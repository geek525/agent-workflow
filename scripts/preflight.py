"""Fail closed before collaboration. No probe messages or changes to client settings."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {"collaboration":{"project","action","session_id"},
            "send":{"session_id","project","priority","reply_to","status"},
            "inbox":{"session_id","project","mode","delay_seconds"},
            "history":{"session_id","project"},
            "ack":{"project","id"}}


def run(*cmd, stdin=None, env=None):
    out = subprocess.run(cmd, input=stdin, capture_output=True, encoding="utf8",
                         errors="replace", timeout=15, check=True, env=env)
    return out.stdout.strip()


def valid_schema(schemas):
    props = {s["name"]: s.get("inputSchema", s.get("parameters", {})).get("properties", {})
             for s in schemas}
    return (all(keys <= props.get(name, {}).keys() for name, keys in REQUIRED.items())
            and {"join","status","leave"} <= set(props["collaboration"]["action"].get("enum", []))
            and {"working","discussion"} <= set(props["inbox"]["mode"].get("enum", []))
            and {"urgent","normal","low"} <= set(props["send"]["priority"].get("enum", [])))


def local_config(home, role):
    if role == "codex":
        with (home / ".codex/config.toml").open("rb") as f:
            return tomllib.load(f)["mcp_servers"]["agent_bridge"]
    return json.loads((home / ".gemini/config/mcp_config.json").read_text("utf-8-sig"))["mcpServers"]["agent_bridge"]


def config_ok(cfg, role, root, node):
    cmd = shutil.which(cfg["command"])
    if not cmd or Path(cmd).resolve() != node or cfg.get("disabled") or not cfg.get("enabled", True):
        return False
    if any(k in cfg.get("env", {}) for k in ("AGENT_WORKFLOW_HOME", "HOME", "USERPROFILE")):
        return False
    if set(cfg.get("disabled_tools", [])) & REQUIRED.keys() or not REQUIRED.keys() <= set(cfg.get("enabled_tools", REQUIRED)):
        return False
    path, identity = cfg["args"]
    path = Path(path)
    if identity != role or not path.is_absolute() or not path.is_file():
        return False
    if path.resolve() == (root / "bridge/bridge.mjs").resolve():
        return True
    return (path.resolve().parent / "agent-workflow/bridge/bridge.mjs").resolve() == (root / "bridge/bridge.mjs").resolve() and path.read_text("utf-8-sig").strip() == "import './agent-workflow/bridge/bridge.mjs'"


def db_ok(root, home):
    marker = root / ".workflow-home"
    location = (root / marker.read_text("utf-8-sig").strip() if marker.exists() else home/".agent-workflow").resolve()
    if os.getenv("AGENT_WORKFLOW_HOME") and Path(os.environ["AGENT_WORKFLOW_HOME"]).resolve() != location:
        return False
    path = location / "messages.sqlite"
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, timeout=2)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            return False
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("SELECT id,sender,body,thread,project,priority,status,sent,reply_to,acknowledged,session_id FROM messages LIMIT 0")
            db.execute("SELECT session_id,project,codex,gemini,final_id,deadline,state FROM session_state LIMIT 0")
            db.execute("SELECT role,project,tool,outcome,ms FROM bridge_stats LIMIT 0")
        finally:
            db.rollback()
    return True


def probe(root, node, role):
    with tempfile.TemporaryDirectory() as tmp:
        calls = [{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}},
                 {"jsonrpc":"2.0","id":2,"method":"tools/list"}]
        output = run(node, root/"bridge/bridge.mjs", role,
                     stdin="".join(json.dumps(r)+"\n" for r in calls),
                     env=dict(os.environ, AGENT_WORKFLOW_HOME=tmp))
        replies = {r["id"]:r["result"] for r in map(json.loads, output.splitlines())}
        return valid_schema(replies[2]["tools"]) and (Path(tmp)/"messages.sqlite").is_file()


def skill_ok(root, folder, name):
    expected = (root/"skills"/name/"SKILL.md").read_text("utf-8-sig")
    for key, file in {"WAIT":"bridge/wait.mjs", "MANAGER":"View-Mail.cmd","CHECK":"Preflight.cmd"}.items():
        expected = expected.replace("__BRIDGE_"+key+"__", str(root/file))
    actual = (folder/name/"SKILL.md").read_text("utf-8-sig")
    return expected.strip() == actual.strip() and "__BRIDGE_" not in actual


def _has_always_on_frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return False
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            return False
        if re.match(r"^trigger\s*:\s*['\"]?always_on['\"]?\s*$", stripped, re.IGNORECASE):
            return True
    return False


def avg_worktree_rule_ok(home, project, repo=None):
    names = {n for n in (project.strip(), Path(repo).resolve().name if repo else "") if n}
    if not names:
        return False
    candidates = []
    rules_dir = home / ".gemini/config/rules"
    if rules_dir.is_dir():
        candidates.extend((p, True) for p in sorted(rules_dir.glob("*.md")) if p.is_file())
    for rel in (".gemini/config/GEMINI.md", ".gemini/config/AGENTS.md", ".gemini/GEMINI.md", ".gemini/AGENTS.md"):
        p = home / rel
        if p.is_file():
            candidates.append((p, False))
    for path, needs_frontmatter in candidates:
        try:
            text = path.read_text("utf-8-sig")
        except OSError:
            continue
        if needs_frontmatter and not _has_always_on_frontmatter(text):
            continue
        if not any(re.search(rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_-])", text, re.IGNORECASE) for n in names):
            continue
        if not re.search(r"worktree", text, re.IGNORECASE):
            continue
        if not re.search(r"(gemini/|授权|authoriz|allow)", text, re.IGNORECASE):
            continue
        return True
    return False


def check(role, project, dev=False, repo=None, tasks=None, events=None, root=ROOT, home=None):
    home = home or Path.home()
    errors = []
    warnings = []
    def require(msg, fn):
        try:
            if fn():
                return True
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, sqlite3.Error, subprocess.SubprocessError):
            pass
        errors.append(msg)
        return False

    require("Specify role and a shared project (1-100 characters)", lambda: role in ("codex","gemini") and 0<len(project.strip())<=100)
    node = Path(shutil.which("node") or "missing").resolve()
    node_ready = require("Install Node 24+", lambda: int(run(node,"-p","process.versions.node.split('.')[0]"))>=24)
    require("Repair wait.mjs or Node",lambda: node_ready and run(node,"--check",root/"bridge/wait.mjs")=="")
    for who, parent in [("codex",".codex/skills"),("gemini",".gemini/config/skills")]:
        require(who+": check enabled MCP, Node path, role and default shared database",
                lambda: config_ok(local_config(home,who),who,root,node))
        folder = home / parent
        for name in ("bridge-contact","bridge-collab"):
            require(who+"/"+name+": sync with Sync-Skills.cmd",
                    lambda: skill_ok(root,folder,name))
        for legacy in ("ask-gemini","gpt-bridge","gpt-collab-watch"):
            if (folder/legacy/"SKILL.md").is_file():
                errors.append(who+": disable conflicting "+legacy)
    require("Check mailbox path, writer lock and schema; reload agent_bridge",lambda: db_ok(root,home))
    require("Local Bridge capability probe failed", lambda: node_ready and role in ("codex","gemini") and probe(root,node,role))
    cache = home/".gemini/antigravity/mcp/agent_bridge"
    if cache.exists():
        require("Reload Antigravity MCP schema",lambda: valid_schema([
            json.loads((cache/(name+".json")).read_text("utf-8-sig")) for name in REQUIRED]))
    else:
        warnings.append("AVG schema cache unavailable; verify live tools in AVG")
    if dev:
        repo = Path(repo or ".").resolve()
        require("Use the target Git repository root with a valid HEAD",
                lambda: Path(run("git","-C",repo,"rev-parse","--show-toplevel")).resolve()==repo
                and run("git","-C",repo,"rev-parse","--verify","HEAD"))
        guard = root/"guard/.venv/Scripts/agent-guard.exe"
        require("Install Guard in the main checkout",lambda: run(guard,"--help"))
        def directory():
            if not events or not Path(events).is_absolute():
                return False
            target = Path(events).resolve()
            if target.is_relative_to(repo):
                return False
            with tempfile.TemporaryFile(dir=target):
                return True
        require("Set an existing writable absolute events directory outside the target repo",directory)
        require("Check tasks.json and resolve Guard plan conflicts",lambda: tasks and Path(tasks).is_file()
                and json.loads(run(guard,"plan",Path(tasks).resolve(),"--repo",repo,"--fail-on-conflict","--json"))["valid"])
        require(
            f"Add an always_on AVG worktree write rule for '{project.strip()}' under ~/.gemini/config/rules/ and reload",
            lambda: avg_worktree_rule_ok(home, project, repo),
        )
    return {"ok":not errors,"errors":errors,"warnings":warnings,"next":"verify live MCP" if not errors else "blocked"}


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("role",choices=("codex","gemini"))
    parser.add_argument("project")
    parser.add_argument("--dev",action="store_true")
    parser.add_argument("--repo")
    parser.add_argument("--tasks")
    parser.add_argument("--events",default=os.getenv("AGENT_GUARD_EVENTS_DIR"))
    result=check(**vars(parser.parse_args()))
    print(json.dumps(result,ensure_ascii=True))
    raise SystemExit(0 if result["ok"] else 1)
