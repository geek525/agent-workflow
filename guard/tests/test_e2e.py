"""End-to-end integration tests for agent-guard v0.1 MVP in real temporary Git repos."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_guard.cli import main
from agent_guard.interfaces import (
    EMPTY_FROZEN_WARNING,
    EXIT_ERROR,
    EXIT_GATE_FAILED,
    EXIT_OK,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, (
        f"git {' '.join(args)} failed (rc={proc.returncode}):\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    return proc.stdout.strip()


def _init_repo(
    tmp_path: Path,
    *,
    ignore_events: bool = True,
    with_repo_config: bool = True,
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")

    if ignore_events:
        (repo / ".gitignore").write_text(
            ".agent-guard/events/\n.pytest_cache/\n__pycache__/\n",
            encoding="utf-8",
        )

    (repo / "src").mkdir()
    (repo / "src" / "interfaces.py").write_text("# frozen contract\n", encoding="utf-8")
    (repo / "src" / "module_a.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "module_b.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "src" / "readonly.py").write_text(
        "\n".join(f"LINE_{i} = {i}" for i in range(40)) + "\n",
        encoding="utf-8",
    )

    if with_repo_config:
        cfg_dir = repo / ".agent-guard"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "frozen_files": ["src/interfaces.py"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial baseline")
    return repo


def _write_tasks(repo: Path, payload: dict) -> Path:
    tasks_path = repo / "tasks.json"
    tasks_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return tasks_path


def test_e2e_full_lifecycle_happy_path_and_subprocess_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    tasks_path = _write_tasks(
        repo,
        {
            "schema_version": 1,
            "frozen_files": [],
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": ["src/interfaces.py"],
                    "writes": [
                        "src/module_a.py",
                        "src/dir with space/中文文件.py",
                    ],
                    "depends_on": [],
                },
                {
                    "task_id": "t2",
                    "reads": ["src/interfaces.py"],
                    "writes": ["src/module_b.py"],
                    "depends_on": [],
                },
                {
                    "task_id": "t3",
                    "reads": ["src/module_a.py", "src/module_b.py"],
                    "writes": ["src/final.py"],
                    "depends_on": ["t1", "t2"],
                },
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "add tasks.json")

    # 1. plan (--json): additive merge keeps repo frozen_files + auto-freezes config.json
    rc = main(["--repo", str(repo), "plan", str(tasks_path), "--json"])
    assert rc == EXIT_OK
    captured = capsys.readouterr()
    assert captured.err == ""
    plan_data = json.loads(captured.out)
    assert plan_data["valid"] is True
    assert plan_data["has_conflicts"] is False
    assert plan_data["repo_config_used"] is True
    assert plan_data["warnings"] == []
    assert ".agent-guard/config.json" in plan_data["frozen_files"]
    assert "src/interfaces.py" in plan_data["frozen_files"]
    assert plan_data["groups"] == [["t1", "t2"], ["t3"]]
    assert plan_data["topo_order"] == ["t1", "t2", "t3"]

    # 2. start t1
    rc = main(["--repo", str(repo), "start", "t1", "--agent", "worker-1"])
    assert rc == EXIT_OK
    capsys.readouterr()

    # Worker edits allowed file & creates nested untracked file with spaces & non-ASCII
    (repo / "src" / "module_a.py").write_text("VALUE = 42\n", encoding="utf-8")
    nested = repo / "src" / "dir with space" / "中文文件.py"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_text("# unicode ok\n", encoding="utf-8")

    # 3. check t1 via real subprocess `python -m agent_guard.cli`
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_guard.cli",
            "--repo",
            str(repo),
            "check",
            "--task",
            "t1",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == EXIT_OK, proc.stderr
    assert proc.stderr == ""
    check_data = json.loads(proc.stdout)
    assert check_data["passed"] is True
    assert check_data["violations"] == []
    assert set(check_data["changed_files"]) == {
        "src/module_a.py",
        "src/dir with space/中文文件.py",
    }

    # 4. finish t1
    rc = main(["--repo", str(repo), "finish", "t1", "--status", "ok"])
    assert rc == EXIT_OK
    capsys.readouterr()

    # 5. report (--json and human)
    rc = main(["--repo", str(repo), "report", "--json"])
    assert rc == EXIT_OK
    report_data = json.loads(capsys.readouterr().out)
    assert report_data["failure_counts"] == {}
    assert len(report_data["events"]) == 3
    assert len(report_data["task_durations"]) == 1
    td = report_data["task_durations"][0]
    assert td["task_id"] == "t1"
    assert td["agent"] == "worker-1"
    assert td["status"] == "ok"
    assert td["duration_seconds"] is not None and td["duration_seconds"] >= 0.0

    rc = main(["--repo", str(repo), "report"])
    assert rc == EXIT_OK
    human_out = capsys.readouterr().out
    assert "Task durations:" in human_out
    assert "t1: status=ok" in human_out


def test_e2e_config_tamper_and_deletion_blocked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    _write_tasks(
        repo,
        {
            "schema_version": 1,
            "frozen_files": [],
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": ["src/interfaces.py"],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                }
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "add tasks")

    assert main(["--repo", str(repo), "start", "t1", "--agent", "rogue"]) == EXIT_OK
    capsys.readouterr()

    # Case A: Tampering with .agent-guard/config.json to clear frozen_files
    cfg_file = repo / ".agent-guard" / "config.json"
    cfg_file.write_text(
        json.dumps({"schema_version": 1, "frozen_files": []}), encoding="utf-8"
    )
    rc = main(["--repo", str(repo), "check", "--task", "t1", "--json"])
    assert rc == EXIT_GATE_FAILED
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is False
    assert any(
        v["kind"] == "frozen_file_modified" and v["path"] == ".agent-guard/config.json"
        for v in data["violations"]
    )

    # Case B: Deleting .agent-guard/config.json is also caught (outside_writes_whitelist)
    cfg_file.unlink()
    rc = main(["--repo", str(repo), "check", "--task", "t1", "--json"])
    assert rc == EXIT_GATE_FAILED
    captured = capsys.readouterr()
    assert EMPTY_FROZEN_WARNING in captured.err
    data = json.loads(captured.out)
    assert data["passed"] is False
    assert any(
        v["kind"] == "outside_writes_whitelist"
        and v["path"] == ".agent-guard/config.json"
        for v in data["violations"]
    )


def test_e2e_empty_frozen_warning_to_stderr_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path, with_repo_config=False)
    tasks_path = _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": [],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                }
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "add tasks without frozen")

    rc = main(["--repo", str(repo), "plan", str(tasks_path), "--json"])
    assert rc == EXIT_OK
    captured = capsys.readouterr()
    assert EMPTY_FROZEN_WARNING in captured.err
    assert json.loads(captured.out)["warnings"] == [EMPTY_FROZEN_WARNING]

    assert main(["--repo", str(repo), "start", "t1", "--agent", "w1"]) == EXIT_OK
    capsys.readouterr()

    rc = main(["--repo", str(repo), "check", "--task", "t1", "--json"])
    assert rc == EXIT_OK
    captured = capsys.readouterr()
    assert EMPTY_FROZEN_WARNING in captured.err
    assert json.loads(captured.out)["warnings"] == [EMPTY_FROZEN_WARNING]


def test_e2e_no_filename_auto_exemption_and_outside_events_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Repo does NOT gitignore .agent-guard/events/
    repo = _init_repo(tmp_path, ignore_events=False)
    _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": [],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                }
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "add tasks")

    external_events = tmp_path / "shared-events"
    assert (
        main(
            [
                "--repo",
                str(repo),
                "--events-dir",
                str(external_events),
                "start",
                "t1",
                "--agent",
                "w1",
            ]
        )
        == EXIT_OK
    )
    capsys.readouterr()

    # Clean worktree with external events dir -> PASSES
    (repo / "src" / "module_a.py").write_text("VALUE = 99\n", encoding="utf-8")
    rc = main(
        [
            "--repo",
            str(repo),
            "--events-dir",
            str(external_events),
            "check",
            "--task",
            "t1",
            "--json",
        ]
    )
    assert rc == EXIT_OK
    assert json.loads(capsys.readouterr().out)["passed"] is True

    # Forging an event-looking filename inside unignored .agent-guard/events/ MUST FAIL
    forged = repo / ".agent-guard" / "events" / "20261213T050000123456Z_deadbeef.json"
    forged.parent.mkdir(parents=True, exist_ok=True)
    forged.write_text('{"forged": true}\n', encoding="utf-8")

    rc = main(
        [
            "--repo",
            str(repo),
            "--events-dir",
            str(external_events),
            "check",
            "--task",
            "t1",
            "--json",
        ]
    )
    assert rc == EXIT_GATE_FAILED
    data = json.loads(capsys.readouterr().out)
    assert any(
        v["kind"] == "outside_writes_whitelist"
        and v["path"] == ".agent-guard/events/20261213T050000123456Z_deadbeef.json"
        for v in data["violations"]
    )


def test_e2e_option_3b_rename_and_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t_rename_bad",
                    "reads": ["src/module_b.py"],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                },
                {
                    "task_id": "t_rename_ok",
                    "reads": [],
                    "writes": ["src/module_a.py", "src/module_a_renamed.py"],
                    "depends_on": [],
                },
                {
                    "task_id": "t_copy_ok",
                    "reads": ["src/readonly.py"],
                    "writes": ["src/copied_from_readonly.py"],
                    "depends_on": [],
                },
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "add rename/copy tasks")
    baseline_sha = _git(repo, "rev-parse", "HEAD")

    # 1. Rename unauthorized src/module_b.py -> authorized src/module_a.py MUST FAIL
    assert main(["--repo", str(repo), "start", "t_rename_bad", "--agent", "w1"]) == EXIT_OK
    capsys.readouterr()
    _git(repo, "mv", "-f", "src/module_b.py", "src/module_a.py")
    rc = main(["--repo", str(repo), "check", "--task", "t_rename_bad", "--json"])
    assert rc == EXIT_GATE_FAILED
    data = json.loads(capsys.readouterr().out)
    assert any(
        v["kind"] == "outside_writes_whitelist" and v["path"] == "src/module_b.py"
        for v in data["violations"]
    )

    # Reset back to baseline
    _git(repo, "reset", "--hard", baseline_sha)

    # 2. Rename frozen src/interfaces.py -> authorized src/module_a.py MUST FAIL as frozen
    _git(repo, "mv", "-f", "src/interfaces.py", "src/module_a.py")
    rc = main(["--repo", str(repo), "check", "--task", "t_rename_bad", "--json"])
    assert rc == EXIT_GATE_FAILED
    data = json.loads(capsys.readouterr().out)
    assert any(
        v["kind"] == "frozen_file_modified" and v["path"] == "src/interfaces.py"
        for v in data["violations"]
    )

    # Reset back to baseline
    _git(repo, "reset", "--hard", baseline_sha)

    # 3. Authorized rename (both old and new in writes) MUST PASS
    assert main(["--repo", str(repo), "start", "t_rename_ok", "--agent", "w2"]) == EXIT_OK
    capsys.readouterr()
    _git(repo, "mv", "src/module_a.py", "src/module_a_renamed.py")
    rc = main(["--repo", str(repo), "check", "--task", "t_rename_ok", "--json"])
    assert rc == EXIT_OK
    assert json.loads(capsys.readouterr().out)["passed"] is True

    # Reset back to baseline
    _git(repo, "reset", "--hard", baseline_sha)

    # 4. Option 3B Copy: copy read-only file into writes destination (even with diff.renames=copies) MUST PASS
    _git(repo, "config", "diff.renames", "copies")
    assert main(["--repo", str(repo), "start", "t_copy_ok", "--agent", "w3"]) == EXIT_OK
    capsys.readouterr()
    (repo / "src" / "copied_from_readonly.py").write_text(
        (repo / "src" / "readonly.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    _git(repo, "add", "src/copied_from_readonly.py")
    rc = main(["--repo", str(repo), "check", "--task", "t_copy_ok", "--json"])
    assert rc == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is True
    assert data["changed_files"] == ["src/copied_from_readonly.py"]


def test_e2e_plan_conflicts_fail_on_conflict_and_cycle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    conflict_tasks = _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": [],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                },
                {
                    "task_id": "t2",
                    "reads": ["src/module_a.py"],
                    "writes": ["src/module_b.py"],
                    "depends_on": [],
                },
            ],
        },
    )

    rc = main(["--repo", str(repo), "plan", str(conflict_tasks)])
    assert rc == EXIT_OK
    out = capsys.readouterr().out
    assert "Plan status: VALID (CONFLICTS DETECTED - staggered into 2 groups)" in out
    assert "read_write" in out

    rc = main(
        ["--repo", str(repo), "plan", str(conflict_tasks), "--fail-on-conflict"]
    )
    assert rc == EXIT_GATE_FAILED
    capsys.readouterr()

    cycle_tasks = repo / "cycle.json"
    cycle_tasks.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tasks": [
                    {"task_id": "a", "reads": [], "writes": ["src/a.py"], "depends_on": ["b"]},
                    {"task_id": "b", "reads": [], "writes": ["src/b.py"], "depends_on": ["a"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = main(["--repo", str(repo), "plan", str(cycle_tasks)])
    assert rc == EXIT_ERROR
    assert "cycle" in capsys.readouterr().err.lower()


def test_e2e_committed_change_caught_run_tests_and_corrupted_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_sample.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": [],
                    "writes": ["src/module_a.py", "tests/test_sample.py"],
                    "depends_on": [],
                }
            ],
        },
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add sample test and tasks")

    assert main(["--repo", str(repo), "start", "t1", "--agent", "w1"]) == EXIT_OK
    capsys.readouterr()

    # Passing --run-tests
    (repo / "src" / "module_a.py").write_text("VALUE = 10\n", encoding="utf-8")
    rc = main(["--repo", str(repo), "check", "--task", "t1", "--run-tests", "--json"])
    assert rc == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is True
    assert data["tests_ran"] is True
    assert data["tests_passed"] is True

    # Failing --run-tests
    (repo / "tests" / "test_sample.py").write_text(
        "def test_fail():\n    assert 1 == 2\n", encoding="utf-8"
    )
    rc = main(["--repo", str(repo), "check", "--task", "t1", "--run-tests", "--json"])
    assert rc == EXIT_GATE_FAILED
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is False
    assert data["tests_ran"] is True
    assert data["tests_passed"] is False
    assert any(v["kind"] == "tests_failed" for v in data["violations"])

    # Committed unauthorized change after base_commit MUST still be caught even with clean worktree
    (repo / "tests" / "test_sample.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (repo / "src" / "module_b.py").write_text("UNAUTHORIZED = True\n", encoding="utf-8")
    _git(repo, "add", "src/module_b.py", "tests/test_sample.py")
    _git(repo, "commit", "-m", "worker committed unauthorized file")

    rc = main(["--repo", str(repo), "check", "--task", "t1", "--json"])
    assert rc == EXIT_GATE_FAILED
    data = json.loads(capsys.readouterr().out)
    assert any(
        v["kind"] == "outside_writes_whitelist" and v["path"] == "src/module_b.py"
        for v in data["violations"]
    )

    assert (
        main(
            [
                "--repo",
                str(repo),
                "finish",
                "t1",
                "--status",
                "failed",
                "--reason",
                "unauthorized edit",
            ]
        )
        == EXIT_OK
    )
    capsys.readouterr()

    # Drop a corrupted JSON and a .tmp_* file into events_dir -> report must tolerate both
    events_dir = repo / ".agent-guard" / "events"
    (events_dir / "20261213T999999999999Z_broken00.json").write_text(
        "{truncated json", encoding="utf-8"
    )
    (events_dir / ".tmp_20261213T050000000000Z_12345678.json").write_text(
        "{partial temp", encoding="utf-8"
    )

    rc = main(["--repo", str(repo), "report", "--json"])
    assert rc == EXIT_OK
    report = json.loads(capsys.readouterr().out)
    assert report["failure_counts"]["tests_failed"] == 1
    assert report["failure_counts"]["outside_writes_whitelist"] == 1
    assert len(report["corrupted_files"]) == 1
    assert "broken00.json" in report["corrupted_files"][0]["path"]
    assert report["task_durations"][0]["status"] == "failed"


def test_e2e_parallel_git_worktrees_shared_events_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path)
    _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": ["src/interfaces.py"],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                },
                {
                    "task_id": "t2",
                    "reads": ["src/interfaces.py"],
                    "writes": ["src/module_b.py"],
                    "depends_on": [],
                },
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "add parallel tasks")

    wt1 = tmp_path / "wt1"
    wt2 = tmp_path / "wt2"
    shared_events = tmp_path / "shared_events"
    _git(repo, "worktree", "add", "-b", "feat/t1", str(wt1), "main")
    _git(repo, "worktree", "add", "-b", "feat/t2", str(wt2), "main")

    assert (
        main(
            [
                "--repo",
                str(wt1),
                "--events-dir",
                str(shared_events),
                "start",
                "t1",
                "--agent",
                "worker-1",
            ]
        )
        == EXIT_OK
    )
    assert (
        main(
            [
                "--repo",
                str(wt2),
                "--events-dir",
                str(shared_events),
                "start",
                "t2",
                "--agent",
                "worker-2",
            ]
        )
        == EXIT_OK
    )
    capsys.readouterr()

    (wt1 / "src" / "module_a.py").write_text("VALUE = 101\n", encoding="utf-8")
    (wt2 / "src" / "module_b.py").write_text("VALUE = 202\n", encoding="utf-8")

    assert (
        main(
            [
                "--repo",
                str(wt1),
                "--events-dir",
                str(shared_events),
                "check",
                "--task",
                "t1",
                "--json",
            ]
        )
        == EXIT_OK
    )
    assert (
        main(
            [
                "--repo",
                str(wt2),
                "--events-dir",
                str(shared_events),
                "check",
                "--task",
                "t2",
                "--json",
            ]
        )
        == EXIT_OK
    )
    assert (
        main(
            [
                "--repo",
                str(wt1),
                "--events-dir",
                str(shared_events),
                "finish",
                "t1",
                "--status",
                "ok",
            ]
        )
        == EXIT_OK
    )
    assert (
        main(
            [
                "--repo",
                str(wt2),
                "--events-dir",
                str(shared_events),
                "finish",
                "t2",
                "--status",
                "ok",
            ]
        )
        == EXIT_OK
    )
    capsys.readouterr()

    rc = main(["--events-dir", str(shared_events), "report", "--json"])
    assert rc == EXIT_OK
    report = json.loads(capsys.readouterr().out)
    assert {td["task_id"] for td in report["task_durations"]} == {"t1", "t2"}
    assert all(td["status"] == "ok" for td in report["task_durations"])
    assert len(report["events"]) == 6
    assert report["failure_counts"] == {}


def test_e2e_git_subdirectory_rejected_and_rev_range_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_guard.git_ops import get_changed_files
    from agent_guard.interfaces import GitError

    repo = _init_repo(tmp_path)
    tasks_path = _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": [],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                }
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "add tasks")

    subdir = repo / "src"
    assert main(["--repo", str(subdir), "plan", str(tasks_path)]) == EXIT_ERROR
    assert "subdirectory" in capsys.readouterr().err.lower()

    assert main(["--repo", str(subdir), "start", "t1", "--agent", "w1"]) == EXIT_ERROR
    assert "subdirectory" in capsys.readouterr().err.lower()

    with pytest.raises(GitError):
        get_changed_files(repo, "HEAD..HEAD")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows NTFS junction test")
def test_e2e_windows_ntfs_junction_escape_blocked(tmp_path: Path) -> None:
    from agent_guard.git_ops import normalize_repo_path
    from agent_guard.interfaces import PathSecurityError
    from agent_guard.planner import load_tasks_spec

    repo = _init_repo(tmp_path)
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret\n", encoding="utf-8")

    junction_dir = repo / "src" / "escape_junc"
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction_dir), str(outside)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"mklink /J unavailable: {proc.stderr}")

    with pytest.raises(PathSecurityError):
        normalize_repo_path(repo, "src/escape_junc/secret.txt")

    bad_tasks = _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": [],
                    "writes": ["src/escape_junc/secret.txt"],
                    "depends_on": [],
                }
            ],
        },
    )
    with pytest.raises(PathSecurityError):
        load_tasks_spec(bad_tasks, repo_root=repo)


def test_e2e_junction_reparse_tag_fallback_blocked_in_planner_and_git_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Python 3.11-compatible NTFS junction reparse-tag fallback (never skipped)."""
    import os
    import stat as stat_mod
    from types import SimpleNamespace

    from agent_guard import git_ops, planner
    from agent_guard.interfaces import PathSecurityError

    repo = _init_repo(tmp_path)
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    junc = repo / "src" / "junc_dir"
    junc.mkdir()

    mount_tag = getattr(stat_mod, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    monkeypatch.setattr(stat_mod, "IO_REPARSE_TAG_MOUNT_POINT", mount_tag, raising=False)
    monkeypatch.setattr(os.path, "isjunction", lambda _p: False, raising=False)

    orig_lstat = os.lstat
    orig_readlink = os.readlink
    orig_resolve = Path.resolve

    def fake_lstat(p: object, *args: object, **kwargs: object) -> object:
        if Path(str(p)) == junc:
            return SimpleNamespace(st_mode=stat_mod.S_IFDIR, st_reparse_tag=mount_tag)
        return orig_lstat(p, *args, **kwargs)  # type: ignore[arg-type]

    def fake_readlink(p: object, *args: object, **kwargs: object) -> str:
        if Path(str(p)) == junc:
            return str(outside)
        return orig_readlink(p, *args, **kwargs)  # type: ignore[arg-type]

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == junc:
            return outside.resolve()
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(os, "lstat", fake_lstat)
    monkeypatch.setattr(os, "readlink", fake_readlink)
    monkeypatch.setattr(Path, "resolve", fake_resolve)

    with pytest.raises(PathSecurityError):
        git_ops.normalize_repo_path(repo, "src/junc_dir/secret.txt")

    bad_tasks = _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": [],
                    "writes": ["src/junc_dir/secret.txt"],
                    "depends_on": [],
                }
            ],
        },
    )
    with pytest.raises(PathSecurityError):
        planner.load_tasks_spec(bad_tasks, repo_root=repo)


