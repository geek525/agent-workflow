"""Tests for agent_guard.git_ops using real temporary Git repositories."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from agent_guard.git_ops import (
    _parse_diff_name_status_z,
    _parse_status_porcelain_v2_z,
    canonical_path_key,
    get_changed_files,
    get_head_commit,
    is_repo_case_insensitive,
    normalize_repo_path,
)
from agent_guard.interfaces import ChangedFile, GitError, PathSecurityError

_ZERO_OID = "0" * 40
_SAMPLE_OID = "a" * 40


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=check,
    )


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    # Disable autocrlf noise in tests.
    _git(repo, "config", "core.autocrlf", "false")
    return repo


def _commit_file(repo: Path, rel_path: str, content: str, message: str = "commit") -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", message)
    return get_head_commit(repo)


def _create_dir_link_or_skip(link_path: Path, target_path: Path) -> None:
    """Create a directory symlink (or NTFS junction on Windows without symlink privs)."""
    try:
        os.symlink(target_path, link_path, target_is_directory=True)
        return
    except OSError:
        if sys.platform == "win32":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
                capture_output=True,
                check=False,
            )
            if proc.returncode == 0:
                return
        pytest.skip("OS does not permit creating directory symlinks or junctions.")


# ---------------------------------------------------------------------------
# is_repo_case_insensitive & canonical_path_key
# ---------------------------------------------------------------------------


def test_is_repo_case_insensitive_existing_file_and_empty_dir(tmp_path: Path) -> None:
    non_empty = tmp_path / "non_empty"
    non_empty.mkdir()
    (non_empty / "SampleFile.txt").write_text("hello", encoding="utf-8")

    empty = tmp_path / "empty"
    empty.mkdir()

    res_non_empty = is_repo_case_insensitive(non_empty)
    res_empty = is_repo_case_insensitive(empty)

    assert isinstance(res_non_empty, bool)
    assert res_non_empty == res_empty
    # Probe file must be cleaned up in empty directory.
    assert list(empty.iterdir()) == []
    if sys.platform == "win32":
        assert res_non_empty is True


def test_is_repo_case_insensitive_fallback_on_missing_or_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "does_not_exist"
    assert is_repo_case_insensitive(missing) is (sys.platform == "win32")

    existing = tmp_path / "err_dir"
    existing.mkdir()

    def _boom(_path: Path) -> list[str]:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "listdir", _boom)
    assert is_repo_case_insensitive(existing) is (sys.platform == "win32")


def test_is_repo_case_insensitive_simulated_sensitive_and_insensitive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "sim"
    repo.mkdir()

    # Coexisting entries differing only in case => strictly case-sensitive.
    monkeypatch.setattr(os, "listdir", lambda _p: ["ReadMe.md", "readme.md"])
    assert is_repo_case_insensitive(repo) is False

    # Swapped name raises FileNotFoundError => case-sensitive.
    monkeypatch.setattr(os, "listdir", lambda _p: ["ReadMe.md"])
    real_lstat = os.lstat
    (repo / "ReadMe.md").write_text("x", encoding="utf-8")

    def _fake_lstat_sensitive(p: os.PathLike[str] | str) -> os.stat_result:
        if Path(p).name == "rEADmE.MD":
            raise FileNotFoundError(p)
        return real_lstat(p)

    monkeypatch.setattr(os, "lstat", _fake_lstat_sensitive)
    assert is_repo_case_insensitive(repo) is False

    # Same inode returned for swapped case on macOS => case-insensitive.
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "lstat", lambda _p: real_lstat(repo / "ReadMe.md"))
    assert is_repo_case_insensitive(repo) is True


def test_canonical_path_key(monkeypatch: pytest.MonkeyPatch) -> None:
    assert canonical_path_key("Src/App.py", case_insensitive=True) == "src/app.py"
    assert canonical_path_key("Src/App.py", case_insensitive=False) == "Src/App.py"

    monkeypatch.setattr(sys, "platform", "win32")
    assert canonical_path_key("Src/App.py") == "src/app.py"

    monkeypatch.setattr(sys, "platform", "linux")
    assert canonical_path_key("Src/App.py") == "Src/App.py"


# ---------------------------------------------------------------------------
# normalize_repo_path & path / symlink security
# ---------------------------------------------------------------------------


def test_normalize_repo_path_valid(tmp_path: Path) -> None:
    assert normalize_repo_path(tmp_path, "src\\agent_guard\\./cli.py") == "src/agent_guard/cli.py"
    assert normalize_repo_path(tmp_path, "./a//b/./c/") == "a/b/c"
    assert normalize_repo_path(tmp_path, "dir with spaces/中文 文件.py") == "dir with spaces/中文 文件.py"


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "a\x00b",
        "\x00",
        "/etc/passwd",
        "/",
        "\\Windows\\System32",
        "C:\\repo\\file.py",
        "C:/repo/file.py",
        "c:relative.py",
        "\\\\server\\share\\file.py",
        "//server/share/file.py",
        "\\\\?\\C:\\repo\\file.py",
        "../outside.py",
        "a/../b.py",
        "a/b/..",
        "..",
        ".",
        "./.",
        "./",
    ],
)
def test_normalize_repo_path_rejects_unsafe_inputs(tmp_path: Path, bad_path: str) -> None:
    with pytest.raises(PathSecurityError):
        normalize_repo_path(tmp_path, bad_path)


def test_normalize_repo_path_rejects_real_dir_link_escape_including_missing_target(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    escape_link = repo / "escape_dir"
    _create_dir_link_or_skip(escape_link, outside)

    # Existing target through escaping link must fail.
    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "escape_dir/secret.txt")

    # Non-existent / deleted target through escaping link must ALSO fail.
    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "escape_dir/deleted_file.txt")

    # Remove outside directory so the link becomes dangling; must STILL fail.
    (outside / "secret.txt").unlink()
    outside.rmdir()
    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "escape_dir/ghost.txt")


def test_normalize_repo_path_allows_internal_dir_link(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "real_dir").mkdir(parents=True)
    (repo / "real_dir" / "inside.txt").write_text("ok", encoding="utf-8")

    internal_link = repo / "internal_dir"
    _create_dir_link_or_skip(internal_link, repo / "real_dir")

    assert normalize_repo_path(repo, "internal_dir/inside.txt") == "internal_dir/inside.txt"
    assert normalize_repo_path(repo, "internal_dir/nonexistent.txt") == "internal_dir/nonexistent.txt"


def test_normalize_repo_path_symlink_logic_dangling_chained_and_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test symlink walker branches deterministically even without OS symlink privileges."""
    repo = tmp_path / "repo"
    repo.mkdir()
    resolved_repo = repo.resolve()

    fake_links: dict[Path, str] = {
        resolved_repo / "rel_escape": "../outside/deleted.txt",
        resolved_repo / "sub" / "deep_escape": "../../outside_dir",
        resolved_repo / "abs_escape": str((tmp_path / "outside_abs" / "missing.txt").resolve()),
        resolved_repo / "chain1": "chain2",
        resolved_repo / "chain2": "../escaped_via_chain",
        resolved_repo / "loop1": "loop2",
        resolved_repo / "loop2": "loop1",
        resolved_repo / "safe_rel": "sub/target.txt",
        resolved_repo / "safe_abs": str((resolved_repo / "sub" / "target.txt")),
    }

    real_lstat = os.lstat

    class _FakeStat:
        def __init__(self, mode: int) -> None:
            self.st_mode = mode

    def _fake_lstat(p: os.PathLike[str] | str) -> object:
        path_obj = Path(p)
        if path_obj in fake_links:
            return _FakeStat(stat.S_IFLNK | 0o777)
        return real_lstat(p)

    def _fake_readlink(p: os.PathLike[str] | str) -> str:
        path_obj = Path(p)
        if path_obj in fake_links:
            return fake_links[path_obj]
        raise OSError("not a symlink")

    monkeypatch.setattr(os, "lstat", _fake_lstat)
    monkeypatch.setattr(os, "readlink", _fake_readlink)

    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "rel_escape")
    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "sub/deep_escape/nonexistent.py")
    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "abs_escape")
    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "chain1/file.py")
    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "loop1")

    assert normalize_repo_path(repo, "safe_rel") == "safe_rel"
    assert normalize_repo_path(repo, "safe_abs") == "safe_abs"


