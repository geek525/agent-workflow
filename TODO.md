# agent-guard v0.1 开发任务清单（TODO）

## 基线与冻结规则
- **冻结文件（Step 2 严禁子代理修改）**：`src/agent_guard/interfaces.py`、`ARCHITECTURE.md`、`pyproject.toml`、`.gitignore`。
- **子代理开工前必读**：仅读取 `ARCHITECTURE.md`、`src/agent_guard/interfaces.py` 与本文件中分配给自己的单条任务，先简短复述关键假设再动工。
- **接口变更流程**：如发现 `interfaces.py` 缺失字段或签名不足，禁止擅自修改，仅提交 `Interface Change Request` 给主代理。
- **零重叠原则**：T1–T4 的独占写入文件完全不相交，可在 Step 2 中全部并行执行。

---

## Step 2 并行子任务（4 个无重叠独立模块）

### T1：计划校验与冲突分析（`planner`）
- **独占写入文件**：
  - `src/agent_guard/planner.py`
  - `tests/test_planner.py`
- **依赖任务**：无（`depends_on: []`）
- **核心交付**：
  1. 实现 `load_tasks_spec(tasks_path, *, repo_root=None, case_insensitive=None) -> TasksConfig`：
     - 校验 `tasks.json` 结构、`schema_version == 1`、非空唯一 `task_id`、`reads/writes/depends_on` 类型、引用存在性与严格相对路径合法性（拒绝空串、NUL、绝对路径、盘符、UNC、`..` 段，统一转 POSIX 正斜杠）。
     - 若 `repo_root` 存在 `.agent-guard/config.json`，校验并**只增不减**合并仓库级 `frozen_files`（`tasks.json` 即使传空列表也不可清除仓库冻结项），且自动将 `.agent-guard/config.json` 自身加入 `frozen_files`，标记 `repo_config_used=True`。
     - 拒绝配置中出现“仅大小写不同的重名路径”（如 `src/A.py` 与 `src/a.py`），抛 `ValidationError`。
     - 禁止任何任务 `writes` 命中合并后的 `frozen_files`。
  2. 实现 `analyze_plan(config, *, case_insensitive=None) -> PlanResult`：显式依赖环检测（抛 `CycleError(cycle=...)`）、确定性字典序拓扑排序、仅对无偏序关系的任务对做文件级 `write_write` / `read_write` 冲突检测、无 LPT 的确定性贪心无冲突并行分组。
  3. 在 `tests/test_planner.py` 覆盖合法 DAG、依赖环、有序任务不误报冲突、无序写-写/读-写冲突、大小写/分隔符冲突、仅大小写不同重名路径拒绝、仓库级 `.agent-guard/config.json` 只增不减合并与自身默认冻结、空 `frozen_files` 场景及非法路径报错。
- **验收命令**：
  ```powershell
  .venv\Scripts\pytest tests/test_planner.py
  ```

### T2：路径安全规范化与 Git 变更采集（`git_ops`）
- **独占写入文件**：
  - `src/agent_guard/git_ops.py`
  - `tests/test_git_ops.py`
- **依赖任务**：无（`depends_on: []`）
- **核心交付**：
  1. 实现 `is_repo_case_insensitive(repo_root) -> bool`（探测仓库文件系统大小写敏感性，兼容 Windows 与大小写不敏感 macOS，探测失败时回退到 `sys.platform == "win32"`）。
  2. 实现 `normalize_repo_path(repo_root, raw_path) -> str` 与 `canonical_path_key(posix_rel_path, *, case_insensitive=None) -> str`：拒绝空串、NUL、绝对路径、盘符、UNC 与 `..` 段，按仓库相对 POSIX 路径规范化，并逐级校验路径中的符号链接（即使目标不存在/已删除，也不允许通过符号链接逃逸出 `repo_root`）。
  3. 实现 `get_head_commit(repo_root) -> str`：返回 `HEAD` 完整 SHA，异常时抛 `GitError`。
  4. 实现 `get_changed_files(repo_root, base_commit) -> tuple[ChangedFile, ...]`：
     - **分别独立解析** `git diff --name-status -z <base_commit>` 与 `git status --porcelain=v2 -z --untracked-files=all`（纯 NUL 与固定字段数解析，绝不按空格/换行切路径；遇到未知状态或畸形记录直接抛 `GitError`，绝不静默忽略）；
     - 合并为规范化变更集合，保留重命名/复制的 `orig_path` 及不同变更状态，不粗暴按单一路径覆盖去重导致丢源路径或误合并。
  5. 在 `tests/test_git_ops.py` 使用真实临时 Git 仓库（`tmp_path`）覆盖工作区修改、暂存、未跟踪（含嵌套目录）、删除、重命名、复制、空格/非 ASCII 文件名、diff+status 合并、畸形输出抛 `GitError` 及路径/符号链接逃逸安全测试。
- **验收命令**：
  ```powershell
  .venv\Scripts\pytest tests/test_git_ops.py
  ```