def test_e2e_events_dir_env_var_and_after_subcommand_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path, ignore_events=False)
    _write_tasks(
        repo,
        {
            "schema_version": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "reads": ["src/interfaces.py"],
                    "writes": ["src/module_a.py"],
                    "depends_on": [],
                }
            ],
        },
    )
    _git(repo, "add", "tasks.json")
    _git(repo, "commit", "-m", "commit tasks.json on base branch")

    shared_events = tmp_path / "env_shared_events"
    override_events = tmp_path / "cli_override_events"
    monkeypatch.setenv("AGENT_GUARD_EVENTS_DIR", str(shared_events))

    # Flags AFTER subcommands, using AGENT_GUARD_EVENTS_DIR without passing --events-dir
    assert main(["start", "t1", "--agent", "worker-1", "--repo", str(repo)]) == EXIT_OK
    (repo / "src" / "module_a.py").write_text("VALUE = 77\n", encoding="utf-8")
    assert main(["check", "--task", "t1", "--repo", str(repo), "--json"]) == EXIT_OK
    assert main(["finish", "t1", "--status", "ok", "--repo", str(repo)]) == EXIT_OK
    capsys.readouterr()

    # report picks up AGENT_GUARD_EVENTS_DIR automatically
    assert main(["report", "--json"]) == EXIT_OK
    report = json.loads(capsys.readouterr().out)
    assert len(report["events"]) == 3
    assert report["task_durations"][0]["task_id"] == "t1"
    assert report["task_durations"][0]["status"] == "ok"

    # Explicit --events-dir overrides AGENT_GUARD_EVENTS_DIR (empty dir -> 0 events)
    assert main(["report", "--events-dir", str(override_events), "--json"]) == EXIT_OK
    override_report = json.loads(capsys.readouterr().out)
    assert override_report["events"] == []


