# agent-guard (v0.1 MVP)

`agent-guard` 是一个轻量、无守护进程的多 Agent 并行协作**命令行质检与观测工具**。

- **技术栈**：纯 Python 3.11+ 标准库（零第三方运行时依赖）+ `pytest`，兼容 Windows / Linux / macOS。
- **核心职责**：配合 `git worktree` 或独立工作副本使用——物理隔离交给 Git，本工具负责**开工前排班冲突检查**、**交付前改动范围与冻结文件门禁**，以及**并发安全的事件落盘与复盘汇总**。
- **v0.1 边界（明确不做）**：暂缓 LPT 调度、AST 函数级锁、文档同步、自制租约锁、甘特图与虚荣效率指标。

---

## 快速安装

推荐使用 `uv`（或任意 Python 3.11+ 虚拟环境）：

```powershell
# 在 agent-guard 仓库根目录安装（含 dev 依赖 pytest）
uv sync

# 验证安装
.venv\Scripts\agent-guard --help
```

也可在任意目标项目环境中以可编辑方式安装：

```powershell
pip install -e C:\path\to\agent-guard
```

运行全量测试：

```powershell
.venv\Scripts\pytest
```

---

## 配置文件说明

### 1. 仓库级默认冻结配置（推荐）：`.agent-guard/config.json`

将该文件提交到目标仓库 Git 中，防止某次 `tasks.json` 漏写冻结文件导致契约失去保护：

```json
{
  "schema_version": 1,
  "frozen_files": [
    "src/my_project/interfaces.py"
  ]
}
```

- 合并策略为**只增不减**：`tasks.json` 不能清空或覆盖 `.agent-guard/config.json` 中的冻结项。
- `.agent-guard/config.json` 存在时**自动默认冻结**，防止子 Agent 篡改配置绕过保护。
- 若仓库配置和 `tasks.json` 合并后冻结清单仍为空，`plan` 与 `check` 会向 `stderr`（以及 `--json` 的 `warnings` 字段）输出明确警告。

### 2. 任务清单：`tasks.json`

```json
{
  "schema_version": 1,
  "frozen_files": [
    "ARCHITECTURE.md"
  ],
  "tasks": [
    {
      "task_id": "t1",
      "reads": ["ARCHITECTURE.md", "src/my_project/interfaces.py"],
      "writes": ["src/my_project/module_a.py", "tests/test_module_a.py"],
      "depends_on": []
    },
    {
      "task_id": "t2",
      "reads": ["ARCHITECTURE.md", "src/my_project/interfaces.py"],
      "writes": ["src/my_project/module_b.py", "tests/test_module_b.py"],
      "depends_on": []
    },
    {
      "task_id": "t3",
      "reads": ["src/my_project/module_a.py", "src/my_project/module_b.py"],
      "writes": ["src/my_project/cli.py", "tests/test_cli.py"],
      "depends_on": ["t1", "t2"]
    }
  ]
}
```

### 3. `.gitignore` 约定

为防止伪造文件名绕过门禁，`agent-guard` **不做基于文件名的事件目录自动豁免**。请在目标仓库选择以下两种方式之一隔离事件文件：

1. 在目标仓库 `.gitignore` 中**仅忽略事件目录**（保留 `.agent-guard/config.json` 受 Git 跟踪）：
   ```gitignore
   .agent-guard/events/
   ```
2. **（多 `git worktree` 推荐）** 通过 `--events-dir <仓外共享目录>` 把所有并行工作副本的事件统一写到仓库外同一个目录。

---

## 5 条 CLI 命令速查

所有命令均支持通用可选参数（放在子命令前后均可）：
- `--repo <路径>`：目标 Git 仓库根目录（默认当前目录；**必须是 Git 工作区根目录，不可为子目录**）
- `--events-dir <路径>`：事件存储目录（默认 `<repo>/.agent-guard/events`）

### 1. `plan` — 校验任务单、检环、查冲突并分批

```powershell
agent-guard plan tasks.json
agent-guard plan tasks.json --fail-on-conflict --json
```

