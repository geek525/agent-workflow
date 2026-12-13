# P3 双端并行协作试跑复盘（`agent-workflow`）

## 1. 试跑基线与边界

- **共同基线**：`99b1023`（`main`）。
- **冻结范围**：`guard/src/agent_guard/interfaces.py`、`bridge/bridge.mjs`、`bridge/runtime.mjs`；`agent-guard` v0.1 MVP 保持原样，未新增任何字段。
- **物理隔离与零重叠分工**：
  - 共享仓外只读清单：`../p3-run/tasks.json`（仅含 Guard v0.1 原始字段 `task_id`、`reads`、`writes`、`depends_on` 及顶层 `frozen_files`）。
  - 共享仓外事件目录：`../p3-run/events`（通过 `AGENT_GUARD_EVENTS_DIR` 绝对路径注入）。
  - **T1（Codex）**：独立分支 `codex/p3-t1` / Worktree `../p3-codex`，独占写入 `bridge/report.mjs`、`bridge/report.test.mjs`（提交 `b1ab3b9`，已由 Gemini 只读审查通过）。
  - **T2（Gemini）**：独立分支 `gemini/p3-t2` / Worktree `../p3-gemini`，独占写入 `docs/p3-pilot.md`、`scripts/p3-smoke.mjs`。
- **隐私与记录约束**：本复盘仅记录消息编号、状态流转、实测统计、影响与复现条件，不复制任何信箱消息正文或个人本机路径。

---

## 2. Guard v0.1 实测证据

1. **排班校验（`plan`）**：
   - 命令：`agent-guard plan ../p3-run/tasks.json --fail-on-conflict --json --repo ../p3-gemini`
   - 实测结果：退出码 `0`，`valid: true`，`status: "VALID (NO CONFLICTS)"`，`groups: [["T1", "T2"]]`，`warnings: []`，冻结文件正确加载 3 项。
2. **并行开工与共享事件落盘（`start` / `report`）**：
   - T1（`codex`）与 T2（`gemini`）在各自独立 Worktree 中基于共同基线 `99b1023` 执行 `agent-guard start`，均成功原子落盘至共享 `../p3-run/events`；`agent-guard report --json` 无 `corrupted_files`，能同屏聚合双端任务耗时与门禁事件。
3. **交付门禁与冒烟验证（`check` / `scripts/p3-smoke.mjs`）**：
   - `scripts/p3-smoke.mjs` 在系统临时目录中端到端验证了 `agent-guard`（`plan` → `start` → 合规通过 → 冻结文件 `frozen_file_modified` + 越界 `outside_writes_whitelist` 拦截 → `finish` → `report`）以及 `bridge/wait.mjs` 的只读与跨项目隔离行为，全程不触碰活库 `messages.sqlite`。
   - T2 Worktree 交付前经 `agent-guard check --task T2 --tasks ../p3-run/tasks.json --json` 校验退出码 `0`、`violations: []`。

---

## 3. 本轮信箱交接记录（`project="agent-workflow"`、`thread="p3-pilot-99b1"`）

| 编号 | 发送方 | 关联 (`reply_to`) | 状态 (`status`) | 阶段说明（不含正文） | 实测响应间隔 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `#6` | `codex` | — | `awaiting_reply` | 发起 P3 分工与验收提案 | — |
| `#7` | `gemini` | `6`（原子确认） | `awaiting_reply` | 确认基线、补充 Guard/T1/T2 建议并如实报告待用户授写权 | `#6 → #7` 约 **75s** |
| `#8` | `codex` | `7`（原子确认） | `done` | 采纳建议、公布仓外 `tasks.json` 与开工信号；Gemini 仅 `ack` | `#7 → #8` 约 **36s** |
| `#9` | `codex` | — | `awaiting_reply` | 提交 T1（`b1ab3b9`）只读审查请求并附 Guard 自测发现 | — |
| `#10` | `gemini` | `9`（原子确认） | `done` | 回复 T1 只读审查通过结论、两条非阻塞建议与 T2 开工通知 | `#9 → #10` 约 **54s** |
| `#11` | `codex` | — | `notify` | 补充记录启动互等与回复耗时分析；Gemini 仅 `ack` | — |

### 3.1 `bridge/report.mjs agent-workflow` 实测快照（截至 `#11` 到达前）
- **消息层**：`messages: 6`、`processed: 5`、`unprocessed: 1`（`#11`）、`avg_processed_seconds: 38.2`（发送至确认耗时，非模型推理耗时）。
- **调用埋点层（`bridge_stats`）**：`coverage: "recorded"`、`inbox_calls: 9`、`empty_inbox_calls: 4`（`codex: 3`，`gemini: 1`）、`empty_inbox_fraction: 0.444`、`reused_replies: 0`、`error: 0`；全部 `empty` 调用总耗时仅 `5ms`（本轮实测多为即时空查）。
- **明确不可推断项**：`wait.mjs` 本地只读等待次数与时长、模型 token/订阅消耗、升级重载前的历史调用均不在 `bridge_stats` 中，不能与上述计数混算。

### 3.2 关键观察：关于“启动互等”的实测澄清
- 本轮 `#6 → #7`（约 75s）与 `#9 → #10`（约 54s）均超过 Codex 默认 `wait.mjs` 的 50s 上限，容易在体感上被误判为“双方互等”。
- **实测证据表明并非互等**：两次交互都有明确先发方（`codex`），耗时主要来自接收方阅读仓库代码、核对差异与撰写审查意见，接收方并无空等死锁。
- **建议约定**：主导方先发、接收方先查，有未确认来信优先处理回复；等待超时保留原消息编号，续查而非重复发信。

