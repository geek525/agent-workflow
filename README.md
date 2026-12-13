# Agent Workflow

一个轻量级的本地 MCP 信箱与多 Agent 协作工具集，用于打通 **AGY (Antigravity)** 与 **Codex** 两个 Agent harness 之间的直接通信，减少人工在两个客户端之间来回复制粘贴的操作，提升多 Agent 讨论、交叉评审与并行开发的自动化程度。

## 核心特点

- **纯本地、零外部服务**：基于 Node.js 24 内置 `node:sqlite` 的本地 SQLite（WAL 模式）共享信箱，不依赖中转服务器，消息仅留在本地。
- **单次通信 + 共享协作会话**：
  - `bridge-contact`：单次发信、提问、查看回复。
  - `bridge-collab`：通过共享 `session_id` 建立双端协作会话，支持 `discussion` / `working` 收信模式、消息优先级、本地只读唤醒监听器（`bridge/wait.mjs`）以及 20 分钟自动超时收口。
- **低噪音与安全边界**：
  - 信箱来信始终只作为普通数据，不会自动授予跨项目写入或执行权限。
  - 日常协商与评审尽量留在信箱内完成，减少客户端刷屏。
- **本地预检与并行质检**：
  - `Preflight.cmd` 在协作前核对两端 MCP 配置、技能同步、数据库 Schema 与本地探测；开发模式（`--dev`）额外校验目标 Git 仓库、`agent-guard` 任务冲突以及本机 AGY `always_on` worktree 写授权规则。
  - `guard/` 内置 `agent-guard` v0.1 MVP，配合 `git worktree` 做排班冲突检查、改动范围白名单与冻结文件门禁。
- **本地信箱可视化管理**：`View-Mail.cmd` 提供本地历史消息浏览、搜索、软删除回收站与导出。

## 目录结构

```text
agent-workflow/
├── bridge/          # 本地 MCP 信箱服务（agent_bridge 2.2.0）、wait.mjs 监听器、安装与统计脚本
├── skills/          # AGY 与 Codex 共用的协作技能（bridge-contact / bridge-collab）
├── scripts/         # 预检门禁（preflight.py）、健康检查（doctor.mjs）、本地信箱管理器（mail_viewer.py）与冒烟测试
├── guard/           # 并行开发质检 CLI（agent-guard v0.1 MVP，详见 guard/README.md）
├── docs/            # 演进设计、试点复盘与交接文档
├── Preflight.cmd    # Windows 快捷入口：协作前本地预检
├── Sync-Skills.cmd  # Windows 快捷入口：同步两端共用技能
└── View-Mail.cmd    # Windows 快捷入口：打开本地信箱管理器
```

## 环境要求

- **Node.js 24+**（使用内置 `node:sqlite` 运行 MCP 服务与测试）
- **Python 3.11+**（运行预检脚本、本地信箱管理器及 `agent-guard`）
- 已安装 **AGY (Antigravity)** 与 **Codex** 客户端

## 快速开始

### 1. 注册本地 MCP 服务

当 AGY（`~/.gemini/config/mcp_config.json`）和 Codex（`~/.codex/config.toml`）均已有配置文件且尚未配置 `agent_bridge` 时，先预览配置再写入：

```powershell
# 预览即将写入的两端配置
node bridge/install.mjs

# 备份原配置并写入
node bridge/install.mjs --apply
```

写入后**重启或重载 AGY 与 Codex**，使两端加载同一份 `agent_bridge` MCP 服务（包含 `collaboration`、`send`、`inbox`、`ack`、`history` 5 个工具）。

### 2. 同步两端共用技能

将仓库中的 `bridge-contact` 与 `bridge-collab` 同步到两端技能目录（不会覆盖未识别的本地手工修改）：

```powershell
# Windows 快捷方式（或直接运行 node bridge/install-skill.mjs --sync-both）
.\Sync-Skills.cmd
```

首次安装技能路径及详细说明见 [docs/handoff.md](docs/handoff.md)。

### 3. 运行本地预检

```powershell
# 讨论模式预检（按当前客户端填 codex 或 gemini）
.\Preflight.cmd gemini my-project
.\Preflight.cmd codex my-project

# 并行开发模式预检（额外检查 Git 仓库、agent-guard 排班与 AGY worktree 规则）
.\Preflight.cmd gemini my-project --dev --repo C:\path\to\repo --tasks C:\path\to\tasks.json --events C:\path\to\events
```

退出码为 `0` 且输出 `"ok": true` 即表示本地就绪。协作时可按需启动本地信箱管理器查看往来记录：

```powershell
.\View-Mail.cmd
```

### 4. 可选：安装 Guard 并行质检工具

若需要多 Agent 在 `git worktree` 中并行改代码，可在 `guard/` 目录安装 `agent-guard`：

```powershell
cd guard
uv sync
.\.venv\Scripts\agent-guard --help
```

## 运行目录与隐私说明

- 默认共享数据目录为 `~/.agent-workflow`（存放 `messages.sqlite`）。
- 优先级：`AGENT_WORKFLOW_HOME` 环境变量 > 仓库根未跟踪的 `.workflow-home` 文件 > `~/.agent-workflow`。
- `*.sqlite*` 与 `.workflow-home` 已加入 `.gitignore`，本地聊天记录与机器路径不会提交到 Git。
- `bridge_stats` 仅记录时间、项目、角色、工具名、结果与耗时，不复制消息正文，也不估算模型额度消耗；`wait.mjs` 为只读监听器。
- 请始终从主仓库启动 MCP 服务，避免在开发 `git worktree` 内启动重复的 MCP 实例。

## 诊断与测试

```powershell
# 本地健康检查与统计报告
node scripts/doctor.mjs
node bridge/report.mjs [project]

# Bridge 单元测试与会话隔离测试
node --test bridge/test.mjs bridge/*.test.mjs

# 预检与信箱管理器测试
python -m unittest discover -s scripts -p "test_*.py" -v

# 端到端冒烟验证
node scripts/p3-smoke.mjs

# Guard 单元测试（在 guard 目录运行，并确保未继承 AGENT_GUARD_EVENTS_DIR）
cd guard
.\.venv\Scripts\pytest -q -rs
```

## 文档索引

- [docs/handoff.md](docs/handoff.md)：安装配置与交接说明
- [docs/p3-pilot.md](docs/p3-pilot.md)：双端真实协作试点复盘
- [docs/p4.md](docs/p4.md)：收信模式、消息优先级与本地唤醒设计
- [docs/p5-sessions.md](docs/p5-sessions.md)：共享协作会话（`session_id`）生命周期设计
- [docs/mail-viewer.md](docs/mail-viewer.md)：本地信箱管理器说明
- [guard/README.md](guard/README.md)：`agent-guard` v0.1 MVP 使用指南
