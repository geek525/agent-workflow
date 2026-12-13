"""Unit tests for agent_guard.events."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re

import pytest

from agent_guard.events import (
    build_report,
    find_latest_task_start,
    read_events,
    write_event,
)
from agent_guard.interfaces import (
    SCHEMA_VERSION,
    CheckResultEvent,
    CheckViolation,
    CorruptedEventFile,
    EventReadResult,
    StateError,
    TaskDuration,
    TaskFinishEvent,
    TaskStartEvent,
    ValidationError,
)

_EVENT_FILENAME_RE = re.compile(r"^\d{8}T\d{6}\d{6}Z_[0-9a-f]{8}\.json$")


def _make_start(
    task_id: str = "t1",
    timestamp: str = "2026-12-13T05:00:00.123456Z",
    agent: str = "worker-1",
    base_commit: str = "0123456789abcdef0123456789abcdef01234567",
) -> TaskStartEvent:
    return TaskStartEvent(
        schema_version=SCHEMA_VERSION,
        event_type="task_start",
        timestamp=timestamp,
        task_id=task_id,
        agent=agent,
        base_commit=base_commit,
    )


def _make_check(
    task_id: str = "t1",
    timestamp: str = "2026-12-13T05:05:00.000000Z",
    *,
    passed: bool = True,
    changed_files: tuple[str, ...] = ("src/agent_guard/events.py",),
    violations: tuple[CheckViolation, ...] = (),
    tests_ran: bool = True,
    tests_passed: bool | None = True,
    base_commit: str = "0123456789abcdef0123456789abcdef01234567",
) -> CheckResultEvent:
    return CheckResultEvent(
        schema_version=SCHEMA_VERSION,
        event_type="check_result",
        timestamp=timestamp,
        task_id=task_id,
        base_commit=base_commit,
        passed=passed,
        changed_files=changed_files,
        violations=violations,
        tests_ran=tests_ran,
        tests_passed=tests_passed,
    )


def _make_finish(
    task_id: str = "t1",
    timestamp: str = "2026-12-13T05:10:00.000000Z",
    *,
    status: str = "ok",
    reason: str = "",
) -> TaskFinishEvent:
    return TaskFinishEvent(
        schema_version=SCHEMA_VERSION,
        event_type="task_finish",
        timestamp=timestamp,
        task_id=task_id,
        status=status,  # type: ignore[arg-type]
        reason=reason,
    )


class TestWriteEvent:
    def test_round_trip_all_three_event_types_and_filename_format(
        self, tmp_path: Path
    ) -> None:
        events_dir = tmp_path / "nested" / ".agent-guard" / "events"
        start = _make_start(timestamp="2026-12-13T05:00:00.123456Z")
        check = _make_check(
            timestamp="2026-12-13T05:05:30.654321Z",
            passed=False,
            changed_files=("src/agent_guard/interfaces.py", "src/extra.py"),
            violations=(
                CheckViolation(
                    kind="frozen_file_modified",
                    detail="Modified frozen file",
                    path="src/agent_guard/interfaces.py",
                ),
                CheckViolation(
                    kind="tests_failed",
                    detail="1 test failed",
                    path=None,
                ),
            ),
            tests_ran=True,
            tests_passed=False,
        )
        finish = _make_finish(
            timestamp="2026-12-13T05:10:00.000000Z",
            status="failed",
            reason="gate failed",
        )

        p1 = write_event(events_dir, start)
        p2 = write_event(events_dir, check)
        p3 = write_event(events_dir, finish)

        for path, prefix in [
            (p1, "20261213T050000123456Z_"),
            (p2, "20261213T050530654321Z_"),
            (p3, "20261213T051000000000Z_"),
        ]:
            assert path.parent == events_dir
            assert path.exists()
            assert _EVENT_FILENAME_RE.match(path.name)
            assert path.name.startswith(prefix)

        # Ensure no leftover .tmp_* files exist
        assert [p.name for p in events_dir.iterdir() if p.name.startswith(".")] == []

        result = read_events(events_dir)
        assert result.corrupted_files == ()
        assert result.events == (start, check, finish)

    def test_timezone_offset_timestamp_converts_to_utc_in_filename(
        self, tmp_path: Path
    ) -> None:
        events_dir = tmp_path / "events"
        ev = _make_start(timestamp="2026-12-13T13:00:00.000042+08:00")
        written = write_event(events_dir, ev)
        assert written.name.startswith("20261213T050000000042Z_")
        assert _EVENT_FILENAME_RE.match(written.name)

    def test_cleans_up_temp_file_when_replace_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        events_dir = tmp_path / "events"

        def _boom(src: Path, dst: Path) -> None:
            raise OSError("simulated atomic replace failure")

        monkeypatch.setattr(os, "replace", _boom)

        with pytest.raises(OSError, match="simulated atomic replace failure"):
            write_event(events_dir, _make_start())

        assert list(events_dir.iterdir()) == []

    def test_validation_errors_on_bad_events(self, tmp_path: Path) -> None:
        events_dir = tmp_path / "events"

        with pytest.raises(ValidationError):
            write_event(events_dir, object())  # type: ignore[arg-type]

        with pytest.raises(ValidationError):
            write_event(
                events_dir,
                TaskStartEvent(
                    schema_version=2,
                    event_type="task_start",
                    timestamp="2026-12-13T05:00:00Z",
                    task_id="t1",
                    agent="a1",
                    base_commit="abc",
                ),
            )

        with pytest.raises(ValidationError):
            write_event(events_dir, _make_start(timestamp="not-a-timestamp"))

        with pytest.raises(ValidationError):
            write_event(events_dir, _make_start(task_id="   "))

        with pytest.raises(ValidationError):
            write_event(events_dir, _make_finish(status="invalid"))

    def test_raises_state_error_when_events_dir_is_file(self, tmp_path: Path) -> None:
        not_a_dir = tmp_path / "events_file"
        not_a_dir.write_text("x", encoding="utf-8")

        with pytest.raises(StateError):
            write_event(not_a_dir, _make_start())


class TestConcurrentWrites:
    def test_concurrent_writes_same_timestamp_preserve_all_events(
        self, tmp_path: Path
    ) -> None:
        events_dir = tmp_path / "events"
        total = 40
        shared_ts = "2026-12-13T05:00:00.123456Z"

        def _writer(idx: int) -> Path:
            if idx % 3 == 0:
                ev = _make_start(task_id=f"t{idx}", timestamp=shared_ts, agent=f"a{idx}")
            elif idx % 3 == 1:
                ev = _make_check(task_id=f"t{idx}", timestamp=shared_ts, passed=True)
            else:
                ev = _make_finish(task_id=f"t{idx}", timestamp=shared_ts, status="ok")
            return write_event(events_dir, ev)

        with ThreadPoolExecutor(max_workers=12) as pool:
            paths = list(pool.map(_writer, range(total)))

        assert len(set(paths)) == total
        assert all(_EVENT_FILENAME_RE.match(p.name) for p in paths)
        assert [p.name for p in events_dir.iterdir() if p.name.startswith(".")] == []

        read_result = read_events(events_dir)
        assert read_result.corrupted_files == ()
        assert len(read_result.events) == total
        assert {e.task_id for e in read_result.events} == {f"t{i}" for i in range(total)}

    def test_concurrent_readers_and_writers_never_see_corrupted_files(
        self, tmp_path: Path
    ) -> None:
        events_dir = tmp_path / "events"
        events_dir.mkdir()
        write_count = 30

        def _writer(idx: int) -> None:
            write_event(
                events_dir,
                _make_start(
                    task_id=f"w{idx}",
                    timestamp=f"2026-12-13T05:00:{idx:02d}.000000Z",
                ),
            )

        def _reader(_: int) -> EventReadResult:
            return read_events(events_dir)

        with ThreadPoolExecutor(max_workers=10) as pool:
            write_futures = [pool.submit(_writer, i) for i in range(write_count)]
            read_futures = [pool.submit(_reader, i) for i in range(write_count)]
            for wf in write_futures:
                wf.result()
            read_results = [rf.result() for rf in read_futures]

        for res in read_results:
            assert res.corrupted_files == ()

        final = read_events(events_dir)
        assert len(final.events) == write_count
        assert final.corrupted_files == ()


class TestReadEvents:
    def test_nonexistent_dir_returns_empty_result(self, tmp_path: Path) -> None:
        result = read_events(tmp_path / "does_not_exist")
        assert result == EventReadResult(events=(), corrupted_files=())

    def test_non_directory_path_raises_state_error(self, tmp_path: Path) -> None:
        file_path = tmp_path / "events.json"
        file_path.write_text("{}", encoding="utf-8")
        with pytest.raises(StateError):
            read_events(file_path)

    def test_skips_dotfiles_non_json_and_subdirectories(self, tmp_path: Path) -> None:
        events_dir = tmp_path / "events"
        events_dir.mkdir()
        ev = _make_start()
        write_event(events_dir, ev)

        (events_dir / ".tmp_20261213T050000000000Z_deadbeef.json").write_text(
            "{truncated", encoding="utf-8"
        )
        (events_dir / ".hidden.json").write_text("not json", encoding="utf-8")
        (events_dir / "notes.txt").write_text("hello", encoding="utf-8")
        (events_dir / "backup.json.bak").write_text("{", encoding="utf-8")
        (events_dir / "subdir.json").mkdir()

        result = read_events(events_dir)
        assert result.events == (ev,)
        assert result.corrupted_files == ()

    def test_tolerates_corrupted_truncated_and_invalid_schema_files(
        self, tmp_path: Path
    ) -> None:
        events_dir = tmp_path / "events"
        events_dir.mkdir()
        valid_ev = _make_start(task_id="t_valid")
        write_event(events_dir, valid_ev)

        bad_files: dict[str, bytes | str] = {
            "01_empty.json": "",
            "02_truncated.json": '{"schema_version": 1, "event_type": "task_start"',
            "03_bad_utf8.json": b"\xff\xfe\x00\x01",
            "04_list_root.json": "[]",
            "05_bad_schema_ver.json": json.dumps(
                {
                    "schema_version": 2,
                    "event_type": "task_start",
                    "timestamp": "2026-12-13T05:00:00Z",
                    "task_id": "t1",
                    "agent": "a1",
                    "base_commit": "abc",
                }
            ),
            "06_bool_schema_ver.json": json.dumps(
                {
                    "schema_version": True,
                    "event_type": "task_start",
                    "timestamp": "2026-12-13T05:00:00Z",
                    "task_id": "t1",
                    "agent": "a1",
                    "base_commit": "abc",
                }
            ),
            "07_unknown_type.json": json.dumps(
                {
                    "schema_version": 1,
                    "event_type": "task_pause",
                    "timestamp": "2026-12-13T05:00:00Z",
                    "task_id": "t1",
                }
            ),
            "08_bad_timestamp.json": json.dumps(
                {
                    "schema_version": 1,
                    "event_type": "task_start",
                    "timestamp": "2026-12-13",
                    "task_id": "t1",
                    "agent": "a1",
                    "base_commit": "abc",
                }
            ),
            "09_missing_commit.json": json.dumps(
                {
                    "schema_version": 1,
                    "event_type": "task_start",
                    "timestamp": "2026-12-13T05:00:00Z",
                    "task_id": "t1",
                    "agent": "a1",
                }
            ),
            "10_bad_violation_kind.json": json.dumps(
                {
                    "schema_version": 1,
                    "event_type": "check_result",
                    "timestamp": "2026-12-13T05:01:00Z",
                    "task_id": "t1",
                    "base_commit": "abc",
                    "passed": False,
                    "changed_files": ["a.py"],
                    "violations": [{"kind": "bogus", "detail": "nope"}],
                    "tests_ran": False,
                    "tests_passed": None,
                }
            ),
            "11_bad_finish_status.json": json.dumps(
                {
                    "schema_version": 1,
                    "event_type": "task_finish",
                    "timestamp": "2026-12-13T05:02:00Z",
                    "task_id": "t1",
                    "status": "cancelled",
                }
            ),
            "12_missing_tests_passed.json": json.dumps(
                {
                    "schema_version": 1,
                    "event_type": "check_result",
                    "timestamp": "2026-12-13T05:01:00Z",
                    "task_id": "t1",
                    "base_commit": "abc",
                    "passed": True,
                    "changed_files": [],
                    "violations": [],
                    "tests_ran": False,
                }
            ),
        }

        for name, content in bad_files.items():
            path = events_dir / name
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")

        result = read_events(events_dir)
        assert result.events == (valid_ev,)
        assert len(result.corrupted_files) == len(bad_files)
        corrupted_names = [Path(item.path).name for item in result.corrupted_files]
        assert corrupted_names == sorted(bad_files.keys())
        assert all(item.error for item in result.corrupted_files)

    def test_chronological_sorting_by_timestamp_then_filename(
        self, tmp_path: Path
    ) -> None:
        events_dir = tmp_path / "events"
        events_dir.mkdir()

        # Deliberately write filenames that disagree with chronological order,
        # plus mixed timestamp precisions and timezone offsets, plus ties.
        files = {
            "z_earliest.json": {
                "schema_version": 1,
                "event_type": "task_start",
                "timestamp": "2026-12-13T05:00:00Z",
                "task_id": "t_first",
                "agent": "a",
                "base_commit": "c1",
            },
            "m_second_frac.json": {
                "schema_version": 1,
                "event_type": "task_start",
                "timestamp": "2026-12-13T05:00:00.100000Z",
                "task_id": "t_second",
                "agent": "a",
                "base_commit": "c2",
            },
            "b_tie_later_name.json": {
                "schema_version": 1,
                "event_type": "task_finish",
                "timestamp": "2026-12-13T07:05:00+02:00",  # == 05:05:00Z
                "task_id": "t_tie_b",
                "status": "ok",
            },
            "a_tie_earlier_name.json": {
                "schema_version": 1,
                "event_type": "task_finish",
                "timestamp": "2026-12-13T05:05:00.000000Z",
                "task_id": "t_tie_a",
                "status": "ok",
            },
        }
        for fname, payload in files.items():
            (events_dir / fname).write_text(json.dumps(payload), encoding="utf-8")

        result = read_events(events_dir)
        assert result.corrupted_files == ()
        assert [ev.task_id for ev in result.events] == [
            "t_first",
            "t_second",
            "t_tie_a",
            "t_tie_b",
        ]
        # Verify optional task_finish.reason defaulted to ""
        assert isinstance(result.events[2], TaskFinishEvent)
        assert result.events[2].reason == ""

    def test_optional_violation_path_defaults_to_none(self, tmp_path: Path) -> None:
        events_dir = tmp_path / "events"
        events_dir.mkdir()
        (events_dir / "check.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "event_type": "check_result",
                    "timestamp": "2026-12-13T05:01:00Z",
                    "task_id": "t1",
                    "base_commit": "abc123",
                    "passed": False,
                    "changed_files": [],
                    "violations": [{"kind": "tests_failed", "detail": "pytest failed"}],
                    "tests_ran": True,
                    "tests_passed": False,
                }
            ),
            encoding="utf-8",
        )

        result = read_events(events_dir)
        assert result.corrupted_files == ()
        assert len(result.events) == 1
        ev = result.events[0]
        assert isinstance(ev, CheckResultEvent)
        assert ev.violations == (
            CheckViolation(kind="tests_failed", detail="pytest failed", path=None),
        )


class TestFindLatestTaskStart:
    def test_returns_none_when_no_matching_start(self) -> None:
        events = [
            _make_start(task_id="t2"),
            _make_check(task_id="t1"),
            _make_finish(task_id="t1"),
        ]
        assert find_latest_task_start([], "t1") is None
        assert find_latest_task_start(events, "t1") is None

    def test_returns_latest_start_even_when_input_unsorted(self) -> None:
        s1 = _make_start(task_id="t1", timestamp="2026-12-13T05:00:00Z", base_commit="c1")
        s2 = _make_start(task_id="t1", timestamp="2026-12-13T05:20:00Z", base_commit="c2")
        s3 = _make_start(task_id="t1", timestamp="2026-12-13T05:10:00Z", base_commit="c3")
        other = _make_start(task_id="t2", timestamp="2026-12-13T06:00:00Z", base_commit="c9")

        assert find_latest_task_start([s1, s2, s3, other], "t1") == s2

    def test_tie_breaks_by_later_sequence_index(self) -> None:
        ts = "2026-12-13T05:00:00Z"
        s1 = _make_start(task_id="t1", timestamp=ts, base_commit="c1")
        s2 = _make_start(task_id="t1", timestamp=ts, base_commit="c2")
        assert find_latest_task_start([s1, s2], "t1") == s2


class TestBuildReport:
    def test_empty_read_result(self) -> None:
        report = build_report(EventReadResult(events=(), corrupted_files=()))
        assert report.task_durations == ()
        assert report.failure_counts == {}
        assert report.events == ()
        assert report.corrupted_files == ()

    def test_multiple_start_finish_runs_restarts_in_progress_and_orphan_finish(
        self,
    ) -> None:
        events = (
            # t1: failed attempt (300s), then retried attempt (120.5s)
            _make_start("t1", "2026-12-13T05:00:00.000000Z", agent="a1"),
            _make_finish("t1", "2026-12-13T05:05:00.000000Z", status="failed"),
            _make_start("t1", "2026-12-13T05:10:00.000000Z", agent="a2"),
            _make_finish("t1", "2026-12-13T05:12:00.500000Z", status="ok"),
            # t2: started twice before single finish -> binds to latest start (180s)
            _make_start("t2", "2026-12-13T05:01:00.000000Z", agent="b1"),
            _make_start("t2", "2026-12-13T05:03:00.000000Z", agent="b2"),
            _make_finish("t2", "2026-12-13T05:06:00.000000Z", status="ok"),
            # t3: finished once (60s), then restarted and still running
            _make_start("t3", "2026-12-13T05:02:00.000000Z", agent="c1"),
            _make_finish("t3", "2026-12-13T05:03:00.000000Z", status="aborted"),
            _make_start("t3", "2026-12-13T05:15:00.000000Z", agent="c2"),
            # t4: orphan finish without any start
            _make_finish("t4", "2026-12-13T05:20:00.000000Z", status="failed"),
        )
        corrupted = (CorruptedEventFile(path="bad.json", error="JSONDecodeError: bad"),)
        report = build_report(EventReadResult(events=events, corrupted_files=corrupted))

        assert report.corrupted_files == corrupted
        assert len(report.events) == len(events)
        assert report.task_durations == (
            TaskDuration(
                task_id="t1",
                agent="a1",
                started_at="2026-12-13T05:00:00.000000Z",
                finished_at="2026-12-13T05:05:00.000000Z",
                status="failed",
                duration_seconds=300.0,
            ),
            TaskDuration(
                task_id="t3",
                agent="c1",
                started_at="2026-12-13T05:02:00.000000Z",
                finished_at="2026-12-13T05:03:00.000000Z",
                status="aborted",
                duration_seconds=60.0,
            ),
            TaskDuration(
                task_id="t2",
                agent="b2",
                started_at="2026-12-13T05:03:00.000000Z",
                finished_at="2026-12-13T05:06:00.000000Z",
                status="ok",
                duration_seconds=180.0,
            ),
            TaskDuration(
                task_id="t1",
                agent="a2",
                started_at="2026-12-13T05:10:00.000000Z",
                finished_at="2026-12-13T05:12:00.500000Z",
                status="ok",
                duration_seconds=120.5,
            ),
            TaskDuration(
                task_id="t3",
                agent="c2",
                started_at="2026-12-13T05:15:00.000000Z",
                finished_at=None,
                status="in_progress",
                duration_seconds=None,
            ),
            TaskDuration(
                task_id="t4",
                agent=None,
                started_at=None,
                finished_at="2026-12-13T05:20:00.000000Z",
                status="failed",
                duration_seconds=None,
            ),
        )

    def test_failure_counts_aggregates_only_failed_check_results(self) -> None:
        events = (
            _make_start("t1", "2026-12-13T05:00:00Z"),
            _make_check(
                "t1",
                "2026-12-13T05:01:00Z",
                passed=False,
                violations=(
                    CheckViolation(
                        kind="frozen_file_modified",
                        detail="interfaces.py",
                        path="src/agent_guard/interfaces.py",
                    ),
                    CheckViolation(
                        kind="outside_writes_whitelist",
                        detail="other.py",
                        path="src/other.py",
                    ),
                    CheckViolation(
                        kind="outside_writes_whitelist",
                        detail="extra.py",
                        path="src/extra.py",
                    ),
                ),
                tests_ran=False,
                tests_passed=None,
            ),
            _make_check(
                "t1",
                "2026-12-13T05:02:00Z",
                passed=False,
                violations=(
                    CheckViolation(kind="tests_failed", detail="pytest rc=1", path=None),
                    CheckViolation(kind="path_escape", detail="../evil", path="../evil"),
                ),
                tests_ran=True,
                tests_passed=False,
            ),
            # Passing check should NOT contribute to failure_counts
            _make_check(
                "t1",
                "2026-12-13T05:03:00Z",
                passed=True,
                violations=(),
                tests_ran=True,
                tests_passed=True,
            ),
            _make_finish("t1", "2026-12-13T05:04:00Z", status="ok"),
        )

        report = build_report(EventReadResult(events=events, corrupted_files=()))
        assert report.failure_counts == {
            "frozen_file_modified": 1,
            "outside_writes_whitelist": 2,
            "path_escape": 1,
            "tests_failed": 1,
        }
        assert len(report.task_durations) == 1
        assert report.task_durations[0].duration_seconds == 240.0
        # Confirm no vanity metrics exist on ReportSummary
        assert not hasattr(report, "concurrency_efficiency")
        assert not hasattr(report, "rework_rate")

    def test_unsorted_input_timezone_offsets_and_double_finish(self) -> None:
        events = (
            _make_finish("t1", "2026-12-13T07:08:00+02:00", status="ok"),
            _make_finish("t1", "2026-12-13T07:05:00+02:00", status="failed"),
            _make_start("t1", "2026-12-13T05:00:00Z", agent="worker-tz"),
        )
        report = build_report(EventReadResult(events=events, corrupted_files=()))

        # Raw events returned chronologically
        assert [e.event_type for e in report.events] == [
            "task_start",
            "task_finish",
            "task_finish",
        ]
        assert report.task_durations == (
            TaskDuration(
                task_id="t1",
                agent="worker-tz",
                started_at="2026-12-13T05:00:00Z",
                finished_at="2026-12-13T07:05:00+02:00",
                status="failed",
                duration_seconds=300.0,
            ),
            TaskDuration(
                task_id="t1",
                agent=None,
                started_at=None,
                finished_at="2026-12-13T07:08:00+02:00",
                status="ok",
                duration_seconds=None,
            ),
        )
