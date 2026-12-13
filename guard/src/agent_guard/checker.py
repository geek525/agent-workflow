"""Gate checking logic for agent-guard v0.1 MVP."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Final, Sequence

from agent_guard.interfaces import (
    SCHEMA_VERSION,
    ChangedFile,
    CheckResultEvent,
    CheckViolation,
    GitError,
    GuardServices,
    StateError,
    TestRunResult,
    ValidationError,
)

MAX_TEST_SUMMARY_LINES: Final[int] = 20


def _utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with microsecond precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _tail_lines(
    stdout: str, stderr: str, *, max_lines: int = MAX_TEST_SUMMARY_LINES
) -> str:
    """Combine stdout/stderr and keep at most the last `max_lines` non-empty tail lines."""
    parts = [part for part in (stdout, stderr) if part]
    combined = "\n".join(parts)
    lines = [line.rstrip() for line in combined.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines[-max_lines:])


def run_pytest(
    repo_root: Path, test_command: Sequence[str] | None = None
) -> TestRunResult:
    """Run pytest (or a custom test command) in `repo_root`.

    Caps output summary to the last 20 lines so failure details remain concise.
    """
    if test_command is None:
        cmd = [sys.executable, "-m", "pytest"]
    else:
        cmd = list(test_command)
        if not cmd:
            raise ValidationError("test_command must not be empty.")

    try:
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        return TestRunResult(
            passed=False,
            returncode=127,
            summary=f"Failed to execute test command: {exc}",
        )

    passed = proc.returncode == 0
    summary = _tail_lines(proc.stdout or "", proc.stderr or "")
    if not summary:
        summary = (
            "Tests passed."
            if passed
            else f"Tests failed with exit code {proc.returncode}."
        )
    return TestRunResult(passed=passed, returncode=proc.returncode, summary=summary)


def _extract_paths_option_3b(entries: Sequence[ChangedFile]) -> list[str]:
    """Extract raw changed paths according to Option 3B semantics.

    - `renamed`: check BOTH `orig_path` (source) and `path` (destination).
    - `copied`: check ONLY `path` (destination).
    - all other kinds: check `path`.
    """
    paths: list[str] = []
    for entry in entries:
        if entry.kind == "renamed":
            if not entry.orig_path or not entry.orig_path.strip():
                raise GitError(
                    f"Renamed git entry for '{entry.path}' is missing orig_path."
                )
            paths.append(entry.orig_path)
            paths.append(entry.path)
        elif entry.kind == "copied":
            paths.append(entry.path)
        else:
            paths.append(entry.path)
    return paths


def run_check(
    repo_root: Path,
    tasks_path: Path,
    events_dir: Path,
    task_id: str,
    *,
    run_tests: bool = False,
    case_insensitive: bool | None = None,
    services: GuardServices | None = None,
) -> CheckResultEvent:
    """Verify all changed entries since `task_start.base_commit` and persist result.

    Enforces:
    - No filename-based auto-exemption for `.agent-guard/events/`.
    - Option 3B semantics for `renamed` (both ends) and `copied` (destination only).
    - Deduplication of checked paths and violations by canonical path key.
    - Priority: `frozen_file_modified` checked before `outside_writes_whitelist`.
    - Optional pytest execution (`--run-tests`) and persistence of `CheckResultEvent`.
    """
    if services is None:
        from agent_guard.cli import default_services

        services = default_services()

    effective_ci = (
        services.is_repo_case_insensitive(repo_root)
        if case_insensitive is None
        else case_insensitive
    )

    config = services.load_tasks_spec(
        tasks_path,
        repo_root=repo_root,
        case_insensitive=effective_ci,
    )

    task = next((spec for spec in config.tasks if spec.task_id == task_id), None)
    if task is None:
        raise StateError(f"Task '{task_id}' not found in {tasks_path}.")

    read_result = services.read_events(events_dir)
    start_event = services.find_latest_task_start(read_result.events, task_id)
    if start_event is None:
        raise StateError(
            f"No task_start event found for task '{task_id}' in {events_dir}."
        )

    changed_entries = services.get_changed_files(repo_root, start_event.base_commit)

    frozen_keys = {
        services.canonical_path_key(
            services.normalize_repo_path(repo_root, path),
            case_insensitive=effective_ci,
        )
        for path in config.frozen_files
    }
    writes_keys = {
        services.canonical_path_key(
            services.normalize_repo_path(repo_root, path),
            case_insensitive=effective_ci,
        )
        for path in task.writes
    }

    deduped_paths: dict[str, str] = {}
    for raw_path in _extract_paths_option_3b(changed_entries):
        norm_path = services.normalize_repo_path(repo_root, raw_path)
        key = services.canonical_path_key(norm_path, case_insensitive=effective_ci)
        if key not in deduped_paths:
            deduped_paths[key] = norm_path

    sorted_checked = sorted(deduped_paths.items(), key=lambda item: (item[0], item[1]))
    checked_paths: list[str] = []
    violations: list[CheckViolation] = []

    for key, norm_path in sorted_checked:
        checked_paths.append(norm_path)
        if key in frozen_keys:
            violations.append(
                CheckViolation(
                    kind="frozen_file_modified",
                    path=norm_path,
                    detail=f"Modified frozen file: {norm_path}",
                )
            )
        elif key not in writes_keys:
            violations.append(
                CheckViolation(
                    kind="outside_writes_whitelist",
                    path=norm_path,
                    detail=(
                        f"Modified file outside task '{task_id}' writes whitelist: "
                        f"{norm_path}"
                    ),
                )
            )

    tests_ran = False
    tests_passed: bool | None = None
    if run_tests:
        tests_ran = True
        test_result = services.run_tests(repo_root)
        tests_passed = test_result.passed
        if not test_result.passed:
            detail = test_result.summary.strip() or (
                f"Tests failed with exit code {test_result.returncode}."
            )
            violations.append(
                CheckViolation(
                    kind="tests_failed",
                    path=None,
                    detail=detail,
                )
            )

    event = CheckResultEvent(
        schema_version=SCHEMA_VERSION,
        event_type="check_result",
        timestamp=_utc_now_iso(),
        task_id=task_id,
        base_commit=start_event.base_commit,
        passed=len(violations) == 0,
        changed_files=tuple(checked_paths),
        violations=tuple(violations),
        tests_ran=tests_ran,
        tests_passed=tests_passed,
    )
    services.write_event(events_dir, event)
    return event
