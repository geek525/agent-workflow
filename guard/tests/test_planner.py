"""Unit tests for agent_guard.planner (T1)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_guard.interfaces import (
    DEFAULT_CONFIG_REL_PATH,
    SCHEMA_VERSION,
    AgentGuardError,
    CycleError,
    FileConflict,
    PathSecurityError,
    TaskSpec,
    TasksConfig,
    ValidationError,
)
from agent_guard.planner import analyze_plan, load_tasks_spec


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _make_tasks_file(
    tmp_path: Path,
    tasks: list[dict[str, Any]],
    *,
    frozen_files: list[str] | None = None,
    schema_version: Any = SCHEMA_VERSION,
    filename: str = "tasks.json",
) -> Path:
    payload: dict[str, Any] = {
        "schema_version": schema_version,
        "tasks": tasks,
    }
    if frozen_files is not None:
        payload["frozen_files"] = frozen_files
    return _write_json(tmp_path / filename, payload)


# ---------------------------------------------------------------------------
# Valid DAG, deterministic topo sort, and grouping
# ---------------------------------------------------------------------------


def test_valid_diamond_dag_and_deterministic_order(tmp_path: Path) -> None:
    # Intentionally unsorted task list in JSON to verify lexicographical determinism.
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=["ARCHITECTURE.md", "src\\agent_guard\\./interfaces.py"],
        tasks=[
            {
                "task_id": "t3",
                "reads": ["ARCHITECTURE.md", "src/a.py", "src/b.py"],
                "writes": ["src/c.py"],
                "depends_on": ["t2", "t1", "t1"],
            },
            {
                "task_id": "t2",
                "reads": ["ARCHITECTURE.md", "src/agent_guard/interfaces.py"],
                "writes": ["src\\b.py", "src/b.py"],
                "depends_on": [],
            },
            {
                "task_id": "t1",
                "reads": ["./ARCHITECTURE.md", "src/a.py"],
                "writes": ["src/a.py"],
                "depends_on": [],
            },
        ],
    )

    config = load_tasks_spec(tasks_path, case_insensitive=True)
    assert config.schema_version == SCHEMA_VERSION
    assert config.repo_config_used is False
    assert config.frozen_files == ("ARCHITECTURE.md", "src/agent_guard/interfaces.py")
    assert [t.task_id for t in config.tasks] == ["t3", "t2", "t1"]
    assert config.tasks[0].depends_on == ("t2", "t1")
    assert config.tasks[1].writes == ("src/b.py",)

    plan = analyze_plan(config, case_insensitive=True)
    assert plan.topo_order == ("t1", "t2", "t3")
    assert plan.groups == (("t1", "t2"), ("t3",))
    assert plan.conflicts == ()


def test_lexicographical_topo_order_multiple_waves(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "z", "reads": [], "writes": ["z.py"], "depends_on": []},
            {"task_id": "a", "reads": [], "writes": ["a.py"], "depends_on": ["z"]},
            {"task_id": "m", "reads": [], "writes": ["m.py"], "depends_on": []},
            {"task_id": "b", "reads": [], "writes": ["b.py"], "depends_on": ["m"]},
        ],
    )
    config = load_tasks_spec(tasks_path, case_insensitive=False)
    plan = analyze_plan(config, case_insensitive=False)
    # Initial ready: m, z -> pop m -> ready: b, z -> pop b -> ready: z -> pop z -> ready: a
    assert plan.topo_order == ("m", "b", "z", "a")
    assert plan.groups == (("m", "z"), ("a", "b"))
    assert plan.conflicts == ()


def test_empty_tasks_list_is_valid(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(tmp_path, frozen_files=[], tasks=[])
    config = load_tasks_spec(tasks_path)
    assert config.tasks == ()
    assert config.frozen_files == ()
    assert config.repo_config_used is False

    plan = analyze_plan(config)
    assert plan.topo_order == ()
    assert plan.groups == ()
    assert plan.conflicts == ()


def test_omitted_optional_fields_default_empty(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=None,
        tasks=[{"task_id": "t1"}],
    )
    config = load_tasks_spec(tasks_path)
    assert config.frozen_files == ()
    assert config.repo_config_used is False
    assert config.tasks == (TaskSpec(task_id="t1", reads=(), writes=(), depends_on=()),)


def test_valid_special_filenames_allowed(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {
                "task_id": "t1",
                "reads": ["src/..hidden", "src/file..name.py", "docs/my file.md", "docs/说明.md"],
                "writes": ["src/a//b/./c.py"],
                "depends_on": [],
            }
        ],
    )
    config = load_tasks_spec(tasks_path, case_insensitive=False)
    assert config.tasks[0].reads == (
        "src/..hidden",
        "src/file..name.py",
        "docs/my file.md",
        "docs/说明.md",
    )
    assert config.tasks[0].writes == ("src/a/b/c.py",)


# ---------------------------------------------------------------------------
# Dependency cycle detection
# ---------------------------------------------------------------------------


def test_cycle_detection_two_node_cycle(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "t1", "reads": [], "writes": ["a.py"], "depends_on": ["t2"]},
            {"task_id": "t2", "reads": [], "writes": ["b.py"], "depends_on": ["t1"]},
        ],
    )
    config = load_tasks_spec(tasks_path)
    with pytest.raises(CycleError) as exc_info:
        analyze_plan(config)
    assert isinstance(exc_info.value, ValidationError)
    assert isinstance(exc_info.value, AgentGuardError)
    assert exc_info.value.cycle == ("t1", "t2", "t1")


def test_cycle_detection_three_node_cycle_excludes_tail(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "t0", "reads": [], "writes": ["0.py"], "depends_on": ["t1"]},
            {"task_id": "t1", "reads": [], "writes": ["1.py"], "depends_on": ["t2"]},
            {"task_id": "t2", "reads": [], "writes": ["2.py"], "depends_on": ["t3"]},
            {"task_id": "t3", "reads": [], "writes": ["3.py"], "depends_on": ["t1"]},
            {"task_id": "t_ok", "reads": [], "writes": ["ok.py"], "depends_on": []},
        ],
    )
    config = load_tasks_spec(tasks_path)
    with pytest.raises(CycleError) as exc_info:
        analyze_plan(config)
    assert exc_info.value.cycle == ("t1", "t2", "t3", "t1")
    assert "t0" not in exc_info.value.cycle


def test_cycle_detection_self_loop(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[{"task_id": "t1", "reads": [], "writes": ["a.py"], "depends_on": ["t1"]}],
    )
    config = load_tasks_spec(tasks_path)
    with pytest.raises(CycleError) as exc_info:
        analyze_plan(config)
    assert exc_info.value.cycle == ("t1", "t1")


# ---------------------------------------------------------------------------
# Ordered vs unordered conflicts & deterministic greedy parallel grouping
# ---------------------------------------------------------------------------


def test_ordered_tasks_direct_and_transitive_have_no_conflicts(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "t1", "reads": [], "writes": ["shared.py"], "depends_on": []},
            {"task_id": "t2", "reads": ["shared.py"], "writes": ["mid.py"], "depends_on": ["t1"]},
            {"task_id": "t3", "reads": ["shared.py"], "writes": ["shared.py"], "depends_on": ["t2"]},
        ],
    )
    config = load_tasks_spec(tasks_path)
    plan = analyze_plan(config)
    assert plan.conflicts == ()
    assert plan.topo_order == ("t1", "t2", "t3")
    assert plan.groups == (("t1",), ("t2",), ("t3",))


def test_unordered_write_write_conflict_and_staggered_groups(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {
                "task_id": "t2",
                "reads": ["src/app.py"],
                "writes": ["src/app.py"],
                "depends_on": [],
            },
            {
                "task_id": "t1",
                "reads": ["src/app.py"],
                "writes": ["src/app.py"],
                "depends_on": [],
            },
            {
                "task_id": "t3",
                "reads": [],
                "writes": ["src/other.py"],
                "depends_on": [],
            },
        ],
    )
    config = load_tasks_spec(tasks_path)
    plan = analyze_plan(config)

    # write_write is NOT duplicated as read_write even though both tasks also read src/app.py
    assert plan.conflicts == (
        FileConflict(kind="write_write", path="src/app.py", task_a="t1", task_b="t2"),
    )
    assert plan.topo_order == ("t1", "t2", "t3")
    # Greedy lexicographical: wave 1 picks t1, skips conflicting t2, adds non-conflicting t3.
    assert plan.groups == (("t1", "t3"), ("t2",))


def test_unordered_read_write_conflicts_both_directions(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "t1", "reads": ["a.py"], "writes": ["b.py"], "depends_on": []},
            {"task_id": "t2", "reads": ["b.py"], "writes": ["a.py"], "depends_on": []},
        ],
    )
    config = load_tasks_spec(tasks_path)
    plan = analyze_plan(config)
    assert plan.conflicts == (
        FileConflict(kind="read_write", path="a.py", task_a="t1", task_b="t2"),
        FileConflict(kind="read_write", path="b.py", task_a="t1", task_b="t2"),
    )
    assert plan.groups == (("t1",), ("t2",))


def test_mixed_dependencies_and_conflicts_staggering(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "t1", "reads": [], "writes": ["a.py"], "depends_on": []},
            {"task_id": "t2", "reads": [], "writes": ["a.py"], "depends_on": []},
            {"task_id": "t3", "reads": [], "writes": ["b.py"], "depends_on": ["t1"]},
        ],
    )
    config = load_tasks_spec(tasks_path)
    plan = analyze_plan(config)
    assert plan.conflicts == (
        FileConflict(kind="write_write", path="a.py", task_a="t1", task_b="t2"),
    )
    # Wave 1: t1 (t2 conflicts); Wave 2: t2 and t3 (t1 done, t2 & t3 don't conflict)
    assert plan.groups == (("t1",), ("t2", "t3"))


# ---------------------------------------------------------------------------
# Case-sensitivity & separator conflict handling
# ---------------------------------------------------------------------------


def test_separator_conflict_detected_across_tasks(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "t1", "reads": [], "writes": ["src\\pkg\\mod.py"], "depends_on": []},
            {"task_id": "t2", "reads": ["src/pkg/./mod.py"], "writes": ["src/x.py"], "depends_on": []},
        ],
    )
    config = load_tasks_spec(tasks_path, case_insensitive=False)
    plan = analyze_plan(config, case_insensitive=False)
    assert plan.conflicts == (
        FileConflict(kind="read_write", path="src/pkg/mod.py", task_a="t1", task_b="t2"),
    )
    assert plan.groups == (("t1",), ("t2",))


def test_analyze_plan_case_and_separator_sensitivity() -> None:
    # Direct TasksConfig construction tests analyze_plan's independent case/separator handling.
    config = TasksConfig(
        schema_version=SCHEMA_VERSION,
        frozen_files=(),
        tasks=(
            TaskSpec(task_id="t1", reads=(), writes=("src\\App.py",), depends_on=()),
            TaskSpec(task_id="t2", reads=("src/app.py",), writes=("src/other.py",), depends_on=()),
        ),
    )

    plan_ci = analyze_plan(config, case_insensitive=True)
    assert plan_ci.conflicts == (
        FileConflict(kind="read_write", path="src/App.py", task_a="t1", task_b="t2"),
    )
    assert plan_ci.groups == (("t1",), ("t2",))

    plan_cs = analyze_plan(config, case_insensitive=False)
    assert plan_cs.conflicts == ()
    assert plan_cs.groups == (("t1", "t2"),)


def test_analyze_plan_default_case_insensitive_follows_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = TasksConfig(
        schema_version=SCHEMA_VERSION,
        frozen_files=(),
        tasks=(
            TaskSpec(task_id="t1", reads=(), writes=("src/App.py",), depends_on=()),
            TaskSpec(task_id="t2", reads=(), writes=("src/app.py",), depends_on=()),
        ),
    )

    monkeypatch.setattr(sys, "platform", "win32")
    assert len(analyze_plan(config).conflicts) == 1

    monkeypatch.setattr(sys, "platform", "linux")
    assert analyze_plan(config).conflicts == ()


# ---------------------------------------------------------------------------
# Case-colliding duplicate paths rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ci_flag", [True, False])
def test_reject_case_colliding_paths_in_frozen_files(tmp_path: Path, ci_flag: bool) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=["src/A.py", "src/a.py"],
        tasks=[],
    )
    with pytest.raises(ValidationError, match="case-colliding"):
        load_tasks_spec(tasks_path, case_insensitive=ci_flag)


@pytest.mark.parametrize("ci_flag", [True, False])
def test_reject_case_colliding_paths_across_tasks(tmp_path: Path, ci_flag: bool) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[
            {"task_id": "t1", "reads": ["src/A.py"], "writes": ["src/one.py"], "depends_on": []},
            {"task_id": "t2", "reads": [], "writes": ["src/a.py"], "depends_on": []},
        ],
    )
    with pytest.raises(ValidationError, match="case-colliding"):
        load_tasks_spec(tasks_path, case_insensitive=ci_flag)


@pytest.mark.parametrize("ci_flag", [True, False])
def test_reject_case_colliding_paths_across_repo_and_tasks_config(
    tmp_path: Path, ci_flag: bool
) -> None:
    repo_root = tmp_path / "repo"
    _write_json(
        repo_root / DEFAULT_CONFIG_REL_PATH,
        {"schema_version": SCHEMA_VERSION, "frozen_files": ["src/Interfaces.py"]},
    )
    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=["src/interfaces.py"],
        tasks=[],
    )
    with pytest.raises(ValidationError, match="case-colliding"):
        load_tasks_spec(tasks_path, repo_root=repo_root, case_insensitive=ci_flag)


def test_reject_case_colliding_with_auto_frozen_repo_config(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _write_json(
        repo_root / DEFAULT_CONFIG_REL_PATH,
        {"schema_version": SCHEMA_VERSION, "frozen_files": []},
    )
    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=[".Agent-Guard/Config.json"],
        tasks=[],
    )
    with pytest.raises(ValidationError, match="case-colliding"):
        load_tasks_spec(tasks_path, repo_root=repo_root, case_insensitive=False)


# ---------------------------------------------------------------------------
# Repo-level .agent-guard/config.json additive-only merge & auto-freezing
# ---------------------------------------------------------------------------


def test_repo_config_additive_merge_and_auto_freeze(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _write_json(
        repo_root / DEFAULT_CONFIG_REL_PATH,
        {
            "schema_version": SCHEMA_VERSION,
            "frozen_files": ["src\\agent_guard\\interfaces.py", "ARCHITECTURE.md"],
        },
    )
    # tasks.json passes empty frozen_files: MUST NOT clear repo frozen files!
    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=[],
        tasks=[
            {
                "task_id": "t1",
                "reads": [DEFAULT_CONFIG_REL_PATH, "src/agent_guard/interfaces.py"],
                "writes": ["src/agent_guard/planner.py"],
                "depends_on": [],
            }
        ],
    )
    config = load_tasks_spec(tasks_path, repo_root=repo_root)
    assert config.repo_config_used is True
    assert config.frozen_files == (
        "src/agent_guard/interfaces.py",
        "ARCHITECTURE.md",
        DEFAULT_CONFIG_REL_PATH,
    )


def test_repo_config_merges_with_tasks_frozen_files_deduped(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _write_json(
        repo_root / DEFAULT_CONFIG_REL_PATH,
        {"schema_version": SCHEMA_VERSION, "frozen_files": ["ARCHITECTURE.md"]},
    )
    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=["ARCHITECTURE.md", "pyproject.toml"],
        tasks=[],
    )
    config = load_tasks_spec(tasks_path, repo_root=repo_root)
    assert config.repo_config_used is True
    assert config.frozen_files == (
        "ARCHITECTURE.md",
        DEFAULT_CONFIG_REL_PATH,
        "pyproject.toml",
    )


def test_task_cannot_write_to_auto_frozen_repo_config(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _write_json(
        repo_root / DEFAULT_CONFIG_REL_PATH,
        {"schema_version": SCHEMA_VERSION, "frozen_files": []},
    )
    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=[],
        tasks=[
            {
                "task_id": "t1",
                "reads": [],
                "writes": [".agent-guard\\config.json"],
                "depends_on": [],
            }
        ],
    )
    with pytest.raises(ValidationError, match="frozen file"):
        load_tasks_spec(tasks_path, repo_root=repo_root)


def test_task_cannot_write_to_repo_or_tasks_frozen_file(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _write_json(
        repo_root / DEFAULT_CONFIG_REL_PATH,
        {"schema_version": SCHEMA_VERSION, "frozen_files": ["src/interfaces.py"]},
    )
    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=["pyproject.toml"],
        tasks=[
            {
                "task_id": "t1",
                "reads": [],
                "writes": ["src/interfaces.py"],
                "depends_on": [],
            }
        ],
    )
    with pytest.raises(ValidationError, match="frozen file"):
        load_tasks_spec(tasks_path, repo_root=repo_root)

    tasks_path_2 = _make_tasks_file(
        repo_root,
        frozen_files=["pyproject.toml"],
        tasks=[
            {
                "task_id": "t1",
                "reads": [],
                "writes": ["pyproject.toml"],
                "depends_on": [],
            }
        ],
        filename="tasks2.json",
    )
    with pytest.raises(ValidationError, match="frozen file"):
        load_tasks_spec(tasks_path_2, repo_root=repo_root)


def test_task_cannot_write_to_frozen_file_case_insensitive(tmp_path: Path) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=["src/Interfaces.py"],
        tasks=[
            {
                "task_id": "t1",
                "reads": [],
                "writes": ["src/interfaces.py"],
                "depends_on": [],
            }
        ],
    )
    with pytest.raises(ValidationError, match="frozen file"):
        load_tasks_spec(tasks_path, case_insensitive=True)


def test_no_repo_config_allows_empty_frozen_files(tmp_path: Path) -> None:
    repo_root = tmp_path / "empty_repo"
    repo_root.mkdir()
    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=[],
        tasks=[{"task_id": "t1", "reads": [], "writes": ["src/a.py"], "depends_on": []}],
    )
    config = load_tasks_spec(tasks_path, repo_root=repo_root)
    assert config.repo_config_used is False
    assert config.frozen_files == ()


def test_invalid_repo_config_rejected(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _write_json(repo_root / DEFAULT_CONFIG_REL_PATH, {"schema_version": 2, "frozen_files": []})
    tasks_path = _make_tasks_file(repo_root, frozen_files=[], tasks=[])
    with pytest.raises(ValidationError, match="schema_version"):
        load_tasks_spec(tasks_path, repo_root=repo_root)

    _write_json(repo_root / DEFAULT_CONFIG_REL_PATH, {"schema_version": 1})
    with pytest.raises(ValidationError, match="frozen_files"):
        load_tasks_spec(tasks_path, repo_root=repo_root)


# ---------------------------------------------------------------------------
# Path security validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        ".",
        "./",
        "./.",
        "src/bad\x00.py",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "//server/share/file.py",
        "\\\\server\\share\\file.py",
        "C:/foo.py",
        "C:\\foo.py",
        "c:relative_drive.py",
        "../outside.py",
        "src/../../outside.py",
        "src/a/../b.py",
    ],
)
def test_invalid_paths_raise_path_security_error(tmp_path: Path, bad_path: str) -> None:
    tasks_path = _make_tasks_file(
        tmp_path,
        frozen_files=[],
        tasks=[{"task_id": "t1", "reads": [], "writes": [bad_path], "depends_on": []}],
    )
    with pytest.raises(PathSecurityError):
        load_tasks_spec(tasks_path)


def test_symlink_escape_rejected_when_repo_root_provided(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.py"
    outside_file.write_text("secret", encoding="utf-8")

    link_path = repo_root / "escape_link"
    try:
        os.symlink(outside_dir, link_path, target_is_directory=True)
    except OSError:
        pytest.skip("OS environment does not permit symlink creation")

    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=[],
        tasks=[
            {
                "task_id": "t1",
                "reads": [],
                "writes": ["escape_link/secret.py"],
                "depends_on": [],
            }
        ],
    )
    with pytest.raises(PathSecurityError, match="symlink"):
        load_tasks_spec(tasks_path, repo_root=repo_root)


# ---------------------------------------------------------------------------
# Schema validation errors
# ---------------------------------------------------------------------------


def test_schema_validation_errors(tmp_path: Path) -> None:
    # Missing file
    with pytest.raises(ValidationError):
        load_tasks_spec(tmp_path / "missing.json")

    # Directory instead of file
    with pytest.raises(ValidationError):
        load_tasks_spec(tmp_path)

    # Malformed JSON
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_tasks_spec(bad_json)

    # Root is array instead of object
    root_list = _write_json(tmp_path / "root_list.json", [])
    with pytest.raises(ValidationError):
        load_tasks_spec(root_list)

    # Boolean schema_version (isinstance(True, int) pitfall)
    bool_ver = _make_tasks_file(tmp_path, tasks=[], schema_version=True, filename="bool_ver.json")
    with pytest.raises(ValidationError, match="schema_version"):
        load_tasks_spec(bool_ver)

    # Wrong schema_version
    bad_ver = _make_tasks_file(tmp_path, tasks=[], schema_version=99, filename="bad_ver.json")
    with pytest.raises(ValidationError, match="schema_version"):
        load_tasks_spec(bad_ver)

    # Missing tasks
    no_tasks = _write_json(tmp_path / "no_tasks.json", {"schema_version": 1})
    with pytest.raises(ValidationError, match="tasks"):
        load_tasks_spec(no_tasks)

    # Non-list tasks
    bad_tasks = _write_json(tmp_path / "bad_tasks.json", {"schema_version": 1, "tasks": {}})
    with pytest.raises(ValidationError, match="tasks"):
        load_tasks_spec(bad_tasks)

    # Duplicate task_id
    dup_id = _make_tasks_file(
        tmp_path,
        tasks=[{"task_id": "t1"}, {"task_id": "t1"}],
        filename="dup_id.json",
    )
    with pytest.raises(ValidationError, match="Duplicate task_id"):
        load_tasks_spec(dup_id)

    # Empty / whitespace task_id
    empty_id = _make_tasks_file(tmp_path, tasks=[{"task_id": "   "}], filename="empty_id.json")
    with pytest.raises(ValidationError, match="task_id"):
        load_tasks_spec(empty_id)

    # String instead of list for reads/writes/depends_on/frozen_files
    str_reads = _make_tasks_file(
        tmp_path,
        tasks=[{"task_id": "t1", "reads": "src/a.py"}],
        filename="str_reads.json",
    )
    with pytest.raises(ValidationError, match="reads"):
        load_tasks_spec(str_reads)

    str_frozen = _write_json(
        tmp_path / "str_frozen.json",
        {"schema_version": 1, "frozen_files": "src/a.py", "tasks": []},
    )
    with pytest.raises(ValidationError, match="frozen_files"):
        load_tasks_spec(str_frozen)

    # Non-string element inside writes
    int_write = _make_tasks_file(
        tmp_path,
        tasks=[{"task_id": "t1", "writes": [123]}],
        filename="int_write.json",
    )
    with pytest.raises(ValidationError, match="writes"):
        load_tasks_spec(int_write)

    # Unknown depends_on target
    bad_dep = _make_tasks_file(
        tmp_path,
        tasks=[{"task_id": "t1", "depends_on": ["does_not_exist"]}],
        filename="bad_dep.json",
    )
    with pytest.raises(ValidationError, match="unknown task_id"):
        load_tasks_spec(bad_dep)


def test_symlink_escape_rejected_via_mocked_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    target_link = repo_root / "linkdir"
    orig_is_symlink = Path.is_symlink
    orig_resolve = Path.resolve

    def fake_is_symlink(self: Path) -> bool:
        if self == target_link:
            return True
        return orig_is_symlink(self)

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == target_link:
            return outside.resolve()
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.setattr(Path, "resolve", fake_resolve)

    tasks_path = _make_tasks_file(
        repo_root,
        frozen_files=[],
        tasks=[
            {
                "task_id": "t1",
                "reads": [],
                "writes": ["linkdir/secret.py"],
                "depends_on": [],
            }
        ],
    )
    with pytest.raises(PathSecurityError, match="symlink"):
        load_tasks_spec(tasks_path, repo_root=repo_root)


def test_analyze_plan_order_invariance_and_cycle_determinism() -> None:
    tasks = (
        TaskSpec("t4", reads=("shared.py",), writes=("d.py",), depends_on=("t2",)),
        TaskSpec("t2", reads=(), writes=("shared.py",), depends_on=()),
        TaskSpec("t3", reads=(), writes=("shared.py",), depends_on=()),
        TaskSpec("t1", reads=(), writes=("a.py",), depends_on=()),
    )
    plan_a = analyze_plan(TasksConfig(SCHEMA_VERSION, (), tasks), case_insensitive=True)
    plan_b = analyze_plan(
        TasksConfig(SCHEMA_VERSION, (), tuple(reversed(tasks))), case_insensitive=True
    )
    assert plan_a == plan_b
    assert plan_a.topo_order == ("t1", "t2", "t3", "t4")
    assert plan_a.groups == (("t1", "t2"), ("t3",), ("t4",))
    assert plan_a.conflicts == (
        FileConflict(kind="write_write", path="shared.py", task_a="t2", task_b="t3"),
        FileConflict(kind="read_write", path="shared.py", task_a="t3", task_b="t4"),
    )

    cyc_tasks = (
        TaskSpec("c", (), ("c.py",), ("a",)),
        TaskSpec("b", (), ("b.py",), ("c",)),
        TaskSpec("a", (), ("a.py",), ("b",)),
    )
    with pytest.raises(CycleError) as e1:
        analyze_plan(TasksConfig(SCHEMA_VERSION, (), cyc_tasks))
    with pytest.raises(CycleError) as e2:
        analyze_plan(TasksConfig(SCHEMA_VERSION, (), tuple(reversed(cyc_tasks))))
    assert e1.value.cycle == e2.value.cycle == ("a", "b", "c", "a")


def test_analyze_plan_defensive_validation_on_direct_config() -> None:
    bad_dep_config = TasksConfig(
        schema_version=SCHEMA_VERSION,
        frozen_files=(),
        tasks=(TaskSpec(task_id="t1", reads=(), writes=(), depends_on=("missing",)),),
    )
    with pytest.raises(ValidationError, match="unknown task_id"):
        analyze_plan(bad_dep_config)

    dup_id_config = TasksConfig(
        schema_version=SCHEMA_VERSION,
        frozen_files=(),
        tasks=(
            TaskSpec(task_id="t1", reads=(), writes=(), depends_on=()),
            TaskSpec(task_id="t1", reads=(), writes=(), depends_on=()),
        ),
    )
    with pytest.raises(ValidationError, match="Duplicate task_id"):
        analyze_plan(dup_id_config)