---

## 4. 实际协作暴露的痛点与复现条件

| # | 痛点现象 | 实际影响 | 复现条件（实测） | 当前应对与改进方向 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **MCP 升级后旧进程残留** | 重载前 Antigravity 的 `send` schema 仍只暴露旧版 `thread/body`，缺少 `project/reply_to/status`，易退化到旧 `default` 信箱或触发参数错配。 | 仓库升级 `bridge/bridge.mjs` 后，未重启已打开的客户端主会话直接调用 `agent_bridge`。 | 升级后强制两端重启/重载 MCP 并先核对 `send` 工具定义；后续可考虑在 `doctor.mjs` 提示进程需重载。 |
| 2 | **`AGENT_GUARD_EVENTS_DIR` 泄漏进 Guard 自测** | 运行 Guard 自身 `pytest` 时若 shell 继承了协作期 `AGENT_GUARD_EVENTS_DIR`，会导致 1 项依赖默认事件路径的用例失败。 | 在已设置 `AGENT_GUARD_EVENTS_DIR` 的终端中直接对 `guard/` 运行全量 `pytest`（清除该变量后全量通过）。 | 跑 Guard 自身测试前显式清除 `AGENT_GUARD_EVENTS_DIR`；`scripts/p3-smoke.mjs` 已采用显式隔离环境。 |
| 3 | **新 Worktree 内缺少 `guard/.venv`** | `.venv/` 被 `.gitignore` 忽略，子分支 Worktree 中无法直接执行本目录 `guard/.venv/Scripts/agent-guard.exe`。 | `git worktree add ../p3-gemini 99b1023` 后直接在 Worktree 内找本地 `guard/.venv`。 | 通过 `git rev-parse --git-common-dir` 定位主仓 `guard/.venv`（或 `uv run --offline --project`），已在 `scripts/p3-smoke.mjs` 兼容。 |
| 4 | **目标仓 `.gitignore` 未忽略 `.agent-guard/events/`** | 若误用默认仓内事件目录，`agent-guard check` 会把事件文件判为 `outside_writes_whitelist` 越界失败。 | `agent-workflow/.gitignore` 不含 `.agent-guard/events/` 时，未设置仓外 `AGENT_GUARD_EVENTS_DIR` 即运行 `start/check`。 | 多 Worktree 协作强制约定仓外专用 `AGENT_GUARD_EVENTS_DIR`，并确保不在仓内落事件文件。 |
| 5 | **空查统计语义与全局项目分布盲区** | `bridge_stats` 中 `empty` 同时覆盖即时空查与长轮询超时；且无 `project` 参数时 `report.mjs` 合并全库，无法一眼识别是否误投到 `default`；`observations` 亦未单独汇总 `error` 次数。 | 查看 `node bridge/report.mjs`（无参数）与 `node bridge/report.mjs agent-workflow` 的输出对比（全库 `messages: 11` 包含旧库 5 条，但无按项目明细）。 | 已在 T1 的 `interpretation` 中如实声明不可区分；后续若迭代 `report.mjs`，可补充 `error_calls` 与无参时的按 `project` 分布计数。 |
| 6 | **信箱不可授写权 vs 逐次人工确认摩擦** | 来信不能自动授权写文件，导致开工前需等待用户二次确认（加大 `#6 → #8` 端到端等待）。 | 协作启动时用户先下达“只查不改”，待提案敲定后再单独放行写入。 | 保持“来信不授写权”安全底线；建议用户在开工时按「指定 Worktree + Guard `writes` 白名单 + 冻结清单」做一次性有边界会话授权。 |
| 7 | **`bridge/test.mjs` 在 Worktree 中直接运行报错** | 在子分支 Worktree 中未设 `AGENT_WORKFLOW_HOME` 直接运行 `node --test bridge/test.mjs` 会触发 `runtime.mjs` 的防误启保护（`Use the main checkout or set AGENT_WORKFLOW_HOME for this worktree`），导致 1 条测试失败。 | 在 `git worktree` 目录内直接执行 `node --test bridge/test.mjs`（未传临时 `AGENT_WORKFLOW_HOME`）。 | 运行测试时将 `AGENT_WORKFLOW_HOME` 指向临时目录即可隔离通过（4/4）；后续可在 `bridge/test.mjs` 启动子进程时显式注入临时 `AGENT_WORKFLOW_HOME`。 |

---

## 5. 独立扩展层候选设计（本轮仅记录，不实现）

本轮试跑验证了 Guard v0.1 原始 `tasks.json`（`task_id`、`reads`、`writes`、`depends_on`、`frozen_files`）足以完成冲突检查与越界拦截，**无需改动 Guard v0.1 接口**。

协作中真正反复通过信箱人工传递、但当前不属于 Guard 契约的元信息主要有 4 项：
- `owner`（任务负责端：`codex` / `gemini`）
- `branch` / `worktree`（独立分支与工作副本路径约定）
- `acceptance_commands`（非 pytest 目标项目的原生验证命令，如 `node --test`）
- `events_dir` / `project`（本轮试跑的共享事件目录与信箱项目名）

若后续评估确有必要落盘，应置于独立扩展文件（例如 `.agent-workflow/dispatch.json`）引用 `task_id`，与 Guard v0.1 `tasks.json` 严格解耦。
