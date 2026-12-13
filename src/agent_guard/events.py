"""Concurrent-safe immutable event storage and report aggregation for agent-guard."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
from typing import Any, Sequence, cast

from agent_guard.interfaces import (
    SCHEMA_VERSION,
    CheckResultEvent,
    CheckViolation,
    CorruptedEventFile,
    EventReadResult,
    GuardEvent,
    ReportSummary,
    StateError,
    TaskDuration,
    TaskFinishEvent,
    TaskStartEvent,
    TaskStatus,
    ValidationError,
    ViolationKind,
)

__all__ = [
    "write_event",
    "read_events",
    "find_latest_task_start",
    "build_report",
]

_VALID_TASK_STATUSES: frozenset[str] = frozenset({"ok", "failed", "aborted"})
_VALID_VIOLATION_KINDS: frozenset[str] = frozenset(
    {
        "frozen_file_modified",
        "outside_writes_whitelist",
        "tests_failed",
        "path_escape",
    }
)
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_ALLOC_ATTEMPTS = 64


def _parse_timestamp(raw: object) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        raise ValueError("timestamp must be a non-empty ISO-8601 string without surrounding whitespace")
    if "T" not in raw and "t" not in raw and " " not in raw:
        raise ValueError(f"timestamp must include a time component: {raw!r}")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _try_parse_timestamp(raw: str) -> datetime | None:
    """Best-effort ISO-8601 UTC parse returning None on invalid input."""
    try:
        return _parse_timestamp(raw)
    except ValueError:
        return None


def _require_int_not_bool(data: dict[str, Any], key: str) -> int:
    if key not in data:
        raise ValueError(f"Missing required field: {key!r}")
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Field {key!r} must be an integer")
    return value


def _require_bool(data: dict[str, Any], key: str) -> bool:
    if key not in data:
        raise ValueError(f"Missing required field: {key!r}")
    value = data[key]
    if not isinstance(value, bool):
        raise ValueError(f"Field {key!r} must be a boolean")
    return value


def _require_str(data: dict[str, Any], key: str, *, non_empty: bool = False) -> str:
    if key not in data:
        raise ValueError(f"Missing required field: {key!r}")
    value = data[key]
    if not isinstance(value, str):
        raise ValueError(f"Field {key!r} must be a string")
    if non_empty and not value.strip():
        raise ValueError(f"Field {key!r} must be a non-empty string")
    return value


def _serialize_event(event: GuardEvent) -> tuple[dict[str, Any], datetime]:
    """Validate and convert a GuardEvent into a JSON-serializable dict + UTC datetime."""
    if not isinstance(event, (TaskStartEvent, CheckResultEvent, TaskFinishEvent)):
        raise ValidationError(f"Unsupported event type: {type(event).__name__}")

    if isinstance(event.schema_version, bool) or event.schema_version != SCHEMA_VERSION:
        raise ValidationError(
            f"Unsupported schema_version: {event.schema_version!r} (expected {SCHEMA_VERSION})"
        )

    try:
        parsed_dt = _parse_timestamp(event.timestamp)
    except ValueError as exc:
        raise ValidationError(f"Invalid event timestamp: {exc}") from exc

    if not isinstance(event.task_id, str) or not event.task_id.strip():
        raise ValidationError("Event task_id must be a non-empty string")

    if isinstance(event, TaskStartEvent):
        if event.event_type != "task_start":
            raise ValidationError(f"Invalid event_type for TaskStartEvent: {event.event_type!r}")
        if not isinstance(event.agent, str):
            raise ValidationError("TaskStartEvent.agent must be a string")
        if not isinstance(event.base_commit, str) or not event.base_commit.strip():
            raise ValidationError("TaskStartEvent.base_commit must be a non-empty string")
        payload: dict[str, Any] = {
            "schema_version": event.schema_version,
            "event_type": event.event_type,
            "timestamp": event.timestamp,
            "task_id": event.task_id,
            "agent": event.agent,
            "base_commit": event.base_commit,
        }
        return payload, parsed_dt

    if isinstance(event, CheckResultEvent):
        if event.event_type != "check_result":
            raise ValidationError(
                f"Invalid event_type for CheckResultEvent: {event.event_type!r}"
            )
        if not isinstance(event.base_commit, str) or not event.base_commit.strip():
            raise ValidationError("CheckResultEvent.base_commit must be a non-empty string")
        if not isinstance(event.passed, bool):
            raise ValidationError("CheckResultEvent.passed must be a boolean")
        if not isinstance(event.tests_ran, bool):
            raise ValidationError("CheckResultEvent.tests_ran must be a boolean")
        if event.tests_passed is not None and not isinstance(event.tests_passed, bool):
            raise ValidationError("CheckResultEvent.tests_passed must be a boolean or None")

        changed_files: list[str] = []
        for item in event.changed_files:
            if not isinstance(item, str):
                raise ValidationError("CheckResultEvent.changed_files entries must be strings")
            changed_files.append(item)

        violations: list[dict[str, Any]] = []
        for violation in event.violations:
            if not isinstance(violation, CheckViolation):
                raise ValidationError(
                    "CheckResultEvent.violations entries must be CheckViolation instances"
                )
            if violation.kind not in _VALID_VIOLATION_KINDS:
                raise ValidationError(f"Invalid violation kind: {violation.kind!r}")
            if not isinstance(violation.detail, str):
                raise ValidationError("CheckViolation.detail must be a string")
            if violation.path is not None and not isinstance(violation.path, str):
                raise ValidationError("CheckViolation.path must be a string or None")
            violations.append(
                {
                    "kind": violation.kind,
                    "detail": violation.detail,
                    "path": violation.path,
                }
            )

        payload = {
            "schema_version": event.schema_version,
            "event_type": event.event_type,
            "timestamp": event.timestamp,
            "task_id": event.task_id,
            "base_commit": event.base_commit,
            "passed": event.passed,
            "changed_files": changed_files,
            "violations": violations,
            "tests_ran": event.tests_ran,
            "tests_passed": event.tests_passed,
        }
        return payload, parsed_dt

    # TaskFinishEvent
    if event.event_type != "task_finish":
        raise ValidationError(f"Invalid event_type for TaskFinishEvent: {event.event_type!r}")
    if event.status not in _VALID_TASK_STATUSES:
        raise ValidationError(f"Invalid TaskFinishEvent.status: {event.status!r}")
    if not isinstance(event.reason, str):
        raise ValidationError("TaskFinishEvent.reason must be a string")
    payload = {
        "schema_version": event.schema_version,
        "event_type": event.event_type,
        "timestamp": event.timestamp,
        "task_id": event.task_id,
        "status": event.status,
        "reason": event.reason,
    }
    return payload, parsed_dt


def _parse_event_dict(raw: Any) -> tuple[GuardEvent, datetime]:
    """Validate a decoded JSON object and return (GuardEvent, parsed_utc_datetime)."""
    if not isinstance(raw, dict):
        raise ValueError("Event JSON root must be an object")

    schema_version = _require_int_not_bool(raw, "schema_version")
    if schema_version != SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported schema_version: {schema_version!r} (expected {SCHEMA_VERSION})"
        )

    event_type = _require_str(raw, "event_type", non_empty=True)
    timestamp = _require_str(raw, "timestamp", non_empty=True)
    parsed_dt = _parse_timestamp(timestamp)
    task_id = _require_str(raw, "task_id", non_empty=True)

    if event_type == "task_start":
        agent = _require_str(raw, "agent", non_empty=False)
        base_commit = _require_str(raw, "base_commit", non_empty=True)
        return (
            TaskStartEvent(
                schema_version=schema_version,
                event_type="task_start",
                timestamp=timestamp,
                task_id=task_id,
                agent=agent,
                base_commit=base_commit,
            ),
            parsed_dt,
        )

    if event_type == "check_result":
        base_commit = _require_str(raw, "base_commit", non_empty=True)
        passed = _require_bool(raw, "passed")

        if "changed_files" not in raw or not isinstance(raw["changed_files"], list):
            raise ValueError("Field 'changed_files' must be a list of strings")
        changed_files: list[str] = []
        for idx, item in enumerate(raw["changed_files"]):
            if not isinstance(item, str):
                raise ValueError(f"changed_files[{idx}] must be a string")
            changed_files.append(item)

        if "violations" not in raw or not isinstance(raw["violations"], list):
            raise ValueError("Field 'violations' must be a list of objects")
        violations: list[CheckViolation] = []
        for idx, item in enumerate(raw["violations"]):
            if not isinstance(item, dict):
                raise ValueError(f"violations[{idx}] must be an object")
            kind = _require_str(item, "kind", non_empty=True)
            if kind not in _VALID_VIOLATION_KINDS:
                raise ValueError(f"violations[{idx}].kind is invalid: {kind!r}")
            detail = _require_str(item, "detail", non_empty=False)
            path_val = item.get("path", None)
            if path_val is not None and not isinstance(path_val, str):
                raise ValueError(f"violations[{idx}].path must be a string or null")
            violations.append(
                CheckViolation(
                    kind=cast(ViolationKind, kind),
                    detail=detail,
                    path=path_val,
                )
            )

        tests_ran = _require_bool(raw, "tests_ran")
        if "tests_passed" not in raw:
            raise ValueError("Missing required field: 'tests_passed'")
        tests_passed = raw["tests_passed"]
        if tests_passed is not None and not isinstance(tests_passed, bool):
            raise ValueError("Field 'tests_passed' must be a boolean or null")

        return (
            CheckResultEvent(
                schema_version=schema_version,
                event_type="check_result",
                timestamp=timestamp,
                task_id=task_id,
                base_commit=base_commit,
                passed=passed,
                changed_files=tuple(changed_files),
                violations=tuple(violations),
                tests_ran=tests_ran,
                tests_passed=tests_passed,
            ),
            parsed_dt,
        )

    if event_type == "task_finish":
        status = _require_str(raw, "status", non_empty=True)
        if status not in _VALID_TASK_STATUSES:
            raise ValueError(f"Invalid task_finish status: {status!r}")
        if "reason" in raw:
            reason = _require_str(raw, "reason", non_empty=False)
        else:
            reason = ""
        return (
            TaskFinishEvent(
                schema_version=schema_version,
                event_type="task_finish",
                timestamp=timestamp,
                task_id=task_id,
                status=cast(TaskStatus, status),
                reason=reason,
            ),
            parsed_dt,
        )

    raise ValueError(f"Unknown event_type: {event_type!r}")


def write_event(events_dir: Path, event: GuardEvent) -> Path:
    """Atomically write an immutable event JSON file into `events_dir`.

    File naming: `<events_dir>/<YYYYMMDDTHHMMSSffffffZ>_<8hex>.json`,
    staged via same-directory `.tmp_<YYYYMMDDTHHMMSSffffffZ>_<8hex>.json` + `os.replace`.
    """
    payload, parsed_dt = _serialize_event(event)
    payload_bytes = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    target_dir = Path(events_dir)
    if target_dir.exists() and not target_dir.is_dir():
        raise StateError(f"Events path is not a directory: {target_dir}")
    target_dir.mkdir(parents=True, exist_ok=True)

    ts_compact = parsed_dt.strftime("%Y%m%dT%H%M%S%fZ")

    for _ in range(_MAX_ALLOC_ATTEMPTS):
        rand8 = secrets.token_hex(4)
        final_path = target_dir / f"{ts_compact}_{rand8}.json"
        tmp_path = target_dir / f".tmp_{ts_compact}_{rand8}.json"
        if final_path.exists():
            continue
        try:
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            continue

        fd_wrapped = False
        try:
            with os.fdopen(fd, "wb") as handle:
                fd_wrapped = True
                handle.write(payload_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, final_path)
            return final_path
        except BaseException:
            if not fd_wrapped:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    raise StateError(f"Failed to allocate unique event filename in {target_dir}")


def read_events(events_dir: Path) -> EventReadResult:
    """Tolerantly scan `*.json` event files (skipping dotfiles) sorted chronologically."""
    target_dir = Path(events_dir)
    if not target_dir.exists():
        return EventReadResult(events=(), corrupted_files=())
    if not target_dir.is_dir():
        raise StateError(f"Events path is not a directory: {target_dir}")

    valid_records: list[tuple[datetime, str, GuardEvent]] = []
    corrupted: list[CorruptedEventFile] = []

    for entry in sorted(target_dir.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name.startswith("."):
            continue
        if not name.endswith(".json"):
            continue
        if entry.is_dir():
            continue

        try:
            text = entry.read_text(encoding="utf-8")
            raw_data = json.loads(text)
            event, parsed_dt = _parse_event_dict(raw_data)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
            corrupted.append(CorruptedEventFile(path=str(entry), error=f"{type(exc).__name__}: {exc}"))
            continue

        valid_records.append((parsed_dt, name, event))

    valid_records.sort(key=lambda item: (item[0], item[1]))
    return EventReadResult(
        events=tuple(item[2] for item in valid_records),
        corrupted_files=tuple(corrupted),
    )


def find_latest_task_start(
    events: Sequence[GuardEvent], task_id: str
) -> TaskStartEvent | None:
    """Return the chronologically latest TaskStartEvent for `task_id`, or None."""
    matches: list[tuple[int, TaskStartEvent, datetime | None]] = [
        (idx, event, _try_parse_timestamp(event.timestamp))
        for idx, event in enumerate(events)
        if isinstance(event, TaskStartEvent) and event.task_id == task_id
    ]
    if not matches:
        return None

    if all(dt is not None for _, _, dt in matches):
        return max(matches, key=lambda item: (cast(datetime, item[2]), item[0]))[1]
    return max(matches, key=lambda item: (item[1].timestamp, item[0]))[1]


def build_report(read_result: EventReadResult) -> ReportSummary:
    """Aggregate real task durations, gate failure violation counts, raw events, and corrupted files."""
    indexed_events: list[tuple[int, GuardEvent, datetime | None]] = [
        (idx, event, _try_parse_timestamp(event.timestamp))
        for idx, event in enumerate(read_result.events)
    ]
    if all(dt is not None for _, _, dt in indexed_events):
        indexed_events.sort(key=lambda item: (cast(datetime, item[2]), item[0]))

    ordered_events = tuple(item[1] for item in indexed_events)

    failure_counts: dict[str, int] = {}
    active_starts: dict[str, tuple[TaskStartEvent, datetime | None]] = {}
    duration_entries: list[tuple[datetime | None, int, TaskDuration]] = []

    for seq_idx, (_, event, event_dt) in enumerate(indexed_events):
        if isinstance(event, CheckResultEvent):
            if not event.passed:
                for violation in event.violations:
                    failure_counts[violation.kind] = failure_counts.get(violation.kind, 0) + 1
            continue

        if isinstance(event, TaskStartEvent):
            active_starts[event.task_id] = (event, event_dt)
            continue

        if isinstance(event, TaskFinishEvent):
            started = active_starts.pop(event.task_id, None)
            if started is not None:
                start_ev, start_dt = started
                duration_seconds: float | None = None
                if start_dt is not None and event_dt is not None:
                    delta = (event_dt - start_dt).total_seconds()
                    if delta >= 0.0:
                        duration_seconds = delta
                td = TaskDuration(
                    task_id=event.task_id,
                    agent=start_ev.agent,
                    started_at=start_ev.timestamp,
                    finished_at=event.timestamp,
                    status=event.status,
                    duration_seconds=duration_seconds,
                )
                duration_entries.append((start_dt if start_dt is not None else event_dt, seq_idx, td))
            else:
                td = TaskDuration(
                    task_id=event.task_id,
                    agent=None,
                    started_at=None,
                    finished_at=event.timestamp,
                    status=event.status,
                    duration_seconds=None,
                )
                duration_entries.append((event_dt, seq_idx, td))

    tail_seq = len(indexed_events)
    for offset, (task_id, (start_ev, start_dt)) in enumerate(active_starts.items()):
        td = TaskDuration(
            task_id=task_id,
            agent=start_ev.agent,
            started_at=start_ev.timestamp,
            finished_at=None,
            status="in_progress",
            duration_seconds=None,
        )
        duration_entries.append((start_dt, tail_seq + offset, td))

    duration_entries.sort(
        key=lambda item: (
            item[0] is None,
            item[0] if item[0] is not None else _EPOCH_UTC,
            item[2].task_id,
            item[1],
        )
    )

    return ReportSummary(
        task_durations=tuple(item[2] for item in duration_entries),
        failure_counts=dict(sorted(failure_counts.items())),
        events=ordered_events,
        corrupted_files=tuple(read_result.corrupted_files),
    )
