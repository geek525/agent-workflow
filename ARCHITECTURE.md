# agent-guard v0.1 架构

## 1. 边界
无守护进程的多 Agent CLI 质检观测工具（纯 Python 标准库）。隔离靠 `git worktree`；仅做 `plan`/`start`/`check`/`finish`/`report`。暂缓 LPT、AST 锁、文档同步、租约锁、甘特图与效率指标。

## 2. 模块（单向依赖 `interfaces.py`）
- `interfaces.py`（冻结）：数据类、异常、常量、协议与 `GuardServices`。
- `planner.py`：合并 `.agent-guard/config.json` 与 `tasks.json`，检环、冲突并分组。
- `git_ops.py`：路径规范化、取 `HEAD`、`diff -z` + `status -z` 解析并去重。
- `events.py`：独立 JSON 原子落盘、容错读、识别自有事件与 `report` 聚合。
- `checker.py` + `cli.py`：门禁与 CLI，借 `GuardServices` 独立单测。

## 3. 数据流与安全
- `plan`（空 `frozen_files` 告警）→ `start` 记 `base_commit` → `check` 查重命名/复制双路径，仅忽略未列冻结/白名单的自有事件/临时文件，先冻结后 `writes`，可选 `pytest` → `finish` → `report` 输出耗时、失败与事件。
- 事件：`.agent-guard/events/<ts>_<rand>.json`（`schema_version=1`），`.tmp_*` + `os.replace`，读容错。
- 路径：限仓库内（防盘符/UNC/`..`/符号链接），POSIX 路径；Windows 用 `casefold()`。

## 4. 错误与退出码
`AgentGuardError`：`ValidationError`（`CycleError`/`PathSecurityError`）、`GitError`、`StateError`。
退出码：`0` 合法/通过；`1` 门禁失败或 `plan --fail-on-conflict` 冲突；`2` 校验/环/Git/状态错。
