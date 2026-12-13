# agent-guard v0.1 架构

## 1. 边界
多 Agent CLI 质检观测工具（无守护进程、纯 Python 标准库）。隔离靠 `git worktree`；仅实现 `plan`/`start`/`check`/`finish`/`report`。暂缓 LPT、AST 锁、文档同步、租约锁、甘特图与效率指标。

## 2. 模块（单向依赖 `interfaces.py`）
- `interfaces.py`（冻结）：数据类、异常、常量、协议与 `GuardServices`。
- `planner.py`：只增不减合并 `.agent-guard/config.json`（存在即默认冻结）与 `tasks.json`，禁大小写重名，检环、冲突并分组。
- `git_ops.py`：相对 POSIX 路径与符号链接安全校验、探测文件系统大小写、独立解析 `diff -z` 与 `status -z`（畸形报错）并合并。
- `events.py`：独立 JSON 原子落盘、容错读与 `report` 聚合。
- `checker.py` + `cli.py`：门禁与 CLI（`plan`/`check` 支持 `--json`，空冻结警告输出 `stderr`），借 `GuardServices` 独立单测。

## 3. 安全约定
- 重命名 `R` 查两端，复制 `C` 仅查目标；不做文件名自动豁免（事件目录由 `.gitignore` 或仓外 `--events-dir`/`AGENT_GUARD_EVENTS_DIR` 隔离）。
- 事件：`<events_dir>/<ts>_<rand>.json`（`schema_version=1`），`.tmp_*` + `os.replace`。

## 4. 错误与退出码
`AgentGuardError`：`ValidationError`（`CycleError`/`PathSecurityError`）、`GitError`、`StateError`。
退出码：`0` 合法/通过；`1` 门禁失败或 `plan --fail-on-conflict` 冲突；`2` 校验/环/Git/状态错。
