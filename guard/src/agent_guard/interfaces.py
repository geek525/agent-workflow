"""Frozen public contracts for agent-guard v0.1 MVP.

FROZEN DURING STEP 2:
- Parallel workers MUST treat this file as read-only.
- If a missing field or signature mismatch is discovered, raise an
  Interface Change Request to the coordinator instead of editing this file.

Module export map (each module implements the matching Protocol signatures):
- agent_guard.git_ops:
    is_repo_case_insensitive, normalize_repo_path, canonical_path_key,
    get_head_commit, get_changed_files
- agent_guard.events:
    write_event, read_events, find_latest_task_start, build_report
- agent_guard.planner:
    load_tasks_spec, analyze_plan
- agent_guard.checker:
    run_pytest, run_check
- agent_guard.cli:
    build_parser, default_services, main
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, Protocol, Sequence, TypeAlias

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION: Final[int] = 1
EVENTS_REL_DIR: Final[str] = ".agent-guard/events"
DEFAULT_CONFIG_REL_PATH: Final[str] = ".agent-guard/config.json"

EXIT_OK: Final[int] = 0
EXIT_GATE_FAILED: Final[int] = 1
EXIT_ERROR: Final[int] = 2

EMPTY_FROZEN_WARNING: Final[str] = (
    "WARNING: frozen_files is empty; no contract files are protected."
)

# ---------------------------------------------------------------------------
# Literal Types
# ---------------------------------------------------------------------------

ConflictKind: TypeAlias = Literal["write_write", "read_write"]
EventType: TypeAlias = Literal["task_start", "check_result", "task_finish"]
TaskStatus: TypeAlias = Literal["ok", "failed", "aborted"]
ViolationKind: TypeAlias = Literal[
    "frozen_file_modified",
    "outside_writes_whitelist",
    "tests_failed",
    "path_escape",
]
ChangeKind: TypeAlias = Literal[
    "added",
    "modified",
    "deleted",
    "renamed",
    "copied",
    "untracked",
    "unmerged",
    "typechange",
]

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class AgentGuardError(Exception):
    """Base exception for all expected agent-guard errors."""


class ValidationError(AgentGuardError):
    """Raised when tasks.json / config.json schema or user input is invalid."""


class CycleError(ValidationError):
    """Raised when tasks.json contains an explicit depends_on cycle."""

    def __init__(self, cycle: Sequence[str], message: str | None = None) -> None:
        self.cycle: tuple[str, ...] = tuple(cycle)
        detail = message or f"Dependency cycle detected: {' -> '.join(self.cycle)}"
        super().__init__(detail)


class PathSecurityError(ValidationError):
    """Raised when a path escapes repo root or violates safety rules."""


class GitError(AgentGuardError):
    """Raised when a git subprocess fails, output is malformed, or target is not a git repo."""


class StateError(AgentGuardError):
    """Raised when required runtime state (e.g. task_start or task_id) is missing."""


# ---------------------------------------------------------------------------
# Public Data Types (all frozen & immutable)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaskSpec:
    """Single task entry from tasks.json.

    Example:
        TaskSpec(
            task_id="t1",
            reads=("ARCHITECTURE.md", "src/agent_guard/interfaces.py"),
            writes=("src/agent_guard/planner.py", "tests/test_planner.py"),
            depends_on=(),
        )
    """

    task_id: str
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    depends_on: tuple[str, ...]


@dataclass(frozen=True)
class TasksConfig:
    """Validated tasks.json merged additively with optional repo config.

    Optional repo-level default config (`.agent-guard/config.json`):
        {
          "schema_version": 1,
          "frozen_files": ["src/agent_guard/interfaces.py"]
        }

    Additive-only merge semantics:
    - When `.agent-guard/config.json` exists under `repo_root`, its `frozen_files`
      are merged additively with tasks.json `frozen_files` (tasks.json cannot
      clear or override repo-level frozen files), AND `.agent-guard/config.json`
      itself is automatically included in `frozen_files`.
    - Case-colliding duplicate paths (e.g. `src/A.py` and `src/a.py`) are
      rejected with ValidationError.
    - If effective `frozen_files` is empty, callers MUST emit
      EMPTY_FROZEN_WARNING to stderr (and in --json `warnings`).
    """

    schema_version: int
    frozen_files: tuple[str, ...]
    tasks: tuple[TaskSpec, ...]
    repo_config_used: bool = False


@dataclass(frozen=True)
class FileConflict:
    """File-level conflict between two unordered tasks.

    Example:
        FileConflict(
            kind="write_write",
            path="src/app.py",
            task_a="t1",
            task_b="t2",
        )
    """

    kind: ConflictKind
    path: str
    task_a: str
    task_b: str


@dataclass(frozen=True)
class PlanResult:
    """Deterministic planning output from analyze_plan().

    Example:
        PlanResult(
            topo_order=("t1", "t2", "t3"),
            groups=(("t1", "t2"), ("t3",)),
            conflicts=(),
        )
    """

    topo_order: tuple[str, ...]
    groups: tuple[tuple[str, ...], ...]
    conflicts: tuple[FileConflict, ...]


@dataclass(frozen=True)
class ChangedFile:
    """Normalized changed entry collected from git diff + git status.

    Semantics (Option 3B):
    - `kind == "renamed"`: BOTH `orig_path` (deleted source) and `path`
      (created destination) MUST be checked against frozen_files and writes.
    - `kind == "copied"`: ONLY `path` (created destination) is checked against
      frozen_files and writes (source was not mutated; if source was also
      modified/deleted, git reports its own change record).

    Example:
        ChangedFile(path="src/new_name.py", kind="renamed", orig_path="src/old_name.py")
    """

    path: str
    kind: ChangeKind
    orig_path: str | None = None


@dataclass(frozen=True)
class CheckViolation:
    """Single gate failure recorded inside CheckResultEvent.

    Example:
        CheckViolation(
            kind="frozen_file_modified",
            path="src/agent_guard/interfaces.py",
            detail="Modified frozen file: src/agent_guard/interfaces.py",
        )
    """

    kind: ViolationKind
    detail: str
    path: str | None = None


@dataclass(frozen=True)
class TaskStartEvent:
    """Immutable event emitted by `agent-guard start`.

    Minimal JSON representation:
        {
          "schema_version": 1,
          "event_type": "task_start",
          "timestamp": "2026-12-13T05:00:00.123456Z",
          "task_id": "t1",
          "agent": "worker-1",
          "base_commit": "0123456789abcdef0123456789abcdef01234567"
        }
    """

    schema_version: int
    event_type: Literal["task_start"]
    timestamp: str
    task_id: str
    agent: str
    base_commit: str


@dataclass(frozen=True)
class CheckResultEvent:
    """Immutable event emitted by `agent-guard check`.

    Minimal JSON representation:
        {
          "schema_version": 1,
          "event_type": "check_result",
          "timestamp": "2026-12-13T05:10:00.000000Z",
          "task_id": "t1",
          "base_commit": "0123456789abcdef0123456789abcdef01234567",
          "passed": true,
          "changed_files": ["src/agent_guard/planner.py"],
          "violations": [],
          "tests_ran": true,
          "tests_passed": true
        }
    """

    schema_version: int
    event_type: Literal["check_result"]
    timestamp: str
    task_id: str
    base_commit: str
    passed: bool
    changed_files: tuple[str, ...]
    violations: tuple[CheckViolation, ...]
    tests_ran: bool
    tests_passed: bool | None


@dataclass(frozen=True)
class TaskFinishEvent:
    """Immutable event emitted by `agent-guard finish`.

    Minimal JSON representation:
        {
          "schema_version": 1,
          "event_type": "task_finish",
          "timestamp": "2026-12-13T05:12:00.000000Z",
          "task_id": "t1",
          "status": "ok",
          "reason": ""
        }
    """

    schema_version: int
    event_type: Literal["task_finish"]
    timestamp: str
    task_id: str
    status: TaskStatus
    reason: str = ""


GuardEvent: TypeAlias = TaskStartEvent | CheckResultEvent | TaskFinishEvent


@dataclass(frozen=True)
class CorruptedEventFile:
    """Non-fatal record of a corrupt or unreadable event JSON file."""

    path: str
    error: str


@dataclass(frozen=True)
class EventReadResult:
    """Result of tolerant scanning of an events directory."""

    events: tuple[GuardEvent, ...]
    corrupted_files: tuple[CorruptedEventFile, ...]


@dataclass(frozen=True)
class TaskDuration:
    """Real elapsed wall-clock duration for one task."""

    task_id: str
    agent: str | None
    started_at: str | None
    finished_at: str | None
    status: str
    duration_seconds: float | None


@dataclass(frozen=True)
class ReportSummary:
    """Aggregated output for `agent-guard report` (no vanity efficiency metrics)."""

    task_durations: tuple[TaskDuration, ...]
    failure_counts: dict[str, int]
    events: tuple[GuardEvent, ...]
    corrupted_files: tuple[CorruptedEventFile, ...]


@dataclass(frozen=True)
class TestRunResult:
    """Outcome of running pytest during `agent-guard check --run-tests`."""

    passed: bool
    returncode: int
    summary: str


# ---------------------------------------------------------------------------
# Frozen Function Signatures (Protocols)
# ---------------------------------------------------------------------------


class IsRepoCaseInsensitiveFn(Protocol):
    """Implemented as `agent_guard.git_ops.is_repo_case_insensitive`.

    Probes whether the filesystem hosting `repo_root` is case-insensitive
    (covering Windows NTFS and case-insensitive macOS APFS/HFS+).
    """

    def __call__(self, repo_root: Path) -> bool: ...


class NormalizeRepoPathFn(Protocol):
    """Implemented as `agent_guard.git_ops.normalize_repo_path`.

    Rejects empty strings, NUL bytes, absolute paths, Windows drive letters,
    UNC prefixes, and `..` segments; normalizes to a repo-relative POSIX path;
    and explicitly validates symlink components along the path so symlinks
    cannot escape `repo_root` (even if the target file does not exist on disk).
    Input:  repo_root=Path("/repo"), raw_path="src\\agent_guard\\./cli.py"
    Output: "src/agent_guard/cli.py"
    Raises: PathSecurityError.
    """

    def __call__(self, repo_root: Path, raw_path: str) -> str: ...


class CanonicalPathKeyFn(Protocol):
    """Implemented as `agent_guard.git_ops.canonical_path_key`.

    Input:  posix_rel_path="Src/App.py", case_insensitive=True
    Output: "src/app.py"
    When `case_insensitive` is None, defaults to `sys.platform == "win32"`.
    """

    def __call__(
        self, posix_rel_path: str, *, case_insensitive: bool | None = None
    ) -> str: ...


class GetHeadCommitFn(Protocol):
    """Implemented as `agent_guard.git_ops.get_head_commit`.

    Input:  repo_root=Path("/repo")
    Output: "0123456789abcdef0123456789abcdef01234567"
    Raises: GitError if not a git repo or HEAD is unborn.
    """

    def __call__(self, repo_root: Path) -> str: ...


class GetChangedFilesFn(Protocol):
    """Implemented as `agent_guard.git_ops.get_changed_files`.

    Independently parses `git diff --name-status -z <base_commit>` and
    `git status --porcelain=v2 -z --untracked-files=all` using strict NUL and
    fixed-field-count parsing (safe for spaces, newlines, non-ASCII), then
    merges records without dropping rename `orig_path` or distinct change
    states. Raises GitError on any unrecognized status or malformed record
    (never silently skips).
    Raises: GitError on git/parse failure; PathSecurityError on path escape.
    """

    def __call__(
        self, repo_root: Path, base_commit: str
    ) -> tuple[ChangedFile, ...]: ...


class WriteEventFn(Protocol):
    """Implemented as `agent_guard.events.write_event`.

    Atomically writes an immutable JSON file `<events_dir>/<ts>_<rand>.json`
    using a same-directory `.tmp_<ts>_<rand>.json` file + `os.replace`.
    """

    def __call__(self, events_dir: Path, event: GuardEvent) -> Path: ...


class ReadEventsFn(Protocol):
    """Implemented as `agent_guard.events.read_events`.

    Scans `*.json` (skipping dotfiles), returns chronologically sorted valid
    events and non-fatal `corrupted_files` records.
    """

    def __call__(self, events_dir: Path) -> EventReadResult: ...


class FindLatestTaskStartFn(Protocol):
    """Implemented as `agent_guard.events.find_latest_task_start`.

    Returns the latest TaskStartEvent for `task_id` or None.
    """

    def __call__(
        self, events: Sequence[GuardEvent], task_id: str
    ) -> TaskStartEvent | None: ...


class BuildReportFn(Protocol):
    """Implemented as `agent_guard.events.build_report`.

    Aggregates task durations, gate failure reason counts, raw events, and
    corrupted file diagnostics.
    """

    def __call__(self, read_result: EventReadResult) -> ReportSummary: ...


class LoadTasksSpecFn(Protocol):
    """Implemented as `agent_guard.planner.load_tasks_spec`.

    Loads and validates tasks.json (schema, unique task_id, valid depends_on,
    safe repo-relative paths, no case-colliding duplicate paths). When
    `repo_root` is provided and `.agent-guard/config.json` exists, merges
    repo-level `frozen_files` additively (cannot be cleared by tasks.json) and
    automatically freezes `.agent-guard/config.json` itself. Rejects any task
    whose `writes` overlaps the merged `frozen_files`.
    Raises: ValidationError / PathSecurityError.
    """

    def __call__(
        self,
        tasks_path: Path,
        *,
        repo_root: Path | None = None,
        case_insensitive: bool | None = None,
    ) -> TasksConfig: ...


class AnalyzePlanFn(Protocol):
    """Implemented as `agent_guard.planner.analyze_plan`.

    Detects cycles (raises CycleError), finds write-write & read-write conflicts
    between unordered tasks, and returns deterministic topo_order + groups.
    """

    def __call__(
        self, config: TasksConfig, *, case_insensitive: bool | None = None
    ) -> PlanResult: ...


class RunTestsFn(Protocol):
    """Implemented as `agent_guard.checker.run_pytest`.

    Runs pytest in `repo_root` and returns TestRunResult (summary capped to
    concise tail lines on failure).
    """

    def __call__(
        self, repo_root: Path, test_command: Sequence[str] | None = None
    ) -> TestRunResult: ...


class RunCheckFn(Protocol):
    """Implemented as `agent_guard.checker.run_check`.

    Verifies all changed entries since task_start.base_commit against merged
    `frozen_files` and task `writes` whitelist with NO filename-based
    auto-exemption (event directories must be gitignored or outside repo).
    Option 3B: `renamed` checks BOTH `orig_path` and `path`; `copied` checks
    `path` only. Optionally runs pytest, persists CheckResultEvent, and
    returns it.
    """

    def __call__(
        self,
        repo_root: Path,
        tasks_path: Path,
        events_dir: Path,
        task_id: str,
        *,
        run_tests: bool = False,
        case_insensitive: bool | None = None,
        services: GuardServices | None = None,
    ) -> CheckResultEvent: ...


class BuildParserFn(Protocol):
    """Implemented as `agent_guard.cli.build_parser`."""

    def __call__(self) -> argparse.ArgumentParser: ...


class CliMainFn(Protocol):
    """Implemented as `agent_guard.cli.main`.

    Returns EXIT_OK (0), EXIT_GATE_FAILED (1), or EXIT_ERROR (2).
    """

    def __call__(
        self,
        argv: Sequence[str] | None = None,
        *,
        services: GuardServices | None = None,
    ) -> int: ...


@dataclass(frozen=True)
class GuardServices:
    """Dependency bundle for checker/cli unit testing and lazy runtime wiring."""

    is_repo_case_insensitive: IsRepoCaseInsensitiveFn
    normalize_repo_path: NormalizeRepoPathFn
    canonical_path_key: CanonicalPathKeyFn
    get_head_commit: GetHeadCommitFn
    get_changed_files: GetChangedFilesFn
    write_event: WriteEventFn
    read_events: ReadEventsFn
    find_latest_task_start: FindLatestTaskStartFn
    build_report: BuildReportFn
    load_tasks_spec: LoadTasksSpecFn
    analyze_plan: AnalyzePlanFn
    run_tests: RunTestsFn
    run_check: RunCheckFn | None = None
