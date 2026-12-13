# 共享协作会话（`agent-bridge` 2.2.0）

为避免双端长期协作被短超时打断、同时防止单端无人响应时无限挂起，`agent-bridge` 2.2.0 在 SQLite 中引入项目级共享会话视图 `session_state` 及第 5 个 MCP 工具 `collaboration`，**Guard v0.1 MVP 保持原样不变**。

## 1. 会话状态与超时规则

- **单项目单活跃会话**：同一 `project` 同时至多存在一轮未关闭会话（`closed IS NULL`）。仅用户明确开启协作并通过 `Preflight.cmd` 后调用 `collaboration(action="join", project)` 加入并记住 `session_id`。
- **共享单一时钟**：超时基于 SQLite `unixepoch()`（Unix 秒），确保 Codex 与 Antigravity 两个独立 MCP 进程共享同一时钟，无需守护进程或跨端唤醒。
- **状态机**：
  - `solo`：仅一方加入（或对端 `leave` 后剩本端），自首方 `join` 或对端 `leave` 起最多保持 **20 分钟（1200s）**；重复 `join` 不续时。
  - `paired`：双端均已 `join`，清除 `solo_deadline`，**无待答 `awaiting_reply` 时可长期静默**（`deadline: null`）。
  - `awaiting_reply` 独立计时：会话内每条 `status="awaiting_reply"` 消息自发出起独立计时 **20 分钟**，最早到期者直接令整轮进入 `timeout`。**必须**通过同 `session_id` + `reply_to` 正式回复才能清除对应待答计时；单独 `ack`、无关消息或重复 `join` 均不续时。
  - `notify` vs `done`：带 `session_id` 时允许用 `status="notify"` + `reply_to` 做出中间答复（原子确认并清除该条待答计时，**不结束会话**）；仅整轮任务交付完结时发带 `session_id` 的 `status="done"`，原子关闭整轮并写入 `final_id`，双端共同收尾。不带 `session_id` 的单次联系与旧 `done` 规则互不干扰。
  - `leave`：单端主动退出；若为 `paired` 则对端转为 `solo`（20 分钟倒计时），若已是 `solo` 则整轮标记 `stopped`。

## 2. 按 `session_id` 隔离与等待器退出码

- **`send`**：传 `session_id` 时要求显式 `project` 与 `status`，且仅在当前角色处于 `solo`/`paired` 时允许发送；`reply_to` 校验原信与回复的 `session_id` 一致；相同参数重试返回 `reused: true`（包含 `session_id`）且不重复触发状态变更。
- **`inbox` / `history`**：支持可选 `session_id` 过滤，将本轮协作与历史旧信、单次联系彻底隔离。
- **`bridge/wait.mjs`**：支持第 8 位置参数 `[session_id]`：
  - 仅监听同一 `project` + `session_id` 的未确认来信（忽略旧信与无 `session_id` 单次联系）；
  - 每次轮询先核对 `session_state`，若会话结束（`done` / `timeout` / `stopped` / `off`）或本端已退出，立即打印 `{"state":"...","final_id":...}` 并以**退出码 `3`** 退出。
- **收尾与恢复流程**：
  - 收到退出码 `3` 或 `collaboration(action="status")` 显示非活跃时，停止监听、不再自动 `join`；
  - 若存在 `final_id`，调用 `history(project, session_id, after=final_id-1, limit=1)` 核对最终消息，若来自对端且未确认则仅调用 `ack(project, id=final_id)`。

## 3. 与 Guard v0.1 的边界

- 未来一轮协作会话（`session_id`）可对应多个 Guard 任务（`task_id`），映射关系保留在独立协作层或扩展清单中，**不修改 `guard/` 的 `tasks.json` 契约与事件结构**。

## 4. 升级与验收步骤

1. 运行全量测试：
   - Node：`node --test bridge/test.mjs bridge/*.test.mjs`
   - Python：`python -m unittest discover -s scripts -p "test_*.py" -v`
   - Guard（清除外部 `AGENT_GUARD_EVENTS_DIR`）：`uv run --offline pytest -q -rs`
2. 经用户授权运行 `Sync-Skills.cmd` 同步双端 Skill；
3. 重载 Antigravity 与 Codex 两端 `agent_bridge` MCP 进程至 `2.2.0`（自动迁移共享库 `messages.session_id` 及会话表/视图）；
4. 运行 `Preflight.cmd gemini <project>` 与 `Preflight.cmd codex <project>` 均返回 `ok: true` 后启用新版协作。
