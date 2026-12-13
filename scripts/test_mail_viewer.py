import sqlite3
import tempfile
import unittest
from pathlib import Path
from mail_viewer import read


class MailTests(unittest.TestCase):
    def test_read_only_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "space #1.sqlite"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY,project,thread,sender,body,sent,status,reply_to,acknowledged)")
            db.executemany("INSERT INTO messages VALUES(?,?,?,?,?,CURRENT_TIMESTAMP,?,?,?)", [
                (i, "A" if i < 1004 else "B", "old" if i == 1 else "new",
                 "codex", f"中文 {i}", "notify", None, "yes" if i%2 else None)
                for i in range(1, 1006)])
            db.commit()
            db.close()
            before = path.read_bytes()
            self.assertEqual([r["id"] for r in read(path)[2]], list(range(1005, 5, -1)))
            self.assertEqual(read(path, "A")[2][0]["id"], 1003)
            self.assertEqual(read(path, "A", "old", "中文")[2][0]["id"], 1)
            self.assertEqual(read(path, "B", "old")[2], [])
            self.assertEqual(read(path, search="' OR 1=1")[2], [])
            self.assertEqual(path.read_bytes(), before)
            missing = Path(tmp) / "missing"
            with self.assertRaises(sqlite3.OperationalError):
                read(missing)
            self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
