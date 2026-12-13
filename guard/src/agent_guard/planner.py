"""Task specification validation, repo config merging, and deterministic DAG planning."""

from __future__ import annotations

import errno
import heapq
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

from agent_guard.interfaces import (
    DEFAULT_CONFIG_REL_PATH,
    SCHEMA_VERSION,
    CycleError,
    FileConflict,
    PathSecurityError,
    PlanResult,
    TaskSpec,
    TasksConfig,
    ValidationError,
)

__all__ = ["load_tasks_spec", "analyze_plan"]


def _resolve_case_insensitive(case_insensitive: bool | None) -> bool:
    if case_insensitive is None:
        return sys.platform == "win32"
    return case_insensitive


def _canonical_key(posix_rel_path: str, *, case_insensitive: bool) -> str:
    return posix_rel_path.casefold() if case_insensitive else posix_rel_path


def _normalize_rel_path(
    raw_path: str,
    *,
    repo_root: Path | None = None,
    context: str = "path",
) -> str:
    """Validate and normalize a strict repo-relative POSIX path."""
    if not isinstance(raw_path, str):
        raise ValidationError(f"{context}: expected string path, got {type(raw_path).__name__}")
    if not raw_path:
        raise PathSecurityError(f"{context}: path must not be empty")
    if "\x00" in raw_path:
        raise PathSecurityError(f"{context}: path must not contain NUL bytes: {raw_path!r}")
    if raw_path.startswith(("/", "\\")):
        raise PathSecurityError(f"{context}: absolute or UNC path is not allowed: {raw_path!r}")
    if len(raw_path) >= 2 and raw_path[0].isascii() and raw_path[0].isalpha() and raw_path[1] == ":":
        raise PathSecurityError(f"{context}: Windows drive path is not allowed: {raw_path!r}")

    posix_candidate = raw_path.replace("\\", "/")
    parts: list[str] = []
    for part in posix_candidate.split("/"):
        if part == "" or part == ".":
            continue
        if part == "..":
            raise PathSecurityError(f"{context}: parent traversal '..' is not allowed: {raw_path!r}")
        parts.append(part)

    if not parts:
        raise PathSecurityError(f"{context}: path resolves to repository root: {raw_path!r}")

    if repo_root is not None:
        _check_symlink_escape(repo_root, parts, raw_path=raw_path, context=context)

    return "/".join(parts)


_MISSING_PATH_ERRNOS = frozenset(
    {errno.ENOENT, errno.ENOTDIR, errno.EINVAL, errno.ENAMETOOLONG}
)
_MISSING_PATH_WINERRORS = frozenset({2, 3, 123, 206, 267})


def _is_symlink_or_junction(path: Path, *, context: str) -> bool:
    """Return True if `path` is a symlink or Windows NTFS junction; fail closed on errors."""
    if path.is_symlink():
        return True
    try:
        st = os.lstat(path)
    except OSError as exc:
        if (
            exc.errno in _MISSING_PATH_ERRNOS
            or getattr(exc, "winerror", None) in _MISSING_PATH_WINERRORS
        ):
            return False
        raise PathSecurityError(
            f"{context}: cannot inspect path component {path}: {exc}"
        ) from exc

    if stat.S_ISLNK(st.st_mode):
        return True
    if hasattr(os.path, "isjunction") and os.path.isjunction(path):
        return True
    reparse_tag = getattr(st, "st_reparse_tag", 0)
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_tag is not None and reparse_tag == mount_tag:
        return True
    return False


def _check_symlink_escape(
    repo_root: Path,
    parts: list[str],
    *,
    raw_path: str,
    context: str,
) -> None:
    """Ensure symlink/junction components along `parts` do not escape `repo_root`."""
    if not repo_root.exists():
        return
    try:
        resolved_root = repo_root.resolve()
    except (OSError, RuntimeError) as exc:
        raise PathSecurityError(f"{context}: failed to resolve repo root: {repo_root}") from exc

    current = repo_root
    for part in parts:
        current = current / part
        if _is_symlink_or_junction(current, context=context):
            try:
                resolved = current.resolve()
            except (OSError, RuntimeError) as exc:
                raise PathSecurityError(
                    f"{context}: symlink/junction cannot be safely resolved: {raw_path!r}"
                ) from exc
            if not resolved.is_relative_to(resolved_root):
                raise PathSecurityError(
                    f"{context}: symlink/junction escapes repository root: {raw_path!r}"
                )


