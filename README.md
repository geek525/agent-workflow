# Agent Workflow

本仓库保留 agent-guard 的完整 main 历史。guard/ 对应原始提交 7fa74a0，bridge/ 是 Node.js 24 的本地 MCP 信箱（当前 2.2.0，支持共享协作会话、收信模式、消息优先级与本地预检）。Guard v0.1 MVP 保持原样，不新增字段。

## 本机入口

从桌面 agent-bridge 进入 agent-workflow。两个 MCP 客户端仍使用上级目录的 bridge.mjs，它转入本仓库的 bridge/bridge.mjs。现有配置和审批设置保持不变。切换版本时重新加载两端 agent_bridge 服务。已运行的旧进程不会自动更新。无需重跑安装器。

- node scripts/doctor.mjs 检查启动路径、数据完整性及组件存在性。此检查不代表已收到对方的真实回复。
- node bridge/report.mjs 可追加项目名。消息和处理时间包括历史数据，调用统计从新进程开始。
- node --test bridge/test.mjs bridge/integration.test.mjs 在临时信箱验证。Guard 在 guard 目录运行 uv run pytest -q -rs。
- 新机器在两个客户端均有配置文件且尚未配置 agent_bridge 时，可先运行 node bridge/install.mjs 预览，然后加 --apply。Guard 可在 guard 目录 uv sync。技能安装见 docs/handoff.md。
- 本机 .workflow-home 记录相对于仓库根的运行目录 ..，指向原信箱，不要单独移动上级目录。显式 AGENT_WORKFLOW_HOME 优先。全新独立安装默认使用用户目录下 .agent-workflow。不要在开发 Worktree 启动另一份 MCP；始终使用主仓库入口。数据库和工作机路径不提交 Git。

## 记录与回退

原信箱 messages.sqlite 在仓库外，保留明文历史。bridge_stats 只记录时间、项目、身份、工具、结果及耗时，不复制消息正文。empty 包括即时空查和空等，reused 表示回复重试复用。error 为已通过参数校验的工具执行失败。wait.mjs 只读，不写入调用统计。没有模型调用量或订阅消耗估算。

本次迁移前的上级入口及数据库快照在上级目录 backup-before-workflow。回退时先停止 MCP，再还原备份中的入口脚本和文档。旧代码可读取扩展后的消息表。保留当前活库，直接恢复旧快照会丢失迁移后的来信。原 agent-guard 仓库未动。

## 协作预检

双击 Sync-Skills.cmd 更新已知版本的两端技能并验证本地设置。未识别的改动不会被覆盖。重新打开技能会话后，启动持续协作时先运行 Preflight.cmd codex PROJECT 或 Preflight.cmd gemini PROJECT。脚本依赖 Python 3.11+、Node 24+，以退出码 0 且 JSON ok=true 为通过条件。失败时不启动协作。检查不发信、不确认消息，模拟 MCP 探测使用临时数据库，实际数据库只在可写检查中短暂获取写锁后回滚。

开发前加 --dev --repo REPO --tasks TASKS --events EVENTS。指定 Git 根目录、任务清单和已有的仓外可写事件目录；同时强检本机 Antigravity 全局规则目录（~/.gemini/config/rules/ 或全局 GEMINI.md/AGENTS.md）是否已配置当前项目的 git worktree 写授权规则。失败阻止并行写入，不影响讨论。

脚本验证本机已知配置、安装文件、存储和本地工具能力；可用时核对 Antigravity 缓存。不能证明对端在线、实时进程版本或用户授权。每端需在启动时核对自身实际工具并成功完成首次非阻塞收信。只有技能引导的协作受此门禁控制，单次发信、诊断和信箱管理仍可独立使用。静默规则减少助手输出，不控制客户端原生工具卡片及权限弹窗。
