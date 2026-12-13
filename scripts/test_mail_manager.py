import tempfile
import sqlite3
import json
import unittest
from pathlib import Path
from mail_store import change, read, export


class ManagerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "history.sqlite"
        with sqlite3.connect(self.file) as db:
            db.executescript("""
              CREATE TABLE messages(id INTEGER PRIMARY KEY, sender TEXT, thread TEXT, body TEXT,
                sent TEXT DEFAULT CURRENT_TIMESTAMP, acknowledged TEXT,project TEXT DEFAULT 'default',
                reply_to INTEGER,status TEXT);
              CREATE UNIQUE INDEX one_reply ON messages(reply_to) WHERE reply_to IS NOT NULL;
              INSERT INTO messages VALUES
                (1,'codex','a','hello','2020-01-01','ok','A',NULL,'awaiting_reply'),
                (2,'gemini','a','中文','2021-01-01',NULL,'A',1,'done'),
                (3,'codex','b','demo','2022-01-01','ok','B',NULL,'notify');
            """)
        db.close()

    def rows(self, **args):
        return read(self.file, **args)[2]

    def test_history_and_ids(self):
        self.assertEqual(len(self.rows(before="2021-06-01")), 2)
        change(self.file, "trash", self.rows(project="B"))
        with sqlite3.connect(self.file) as db:
            self.assertEqual(db.execute("INSERT INTO messages(body) VALUES('new')").lastrowid, 4)
            self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE name='one_reply'").fetchone())
        db.close()
        change(self.file, "restore", self.rows(trash=True))
        self.assertEqual(self.rows(project="B")[0]["id"], 3)
        change(self.file, "trash", self.rows(project="B"))
        change(self.file, "purge", self.rows(trash=True))
        self.assertEqual(self.rows(trash=True), [])
        self.assertEqual(len(self.rows(project="A")), 2)

    def test_pending_and_stale_rollback(self):
        snapshot = self.rows()
        with self.assertRaises(ValueError):
            change(self.file, "trash", snapshot)
        self.assertEqual(self.rows(), snapshot)
        with sqlite3.connect(self.file) as db:
            db.execute("UPDATE messages SET acknowledged='ok' WHERE id=2")
        db.close()
        with self.assertRaises(ValueError):
            change(self.file, "trash", snapshot, True)
        self.assertEqual(len(self.rows()), 3)
        self.assertFalse(self.rows(trash=True))

    def test_priority_and_session_id_survive_restore(self):
        self.assertEqual(self.rows()[0]["priority"], "normal")
        self.assertIsNone(self.rows()[0]["session_id"])
        with sqlite3.connect(self.file) as db:
            db.execute("ALTER TABLE messages ADD COLUMN priority TEXT NOT NULL DEFAULT 'normal'")
            db.execute("ALTER TABLE messages ADD COLUMN session_id INTEGER")
            db.execute("UPDATE messages SET priority='urgent', session_id=7 WHERE id=3")
        db.close()
        change(self.file, "trash", self.rows(project="B"))
        trashed = self.rows(trash=True)[0]
        self.assertEqual(trashed["priority"], "urgent")
        self.assertEqual(trashed["session_id"], 7)
        change(self.file, "restore", self.rows(trash=True))
        restored = self.rows(project="B")[0]
        self.assertEqual(restored["priority"], "urgent")
        self.assertEqual(restored["session_id"], 7)

    def test_restore_without_trash_table_raises_value_error(self):
        with self.assertRaises(ValueError):
            change(self.file, "restore", self.rows(project="B"))

    def test_exports(self):
        for suffix in (".md", ".json"):
            path = self.file.with_suffix(suffix)
            export(path, self.rows(project="A"))
            data = path.read_text(encoding="utf-8")
            self.assertIn("中文", data)
            self.assertNotIn("demo", data)
            if suffix == ".json":
                self.assertEqual(json.loads(data)[1]["reply_to"], 1)
                self.assertIsNone(json.loads(data)[1]["session_id"])
            else:
                self.assertIn("会话 —", data)
            with self.assertRaises(FileExistsError):
                export(path, self.rows())


if __name__ == "__main__":
    unittest.main()