def _load_json_object(path: Path, *, label: str) -> dict[str, Any]:
    if not path.exists():
        raise ValidationError(f"{label}: file not found: {path}")
    if not path.is_file():
        raise ValidationError(f"{label}: path is not a regular file: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"{label}: failed to read file {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"{label}: invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError(f"{label}: root JSON value must be an object")
    return data


def _validate_schema_version(data: dict[str, Any], *, label: str) -> int:
    if "schema_version" not in data:
        raise ValidationError(f"{label}: missing required field 'schema_version'")
    version = data["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ValidationError(
            f"{label}: unsupported schema_version {version!r}; expected {SCHEMA_VERSION}"
        )
    return version


def _validate_str_list(
    data: dict[str, Any],
    key: str,
    *,
    label: str,
    required: bool = False,
) -> list[str]:
    if key not in data:
        if required:
            raise ValidationError(f"{label}: missing required field '{key}'")
        return []
    val = data[key]
    if not isinstance(val, list):
        raise ValidationError(f"{label}: field '{key}' must be a list of strings")
    for idx, item in enumerate(val):
        if not isinstance(item, str):
            raise ValidationError(
                f"{label}: field '{key}[{idx}]' must be a string, got {type(item).__name__}"
            )
    return val


def _register_case_unique(path: str, seen_casefold: dict[str, str], *, context: str) -> None:
    cf = path.casefold()
    existing = seen_casefold.get(cf)
    if existing is not None and existing != path:
        raise ValidationError(
            f"{context}: case-colliding duplicate paths detected: {existing!r} and {path!r}"
        )
    seen_casefold[cf] = path


def _normalize_and_dedupe_paths(
    raw_paths: list[str],
    *,
    repo_root: Path | None,
    seen_casefold: dict[str, str],
    context: str,
) -> tuple[str, ...]:
    result: list[str] = []
    seen_local: set[str] = set()
    for raw in raw_paths:
        norm = _normalize_rel_path(raw, repo_root=repo_root, context=context)
        _register_case_unique(norm, seen_casefold, context=context)
        if norm not in seen_local:
            seen_local.add(norm)
            result.append(norm)
    return tuple(result)


def load_tasks_spec(
    tasks_path: Path,
    *,
    repo_root: Path | None = None,
    case_insensitive: bool | None = None,
) -> TasksConfig:
    """Load and validate tasks.json merged additively with optional repo config."""
    tasks_file = Path(tasks_path)
    root = Path(repo_root) if repo_root is not None else None
    effective_ci = _resolve_case_insensitive(case_insensitive)

    tasks_data = _load_json_object(tasks_file, label="tasks.json")
    schema_version = _validate_schema_version(tasks_data, label="tasks.json")

    repo_config_used = False
    repo_frozen_raw: list[str] = []
    if root is not None:
        # Always validate `.agent-guard/config.json` path components (catches escaping
        # `.agent-guard` symlinks/junctions even when `config.json` does not exist).
        _normalize_rel_path(
            DEFAULT_CONFIG_REL_PATH,
            repo_root=root,
            context=DEFAULT_CONFIG_REL_PATH,
        )
        config_path = root / DEFAULT_CONFIG_REL_PATH
        if config_path.exists() or _is_symlink_or_junction(
            config_path, context=DEFAULT_CONFIG_REL_PATH
        ):
            repo_data = _load_json_object(config_path, label=DEFAULT_CONFIG_REL_PATH)
            _validate_schema_version(repo_data, label=DEFAULT_CONFIG_REL_PATH)
            repo_frozen_raw = _validate_str_list(
                repo_data,
                "frozen_files",
                label=DEFAULT_CONFIG_REL_PATH,
                required=True,
            )
            repo_config_used = True

    tasks_frozen_raw = _validate_str_list(
        tasks_data,
        "frozen_files",
        label="tasks.json",
        required=False,
    )

    seen_casefold: dict[str, str] = {}
    merged_frozen_list: list[str] = []
    merged_frozen_exact: set[str] = set()

    def _add_frozen(raw: str, ctx: str) -> None:
        norm = _normalize_rel_path(raw, repo_root=root, context=ctx)
        _register_case_unique(norm, seen_casefold, context=ctx)
        if norm not in merged_frozen_exact:
            merged_frozen_exact.add(norm)
            merged_frozen_list.append(norm)

    if repo_config_used:
        for raw in repo_frozen_raw:
            _add_frozen(raw, f"{DEFAULT_CONFIG_REL_PATH}.frozen_files")
        _add_frozen(DEFAULT_CONFIG_REL_PATH, f"{DEFAULT_CONFIG_REL_PATH} (auto-frozen)")

    for raw in tasks_frozen_raw:
        _add_frozen(raw, "tasks.json.frozen_files")

    merged_frozen = tuple(merged_frozen_list)
    frozen_by_key: dict[str, str] = {
        _canonical_key(p, case_insensitive=effective_ci): p for p in merged_frozen
    }

    if "tasks" not in tasks_data:
        raise ValidationError("tasks.json: missing required field 'tasks'")
    raw_tasks = tasks_data["tasks"]
    if not isinstance(raw_tasks, list):
        raise ValidationError("tasks.json: field 'tasks' must be a list of task objects")

    parsed_entries: list[tuple[str, tuple[str, ...], tuple[str, ...], list[str]]] = []
    seen_task_ids: set[str] = set()

    for idx, entry in enumerate(raw_tasks):
        tlabel = f"tasks[{idx}]"
        if not isinstance(entry, dict):
            raise ValidationError(f"{tlabel}: task entry must be an object")

        if "task_id" not in entry:
            raise ValidationError(f"{tlabel}: missing required field 'task_id'")
        task_id = entry["task_id"]
        if not isinstance(task_id, str) or not task_id.strip() or task_id != task_id.strip():
            raise ValidationError(
                f"{tlabel}: 'task_id' must be a non-empty string without leading/trailing whitespace"
            )
        if task_id in seen_task_ids:
            raise ValidationError(f"Duplicate task_id: {task_id!r}")
        seen_task_ids.add(task_id)

        raw_reads = _validate_str_list(entry, "reads", label=f"task '{task_id}'", required=False)
        raw_writes = _validate_str_list(entry, "writes", label=f"task '{task_id}'", required=False)
        raw_deps = _validate_str_list(
            entry, "depends_on", label=f"task '{task_id}'", required=False
        )

        # Validate writes against merged frozen_files before/with case-collision registration
        norm_writes_list: list[str] = []
        seen_writes_local: set[str] = set()
        for raw_w in raw_writes:
            norm_w = _normalize_rel_path(raw_w, repo_root=root, context=f"task '{task_id}'.writes")
            w_key = _canonical_key(norm_w, case_insensitive=effective_ci)
            if w_key in frozen_by_key:
                matched_frozen = frozen_by_key[w_key]
                raise ValidationError(
                    f"Task '{task_id}' writes to frozen file '{norm_w}' "
                    f"(protected by frozen_files entry '{matched_frozen}')"
                )
            _register_case_unique(norm_w, seen_casefold, context=f"task '{task_id}'.writes")
            if norm_w not in seen_writes_local:
                seen_writes_local.add(norm_w)
                norm_writes_list.append(norm_w)

        norm_reads = _normalize_and_dedupe_paths(
            raw_reads,
            repo_root=root,
            seen_casefold=seen_casefold,
            context=f"task '{task_id}'.reads",
        )

        parsed_entries.append((task_id, norm_reads, tuple(norm_writes_list), raw_deps))

    task_specs: list[TaskSpec] = []
    for task_id, norm_reads, norm_writes, raw_deps in parsed_entries:
        deduped_deps: list[str] = []
        seen_deps: set[str] = set()
        for dep in raw_deps:
            if not dep.strip() or dep not in seen_task_ids:
                raise ValidationError(
                    f"Task '{task_id}' depends_on unknown task_id: {dep!r}"
                )
            if dep not in seen_deps:
                seen_deps.add(dep)
                deduped_deps.append(dep)
        task_specs.append(
            TaskSpec(
                task_id=task_id,
                reads=norm_reads,
                writes=norm_writes,
                depends_on=tuple(deduped_deps),
            )
        )

    return TasksConfig(
        schema_version=schema_version,
        frozen_files=merged_frozen,
        tasks=tuple(task_specs),
        repo_config_used=repo_config_used,
    )


def _find_cycle(deps_map: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    """Deterministically find a dependency cycle via sorted 3-color DFS."""
    white, gray, black = 0, 1, 2
    color: dict[str, int] = {tid: white for tid in deps_map}
    stack: list[str] = []

    def _dfs(node: str) -> tuple[str, ...] | None:
        color[node] = gray
        stack.append(node)
        for dep in sorted(deps_map[node]):
            state = color[dep]
            if state == gray:
                idx = stack.index(dep)
                return tuple(stack[idx:] + [dep])
            if state == white:
                found = _dfs(dep)
                if found is not None:
                    return found
        stack.pop()
        color[node] = black
        return None

    for tid in sorted(deps_map):
        if color[tid] == white:
            cycle = _dfs(tid)
            if cycle is not None:
                return cycle
    raise ValidationError("Dependency cycle detected")  # pragma: no cover


def analyze_plan(
    config: TasksConfig,
    *,
    case_insensitive: bool | None = None,
) -> PlanResult:
    """Analyze DAG validity, detect file conflicts on unordered pairs, and group tasks."""
    effective_ci = _resolve_case_insensitive(case_insensitive)

    task_map: dict[str, TaskSpec] = {}
    for task in config.tasks:
        if not task.task_id or not task.task_id.strip():
            raise ValidationError("TaskSpec.task_id must be a non-empty string")
        if task.task_id in task_map:
            raise ValidationError(f"Duplicate task_id: {task.task_id!r}")
        task_map[task.task_id] = task

    deps_map: dict[str, tuple[str, ...]] = {}
    dependents: dict[str, list[str]] = {tid: [] for tid in task_map}
    in_degree: dict[str, int] = {tid: 0 for tid in task_map}

    for tid, task in task_map.items():
        deduped: list[str] = []
        seen_deps: set[str] = set()
        for dep in task.depends_on:
            if dep not in task_map:
                raise ValidationError(f"Task '{tid}' depends_on unknown task_id: {dep!r}")
            if dep not in seen_deps:
                seen_deps.add(dep)
                deduped.append(dep)
                dependents[dep].append(tid)
                in_degree[tid] += 1
        deps_map[tid] = tuple(deduped)

    # Deterministic lexicographical topological sort (Kahn + min-heap)
    heap: list[str] = [tid for tid, deg in in_degree.items() if deg == 0]
    heapq.heapify(heap)
    topo_order: list[str] = []

    while heap:
        curr = heapq.heappop(heap)
        topo_order.append(curr)
        for nxt in dependents[curr]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                heapq.heappush(heap, nxt)

    if len(topo_order) != len(task_map):
        cycle = _find_cycle(deps_map)
        raise CycleError(cycle)

    # Transitive ancestors for exact partial-order checks
    ancestors: dict[str, set[str]] = {}
    for tid in topo_order:
        anc: set[str] = set()
        for dep in deps_map[tid]:
            anc.add(dep)
            anc.update(ancestors[dep])
        ancestors[tid] = anc

    # Canonical path maps per task
    read_keys: dict[str, dict[str, str]] = {}
    write_keys: dict[str, dict[str, str]] = {}
    for tid, task in task_map.items():
        r_map: dict[str, str] = {}
        for raw_r in task.reads:
            norm_r = _normalize_rel_path(raw_r, context=f"task '{tid}'.reads")
            r_map.setdefault(_canonical_key(norm_r, case_insensitive=effective_ci), norm_r)
        read_keys[tid] = r_map

        w_map: dict[str, str] = {}
        for raw_w in task.writes:
            norm_w = _normalize_rel_path(raw_w, context=f"task '{tid}'.writes")
            w_map.setdefault(_canonical_key(norm_w, case_insensitive=effective_ci), norm_w)
        write_keys[tid] = w_map

    # Detect file conflicts only between unordered task pairs (canonical task_a < task_b)
    sorted_ids = sorted(task_map)
    conflicts: list[FileConflict] = []
    conflict_peers: dict[str, set[str]] = {tid: set() for tid in task_map}

    for i, task_a in enumerate(sorted_ids):
        wa = write_keys[task_a]
        ra = read_keys[task_a]
        for task_b in sorted_ids[i + 1 :]:
            if task_a in ancestors[task_b] or task_b in ancestors[task_a]:
                continue
            wb = write_keys[task_b]
            rb = read_keys[task_b]

            ww_keys = wa.keys() & wb.keys()
            rw_keys = ((wa.keys() & rb.keys()) | (ra.keys() & wb.keys())) - ww_keys

            for key in sorted(ww_keys):
                conflicts.append(
                    FileConflict(
                        kind="write_write",
                        path=wa[key],
                        task_a=task_a,
                        task_b=task_b,
                    )
                )
            for key in sorted(rw_keys):
                display_path = wa[key] if key in wa else ra[key]
                conflicts.append(
                    FileConflict(
                        kind="read_write",
                        path=display_path,
                        task_a=task_a,
                        task_b=task_b,
                    )
                )
            if ww_keys or rw_keys:
                conflict_peers[task_a].add(task_b)
                conflict_peers[task_b].add(task_a)

    conflicts.sort(key=lambda c: (c.task_a, c.task_b, c.path, c.kind))

    # Deterministic conflict-free greedy parallel groups (no LPT)
    groups: list[tuple[str, ...]] = []
    completed: set[str] = set()
    remaining: set[str] = set(task_map)
    dep_sets: dict[str, set[str]] = {tid: set(deps_map[tid]) for tid in task_map}

    while remaining:
        ready = sorted(tid for tid in remaining if dep_sets[tid].issubset(completed))
        group: list[str] = []
        for tid in ready:
            if all(other not in conflict_peers[tid] for other in group):
                group.append(tid)
        groups.append(tuple(group))
        completed.update(group)
        remaining.difference_update(group)

    return PlanResult(
        topo_order=tuple(topo_order),
        groups=tuple(groups),
        conflicts=tuple(conflicts),
    )
