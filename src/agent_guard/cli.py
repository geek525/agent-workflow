"""Command-line interface for agent-guard v0.1 MVP."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Sequence

from agent_guard import checker
from agent_guard.interfaces import (
    EMPTY_FROZEN_WARNING,
    EVENTS_REL_DIR,
    EXIT_ERROR,
    EXIT_GATE_FAILED,
    EXIT_OK,
    SCHEMA_VERSION,
    AgentGuardError,
    CheckResultEvent,
    GitError,
    GuardEvent,
    GuardServices,
    PlanResult,
    ReportSummary,
    StateError,
    TaskFinishEvent,
    TasksConfig,
    TaskStartEvent,
    ValidationError,
)


EVENTS_DIR_ENV_VAR: Final[str] = "AGENT_GUARD_EVENTS_DIR"


def _utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with microsecond precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def default_services() -> GuardServices:
    """Lazily import T1-T3 modules and return the default runtime service bundle."""
    from agent_guard import events, git_ops, planner

    return GuardServices(
        is_repo_case_insensitive=git_ops.is_repo_case_insensitive,
        normalize_repo_path=git_ops.normalize_repo_path,
        canonical_path_key=git_ops.canonical_path_key,
        get_head_commit=git_ops.get_head_commit,
        get_changed_files=git_ops.get_changed_files,
        write_event=events.write_event,
        read_events=events.read_events,
        find_latest_task_start=events.find_latest_task_start,
        build_report=events.build_report,
        load_tasks_spec=planner.load_tasks_spec,
        analyze_plan=planner.analyze_plan,
        run_tests=checker.run_pytest,
        run_check=checker.run_check,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the 5-command CLI parser (`plan`, `start`, `check`, `finish`, `report`)."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--repo",
        type=Path,
        default=argparse.SUPPRESS,
        help="Path to git repository root (defaults to current working directory).",
    )
    common.add_argument(
        "--events-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help=(
            "Path to events directory (precedence: --events-dir > "
            "AGENT_GUARD_EVENTS_DIR > <repo>/.agent-guard/events)."
        ),
    )

    parser = argparse.ArgumentParser(
        prog="agent-guard",
        description="Multi-agent CLI gatekeeper and execution observer (v0.1 MVP).",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Path to git repository root (defaults to current working directory).",
    )
    parser.add_argument(
        "--events-dir",
        type=Path,
        default=None,
        help=(
            "Path to events directory (precedence: --events-dir > "
            "AGENT_GUARD_EVENTS_DIR > <repo>/.agent-guard/events)."
        ),
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # plan
    plan_parser = subparsers.add_parser(
        "plan",
        parents=[common],
        help="Validate tasks.json, detect conflicts, and compute parallel groups.",
    )
    plan_parser.add_argument(
        "tasks_path",
        nargs="?",
        type=Path,
        default=None,
        help="Path to tasks.json specification.",
    )
    plan_parser.add_argument(
        "--tasks",
        dest="tasks_opt",
        type=Path,
        default=None,
        help="Path to tasks.json specification (alternative to positional path).",
    )
    plan_parser.add_argument(
        "--fail-on-conflict",
        action="store_true",
        help="Return exit code 1 if any file-level conflicts are detected.",
    )
    plan_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output to stdout.",
    )

    # start
    start_parser = subparsers.add_parser(
        "start",
        parents=[common],
        help="Record a task_start event with the current HEAD commit.",
    )
    start_parser.add_argument(
        "task_id",
        nargs="?",
        default=None,
        help="Task identifier.",
    )
    start_parser.add_argument(
        "--task",
        "--task-id",
        dest="task_opt",
        default=None,
        help="Task identifier (alternative to positional task_id).",
    )
    start_parser.add_argument(
        "--agent",
        default="default",
        help="Agent identifier starting this task (default: 'default').",
    )

    # check
    check_parser = subparsers.add_parser(
        "check",
        parents=[common],
        help="Check changed files against frozen_files and task writes whitelist.",
    )
    check_parser.add_argument(
        "task_id",
        nargs="?",
        default=None,
        help="Task identifier.",
    )
    check_parser.add_argument(
        "--task",
        "--task-id",
        dest="task_opt",
        default=None,
        help="Task identifier (alternative to positional task_id).",
    )
    check_parser.add_argument(
        "--tasks",
        type=Path,
        default=None,
        help="Path to tasks.json specification (defaults to <repo>/tasks.json).",
    )
    check_parser.add_argument(
        "--run-tests",
        action="store_true",
        help="Run pytest as part of the gate check.",
    )
    check_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output to stdout.",
    )

    # finish
    finish_parser = subparsers.add_parser(
        "finish",
        parents=[common],
        help="Record a task_finish event for a task.",
    )
    finish_parser.add_argument(
        "task_id",
        nargs="?",
        default=None,
        help="Task identifier.",
    )
    finish_parser.add_argument(
        "--task",
        "--task-id",
        dest="task_opt",
        default=None,
        help="Task identifier (alternative to positional task_id).",
    )
    finish_parser.add_argument(
        "--status",
        choices=("ok", "failed", "aborted"),
        default="ok",
        help="Final status for the task (default: ok).",
    )
    finish_parser.add_argument(
        "--reason",
        default="",
        help="Optional reason or note recorded with task_finish.",
    )

    # report
    report_parser = subparsers.add_parser(
        "report",
        parents=[common],
        help="Aggregate and display recorded task durations, failures, and events.",
    )
    report_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output to stdout.",
    )

    return parser


def _resolve_repo_and_events(args: argparse.Namespace) -> tuple[Path, Path, bool]:
    """Resolve repo_root and events_dir with precedence: CLI > env > default."""
    repo_root = (args.repo if args.repo is not None else Path.cwd()).resolve()
    if args.events_dir is not None:
        return repo_root, args.events_dir.resolve(), True
    env_events = os.environ.get(EVENTS_DIR_ENV_VAR, "").strip()
    if env_events:
        return repo_root, Path(env_events).resolve(), True
    return repo_root, (repo_root / EVENTS_REL_DIR), False


def _resolve_task_id(args: argparse.Namespace) -> str:
    pos: str | None = args.task_id
    opt: str | None = args.task_opt
    if pos is not None and opt is not None:
        if pos != opt:
            raise ValidationError(
                f"Conflicting task_id values provided: '{pos}' vs '{opt}'."
            )
        raw = pos
    elif pos is not None:
        raw = pos
    elif opt is not None:
        raw = opt
    else:
        raise ValidationError("Missing required task_id.")

    if not raw.strip() or raw != raw.strip():
        raise ValidationError(
            "task_id must be a non-empty string without leading or trailing whitespace."
        )
    return raw


def _resolve_plan_tasks_path(args: argparse.Namespace) -> Path:
    pos: Path | None = args.tasks_path
    opt: Path | None = args.tasks_opt
    if pos is not None and opt is not None:
        if pos != opt:
            raise ValidationError(
                f"Conflicting tasks path values provided: '{pos}' vs '{opt}'."
            )
        return pos
    if pos is not None:
        return pos
    if opt is not None:
        return opt
    raise ValidationError("Missing required tasks.json path.")


def _collect_frozen_warnings(config: TasksConfig) -> list[str]:
    if config.frozen_files:
        return []
    print(EMPTY_FROZEN_WARNING, file=sys.stderr)
    return [EMPTY_FROZEN_WARNING]


def _plan_status_text(plan_result: PlanResult) -> str:
    if plan_result.conflicts:
        return (
            "VALID (CONFLICTS DETECTED - "
            f"staggered into {len(plan_result.groups)} groups)"
        )
    return "VALID (NO CONFLICTS)"


def _handle_plan(
    args: argparse.Namespace,
    svc: GuardServices,
    repo_root: Path,
) -> int:
    tasks_path = _resolve_plan_tasks_path(args)
    case_insensitive = svc.is_repo_case_insensitive(repo_root)
    config = svc.load_tasks_spec(
        tasks_path,
        repo_root=repo_root,
        case_insensitive=case_insensitive,
    )
    plan_result = svc.analyze_plan(config, case_insensitive=case_insensitive)
    warnings = _collect_frozen_warnings(config)
    status_text = _plan_status_text(plan_result)

    if args.as_json:
        payload = {
            "valid": True,
            "status": status_text,
            "has_conflicts": bool(plan_result.conflicts),
            "topo_order": list(plan_result.topo_order),
            "groups": [list(group) for group in plan_result.groups],
            "conflicts": [
                {
                    "kind": conflict.kind,
                    "path": conflict.path,
                    "task_a": conflict.task_a,
                    "task_b": conflict.task_b,
                }
                for conflict in plan_result.conflicts
            ],
            "frozen_files": list(config.frozen_files),
            "repo_config_used": config.repo_config_used,
            "warnings": warnings,
        }
        print(json.dumps(payload, indent=2))
    else:
        print(f"Plan status: {status_text}")
        topo_str = ", ".join(plan_result.topo_order) if plan_result.topo_order else "(none)"
        print(f"Topo order: {topo_str}")
        print("Parallel groups:")
        if plan_result.groups:
            for idx, group in enumerate(plan_result.groups, start=1):
                print(f"  Group {idx}: {', '.join(group)}")
        else:
            print("  (none)")
        if plan_result.conflicts:
            print("Conflicts:")
            for conflict in plan_result.conflicts:
                print(
                    f"  - [{conflict.kind}] {conflict.path} "
                    f"({conflict.task_a} <-> {conflict.task_b})"
                )

    if args.fail_on_conflict and plan_result.conflicts:
        return EXIT_GATE_FAILED
    return EXIT_OK


def _handle_start(
    args: argparse.Namespace,
    svc: GuardServices,
    repo_root: Path,
    events_dir: Path,
) -> int:
    task_id = _resolve_task_id(args)
    agent: str = args.agent
    if not agent or not agent.strip() or agent != agent.strip():
        raise ValidationError(
            "agent must be a non-empty string without leading or trailing whitespace."
        )

    base_commit = svc.get_head_commit(repo_root)
    event = TaskStartEvent(
        schema_version=SCHEMA_VERSION,
        event_type="task_start",
        timestamp=_utc_now_iso(),
        task_id=task_id,
        agent=agent,
        base_commit=base_commit,
    )
    event_path = svc.write_event(events_dir, event)
    print(
        f"Started task '{task_id}' (agent={agent}, base_commit={base_commit}) -> {event_path}"
    )
    return EXIT_OK


def _handle_check(
    args: argparse.Namespace,
    svc: GuardServices,
    repo_root: Path,
    events_dir: Path,
) -> int:
    task_id = _resolve_task_id(args)
    tasks_path = args.tasks if args.tasks is not None else (repo_root / "tasks.json")
    case_insensitive = svc.is_repo_case_insensitive(repo_root)
    config = svc.load_tasks_spec(
        tasks_path,
        repo_root=repo_root,
        case_insensitive=case_insensitive,
    )

    check_fn = svc.run_check if svc.run_check is not None else checker.run_check
    event = check_fn(
        repo_root,
        tasks_path,
        events_dir,
        task_id,
        run_tests=args.run_tests,
        case_insensitive=case_insensitive,
        services=svc,
    )
    warnings = _collect_frozen_warnings(config)

    if args.as_json:
        payload = {
            "schema_version": event.schema_version,
            "event_type": event.event_type,
            "timestamp": event.timestamp,
            "task_id": event.task_id,
            "base_commit": event.base_commit,
            "passed": event.passed,
            "changed_files": list(event.changed_files),
            "violations": [
                {
                    "kind": violation.kind,
                    "path": violation.path,
                    "detail": violation.detail,
                }
                for violation in event.violations
            ],
            "tests_ran": event.tests_ran,
            "tests_passed": event.tests_passed,
            "warnings": warnings,
        }
        print(json.dumps(payload, indent=2))
    else:
        verdict = "PASSED" if event.passed else "FAILED"
        print(
            f"Check status: {verdict} "
            f"(task={event.task_id}, base_commit={event.base_commit})"
        )
        print(f"Changed files ({len(event.changed_files)}):")
        if event.changed_files:
            for path in event.changed_files:
                print(f"  - {path}")
        else:
            print("  (none)")
        if event.tests_ran:
            print(f"Tests: {'PASSED' if event.tests_passed else 'FAILED'}")
        if event.violations:
            print(f"Violations ({len(event.violations)}):")
            for violation in event.violations:
                loc = f" [{violation.path}]" if violation.path is not None else ""
                print(f"  - ({violation.kind}){loc}: {violation.detail}")

    return EXIT_OK if event.passed else EXIT_GATE_FAILED


def _reject_git_subdirectory(repo_root: Path) -> None:
    """Reject running against a subdirectory inside a Git worktree."""
    if not repo_root.is_dir():
        return
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--show-prefix"],
            capture_output=True,
            check=False,
        )
    except OSError:
        return
    if proc.returncode == 0:
        prefix = proc.stdout.decode("utf-8", errors="replace").strip()
        if prefix:
            raise GitError(
                f"Repository path must be the Git worktree root, not a subdirectory "
                f"(prefix={prefix!r}): {repo_root}"
            )


def _handle_finish(
    args: argparse.Namespace,
    svc: GuardServices,
    repo_root: Path,
    events_dir: Path,
    *,
    events_dir_explicit: bool,
) -> int:
    task_id = _resolve_task_id(args)
    if not events_dir_explicit and not repo_root.is_dir():
        raise StateError(
            f"Repository path does not exist or is not a directory: {repo_root}"
        )
    event = TaskFinishEvent(
        schema_version=SCHEMA_VERSION,
        event_type="task_finish",
        timestamp=_utc_now_iso(),
        task_id=task_id,
        status=args.status,
        reason=args.reason,
    )
    event_path = svc.write_event(events_dir, event)
    print(f"Finished task '{task_id}' (status={args.status}) -> {event_path}")
    return EXIT_OK


def _serialize_event(event: GuardEvent) -> dict[str, Any]:
    if isinstance(event, TaskStartEvent):
        return {
            "schema_version": event.schema_version,
            "event_type": event.event_type,
            "timestamp": event.timestamp,
            "task_id": event.task_id,
            "agent": event.agent,
            "base_commit": event.base_commit,
        }
    if isinstance(event, CheckResultEvent):
        return {
            "schema_version": event.schema_version,
            "event_type": event.event_type,
            "timestamp": event.timestamp,
            "task_id": event.task_id,
            "base_commit": event.base_commit,
            "passed": event.passed,
            "changed_files": list(event.changed_files),
            "violations": [
                {"kind": v.kind, "path": v.path, "detail": v.detail}
                for v in event.violations
            ],
            "tests_ran": event.tests_ran,
            "tests_passed": event.tests_passed,
        }
    return {
        "schema_version": event.schema_version,
        "event_type": event.event_type,
        "timestamp": event.timestamp,
        "task_id": event.task_id,
        "status": event.status,
        "reason": event.reason,
    }


def _print_report_human(summary: ReportSummary) -> None:
    print("Task durations:")
    if summary.task_durations:
        for td in summary.task_durations:
            dur = (
                f"{td.duration_seconds:.2f}s"
                if td.duration_seconds is not None
                else "n/a"
            )
            agent = td.agent or "unknown"
            print(f"  - {td.task_id}: status={td.status}, agent={agent}, duration={dur}")
    else:
        print("  (none)")

    print("Gate failure counts:")
    if summary.failure_counts:
        for kind, count in sorted(summary.failure_counts.items()):
            print(f"  - {kind}: {count}")
    else:
        print("  (none)")

    print(f"Events ({len(summary.events)}):")
    if summary.events:
        for event in summary.events:
            if isinstance(event, TaskStartEvent):
                extra = f"agent={event.agent}, base_commit={event.base_commit}"
            elif isinstance(event, CheckResultEvent):
                extra = (
                    f"passed={event.passed}, violations={len(event.violations)}"
                )
            else:
                extra = f"status={event.status}"
            print(f"  - [{event.timestamp}] {event.event_type} task={event.task_id} ({extra})")
    else:
        print("  (none)")

    if summary.corrupted_files:
        print(f"Corrupted event files ({len(summary.corrupted_files)}):")
        for corrupted in summary.corrupted_files:
            print(f"  - {corrupted.path}: {corrupted.error}")


def _handle_report(
    args: argparse.Namespace,
    svc: GuardServices,
    events_dir: Path,
) -> int:
    read_result = svc.read_events(events_dir)
    summary = svc.build_report(read_result)

    if args.as_json:
        payload = {
            "task_durations": [
                {
                    "task_id": td.task_id,
                    "agent": td.agent,
                    "started_at": td.started_at,
                    "finished_at": td.finished_at,
                    "status": td.status,
                    "duration_seconds": td.duration_seconds,
                }
                for td in summary.task_durations
            ],
            "failure_counts": dict(sorted(summary.failure_counts.items())),
            "events": [_serialize_event(event) for event in summary.events],
            "corrupted_files": [
                {"path": cf.path, "error": cf.error}
                for cf in summary.corrupted_files
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        _print_report_human(summary)

    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    services: GuardServices | None = None,
) -> int:
    """CLI entry point returning EXIT_OK (0), EXIT_GATE_FAILED (1), or EXIT_ERROR (2)."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code is None:
            return EXIT_OK
        if isinstance(exc.code, int):
            return exc.code
        return EXIT_ERROR

    svc = services if services is not None else default_services()

    try:
        repo_root, events_dir, events_dir_explicit = _resolve_repo_and_events(args)
        if services is None and args.command in ("plan", "start", "check", "finish"):
            _reject_git_subdirectory(repo_root)
        if args.command == "plan":
            return _handle_plan(args, svc, repo_root)
        if args.command == "start":
            return _handle_start(args, svc, repo_root, events_dir)
        if args.command == "check":
            return _handle_check(args, svc, repo_root, events_dir)
        if args.command == "finish":
            return _handle_finish(
                args,
                svc,
                repo_root,
                events_dir,
                events_dir_explicit=events_dir_explicit,
            )
        if args.command == "report":
            return _handle_report(args, svc, events_dir)
        raise ValidationError(f"Unknown command: {args.command}")
    except (AgentGuardError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
