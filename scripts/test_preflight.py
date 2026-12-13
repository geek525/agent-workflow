import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from preflight import check, avg_worktree_rule_ok, ROOT, REQUIRED


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home/"agent-workflow"
        shutil.copytree(ROOT/"bridge",self.root/"bridge",ignore=shutil.ignore_patterns("*.sqlite*"))
        shutil.copytree(ROOT/"skills",self.root/"skills")
        self.db = self.home/"messages.sqlite"
        (self.root/".workflow-home").write_text("..")
        env=patch.dict(os.environ,{"AGENT_WORKFLOW_HOME":str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        node=json.dumps(shutil.which("node"))
        bridge=json.dumps(str(self.root/"bridge/bridge.mjs"))
        self.gemini=self.home/".gemini/config"
        for parent in (self.home/".codex",self.gemini):
            for name in ("bridge-contact","bridge-collab"):
                file=parent/"skills"/name/"SKILL.md"
                file.parent.mkdir(parents=True)
                s=(self.root/"skills"/name/"SKILL.md").read_text(encoding="utf8")
                for key,f in [("WAIT","bridge/wait.mjs"),("MANAGER","View-Mail.cmd"),("CHECK","Preflight.cmd")]:
                    s=s.replace("__BRIDGE_"+key+"__",str(self.root/f))
                file.write_text(s,encoding="utf8")
        (self.home/".codex/config.toml").write_text(f'[mcp_servers.agent_bridge]\ncommand={node}\nargs=[{bridge},"codex"]')
        self.cfg=self.gemini/"mcp_config.json"
        self.cfg.write_text(json.dumps({"mcpServers":{"agent_bridge":{"command":json.loads(node),"args":[json.loads(bridge),"gemini"]}}}))
        db=sqlite3.connect(self.db)
        db.executescript("""
            CREATE TABLE messages(id,sender,body,thread,project,priority,status,sent,reply_to,acknowledged,session_id);
            CREATE TABLE bridge_stats(role,project,tool,outcome,ms);
            CREATE VIEW session_state AS SELECT 1 AS session_id,'pilot' AS project,1 AS codex,1 AS gemini,NULL AS final_id,NULL AS deadline,'paired' AS state;
        """)
        db.close()

    def gate(self, **kw):
        return check("codex","pilot",home=self.home,root=self.root,**kw)

    def test_ready_and_no_side_effects(self):
        before=self.db.read_bytes()
        self.assertTrue(self.gate()["ok"])
        self.assertEqual(self.db.read_bytes(),before)
        self.assertFalse(self.gate(dev=True)["ok"])

    def test_stale_and_conflict(self):
        (self.gemini/"skills/bridge-contact/SKILL.md").write_text("stale")
        old=self.gemini/"skills/gpt-bridge"
        old.mkdir()
        (old/"SKILL.md").touch()
        cache=self.home/".gemini/antigravity/mcp/agent_bridge"
        cache.mkdir(parents=True)
        for name in REQUIRED:
            (cache/(name+".json")).write_text("{}")
        self.assertEqual(len(self.gate()["errors"]),3)

    def test_wrong_role_and_missing_database(self):
        self.cfg.write_text(self.cfg.read_text().replace('"gemini"','"codex"'))
        self.db.unlink()
        self.assertEqual(len(self.gate()["errors"]),2)
        self.assertFalse(self.db.exists())

    def test_pre_session_schema_blocked(self):
        db=sqlite3.connect(self.db)
        db.executescript("DROP VIEW session_state;")
        db.close()
        res=self.gate()
        self.assertFalse(res["ok"])
        self.assertTrue(any("schema" in e for e in res["errors"]))

    def test_avg_worktree_rule_required_only_in_dev_and_local_global_rules(self):
        # Discussion mode passes without any AVG worktree rule
        self.assertTrue(self.gate()["ok"])
        # Dev mode blocks when missing
        dev_res = self.gate(dev=True)
        self.assertFalse(dev_res["ok"])
        self.assertTrue(any("worktree write rule" in e for e in dev_res["errors"]))
        # Repo-local AGENTS.md must NOT satisfy user-local AVG rule check
        (self.root/"AGENTS.md").write_text("pilot worktree gemini/* 授权", encoding="utf8")
        self.assertFalse(avg_worktree_rule_ok(self.home, "pilot", self.root))
        # Rule under ~/.gemini/config/rules without always_on frontmatter is rejected
        rules = self.gemini/"rules"
        rules.mkdir(parents=True)
        rule_file = rules/"pilot-worktree.md"
        rule_file.write_text("# pilot\nworktree gemini/* 授权\n", encoding="utf8")
        self.assertFalse(avg_worktree_rule_ok(self.home, "pilot", self.root))
        # Always-on rule for a different project (including substring mismatch) is rejected
        rule_file.write_text("---\ntrigger: always_on\n---\npilot-extra worktree gemini/* 授权\n", encoding="utf8")
        self.assertFalse(avg_worktree_rule_ok(self.home, "pilot", self.root))
        # Always-on rule matching current project + worktree + write authorization passes
        rule_file.write_text("---\ntrigger: always_on\n---\npilot worktree gemini/* 授权\n", encoding="utf8")
        self.assertTrue(avg_worktree_rule_ok(self.home, "pilot", self.root))
        dev_after = self.gate(dev=True)
        self.assertFalse(any("worktree write rule" in e for e in dev_after["errors"]))


if __name__=="__main__":
    unittest.main()
