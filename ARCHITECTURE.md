# agent-guard v0.1 架构

## 1. 边界
无守护进程的多 Agent CLI 质检与观测工具（纯 Python 3 标准库，跨平台）。隔离靠 `git worktree`；仅做 `plan`/`start`/`check`/`finish`/`report`。暂缓 LPT、AST 锁、文档同步、租约锁、甘特图与效率指标。

## 2. 模块（单向依赖 `interfaces.py`）
- `interfaces.py`（冻结）：数据类、异常、常量、协议与 `GuardServices`。
- `planner.py`：校验 `tasks.json`，检环与写-写/读-写冲突，输出拓扑序与无冲突分组。
- `git_ops.py`：路径安全规范化、取 `HEAD`、`diff -z` + `status --porcelain=v2 -z` 采变更。
- `events.py`：独立 JSON 原子落盘、容错读取与 `report` 聚合。
- `checker.py` + `cli.py`：门禁判定与 CLI，借 `GuardServices` 独立单测。

## 3. 数据流与安全
- `plan` 分组 → `start` 记 `base_commit` → `check` 覆盖修改/暂存/未跟踪/删改/重命名（含原路径），忽略 `.agent-guard/`，先冻结后 `writes`，可选 `pytest` → `finish` 记终态 → `report` 汇总耗时、失败分类与原始事件。
- 事件：`.agent-guard/events/<ts>_<rand>.json`（`schema_version=1`），`.tmp_*` + `os.replace`，读容错。
- 路径：限仓库内（防盘符/UNC/`..`/符号链接），转 POSIX 相对路径；Windows 用 `casefold()`。

## 4. 错误与退出码
异常基类 `AgentGuardError`：`ValidationError`（`CycleError`/`PathSecurityError`）、`GitError`、`StateError`。
退出码：`0` 通过；`1` 门禁失败；`2` 参数、校验、环、Git 或状态错误。
