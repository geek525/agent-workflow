# Agent Bridge

项目只使用两份双端共用的协作规则。请直接读取对应文件。

- 找基米、找 Gemini、找GPT、单次联系或查回复时，按 skills/bridge-contact/SKILL.md 操作。
- 协作基米、协作GPT、协作模式以及停止或结束协作时，按 skills/bridge-collab/SKILL.md 操作。__BRIDGE_WAIT__ 指本仓库 bridge/wait.mjs 的绝对路径。
- 引用、配置、测试口令不触发通信。仅主会话使用自己的身份，不切换角色。

Guard MVP 保持原样，新增字段只能在独立扩展层讨论。工作流见 skills/bridge-collab/SKILL.md。

- 用户明确要求“查看信箱”时直接打开主仓库根目录 View-Mail.cmd，不发送消息。__BRIDGE_MANAGER__ 指此文件的绝对路径。

## 协作门禁和静默输出

仅在用户请求持续协作时，按 skills/bridge-collab/SKILL.md 先执行 Preflight.cmd。__BRIDGE_CHECK__ 指主仓库 Preflight.cmd 的绝对路径。脚本未通过或本端实际 MCP 工具验证失败时不启动。停止协作和打开管理器始终可用。协作细节在信箱内沟通，客户端仅简报关键阻塞、授权、用户询问与交付结果。
