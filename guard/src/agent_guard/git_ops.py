"""Path security normalization and Git change collection for agent-guard v0.1."""

from __future__ import annotations

import errno
import os
import secrets
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

from agent_guard.interfaces import ChangeKind, ChangedFile, GitError, PathSecurityError

_MAX_SYMLINK_HOPS = 40
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_OCTAL_CHARS = frozenset("01234567")

_DIFF_SINGLE_STATUS_MAP: dict[str, ChangeKind] = {
    "A": "added",
    "M": "modified",
    "D": "deleted",
    "T": "typechange",
    "U": "unmerged",
}

_STATUS_XY_KIND_MAP: dict[str, ChangeKind] = {
    "A": "added",
    "M": "modified",
    "D": "deleted",
    "T": "typechange",
}

_UNMERGED_XY_VALUES = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})

_MISSING_PATH_ERRNOS = frozenset(
    {
        errno.ENOENT,
        errno.ENOTDIR,
        errno.EINVAL,
        errno.ENAMETOOLONG,
    }
)
# Windows error codes for file/path not found or invalid filename syntax.
_MISSING_PATH_WINERRORS = frozenset({2, 3, 123, 206, 267})


def _swap_ascii_case(text: str) -> str:
    """Swap case of ASCII letters only (leaves non-ASCII characters unchanged)."""
    out: list[str] = []
    for ch in text:
        if "a" <= ch <= "z":
            out.append(ch.upper())
        elif "A" <= ch <= "Z":
            out.append(ch.lower())
        else:
            out.append(ch)
    return "".join(out)


def _stat_matches_case_insensitive(orig_path: Path, alt_path: Path) -> bool:
    """Return True if alt_path resolves to the same filesystem object as orig_path."""
    st_orig = os.lstat(orig_path)
    try:
        st_alt = os.lstat(alt_path)
    except FileNotFoundError:
        return False
    if st_orig.st_ino != 0 and st_alt.st_ino != 0:
        return os.path.samestat(st_orig, st_alt)
    return True