# ---------------------------------------------------------------------------
# get_head_commit
# ---------------------------------------------------------------------------


def test_get_head_commit_success_and_errors(tmp_path: Path) -> None:
    # Non-existent dir
    with pytest.raises(GitError):
        get_head_commit(tmp_path / "nope")

    # Non-git dir
    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    with pytest.raises(GitError):
        get_head_commit(non_git)

    # Unborn HEAD (no commits yet)
    repo = _init_repo(tmp_path / "repo")
    with pytest.raises(GitError):
        get_head_commit(repo)

    # Valid commit
    sha = _commit_file(repo, "README.md", "hello\n", "initial")
    expected = _git(repo, "rev-parse", "HEAD").stdout.decode("utf-8").strip()
    assert sha == expected
    assert len(sha) in (40, 64)


# ---------------------------------------------------------------------------
# get_changed_files with real temporary Git repositories
# ---------------------------------------------------------------------------


def test_get_changed_files_clean_modified_staged_untracked_deleted(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _commit_file(repo, "keep.py", "print(1)\n", "base")
    _commit_file(repo, "to_delete.py", "bye\n", "add delete target")
    base = get_head_commit(repo)

    assert get_changed_files(repo, base) == ()

    # Unstaged modification
    (repo / "keep.py").write_text("print(2)\n", encoding="utf-8")
    # Staged addition
    (repo / "staged_new.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "staged_new.py")
    # Untracked file in nested directory (must not collapse to dir name)
    nested = repo / "deep" / "nested" / "untracked.txt"
    nested.parent.mkdir(parents=True)
    nested.write_text("hi\n", encoding="utf-8")
    # Unstaged deletion
    (repo / "to_delete.py").unlink()

    changed = get_changed_files(repo, base)
    assert changed == (
        ChangedFile(path="deep/nested/untracked.txt", kind="untracked"),
        ChangedFile(path="keep.py", kind="modified"),
        ChangedFile(path="staged_new.py", kind="added"),
        ChangedFile(path="to_delete.py", kind="deleted"),
    )


def test_get_changed_files_rename_staged_and_committed_and_merged_with_worktree_mod(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    content = "\n".join(f"line_{i} = {i}" for i in range(40)) + "\n"
    base = _commit_file(repo, "src/old_name.py", content, "base")

    # Staged rename via git mv
    (repo / "src").mkdir(exist_ok=True)
    _git(repo, "mv", "src/old_name.py", "src/new_name.py")
    changed_staged = get_changed_files(repo, base)
    assert changed_staged == (
        ChangedFile(path="src/new_name.py", kind="renamed", orig_path="src/old_name.py"),
    )

    # Commit the rename, then modify the renamed file in working tree!
    # Diff reports renamed(orig_path=src/old_name.py), status reports modified(orig_path=None).
    # Merge MUST preserve BOTH without dropping orig_path.
    _git(repo, "commit", "-m", "rename file")
    (repo / "src/new_name.py").write_text(content + "line_extra = 99\n", encoding="utf-8")

    changed_merged = get_changed_files(repo, base)
    assert ChangedFile(
        path="src/new_name.py", kind="renamed", orig_path="src/old_name.py"
    ) in changed_merged
    assert ChangedFile(path="src/new_name.py", kind="modified", orig_path=None) in changed_merged


def test_get_changed_files_staged_added_then_deleted_preserves_distinct_states(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _commit_file(repo, "base.txt", "base\n", "base")

    # Add file to index, then delete from working tree (status XY == "AD").
    # `git diff <base>` sees no difference between base and worktree, but status reports AD.
    ephemeral = repo / "ephemeral.txt"
    ephemeral.write_text("temp\n", encoding="utf-8")
    _git(repo, "add", "ephemeral.txt")
    ephemeral.unlink()

    changed = get_changed_files(repo, base)
    assert changed == (
        ChangedFile(path="ephemeral.txt", kind="added"),
        ChangedFile(path="ephemeral.txt", kind="deleted"),
    )


def test_get_changed_files_copy_detection_in_real_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "config", "diff.renames", "copies")
    _git(repo, "config", "status.renames", "copies")

    body = "\n".join(f"def fn_{i}(): return {i}" for i in range(40)) + "\n"
    base = _commit_file(repo, "orig.py", body, "base")

    # Copy orig.py -> copied.py and touch orig.py so git's default -C copy detection triggers.
    (repo / "copied.py").write_text(body, encoding="utf-8")
    (repo / "orig.py").write_text(body + "# edited\n", encoding="utf-8")
    _git(repo, "add", "orig.py", "copied.py")

    changed = get_changed_files(repo, base)
    assert ChangedFile(path="copied.py", kind="copied", orig_path="orig.py") in changed
    assert ChangedFile(path="orig.py", kind="modified") in changed


def test_get_changed_files_spaces_and_non_ascii_filenames(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    body = "\n".join(f"内容_{i}" for i in range(30)) + "\n"
    base = _commit_file(repo, "dir with spaces/旧 文件.txt", body, "base")

    # Rename file with spaces & Chinese characters
    _git(repo, "mv", "dir with spaces/旧 文件.txt", "dir with spaces/新 文件.txt")
    # Also add untracked file with spaces & Unicode
    extra = repo / "中文 目录" / "hello 世界.txt"
    extra.parent.mkdir(parents=True)
    extra.write_text("data\n", encoding="utf-8")

    changed = get_changed_files(repo, base)
    assert changed == (
        ChangedFile(
            path="dir with spaces/新 文件.txt",
            kind="renamed",
            orig_path="dir with spaces/旧 文件.txt",
        ),
        ChangedFile(path="中文 目录/hello 世界.txt", kind="untracked"),
    )


def test_get_changed_files_unmerged_conflict_in_real_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _commit_file(repo, "shared.txt", "line1\n", "base")

    _git(repo, "checkout", "-b", "side")
    _commit_file(repo, "shared.txt", "side change\n", "side")

    _git(repo, "checkout", "-")
    _commit_file(repo, "shared.txt", "main change\n", "main")

    # Trigger merge conflict (expected non-zero exit)
    merge_proc = _git(repo, "merge", "side", check=False)
    assert merge_proc.returncode != 0

    changed = get_changed_files(repo, base)
    assert ChangedFile(path="shared.txt", kind="unmerged") in changed


def test_get_changed_files_invalid_base_commit_and_non_git_errors(tmp_path: Path) -> None:
    non_git = tmp_path / "non_git"
    non_git.mkdir()
    with pytest.raises(GitError):
        get_changed_files(non_git, _SAMPLE_OID)

    repo = _init_repo(tmp_path / "repo")
    _commit_file(repo, "a.txt", "a\n", "base")

    for bad_ref in ("", "   ", "--help", "abc def", "a\x00b", "deadbeef" * 5):
        with pytest.raises(GitError):
            get_changed_files(repo, bad_ref)


def test_get_changed_files_rejects_escaping_dir_link_in_repo(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.txt").write_text("secret\n", encoding="utf-8")

    repo = _init_repo(tmp_path / "repo")
    base = _commit_file(repo, "ok.txt", "ok\n", "base")

    _create_dir_link_or_skip(repo / "bad_link", outside)

    with pytest.raises(PathSecurityError):
        get_changed_files(repo, base)


def test_get_changed_files_rejects_escaping_symlink_simulated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify get_changed_files propagates PathSecurityError when a changed path traverses an escaping symlink."""
    repo = _init_repo(tmp_path / "repo")
    base = _commit_file(repo, "ok.txt", "ok\n", "base")

    leak_dir = repo / "escape_dir"
    leak_dir.mkdir()
    (leak_dir / "leak.txt").write_text("secret\n", encoding="utf-8")

    resolved_escape_dir = leak_dir.resolve()
    real_lstat = os.lstat

    class _FakeLinkStat:
        st_mode = stat.S_IFLNK | 0o777

    def _fake_lstat(p: os.PathLike[str] | str) -> object:
        if Path(p) == resolved_escape_dir:
            return _FakeLinkStat()
        return real_lstat(p)

    def _fake_readlink(p: os.PathLike[str] | str) -> str:
        if Path(p) == resolved_escape_dir:
            return "../outside_deleted_dir"
        raise OSError("not a symlink")

    monkeypatch.setattr(os, "lstat", _fake_lstat)
    monkeypatch.setattr(os, "readlink", _fake_readlink)

    with pytest.raises(PathSecurityError):
        get_changed_files(repo, base)


# ---------------------------------------------------------------------------
# Strict NUL & fixed-field-count parser unit tests
# ---------------------------------------------------------------------------


def test_parse_diff_name_status_z_valid_including_newlines_and_copies(tmp_path: Path) -> None:
    raw = (
        b"A\x00dir/line1\nline2.txt\x00"
        b"M\x00with spaces/file.py\x00"
        b"D\x00removed.py\x00"
        b"T\x00type_changed\x00"
        b"U\x00conflict.py\x00"
        b"R085\x00old name.py\x00new\nname.py\x00"
        b"C100\x00src/a.py\x00src/b copy.py\x00"
    )
    records = _parse_diff_name_status_z(tmp_path, raw)
    assert records == [
        ChangedFile(path="dir/line1\nline2.txt", kind="added"),
        ChangedFile(path="with spaces/file.py", kind="modified"),
        ChangedFile(path="removed.py", kind="deleted"),
        ChangedFile(path="type_changed", kind="typechange"),
        ChangedFile(path="conflict.py", kind="unmerged"),
        ChangedFile(path="new\nname.py", kind="renamed", orig_path="old name.py"),
        ChangedFile(path="src/b copy.py", kind="copied", orig_path="src/a.py"),
    ]


@pytest.mark.parametrize(
    "bad_raw",
    [
        b"M\x00a.py",  # missing trailing NUL
        b"\x00",  # empty status token
        b"M\x00a.py\x00\x00",  # trailing empty token
        b"M\x00\xff\xfe\x00",  # invalid UTF-8
        b"X\x00a.py\x00",  # unknown status
        b"B\x00a.py\x00",  # unsupported status
        b"R101\x00a.py\x00b.py\x00",  # score > 100
        b"Rabc\x00a.py\x00b.py\x00",  # non-numeric score
        b"M\x00",  # truncated 1-path record
        b"R100\x00only_orig.py\x00",  # truncated 2-path record
        b"M\x00\x00",  # empty path
        b"C100\x00\x00dst.py\x00",  # empty orig_path
    ],
)
def test_parse_diff_name_status_z_malformed_raises_git_error(
    tmp_path: Path, bad_raw: bytes
) -> None:
    with pytest.raises(GitError):
        _parse_diff_name_status_z(tmp_path, bad_raw)


def test_parse_diff_name_status_z_path_escape_raises_path_security_error(tmp_path: Path) -> None:
    with pytest.raises(PathSecurityError):
        _parse_diff_name_status_z(tmp_path, b"M\x00../escape.py\x00")


def test_parse_status_porcelain_v2_z_valid_all_record_types(tmp_path: Path) -> None:
    raw = (
        f"1 AM N... 000000 100644 100644 {_ZERO_OID} {_SAMPLE_OID} dir/a b\nc.txt\x00"
        f"1 .M S.M. 160000 160000 160000 {_SAMPLE_OID} {_SAMPLE_OID} submod\x00"
        f"2 RM N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} R092 new path.py\x00old path.py\x00"
        f"2 C. N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} C100 copied file.py\x00src file.py\x00"
        f"u UU N... 100644 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} {_SAMPLE_OID} merge file.py\x00"
        f"? untracked/file with space.txt\x00"
    ).encode("utf-8")

    records = _parse_status_porcelain_v2_z(tmp_path, raw)
    assert records == [
        ChangedFile(path="dir/a b\nc.txt", kind="added"),
        ChangedFile(path="dir/a b\nc.txt", kind="modified"),
        ChangedFile(path="submod", kind="modified"),
        ChangedFile(path="new path.py", kind="renamed", orig_path="old path.py"),
        ChangedFile(path="new path.py", kind="modified"),
        ChangedFile(path="copied file.py", kind="copied", orig_path="src file.py"),
        ChangedFile(path="merge file.py", kind="unmerged"),
        ChangedFile(path="untracked/file with space.txt", kind="untracked"),
    ]


@pytest.mark.parametrize(
    "bad_raw",
    [
        b"? a.py",  # missing trailing NUL
        b"\x00",  # empty token
        b"? \xff\xfe\x00",  # invalid UTF-8
        b"! ignored.txt\x00",  # ignored entry not expected
        b"# branch.oid abc\x00",  # header entry not expected
        b"Z unknown\x00",  # unknown prefix
        b"?\x00",  # malformed untracked
        b"? \x00",  # empty untracked path
        b"1 .M N... 100644 100644\x00",  # too few fields for type 1
        f"1 .. N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} a.py\x00".encode(),  # invalid XY ..
        f"1 X. N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} a.py\x00".encode(),  # unknown XY
        f"1 .M BAD! 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} a.py\x00".encode(),  # bad sub
        f"1 .M N... 999999 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} a.py\x00".encode(),  # bad octal mode
        f"1 .M N... 100644 100644 100644 not_a_sha {_SAMPLE_OID} a.py\x00".encode(),  # bad oid
        f"1 .M N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} \x00".encode(),  # empty path
        f"2 R. N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} R100 new.py\x00".encode(),  # missing orig_path
        f"2 R. N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} C100 new.py\x00old.py\x00".encode(),  # mismatched score prefix
        f"2 R. N... 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} R105 new.py\x00old.py\x00".encode(),  # score > 100
        f"u XX N... 100644 100644 100644 100644 {_SAMPLE_OID} {_SAMPLE_OID} {_SAMPLE_OID} c.py\x00".encode(),  # invalid unmerged XY
        b"u UU N... 100644\x00",  # truncated unmerged
    ],
)
def test_parse_status_porcelain_v2_z_malformed_raises_git_error(
    tmp_path: Path, bad_raw: bytes
) -> None:
    with pytest.raises(GitError):
        _parse_status_porcelain_v2_z(tmp_path, bad_raw)


def test_parse_status_porcelain_v2_z_path_escape_raises_path_security_error(
    tmp_path: Path,
) -> None:
    with pytest.raises(PathSecurityError):
        _parse_status_porcelain_v2_z(tmp_path, b"? ../escape.py\x00")