### T3：并发安全事件存储与报告汇总（`events`）
- **独占写入文件**：
  - `src/agent_guard/events.py`
  - `tests/test_events.py`
- **依赖任务**：无（`depends_on: []`）
- **核心交付**：
  1. 实现 `write_event(events_dir, event) -> Path`：写入独立不可变 JSON 文件 `<ts_compact>_<rand8>.json`（含 `schema_version=1`），使用同目录 `.tmp_<ts_compact>_<rand8>.json` + `os.replace` 保证并发原子落盘。
  2. 实现 `read_events(events_dir) -> EventReadResult`：忽略 `.tmp_*` 临时文件与非 `.json` 文件，解析校验 3 类事件（`task_start`/`check_result`/`task_finish`），容忍损坏、截断或字段缺失文件并记录到 `corrupted_files`，按时间升序返回。
  3. 实现 `find_latest_task_start(events, task_id)` 与 `build_report(read_result) -> ReportSummary`：计算各任务真实耗时、统计门禁失败原因分类计数、保留原始事件清单与损坏文件列表（不计算并发效率或返工率）。
  4. 在 `tests/test_events.py` 覆盖并发写入、损坏/半截 JSON 容错、多次 start/finish 耗时计算与失败分类统计。
- **验收命令**：
  ```powershell
  .venv\Scripts\pytest tests/test_events.py
  ```

### T4：门禁判定与 5 命令 CLI（`checker` + `cli`）
- **独占写入文件**：
  - `src/agent_guard/checker.py`
  - `src/agent_guard/cli.py`
  - `tests/test_checker_cli.py`
- **依赖任务**：无（`depends_on: []`，单测通过 `GuardServices` 注入桩实现独立验证；运行时由 `default_services()` 惰性导入 T1–T3 模块）
- **核心交付**：
  1. 实现 `run_pytest(repo_root, test_command=None)`（失败摘要截取最后 20 行）与 `run_check(...) -> CheckResultEvent`：
     - 加载合并后的 `TasksConfig` 并校验 `task_start` 存在性；当 `case_insensitive is None` 时调用 `services.is_repo_case_insensitive(repo_root)`；
     - **绝不做基于文件名的 `.agent-guard/events/` 自动豁免**（所有 Git 报告的变更一律检查）；
     - 严格采用 **方案 3B**：`renamed` 检查 `orig_path` 与 `path` 两端；`copied` 仅检查目标 `path`；其余类型检查 `path`；结果路径与违规去重；优先判定 `frozen_file_modified`，再判定 `outside_writes_whitelist`；
     - 支持 `--run-tests` 执行 `pytest`；落盘 `check_result` 事件。
  2. 实现 `build_parser()`、`default_services()` 与 `main(argv=None, *, services=None) -> int`：
     - 提供 5 条子命令：`plan`（支持 `--fail-on-conflict`、`--json`）、`start`、`check`（支持 `--run-tests`、`--tasks`、`--json`）、`finish`、`report`（公共支持 `--repo`、`--events-dir`）；
     - `plan` 人类可读输出区分 `Plan status: VALID (NO CONFLICTS)` 与 `Plan status: VALID (CONFLICTS DETECTED - staggered into N groups)`；`--json` 输出稳定机器可读字段（含 `warnings`）；
     - `frozen_files` 为空时，将 `EMPTY_FROZEN_WARNING` 输出到 **`stderr`**（并在 `--json` 的 `warnings` 字段返回）；
     - 严格遵循退出码 `0/1/2`。
  3. 在 `tests/test_checker_cli.py` 使用桩 `GuardServices` 覆盖 5 条命令、`plan --fail-on-conflict`、`plan --json`、`check --json`、空 `frozen_files` 写 `stderr` 告警、冻结文件优先拦截、方案 3B（重命名查两端、复制仅查目标）、未忽略的 `.agent-guard/events/` 文件不豁免及退出码验证。
- **验收命令**：
  ```powershell
  .venv\Scripts\pytest tests/test_checker_cli.py
  ```

---

## Step 3 增量合并、端到端验证与独立审稿（主代理负责）

### T5：增量合并 + 端到端集成测试 + 独立 Code Review
- **独占写入文件**：`tests/test_e2e.py`
- **依赖任务**：`T1`, `T2`, `T3`, `T4`
- **验收步骤**：
  1. 逐个将 T1–T4 合并到 `main`，每步运行对应单测确认无回归。
  2. 在 `tests/test_e2e.py` 中基于真实临时 Git 仓库跑通完整 `plan (--fail-on-conflict / --json / 仓库默认 config.json) → start → check (pass/fail/frozen/config篡改/rename/copy/--run-tests/--json) → finish → report` 端到端链路（通过 CLI 入口调用）。
  3. 运行全量测试：`.venv\Scripts\pytest`
  4. 启动全新干净上下文执行独立 Code Review 并修正发现的问题。