def is_repo_case_insensitive(repo_root: Path) -> bool:
    """Probe whether the filesystem hosting `repo_root` is case-insensitive.

    Covers Windows NTFS, case-insensitive macOS APFS/HFS+, Linux filesystems,
    and per-directory case sensitivity. Falls back to `sys.platform == "win32"`
    if probing fails.
    """
    root = Path(repo_root)
    try:
        if not root.is_dir():
            return sys.platform == "win32"

        names = set(os.listdir(root))
        if len({name.casefold() for name in names}) < len(names):
            # Two distinct entries differing only in case coexist -> case-sensitive.
            return False

        for name in sorted(names):
            swapped = _swap_ascii_case(name)
            if swapped == name:
                continue
            try:
                return _stat_matches_case_insensitive(root / name, root / swapped)
            except FileNotFoundError:
                continue

        # Directory has no entries with ASCII letters; create a short-lived probe file.
        probe_name = f".agent_guard_case_probe_{secrets.token_hex(8)}"
        probe_path = root / probe_name
        alt_path = root / _swap_ascii_case(probe_name)
        fd = os.open(probe_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            return _stat_matches_case_insensitive(probe_path, alt_path)
        finally:
            try:
                os.unlink(probe_path)
            except FileNotFoundError:
                pass
    except OSError:
        return sys.platform == "win32"


def _is_within_root(candidate: Path, resolved_root: Path) -> bool:
    """Return True if `candidate` is equal to or inside `resolved_root`."""
    try:
        candidate.relative_to(resolved_root)
        return True
    except ValueError:
        if sys.platform == "win32":
            try:
                Path(os.path.normcase(str(candidate))).relative_to(
                    Path(os.path.normcase(str(resolved_root)))
                )
                return True
            except ValueError:
                return False
        return False


def _is_symlink_or_junction(path: Path) -> bool:
    """Return True if `path` is a symlink or (on Windows) an NTFS junction."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        if (
            exc.errno in _MISSING_PATH_ERRNOS
            or getattr(exc, "winerror", None) in _MISSING_PATH_WINERRORS
        ):
            return False
        raise PathSecurityError(f"Cannot inspect path component {path}: {exc}") from exc

    if stat.S_ISLNK(st.st_mode):
        return True
    if hasattr(os.path, "isjunction") and os.path.isjunction(path):
        return True
    reparse_tag = getattr(st, "st_reparse_tag", 0)
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_tag is not None and reparse_tag == mount_tag:
        return True
    return False


def _strip_windows_extended_prefix(target: str) -> str:
    """Strip Windows `\\\\?\\` extended-length path prefixes returned by readlink."""
    if sys.platform != "win32":
        return target
    if target.startswith("\\\\?\\UNC\\"):
        return "\\\\" + target[8:]
    if target.startswith("\\\\?\\"):
        return target[4:]
    return target


def _is_absolute_link_target(target_str: str) -> bool:
    """Return True if a symlink target is absolute or Windows drive/root-qualified."""
    if target_str.startswith("/") or target_str.startswith("\\"):
        return True
    win_target = PureWindowsPath(target_str)
    if win_target.drive or win_target.root or win_target.is_absolute():
        return True
    return Path(target_str).is_absolute()


def _validate_no_symlink_escape(
    repo_root: Path, parts: list[str], raw_path: str
) -> None:
    """Walk every component along `parts` and reject symlinks escaping `repo_root`."""
    try:
        resolved_root = repo_root.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise PathSecurityError(
            f"Cannot resolve repository root {repo_root}: {exc}"
        ) from exc

    current = resolved_root
    queue: list[str] = list(parts)
    hops = 0

    while queue:
        part = queue.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            if not _is_within_root(current, resolved_root):
                raise PathSecurityError(
                    f"Symlink target escapes repository root: {raw_path!r}"
                )
            continue

        candidate = current / part
        if _is_symlink_or_junction(candidate):
            hops += 1
            if hops > _MAX_SYMLINK_HOPS:
                raise PathSecurityError(
                    f"Symlink loop or excessive indirection in path: {raw_path!r}"
                )
            try:
                target_str = os.readlink(candidate)
            except OSError as exc:
                raise PathSecurityError(
                    f"Failed to read symlink for path {raw_path!r}: {exc}"
                ) from exc

            target_str = _strip_windows_extended_prefix(target_str)
            if _is_absolute_link_target(target_str):
                # Resolve existing prefix of absolute target and verify containment.
                try:
                    resolved_target = Path(target_str).resolve(strict=False)
                except (OSError, RuntimeError) as exc:
                    raise PathSecurityError(
                        f"Symlink target cannot be safely resolved for {raw_path!r}: {exc}"
                    ) from exc
                if not _is_within_root(resolved_target, resolved_root):
                    raise PathSecurityError(
                        f"Symlink escapes repository root: {raw_path!r}"
                    )
                if (
                    resolved_target != resolved_root
                    and _is_symlink_or_junction(resolved_target)
                ):
                    current = resolved_target.parent
                    queue = [resolved_target.name] + queue
                    continue
                current = resolved_target
            else:
                rel_parts = [
                    p
                    for p in target_str.replace("\\", "/").split("/")
                    if p not in ("", ".")
                ]
                queue = rel_parts + queue
            continue

        current = candidate
        if not _is_within_root(current, resolved_root):
            raise PathSecurityError(f"Path escapes repository root: {raw_path!r}")


def normalize_repo_path(repo_root: Path, raw_path: str) -> str:
    """Validate and normalize `raw_path` to a safe repo-relative POSIX path.

    Rejects empty strings, NUL bytes, absolute paths, Windows drive letters,
    UNC prefixes, and `..` segments; normalizes separators to `/`; and walks
    all path components so symlinks/junctions cannot escape `repo_root` even
    when the target file does not exist or has been deleted.
    """
    if not isinstance(raw_path, str) or raw_path == "":
        raise PathSecurityError("Path must be a non-empty string.")
    if "\x00" in raw_path:
        raise PathSecurityError("Path must not contain NUL bytes.")
    if raw_path.startswith("\\\\") or raw_path.startswith("//"):
        raise PathSecurityError(f"UNC paths are not allowed: {raw_path!r}")
    if raw_path.startswith("/") or raw_path.startswith("\\"):
        raise PathSecurityError(f"Absolute paths are not allowed: {raw_path!r}")
    if (
        len(raw_path) >= 2
        and raw_path[0].isascii()
        and raw_path[0].isalpha()
        and raw_path[1] == ":"
    ):
        raise PathSecurityError(f"Windows drive paths are not allowed: {raw_path!r}")

    win_path = PureWindowsPath(raw_path)
    posix_path = PurePosixPath(raw_path)
    if (
        win_path.drive
        or win_path.root
        or win_path.is_absolute()
        or posix_path.is_absolute()
    ):
        raise PathSecurityError(
            f"Absolute or drive-qualified paths are not allowed: {raw_path!r}"
        )

    posix_raw = raw_path.replace("\\", "/")
    parts: list[str] = []
    for segment in posix_raw.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise PathSecurityError(
                f"Parent directory segment '..' is not allowed: {raw_path!r}"
            )
        parts.append(segment)

    if not parts:
        raise PathSecurityError(
            f"Path resolves to repository root or empty: {raw_path!r}"
        )

    _validate_no_symlink_escape(Path(repo_root), parts, raw_path)
    return "/".join(parts)


def canonical_path_key(
    posix_rel_path: str, *, case_insensitive: bool | None = None
) -> str:
    """Return canonical comparison key for a normalized POSIX relative path."""
    if case_insensitive is None:
        case_insensitive = sys.platform == "win32"
    return posix_rel_path.casefold() if case_insensitive else posix_rel_path


def _run_git(repo_root: Path, args: list[str]) -> bytes:
    """Execute a git command in `repo_root` and return raw stdout bytes."""
    root = Path(repo_root)
    if not root.is_dir():
        raise GitError(f"Repository path does not exist or is not a directory: {root}")

    cmd = ["git", "-C", str(root), *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False)
    except OSError as exc:
        raise GitError(f"Failed to execute git command {cmd!r}: {exc}") from exc

    if proc.returncode != 0:
        stderr_text = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(
            f"git command failed (exit {proc.returncode}): {' '.join(args)}"
            + (f": {stderr_text}" if stderr_text else "")
        )
    return proc.stdout


def _is_valid_oid(value: str) -> bool:
    """Return True if `value` looks like a SHA-1 (40) or SHA-256 (64) hex OID."""
    return len(value) in (40, 64) and all(c in _HEX_CHARS for c in value)


def _is_valid_mode(value: str) -> bool:
    """Return True if `value` is a non-empty octal file mode string."""
    return len(value) > 0 and all(c in _OCTAL_CHARS for c in value)


def _is_valid_submodule_field(value: str) -> bool:
    """Validate porcelain v2 `<sub>` 4-character field."""
    if value == "N...":
        return True
    return (
        len(value) == 4
        and value[0] == "S"
        and value[1] in ("C", ".")
        and value[2] in ("M", ".")
        and value[3] in ("U", ".")
    )


def _is_valid_score(score_str: str) -> bool:
    """Validate similarity score string in range 0..100."""
    if not (score_str.isascii() and score_str.isdigit()):
        return False
    score = int(score_str)
    return 0 <= score <= 100


def _split_nul_tokens(raw_output: bytes, *, source: str) -> list[str]:
    """Strictly split NUL-terminated UTF-8 output into string tokens."""
    if raw_output == b"":
        return []
    if not raw_output.endswith(b"\x00"):
        raise GitError(f"Malformed {source} output: missing trailing NUL terminator.")

    raw_tokens = raw_output[:-1].split(b"\x00")
    tokens: list[str] = []
    for raw_token in raw_tokens:
        try:
            tokens.append(raw_token.decode("utf-8", errors="strict"))
        except UnicodeDecodeError as exc:
            raise GitError(
                f"Malformed {source} output: invalid UTF-8 byte sequence."
            ) from exc
    return tokens


def _parse_diff_name_status_z(repo_root: Path, raw_output: bytes) -> list[ChangedFile]:
    """Strictly parse `git diff --name-status -z` output."""
    tokens = _split_nul_tokens(raw_output, source="git diff --name-status -z")
    records: list[ChangedFile] = []
    i = 0
    total = len(tokens)

    while i < total:
        status = tokens[i]
        if not status:
            raise GitError("Malformed git diff record: empty status token.")

        if status in _DIFF_SINGLE_STATUS_MAP:
            if i + 1 >= total:
                raise GitError(
                    f"Malformed git diff record for status {status!r}: missing path token."
                )
            raw_path = tokens[i + 1]
            if not raw_path:
                raise GitError(
                    f"Malformed git diff record for status {status!r}: empty path token."
                )
            norm_path = normalize_repo_path(repo_root, raw_path)
            records.append(
                ChangedFile(path=norm_path, kind=_DIFF_SINGLE_STATUS_MAP[status])
            )
            i += 2
            continue

        if status[0] in ("R", "C") and (
            len(status) == 1 or _is_valid_score(status[1:])
        ):
            if i + 2 >= total:
                raise GitError(
                    f"Malformed git diff record for status {status!r}: "
                    "expected orig_path and new_path tokens."
                )
            raw_orig = tokens[i + 1]
            raw_new = tokens[i + 2]
            if not raw_orig or not raw_new:
                raise GitError(
                    f"Malformed git diff record for status {status!r}: empty path token."
                )
            norm_orig = normalize_repo_path(repo_root, raw_orig)
            norm_new = normalize_repo_path(repo_root, raw_new)
            kind: ChangeKind = "renamed" if status[0] == "R" else "copied"
            records.append(
                ChangedFile(path=norm_new, kind=kind, orig_path=norm_orig)
            )
            i += 3
            continue

        raise GitError(f"Unrecognized git diff status code: {status!r}")

    return records


def _parse_status_porcelain_v2_z(
    repo_root: Path, raw_output: bytes
) -> list[ChangedFile]:
    """Strictly parse `git status --porcelain=v2 -z --untracked-files=all` output."""
    tokens = _split_nul_tokens(raw_output, source="git status --porcelain=v2 -z")
    records: list[ChangedFile] = []
    i = 0
    total = len(tokens)

    while i < total:
        token = tokens[i]
        if not token:
            raise GitError("Malformed git status record: empty token.")

        if token.startswith("1 "):
            fields = token.split(" ", 8)
            if len(fields) != 9:
                raise GitError(
                    f"Malformed git status type-1 record (expected 9 fields): {token!r}"
                )
            _, xy, sub, m_head, m_idx, m_wt, h_head, h_idx, raw_path = fields
            if (
                len(xy) != 2
                or xy == ".."
                or any(ch not in (".", "A", "M", "D", "T") for ch in xy)
            ):
                raise GitError(f"Unrecognized git status type-1 XY code: {xy!r}")
            if not _is_valid_submodule_field(sub):
                raise GitError(f"Malformed git status type-1 submodule field: {sub!r}")
            if not (
                _is_valid_mode(m_head)
                and _is_valid_mode(m_idx)
                and _is_valid_mode(m_wt)
            ):
                raise GitError(f"Malformed git status type-1 file mode in: {token!r}")
            if not (_is_valid_oid(h_head) and _is_valid_oid(h_idx)):
                raise GitError(f"Malformed git status type-1 object hash in: {token!r}")
            if not raw_path:
                raise GitError("Malformed git status type-1 record: empty path.")

            norm_path = normalize_repo_path(repo_root, raw_path)
            for code in xy:
                if code != ".":
                    records.append(
                        ChangedFile(path=norm_path, kind=_STATUS_XY_KIND_MAP[code])
                    )
            i += 1
            continue

        if token.startswith("2 "):
            fields = token.split(" ", 9)
            if len(fields) != 10:
                raise GitError(
                    f"Malformed git status type-2 record (expected 10 fields): {token!r}"
                )
            (
                _,
                xy,
                sub,
                m_head,
                m_idx,
                m_wt,
                h_head,
                h_idx,
                x_score,
                raw_path,
            ) = fields
            if (
                len(xy) != 2
                or xy[0] not in ("R", "C")
                or xy[1] not in (".", "M", "T", "D")
            ):
                raise GitError(f"Unrecognized git status type-2 XY code: {xy!r}")
            if not _is_valid_submodule_field(sub):
                raise GitError(f"Malformed git status type-2 submodule field: {sub!r}")
            if not (
                _is_valid_mode(m_head)
                and _is_valid_mode(m_idx)
                and _is_valid_mode(m_wt)
            ):
                raise GitError(f"Malformed git status type-2 file mode in: {token!r}")
            if not (_is_valid_oid(h_head) and _is_valid_oid(h_idx)):
                raise GitError(f"Malformed git status type-2 object hash in: {token!r}")
            if (
                len(x_score) < 2
                or x_score[0] != xy[0]
                or not _is_valid_score(x_score[1:])
            ):
                raise GitError(f"Malformed git status type-2 score field: {x_score!r}")
            if i + 1 >= total:
                raise GitError(
                    f"Malformed git status type-2 record: missing orig_path token for {raw_path!r}"
                )
            raw_orig = tokens[i + 1]
            if not raw_path or not raw_orig:
                raise GitError("Malformed git status type-2 record: empty path.")

            norm_path = normalize_repo_path(repo_root, raw_path)
            norm_orig = normalize_repo_path(repo_root, raw_orig)
            primary_kind: ChangeKind = "renamed" if xy[0] == "R" else "copied"
            records.append(
                ChangedFile(path=norm_path, kind=primary_kind, orig_path=norm_orig)
            )
            if xy[1] != ".":
                records.append(
                    ChangedFile(path=norm_path, kind=_STATUS_XY_KIND_MAP[xy[1]])
                )
            i += 2
            continue

        if token.startswith("u "):
            fields = token.split(" ", 10)
            if len(fields) != 11:
                raise GitError(
                    f"Malformed git status unmerged record (expected 11 fields): {token!r}"
                )
            _, xy, sub, m1, m2, m3, m_wt, h1, h2, h3, raw_path = fields
            if xy not in _UNMERGED_XY_VALUES:
                raise GitError(f"Unrecognized git status unmerged XY code: {xy!r}")
            if not _is_valid_submodule_field(sub):
                raise GitError(f"Malformed git status unmerged submodule field: {sub!r}")
            if not (
                _is_valid_mode(m1)
                and _is_valid_mode(m2)
                and _is_valid_mode(m3)
                and _is_valid_mode(m_wt)
            ):
                raise GitError(f"Malformed git status unmerged file mode in: {token!r}")
            if not (_is_valid_oid(h1) and _is_valid_oid(h2) and _is_valid_oid(h3)):
                raise GitError(
                    f"Malformed git status unmerged object hash in: {token!r}"
                )
            if not raw_path:
                raise GitError("Malformed git status unmerged record: empty path.")

            norm_path = normalize_repo_path(repo_root, raw_path)
            records.append(ChangedFile(path=norm_path, kind="unmerged"))
            i += 1
            continue

        if token.startswith("? "):
            raw_path = token[2:]
            if not raw_path:
                raise GitError("Malformed git status untracked record: empty path.")
            norm_path = normalize_repo_path(repo_root, raw_path)
            records.append(ChangedFile(path=norm_path, kind="untracked"))
            i += 1
            continue

        raise GitError(f"Unrecognized git status porcelain v2 record: {token!r}")

    return records


def _ensure_git_toplevel(repo_root: Path) -> None:
    """Verify `repo_root` is the Git worktree root, not a subdirectory."""
    prefix = _run_git(repo_root, ["rev-parse", "--show-prefix"]).decode(
        "utf-8", errors="replace"
    ).strip()
    if prefix:
        raise GitError(
            f"Repository path must be the Git worktree root, not a subdirectory "
            f"(prefix={prefix!r}): {repo_root}"
        )


def get_head_commit(repo_root: Path) -> str:
    """Return the full HEAD commit SHA for `repo_root`, or raise `GitError`."""
    root = Path(repo_root)
    _ensure_git_toplevel(root)
    out = _run_git(root, ["rev-parse", "--verify", "HEAD^{commit}"])
    sha = out.decode("utf-8", errors="strict").strip()
    if not _is_valid_oid(sha):
        raise GitError(f"Unexpected HEAD commit SHA format: {sha!r}")
    return sha.lower()


def get_changed_files(repo_root: Path, base_commit: str) -> tuple[ChangedFile, ...]:
    """Collect and merge changed files since `base_commit` plus working-tree status.

    Independently parses:
    - `git -C <repo_root> -c core.quotepath=false -c diff.relative=false diff --name-status -z <sha> --`
    - `git -C <repo_root> -c core.quotepath=false status --porcelain=v2 -z --untracked-files=all`

    Merges by exact `(path, kind, orig_path)` so rename/copy `orig_path` and
    distinct change states are never dropped.
    """
    if (
        not isinstance(base_commit, str)
        or not base_commit
        or "\x00" in base_commit
        or any(ch.isspace() for ch in base_commit)
        or base_commit.startswith("-")
    ):
        raise GitError(f"Invalid base_commit reference: {base_commit!r}")

    root = Path(repo_root)
    _ensure_git_toplevel(root)
    resolved_sha = (
        _run_git(root, ["rev-parse", "--verify", f"{base_commit}^{{commit}}"])
        .decode("utf-8", errors="strict")
        .strip()
    )
    if not _is_valid_oid(resolved_sha):
        raise GitError(f"Invalid resolved base_commit SHA: {resolved_sha!r}")

    diff_stdout = _run_git(
        root,
        [
            "-c",
            "core.quotepath=false",
            "-c",
            "diff.relative=false",
            "diff",
            "--name-status",
            "-z",
            resolved_sha,
            "--",
        ],
    )
    status_stdout = _run_git(
        root,
        [
            "-c",
            "core.quotepath=false",
            "status",
            "--porcelain=v2",
            "-z",
            "--untracked-files=all",
        ],
    )

    diff_records = _parse_diff_name_status_z(root, diff_stdout)
    status_records = _parse_status_porcelain_v2_z(root, status_stdout)

    merged: dict[tuple[str, ChangeKind, str | None], ChangedFile] = {}
    for rec in (*diff_records, *status_records):
        merged[(rec.path, rec.kind, rec.orig_path)] = rec

    return tuple(
        sorted(merged.values(), key=lambda c: (c.path, c.kind, c.orig_path or ""))
    )