- 校验字段合法性、路径安全（禁绝对路径/盘符/UNC/`..`/符号链接或 NTFS Junction 逃逸、禁仅大小写不同的重名路径）及禁止写入冻结文件。
- 检测 `depends_on` 依赖环，仅对无依赖先后关系的任务对检测文件级 `write_write` / `read_write` 冲突，输出确定性拓扑序与无冲突并行分组。
- 默认只要任务单合法就返回 `0`（输出中会明确区分 `VALID (NO CONFLICTS)` 与 `VALID (CONFLICTS DETECTED - staggered into N groups)`）；加 `--fail-on-conflict` 后检出冲突即返回 `1`。

### 2. `start` — 记录任务基线提交

```powershell
agent-guard start t1 --agent worker-1
```

- 自动读取当前仓库 `HEAD` 作为 `base_commit`，写入一条不可变 `task_start` 事件。

### 3. `check` — 交付门禁校验

```powershell
agent-guard check --task t1 --run-tests
agent-guard check --task t1 --tasks tasks.json --run-tests --json
```

- 结合 `git diff --name-status -z <base_commit> --` 与 `git status --porcelain=v2 -z --untracked-files=all` 严格 NUL 解析，覆盖开工后的已提交改动、工作区修改、暂存区改动、未跟踪文件、删除、重命名与复制（支持含空格与非 ASCII 文件名）。
- **重命名 / 复制规则**：
  - **重命名（`R`）**：原路径与新路径**两端**均须通过冻结文件与 `writes` 白名单检查；
  - **复制（`C`）**：仅检查目标路径（不误伤只读源文件）。
- 优先拦截 `frozen_file_modified`，其次拦截 `outside_writes_whitelist`；加 `--run-tests` 时执行 `pytest`（失败摘要保留最后 20 行）。
- 写入 `check_result` 事件，通过返回 `0`，门禁失败返回 `1`。

### 4. `finish` — 记录任务结束状态

```powershell
agent-guard finish t1 --status ok
agent-guard finish t1 --status failed --reason "unit tests failed"
```

- `--status` 支持 `ok`、`failed`、`aborted`，写入 `task_finish` 事件。

### 5. `report` — 汇总复盘报告

```powershell
agent-guard report
agent-guard report --json
```

- 容错扫描事件目录（忽略 `.tmp_*` 临时文件，容忍损坏或截断的 JSON 并单独列出）。
- 输出各任务真实耗时、门禁失败原因分类统计与按时间排序的原始事件清单。

---

## 退出码约定

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 命令执行成功 / `plan` 任务单合法 / `check` 门禁通过 |
| `1` | `check` 门禁未通过，或 `plan --fail-on-conflict` 检测到文件冲突 |
| `2` | 参数错误、配置校验失败、依赖环、路径逃逸、Git 错误或运行时状态/IO 错误 |

---

## 多 `git worktree` 并行协作标准工作流

```powershell
# 1. 主代理先在主仓库跑 plan 确认无冲突分组
agent-guard --repo C:\work\study-digest plan C:\work\study-digest\tasks.json --fail-on-conflict --json

# 2. 为并行子任务创建独立 git worktree，共享同一个仓外事件目录
git -C C:\work\study-digest worktree add -b feat/t1 C:\work\wt-t1 main
git -C C:\work\study-digest worktree add -b feat/t2 C:\work\wt-t2 main

# 3. 各子代理在自己的 worktree 中执行 start -> 开发 -> check -> finish
agent-guard --repo C:\work\wt-t1 --events-dir C:\work\events start t1 --agent worker-1
# ... 开发并自测 ...
agent-guard --repo C:\work\wt-t1 --events-dir C:\work\events check --task t1 --run-tests --json
agent-guard --repo C:\work\wt-t1 --events-dir C:\work\events finish t1 --status ok

# 4. 全部合入主干后生成复盘报告
agent-guard --events-dir C:\work\events report
```

---

## 事件存储机制

每次写入均在 `<events_dir>` 下生成独立不可变 JSON 文件：

```text
<events_dir>/<YYYYMMDDTHHMMSSffffffZ>_<8位随机hex>.json
```

写入时先以独占方式创建同目录 `.tmp_*` 文件并 `fsync`，再通过 `os.replace` 原子替换，支持多进程/多 worktree 并发安全落盘。每条事件固定携带 `schema_version: 1`，仅记录 `task_start`、`check_result`、`task_finish` 三类事件。
