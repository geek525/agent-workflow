"""Unit tests for agent_guard.checker and agent_guard.cli using stub GuardServices."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Sequence

import pytest

from agent_guard.checker import MAX_TEST_SUMMARY_LINES, run_check, run_pytest
from agent_guard.cli import build_parser, main
from agent_guard.interfaces import (
    EMPTY_FROZEN_WARNING,
    EVENTS_REL_DIR,
    EXIT_ERROR,
    EXIT_GATE_FAILED,
    EXIT_OK,
    SCHEMA_VERSION,
    ChangedFile,
    CheckResultEvent,
    CheckViolation,
    CorruptedEventFile,
    CycleError,
    EventReadResult,
    FileConflict,
    GitError,
    GuardEvent,
    GuardServices,
    PathSecurityError,
    PlanResult,
    ReportSummary,
    StateError,
    TaskDuration,
    TaskFinishEvent,
    TasksConfig,
    TaskSpec,
    TaskStartEvent,
    TestRunResult as _TestRunResult,
    ValidationError,
)


# ---------------------------------------------------------------------------
# Stub helpers (zero dependency on unmerged T1-T3 modules)
# ---------------------------------------------------------------------------


def _stub_normalize(repo_root: Path, raw_path: str) -> str:
    if not raw_path or "\x00" in raw_path:
        raise PathSecurityError(f"Invalid path: {raw_path!r}")
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith("/") or ".." in normalized.split("/"):
        raise PathSecurityError(f"Path escapes repo root: {raw_path!r}")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _stub_canonical_key(
    posix_rel_path: str, *, case_insensitive: bool | None = None
) -> str:
    ci = (sys.platform == "win32") if case_insensitive is None else case_insensitive
    return posix_rel_path.lower() if ci else posix_rel_path


def _make_stub_services(
    *,
    case_insensitive: bool = False,
    head_commit: str = "a" * 40,
    changed_files: Sequence[ChangedFile] = (),
    config: TasksConfig | None = None,
    plan_result: PlanResult | None = None,
    initial_events: Sequence[GuardEvent] = (),
    corrupted_files: Sequence[CorruptedEventFile] = (),
    report_summary: ReportSummary | None = None,
    test_result: _TestRunResult | None = None,
    recorded_events: list[tuple[Path, GuardEvent]] | None = None,
    probe_calls: list[Path] | None = None,
    load_error: Exception | None = None,
    plan_error: Exception | None = None,
    head_error: Exception | None = None,
    changed_error: Exception | None = None,
    normalize_fn: Any = None,
) -> GuardServices:
    """Build a self-contained stub GuardServices bundle for isolated T4 tests."""
    events_store: list[GuardEvent] = list(initial_events)
    written = recorded_events if recorded_events is not None else []
    probes = probe_calls if probe_calls is not None else []

    default_config = config or TasksConfig(
        schema_version=SCHEMA_VERSION,
        frozen_files=("src/agent_guard/interfaces.py",),
        tasks=(
            TaskSpec(
                task_id="t1",
                reads=("ARCHITECTURE.md",),
                writes=("src/agent_guard/checker.py", "tests/test_checker_cli.py"),
                depends_on=(),
            ),
        ),
        repo_config_used=False,
    )

    default_plan = plan_result or PlanResult(
        topo_order=tuple(t.task_id for t in default_config.tasks),
        groups=(tuple(t.task_id for t in default_config.tasks),),
        conflicts=(),
    )

    def is_repo_case_insensitive(repo_root: Path) -> bool:
        probes.append(repo_root)
        return case_insensitive

    def get_head_commit(repo_root: Path) -> str:
        if head_error is not None:
            raise head_error
        return head_commit

    def get_changed_files(
        repo_root: Path, base_commit: str
    ) -> tuple[ChangedFile, ...]:
        if changed_error is not None:
            raise changed_error
        return tuple(changed_files)

    def write_event(events_dir: Path, event: GuardEvent) -> Path:
        events_store.append(event)
        written.append((events_dir, event))
        return events_dir / f"event_{len(written)}.json"

    def read_events(events_dir: Path) -> EventReadResult:
        return EventReadResult(
            events=tuple(events_store),
            corrupted_files=tuple(corrupted_files),
        )

    def find_latest_task_start(
        events: Sequence[GuardEvent], task_id: str
    ) -> TaskStartEvent | None:
        latest: TaskStartEvent | None = None
        for ev in events:
            if isinstance(ev, TaskStartEvent) and ev.task_id == task_id:
                latest = ev
        return latest

    def build_report(read_result: EventReadResult) -> ReportSummary:
        if report_summary is not None:
            return report_summary
        return ReportSummary(
            task_durations=(),
            failure_counts={},
            events=read_result.events,
            corrupted_files=read_result.corrupted_files,
        )

    def load_tasks_spec(
        tasks_path: Path,
        *,
        repo_root: Path | None = None,
        case_insensitive: bool | None = None,
    ) -> TasksConfig:
        if load_error is not None:
            raise load_error
        return default_config

    def analyze_plan(
        cfg: TasksConfig, *, case_insensitive: bool | None = None
    ) -> PlanResult:
        if plan_error is not None:
            raise plan_error
        return default_plan

    def run_tests_stub(
        repo_root: Path, test_command: Sequence[str] | None = None
    ) -> _TestRunResult:
        return test_result or _TestRunResult(passed=True, returncode=0, summary="1 passed")

    return GuardServices(
        is_repo_case_insensitive=is_repo_case_insensitive,
        normalize_repo_path=normalize_fn or _stub_normalize,
        canonical_path_key=_stub_canonical_key,
        get_head_commit=get_head_commit,
        get_changed_files=get_changed_files,
        write_event=write_event,
        read_events=read_events,
        find_latest_task_start=find_latest_task_start,
        build_report=build_report,
        load_tasks_spec=load_tasks_spec,
        analyze_plan=analyze_plan,
        run_tests=run_tests_stub,
        run_check=None,
    )


def _start_event(task_id: str = "t1", base_commit: str = "a" * 40) -> TaskStartEvent:
    return TaskStartEvent(
        schema_version=SCHEMA_VERSION,
        event_type="task_start",
        timestamp="2026-12-13T05:00:00.000000Z",
        task_id=task_id,
        agent="worker-1",
        base_commit=base_commit,
    )


# ---------------------------------------------------------------------------
# checker.run_pytest tests
# ---------------------------------------------------------------------------


def test_run_pytest_passes(tmp_path: Path) -> None:
    result = run_pytest(
        tmp_path,
        test_command=[sys.executable, "-c", "print('ok line 1'); print('ok line 2')"],
    )
    assert result.passed is True
    assert result.returncode == 0
    assert "ok line 2" in result.summary


def test_run_pytest_caps_failure_summary_to_last_20_lines(tmp_path: Path) -> None:
    script = "import sys\nfor i in range(1, 51):\n    print(f'line-{i}')\nsys.exit(1)\n"
    result = run_pytest(tmp_path, test_command=[sys.executable, "-c", script])

    assert result.passed is False
    assert result.returncode == 1
    lines = result.summary.splitlines()
    assert len(lines) == MAX_TEST_SUMMARY_LINES == 20
    assert lines[0] == "line-31"
    assert lines[-1] == "line-50"


def test_run_pytest_handles_missing_binary(tmp_path: Path) -> None:
    result = run_pytest(
        tmp_path, test_command=["definitely-nonexistent-binary-agent-guard-xyz"]
    )
    assert result.passed is False
    assert result.returncode == 127
    assert "Failed to execute test command" in result.summary


def test_run_pytest_rejects_empty_command(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        run_pytest(tmp_path, test_command=[])


# ---------------------------------------------------------------------------
# checker.run_check tests
# ---------------------------------------------------------------------------


def test_run_check_passes_within_writes_and_probes_case_sensitivity(
    tmp_path: Path,
) -> None:
    recorded: list[tuple[Path, GuardEvent]] = []
    probes: list[Path] = []
    svc = _make_stub_services(
        case_insensitive=False,
        changed_files=(
            ChangedFile(path="src/agent_guard/checker.py", kind="modified"),
        ),
        initial_events=(_start_event("t1"),),
        recorded_events=recorded,
        probe_calls=probes,
    )

    event = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        case_insensitive=None,
        services=svc,
    )

    assert probes == [tmp_path]
    assert event.passed is True
    assert event.violations == ()
    assert event.changed_files == ("src/agent_guard/checker.py",)
    assert event.tests_ran is False
    assert event.tests_passed is None
    assert len(recorded) == 1
    assert recorded[0][1] == event


def test_run_check_frozen_file_takes_priority_over_outside_writes(
    tmp_path: Path,
) -> None:
    svc = _make_stub_services(
        changed_files=(
            ChangedFile(path="src/agent_guard/interfaces.py", kind="modified"),
        ),
        initial_events=(_start_event("t1"),),
    )

    event = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc,
    )

    assert event.passed is False
    assert len(event.violations) == 1
    assert event.violations[0].kind == "frozen_file_modified"
    assert event.violations[0].path == "src/agent_guard/interfaces.py"


def test_run_check_option_3b_renamed_checks_both_orig_and_dest(tmp_path: Path) -> None:
    # Renaming a frozen file to an allowed write destination MUST fail on orig_path.
    svc_from_frozen = _make_stub_services(
        changed_files=(
            ChangedFile(
                path="src/agent_guard/checker.py",
                kind="renamed",
                orig_path="src/agent_guard/interfaces.py",
            ),
        ),
        initial_events=(_start_event("t1"),),
    )
    ev1 = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc_from_frozen,
    )
    assert ev1.passed is False
    assert ev1.changed_files == (
        "src/agent_guard/checker.py",
        "src/agent_guard/interfaces.py",
    )
    assert len(ev1.violations) == 1
    assert ev1.violations[0].kind == "frozen_file_modified"
    assert ev1.violations[0].path == "src/agent_guard/interfaces.py"

    # Renaming an allowed file to an unlisted destination MUST fail on dest path.
    svc_to_unlisted = _make_stub_services(
        changed_files=(
            ChangedFile(
                path="src/agent_guard/sneaky.py",
                kind="renamed",
                orig_path="src/agent_guard/checker.py",
            ),
        ),
        initial_events=(_start_event("t1"),),
    )
    ev2 = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc_to_unlisted,
    )
    assert ev2.passed is False
    assert len(ev2.violations) == 1
    assert ev2.violations[0].kind == "outside_writes_whitelist"
    assert ev2.violations[0].path == "src/agent_guard/sneaky.py"

    # Renaming between two allowed write paths MUST pass and include both paths.
    svc_both_allowed = _make_stub_services(
        changed_files=(
            ChangedFile(
                path="tests/test_checker_cli.py",
                kind="renamed",
                orig_path="src/agent_guard/checker.py",
            ),
        ),
        initial_events=(_start_event("t1"),),
    )
    ev3 = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc_both_allowed,
    )
    assert ev3.passed is True
    assert ev3.changed_files == (
        "src/agent_guard/checker.py",
        "tests/test_checker_cli.py",
    )


def test_run_check_option_3b_renamed_missing_orig_path_raises_git_error(
    tmp_path: Path,
) -> None:
    svc = _make_stub_services(
        changed_files=(
            ChangedFile(path="src/agent_guard/checker.py", kind="renamed", orig_path=None),
        ),
        initial_events=(_start_event("t1"),),
    )
    with pytest.raises(GitError):
        run_check(
            tmp_path,
            tmp_path / "tasks.json",
            tmp_path / EVENTS_REL_DIR,
            "t1",
            services=svc,
        )


def test_run_check_option_3b_copied_checks_destination_only(tmp_path: Path) -> None:
    # Copying FROM a frozen file INTO an allowed write path MUST pass.
    svc_copy_ok = _make_stub_services(
        changed_files=(
            ChangedFile(
                path="src/agent_guard/checker.py",
                kind="copied",
                orig_path="src/agent_guard/interfaces.py",
            ),
        ),
        initial_events=(_start_event("t1"),),
    )
    ev1 = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc_copy_ok,
    )
    assert ev1.passed is True
    assert ev1.changed_files == ("src/agent_guard/checker.py",)
    assert ev1.violations == ()

    # Copying FROM a frozen file INTO an unlisted path fails ONLY on dest (not frozen source).
    svc_copy_bad = _make_stub_services(
        changed_files=(
            ChangedFile(
                path="src/agent_guard/copy_dest.py",
                kind="copied",
                orig_path="src/agent_guard/interfaces.py",
            ),
        ),
        initial_events=(_start_event("t1"),),
    )
    ev2 = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc_copy_bad,
    )
    assert ev2.passed is False
    assert ev2.changed_files == ("src/agent_guard/copy_dest.py",)
    assert len(ev2.violations) == 1
    assert ev2.violations[0].kind == "outside_writes_whitelist"
    assert ev2.violations[0].path == "src/agent_guard/copy_dest.py"


def test_run_check_does_not_auto_exempt_events_dir(tmp_path: Path) -> None:
    svc = _make_stub_services(
        changed_files=(
            ChangedFile(
                path=".agent-guard/events/20261213T050000Z_abcd1234.json",
                kind="untracked",
            ),
        ),
        initial_events=(_start_event("t1"),),
    )

    event = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc,
    )

    assert event.passed is False
    assert len(event.violations) == 1
    assert event.violations[0].kind == "outside_writes_whitelist"
    assert (
        event.violations[0].path
        == ".agent-guard/events/20261213T050000Z_abcd1234.json"
    )


def test_run_check_deduplicates_paths_and_violations_case_insensitively(
    tmp_path: Path,
) -> None:
    svc = _make_stub_services(
        case_insensitive=True,
        changed_files=(
            ChangedFile(path="SRC/AGENT_GUARD/INTERFACES.PY", kind="modified"),
            ChangedFile(path="src/agent_guard/interfaces.py", kind="added"),
            ChangedFile(path="src/other.py", kind="modified"),
            ChangedFile(path="SRC/OTHER.PY", kind="untracked"),
        ),
        initial_events=(_start_event("t1"),),
    )

    event = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        services=svc,
    )

    assert event.passed is False
    assert len(event.changed_files) == 2
    assert len(event.violations) == 2
    kinds = [v.kind for v in event.violations]
    assert kinds == ["frozen_file_modified", "outside_writes_whitelist"]


def test_run_check_run_tests_pass_and_fail(tmp_path: Path) -> None:
    svc_pass = _make_stub_services(
        changed_files=(
            ChangedFile(path="src/agent_guard/checker.py", kind="modified"),
        ),
        initial_events=(_start_event("t1"),),
        test_result=_TestRunResult(passed=True, returncode=0, summary="5 passed"),
    )
    ev_pass = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        run_tests=True,
        services=svc_pass,
    )
    assert ev_pass.passed is True
    assert ev_pass.tests_ran is True
    assert ev_pass.tests_passed is True
    assert ev_pass.violations == ()

    svc_fail = _make_stub_services(
        changed_files=(
            ChangedFile(path="src/agent_guard/checker.py", kind="modified"),
        ),
        initial_events=(_start_event("t1"),),
        test_result=_TestRunResult(passed=False, returncode=1, summary="1 failed"),
    )
    ev_fail = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        run_tests=True,
        services=svc_fail,
    )
    assert ev_fail.passed is False
    assert ev_fail.tests_ran is True
    assert ev_fail.tests_passed is False
    assert len(ev_fail.violations) == 1
    assert ev_fail.violations[0].kind == "tests_failed"
    assert ev_fail.violations[0].path is None
    assert "1 failed" in ev_fail.violations[0].detail


def test_run_check_missing_task_or_start_raises_state_error(tmp_path: Path) -> None:
    svc_no_start = _make_stub_services(initial_events=())
    with pytest.raises(StateError, match="task_start"):
        run_check(
            tmp_path,
            tmp_path / "tasks.json",
            tmp_path / EVENTS_REL_DIR,
            "t1",
            services=svc_no_start,
        )

    svc_unknown_task = _make_stub_services(initial_events=(_start_event("unknown"),))
    with pytest.raises(StateError, match="not found"):
        run_check(
            tmp_path,
            tmp_path / "tasks.json",
            tmp_path / EVENTS_REL_DIR,
            "unknown",
            services=svc_unknown_task,
        )


# ---------------------------------------------------------------------------
# cli.py tests (all 5 commands, flags, warnings, JSON, exit codes)
# ---------------------------------------------------------------------------


def test_cli_plan_no_conflicts_human_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = TasksConfig(
        schema_version=1,
        frozen_files=("src/agent_guard/interfaces.py",),
        tasks=(
            TaskSpec("t1", (), ("a.py",), ()),
            TaskSpec("t2", (), ("b.py",), ()),
        ),
        repo_config_used=True,
    )
    plan = PlanResult(
        topo_order=("t1", "t2"),
        groups=(("t1", "t2"),),
        conflicts=(),
    )
    svc = _make_stub_services(config=cfg, plan_result=plan)

    rc = main(["plan", str(tmp_path / "tasks.json"), "--repo", str(tmp_path)], services=svc)
    captured = capsys.readouterr()
    assert rc == EXIT_OK
    assert "Plan status: VALID (NO CONFLICTS)" in captured.out
    assert captured.err == ""

    rc_json = main(
        ["plan", str(tmp_path / "tasks.json"), "--json", "--repo", str(tmp_path)],
        services=svc,
    )
    captured_json = capsys.readouterr()
    assert rc_json == EXIT_OK
    assert captured_json.err == ""
    data = json.loads(captured_json.out)
    assert data["valid"] is True
    assert data["status"] == "VALID (NO CONFLICTS)"
    assert data["has_conflicts"] is False
    assert data["topo_order"] == ["t1", "t2"]
    assert data["groups"] == [["t1", "t2"]]
    assert data["conflicts"] == []
    assert data["repo_config_used"] is True
    assert data["warnings"] == []


def test_cli_plan_with_conflicts_and_fail_on_conflict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = TasksConfig(
        schema_version=1,
        frozen_files=("src/agent_guard/interfaces.py",),
        tasks=(
            TaskSpec("t1", (), ("shared.py",), ()),
            TaskSpec("t2", (), ("shared.py",), ()),
        ),
    )
    plan = PlanResult(
        topo_order=("t1", "t2"),
        groups=(("t1",), ("t2",)),
        conflicts=(
            FileConflict(
                kind="write_write", path="shared.py", task_a="t1", task_b="t2"
            ),
        ),
    )
    svc = _make_stub_services(config=cfg, plan_result=plan)

    # Without --fail-on-conflict: valid plan staggered into 2 groups -> exit 0.
    rc = main(["plan", str(tmp_path / "tasks.json"), "--repo", str(tmp_path)], services=svc)
    captured = capsys.readouterr()
    assert rc == EXIT_OK
    assert (
        "Plan status: VALID (CONFLICTS DETECTED - staggered into 2 groups)"
        in captured.out
    )

    # With --fail-on-conflict: exit 1.
    rc_fail = main(
        [
            "plan",
            str(tmp_path / "tasks.json"),
            "--fail-on-conflict",
            "--json",
            "--repo",
            str(tmp_path),
        ],
        services=svc,
    )
    captured_fail = capsys.readouterr()
    assert rc_fail == EXIT_GATE_FAILED
    data = json.loads(captured_fail.out)
    assert data["has_conflicts"] is True
    assert (
        data["status"]
        == "VALID (CONFLICTS DETECTED - staggered into 2 groups)"
    )
    assert len(data["conflicts"]) == 1
    assert data["conflicts"][0]["kind"] == "write_write"


def test_cli_empty_frozen_files_emits_warning_to_stderr_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = TasksConfig(
        schema_version=1,
        frozen_files=(),
        tasks=(TaskSpec("t1", (), ("src/a.py",), ()),),
    )
    svc = _make_stub_services(
        config=cfg,
        changed_files=(ChangedFile(path="src/a.py", kind="modified"),),
        initial_events=(_start_event("t1"),),
    )

    # plan --json
    rc_plan = main(
        ["plan", str(tmp_path / "tasks.json"), "--json", "--repo", str(tmp_path)],
        services=svc,
    )
    cap_plan = capsys.readouterr()
    assert rc_plan == EXIT_OK
    assert EMPTY_FROZEN_WARNING in cap_plan.err
    plan_data = json.loads(cap_plan.out)
    assert plan_data["warnings"] == [EMPTY_FROZEN_WARNING]

    # check --json
    rc_check = main(
        [
            "check",
            "t1",
            "--tasks",
            str(tmp_path / "tasks.json"),
            "--json",
            "--repo",
            str(tmp_path),
        ],
        services=svc,
    )
    cap_check = capsys.readouterr()
    assert rc_check == EXIT_OK
    assert EMPTY_FROZEN_WARNING in cap_check.err
    check_data = json.loads(cap_check.out)
    assert check_data["passed"] is True
    assert check_data["warnings"] == [EMPTY_FROZEN_WARNING]


def test_cli_start_check_finish_report_lifecycle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded: list[tuple[Path, GuardEvent]] = []
    events_dir = tmp_path / "external-events"
    report_summary = ReportSummary(
        task_durations=(
            TaskDuration(
                task_id="t1",
                agent="worker-1",
                started_at="2026-12-13T05:00:00.000000Z",
                finished_at="2026-12-13T05:01:30.000000Z",
                status="ok",
                duration_seconds=90.0,
            ),
        ),
        failure_counts={"outside_writes_whitelist": 1},
        events=(_start_event("t1"),),
        corrupted_files=(CorruptedEventFile(path="bad.json", error="invalid json"),),
    )
    svc = _make_stub_services(
        head_commit="b" * 40,
        changed_files=(
            ChangedFile(path="src/agent_guard/checker.py", kind="modified"),
        ),
        recorded_events=recorded,
        report_summary=report_summary,
    )

    # 1. start (with --repo/--events-dir before subcommand)
    rc_start = main(
        [
            "--repo",
            str(tmp_path),
            "--events-dir",
            str(events_dir),
            "start",
            "--task",
            "t1",
            "--agent",
            "worker-1",
        ],
        services=svc,
    )
    assert rc_start == EXIT_OK
    assert "Started task 't1'" in capsys.readouterr().out
    assert isinstance(recorded[-1][1], TaskStartEvent)
    assert recorded[-1][0] == events_dir.resolve()
    assert recorded[-1][1].base_commit == "b" * 40

    # 2. check (passes -> exit 0)
    rc_check = main(
        [
            "check",
            "t1",
            "--tasks",
            str(tmp_path / "tasks.json"),
            "--repo",
            str(tmp_path),
            "--events-dir",
            str(events_dir),
            "--json",
        ],
        services=svc,
    )
    cap_check = capsys.readouterr()
    assert rc_check == EXIT_OK
    check_payload = json.loads(cap_check.out)
    assert check_payload["passed"] is True
    assert check_payload["task_id"] == "t1"
    assert check_payload["base_commit"] == "b" * 40
    assert check_payload["changed_files"] == ["src/agent_guard/checker.py"]
    assert check_payload["warnings"] == []
    assert isinstance(recorded[-1][1], CheckResultEvent)
    assert recorded[-1][1].passed is True

    # 3. finish
    rc_finish = main(
        [
            "finish",
            "--task",
            "t1",
            "--status",
            "ok",
            "--reason",
            "all green",
            "--repo",
            str(tmp_path),
            "--events-dir",
            str(events_dir),
        ],
        services=svc,
    )
    assert rc_finish == EXIT_OK
    assert isinstance(recorded[-1][1], TaskFinishEvent)
    assert recorded[-1][1].status == "ok"
    assert recorded[-1][1].reason == "all green"

    # Clear buffer before report
    capsys.readouterr()

    # 4. report (human)
    rc_report = main(
        ["report", "--repo", str(tmp_path), "--events-dir", str(events_dir)],
        services=svc,
    )
    cap_report = capsys.readouterr()
    assert rc_report == EXIT_OK
    assert "t1: status=ok, agent=worker-1, duration=90.00s" in cap_report.out
    assert "outside_writes_whitelist: 1" in cap_report.out
    assert "bad.json: invalid json" in cap_report.out

    # 5. report (--json)
    rc_report_json = main(
        ["report", "--json", "--repo", str(tmp_path), "--events-dir", str(events_dir)],
        services=svc,
    )
    cap_report_json = capsys.readouterr()
    assert rc_report_json == EXIT_OK
    rep_data = json.loads(cap_report_json.out)
    assert rep_data["failure_counts"] == {"outside_writes_whitelist": 1}
    assert len(rep_data["corrupted_files"]) == 1


def test_cli_check_gate_failed_returns_exit_1_and_json_details(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = _make_stub_services(
        changed_files=(
            ChangedFile(path="src/agent_guard/interfaces.py", kind="modified"),
            ChangedFile(path="README.md", kind="modified"),
        ),
        initial_events=(_start_event("t1"),),
    )

    rc = main(
        [
            "check",
            "t1",
            "--tasks",
            str(tmp_path / "tasks.json"),
            "--json",
            "--repo",
            str(tmp_path),
        ],
        services=svc,
    )
    captured = capsys.readouterr()
    assert rc == EXIT_GATE_FAILED
    data = json.loads(captured.out)
    assert data["passed"] is False
    kinds = {v["kind"] for v in data["violations"]}
    assert kinds == {"frozen_file_modified", "outside_writes_whitelist"}


def test_cli_errors_return_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CycleError during plan -> EXIT_ERROR (2)
    svc_cycle = _make_stub_services(plan_error=CycleError(["t1", "t2", "t1"]))
    assert main(["plan", str(tmp_path / "tasks.json")], services=svc_cycle) == EXIT_ERROR
    assert "Dependency cycle detected" in capsys.readouterr().err

    # ValidationError during plan -> EXIT_ERROR (2)
    svc_val = _make_stub_services(load_error=ValidationError("bad schema"))
    assert main(["plan", str(tmp_path / "tasks.json")], services=svc_val) == EXIT_ERROR
    assert "bad schema" in capsys.readouterr().err

    # GitError during start -> EXIT_ERROR (2)
    svc_git = _make_stub_services(head_error=GitError("not a git repo"))
    assert main(["start", "t1"], services=svc_git) == EXIT_ERROR
    assert "not a git repo" in capsys.readouterr().err

    # PathSecurityError during check -> EXIT_ERROR (2)
    svc_escape = _make_stub_services(
        initial_events=(_start_event("t1"),),
        changed_error=PathSecurityError("symlink escape"),
    )
    assert main(["check", "t1", "--tasks", str(tmp_path / "tasks.json")], services=svc_escape) == EXIT_ERROR
    assert "symlink escape" in capsys.readouterr().err

    # StateError (missing task_start) during check -> EXIT_ERROR (2)
    svc_no_start = _make_stub_services(initial_events=())
    assert main(["check", "t1", "--tasks", str(tmp_path / "tasks.json")], services=svc_no_start) == EXIT_ERROR
    assert "task_start" in capsys.readouterr().err

    # Argparse error (unknown subcommand / missing args) -> EXIT_ERROR (2)
    assert main(["unknown-command"], services=svc_no_start) == EXIT_ERROR
    assert main([], services=svc_no_start) == EXIT_ERROR
    assert main(["start"], services=svc_no_start) == EXIT_ERROR


def test_build_parser_supports_all_five_subcommands() -> None:
    parser = build_parser()
    assert parser.parse_args(["plan", "tasks.json", "--fail-on-conflict", "--json"]).command == "plan"
    assert parser.parse_args(["start", "t1", "--agent", "a1"]).command == "start"
    assert parser.parse_args(["check", "t1", "--run-tests", "--tasks", "tasks.json", "--json"]).command == "check"
    assert parser.parse_args(["finish", "t1", "--status", "aborted", "--reason", "stopped"]).command == "finish"
    assert parser.parse_args(["report"]).command == "report"


def test_cli_check_human_output_with_run_tests_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = _make_stub_services(
        changed_files=(
            ChangedFile(path="src/agent_guard/checker.py", kind="modified"),
        ),
        initial_events=(_start_event("t1"),),
        test_result=_TestRunResult(passed=False, returncode=1, summary="FAILED test_a"),
    )
    rc = main(
        [
            "check",
            "t1",
            "--tasks",
            str(tmp_path / "tasks.json"),
            "--run-tests",
            "--repo",
            str(tmp_path),
        ],
        services=svc,
    )
    captured = capsys.readouterr()
    assert rc == EXIT_GATE_FAILED
    assert "Check status: FAILED" in captured.out
    assert "Tests: FAILED" in captured.out
    assert "(tests_failed)" in captured.out
    assert "FAILED test_a" in captured.out


def test_cli_help_returns_exit_ok_and_conflicting_task_args_return_exit_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = _make_stub_services()
    assert main(["--help"], services=svc) == EXIT_OK
    assert "agent-guard" in capsys.readouterr().out

    assert main(["start", "t1", "--task", "t2"], services=svc) == EXIT_ERROR
    assert "Conflicting task_id" in capsys.readouterr().err

    assert main(["plan", str(tmp_path / "a.json"), "--tasks", str(tmp_path / "b.json")], services=svc) == EXIT_ERROR
    assert "Conflicting tasks path" in capsys.readouterr().err


def test_run_pytest_default_command_uses_sys_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from agent_guard import checker

    captured_call: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_call["cmd"] = cmd
        captured_call["cwd"] = kwargs.get("cwd")
        return subprocess.CompletedProcess(cmd, 0, stdout="2 passed\n", stderr="")

    monkeypatch.setattr(checker.subprocess, "run", fake_run)
    res = run_pytest(tmp_path)
    assert res.passed is True
    assert captured_call["cmd"] == [sys.executable, "-m", "pytest"]
    assert captured_call["cwd"] == tmp_path


def test_run_check_all_other_change_kinds_and_case_sensitive_mismatch(
    tmp_path: Path,
) -> None:
    svc = _make_stub_services(
        case_insensitive=False,
        changed_files=(
            ChangedFile(path="src/agent_guard/checker.py", kind="added"),
            ChangedFile(path="tests/test_checker_cli.py", kind="deleted"),
            ChangedFile(path="src/agent_guard/Checker.py", kind="untracked"),
            ChangedFile(path="src/unmerged.py", kind="unmerged"),
            ChangedFile(path="src/link.py", kind="typechange"),
        ),
        initial_events=(_start_event("t1"),),
    )

    event = run_check(
        tmp_path,
        tmp_path / "tasks.json",
        tmp_path / EVENTS_REL_DIR,
        "t1",
        case_insensitive=False,
        services=svc,
    )

    assert event.passed is False
    violation_paths = [v.path for v in event.violations]
    assert violation_paths == [
        "src/agent_guard/Checker.py",
        "src/link.py",
        "src/unmerged.py",
    ]
    assert all(v.kind == "outside_writes_whitelist" for v in event.violations)


def test_cli_check_uses_custom_services_run_check_and_plan_tasks_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    called_with: list[tuple[str, bool]] = []

    def custom_run_check(
        repo_root: Path,
        tasks_path: Path,
        events_dir: Path,
        task_id: str,
        *,
        run_tests: bool = False,
        case_insensitive: bool | None = None,
        services: GuardServices | None = None,
    ) -> CheckResultEvent:
        called_with.append((task_id, run_tests))
        return CheckResultEvent(
            schema_version=SCHEMA_VERSION,
            event_type="check_result",
            timestamp="2026-12-13T05:10:00.000000Z",
            task_id=task_id,
            base_commit="c" * 40,
            passed=True,
            changed_files=("src/agent_guard/checker.py",),
            violations=(),
            tests_ran=run_tests,
            tests_passed=True if run_tests else None,
        )

    base = _make_stub_services()
    svc = GuardServices(
        is_repo_case_insensitive=base.is_repo_case_insensitive,
        normalize_repo_path=base.normalize_repo_path,
        canonical_path_key=base.canonical_path_key,
        get_head_commit=base.get_head_commit,
        get_changed_files=base.get_changed_files,
        write_event=base.write_event,
        read_events=base.read_events,
        find_latest_task_start=base.find_latest_task_start,
        build_report=base.build_report,
        load_tasks_spec=base.load_tasks_spec,
        analyze_plan=base.analyze_plan,
        run_tests=base.run_tests,
        run_check=custom_run_check,
    )

    rc_plan = main(["plan", "--tasks", str(tmp_path / "tasks.json")], services=svc)
    assert rc_plan == EXIT_OK
    assert "Plan status: VALID (NO CONFLICTS)" in capsys.readouterr().out

    rc_check = main(["check", "--task", "t1", "--run-tests"], services=svc)
    assert rc_check == EXIT_OK
    assert called_with == [("t1", True)]
    assert "Check status: PASSED" in capsys.readouterr().out


def test_cli_events_dir_env_var_precedence_and_flag_positions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify --events-dir > AGENT_GUARD_EVENTS_DIR > default and before/after subcommand flags."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    env_dir = tmp_path / "env-events"
    cli_dir = tmp_path / "cli-events"

    seen_write_dirs: list[Path] = []
    seen_read_dirs: list[Path] = []
    seen_repos: list[Path] = []

    base = _make_stub_services()

    def tracking_write(events_dir: Path, event: object) -> Path:
        seen_write_dirs.append(events_dir)
        return base.write_event(events_dir, event)  # type: ignore[arg-type]

    def tracking_read(events_dir: Path) -> EventReadResult:
        seen_read_dirs.append(events_dir)
        return base.read_events(events_dir)

    def tracking_head(repo_root: Path) -> str:
        seen_repos.append(repo_root)
        return base.get_head_commit(repo_root)

    svc = GuardServices(
        is_repo_case_insensitive=base.is_repo_case_insensitive,
        normalize_repo_path=base.normalize_repo_path,
        canonical_path_key=base.canonical_path_key,
        get_head_commit=tracking_head,
        get_changed_files=base.get_changed_files,
        write_event=tracking_write,
        read_events=tracking_read,
        find_latest_task_start=base.find_latest_task_start,
        build_report=base.build_report,
        load_tasks_spec=base.load_tasks_spec,
        analyze_plan=base.analyze_plan,
        run_tests=base.run_tests,
    )

    # 1. Default (env unset): <repo>/.agent-guard/events; flags AFTER subcommand
    monkeypatch.delenv("AGENT_GUARD_EVENTS_DIR", raising=False)
    assert main(["start", "t1", "--agent", "w1", "--repo", str(repo_dir)], services=svc) == EXIT_OK
    assert seen_repos[-1] == repo_dir.resolve()
    assert seen_write_dirs[-1] == repo_dir.resolve() / ".agent-guard/events"

    # 2. Blank env var falls back to default; flags BEFORE subcommand
    monkeypatch.setenv("AGENT_GUARD_EVENTS_DIR", "   ")
    assert main(["--repo", str(repo_dir), "report"], services=svc) == EXIT_OK
    assert seen_read_dirs[-1] == repo_dir.resolve() / ".agent-guard/events"

    # 3. AGENT_GUARD_EVENTS_DIR used when --events-dir omitted (start, finish, report)
    monkeypatch.setenv("AGENT_GUARD_EVENTS_DIR", str(env_dir))
    assert main(["start", "t1", "--agent", "w1", "--repo", str(repo_dir)], services=svc) == EXIT_OK
    assert seen_write_dirs[-1] == env_dir.resolve()
    assert main(["finish", "t1", "--status", "ok", "--repo", str(tmp_path / "nonexistent")], services=svc) == EXIT_OK
    assert seen_write_dirs[-1] == env_dir.resolve()
    assert main(["report"], services=svc) == EXIT_OK
    assert seen_read_dirs[-1] == env_dir.resolve()

    # 4. --events-dir overrides AGENT_GUARD_EVENTS_DIR both BEFORE and AFTER subcommand
    assert (
        main(
            ["--events-dir", str(cli_dir), "start", "t1", "--agent", "w1", "--repo", str(repo_dir)],
            services=svc,
        )
        == EXIT_OK
    )
    assert seen_write_dirs[-1] == cli_dir.resolve()

    assert (
        main(
            ["report", "--events-dir", str(cli_dir)],
            services=svc,
        )
        == EXIT_OK
    )
    assert seen_read_dirs[-1] == cli_dir.resolve()

    # 5. plan & check accept --repo / --events-dir both before and after subcommand
    tasks_file = repo_dir / "tasks.json"
    assert main(["--repo", str(repo_dir), "plan", str(tasks_file)], services=svc) == EXIT_OK
    assert main(["plan", str(tasks_file), "--repo", str(repo_dir)], services=svc) == EXIT_OK
    assert (
        main(
            ["check", "--task", "t1", "--repo", str(repo_dir), "--events-dir", str(cli_dir)],
            services=svc,
        )
        == EXIT_OK
    )
    assert seen_read_dirs[-1] == cli_dir.resolve()
    assert seen_write_dirs[-1] == cli_dir.resolve()
    capsys.readouterr()



