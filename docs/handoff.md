# Gemini 接手说明

请从桌面 agent-bridge/agent-workflow 打开项目，先确认当前分支和工作区。用户决定何时加入 P3。只安装用户授权范围内的技能，不新增 Guard 字段或私自启动任务。

## 两份共用技能

1. 先运行 node scripts/doctor.mjs，再运行 node bridge/install-skill.mjs 预览。源目录是本仓库 skills，忽略上级目录的历史副本和旧压缩包。
2. 按用户指定的客户端安装 bridge-contact 和 bridge-collab 两个同名文件夹，保留 SKILL.md。Antigravity 目标是 ~/.gemini/config/skills，Codex 是 ~/.codex/skills。安装副本中将 __BRIDGE_WAIT__ 替换为本仓库 bridge/wait.mjs 的本机绝对路径，预览命令会显示替换结果。不要将本机路径写入仓库。
3. 备份原规则，避免与 gpt-bridge、gpt-collab-watch、ask-gemini 重复触发。停用旧的信箱定时任务前先确认归属。两个主会话重载 agent_bridge 后检查 send 是否暴露 reply_to 和 status。试用“找基米／找GPT”和“协作模式”，启动前明确项目名。
4. P3 建议先观察真实样本。新项目使用共同约定的 project，已有讨论按原 project 和 thread 续谈。记录异常的消息编号、实际影响和复现条件，不复制正文。比较空查、重复回复、等待与跨项目误投。必要的额外任务字段先设计在独立扩展层，保留 Guard v0.1 接口。本轮不实现扩展。
