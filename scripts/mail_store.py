"""SQLite operations used only by the local mailbox manager."""
import json
import re
import sqlite3
from contextlib import closing
from datetime import date

FIELDS = "id,project,thread,sender,body,sent,status,reply_to,acknowledged,priority,session_id"


def connect(path, write=False):
    uri = path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro")
    db = sqlite3.connect(uri, uri=True, timeout=2 if write else .4)
    db.row_factory = sqlite3.Row
    return db


def read(path, project="", thread="", search="", before="", trash=False, page=0):
    """page=None snapshots the full filtered set for bulk operations."""
    if before:
        before = date.fromisoformat(before).isoformat()
    table = "mail_trash" if trash else "messages"
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        if trash and not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_trash'").fetchone():
            return [], [], []
        fields = FIELDS
        if not any(c[1] == "priority" for c in db.execute(f"PRAGMA table_info({table})")):
            fields = FIELDS.replace(",priority", ", 'normal' AS priority")
        if not any(c[1] == "session_id" for c in db.execute(f"PRAGMA table_info({table})")):
            fields = fields.replace(",session_id", ", NULL AS session_id")
        projects = [r[0] for r in db.execute(f"SELECT DISTINCT project FROM {table} ORDER BY project")]
        topics = [r[0] for r in db.execute(
            f"SELECT DISTINCT thread FROM {table} WHERE (?='' OR project=?) ORDER BY thread",
            (project, project))]
        rows = db.execute(f"""
            SELECT {fields},datetime(sent,'localtime') AS time,
                   {"datetime(deleted_at,'localtime')" if trash else "NULL"} AS removed
            FROM {table} WHERE (?='' OR project=?) AND (?='' OR thread=?)
              AND (?='' OR instr(lower(body),lower(?)) > 0 OR CAST(id AS TEXT)=?)
              AND (?='' OR date(sent,'localtime') < ?)
            ORDER BY id DESC LIMIT ? OFFSET ?
        """, (project, project, thread, thread, search, search, search, before, before,
              -1 if page is None else 1000, (page or 0)*1000)).fetchall()
    return projects, topics, rows


def prepare_trash(db):
    # Even after deleting the newest row, old reply IDs must never be reused.
    schema = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='messages'").fetchone()[0]
    if "AUTOINCREMENT" not in schema.upper():
        replacement, count = re.subn(r'(?i)\bid\s+integer\s+primary\s+key\b',
                                     "id INTEGER PRIMARY KEY AUTOINCREMENT", schema)
        if count != 1:
            raise ValueError("无法安全升级消息编号，请检查数据库结构。")
        objects = db.execute("SELECT sql FROM sqlite_master WHERE tbl_name='messages' AND type IN ('index','trigger') AND sql IS NOT NULL").fetchall()
        db.execute("ALTER TABLE messages RENAME TO old_mail_upgrade")
        db.execute(replacement)
        db.execute("INSERT INTO messages SELECT * FROM old_mail_upgrade")
        db.execute("DROP TABLE old_mail_upgrade")
        for obj in objects:
            db.execute(obj[0])
    db.execute("""CREATE TABLE IF NOT EXISTS mail_trash(
        id INTEGER PRIMARY KEY, project TEXT, thread TEXT, sender TEXT, body TEXT,
        sent TEXT, status TEXT, reply_to INTEGER, acknowledged TEXT,
        deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")


def change(path, action, rows, allow_pending=False):
    if action not in ("trash", "restore", "purge") or not rows:
        raise ValueError("请选择邮件。")
    source = "messages" if action == "trash" else "mail_trash"
    with closing(connect(path, True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if action == "trash":
            prepare_trash(db)
        for table in ("messages", "mail_trash"):
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            if not any(c[1] == "priority" for c in db.execute(f"PRAGMA table_info({table})")):
                db.execute(f"ALTER TABLE {table} ADD COLUMN priority TEXT NOT NULL DEFAULT 'normal'")
            if not any(c[1] == "session_id" for c in db.execute(f"PRAGMA table_info({table})")):
                db.execute(f"ALTER TABLE {table} ADD COLUMN session_id INTEGER")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (source,)).fetchone():
            raise ValueError("信件状态有变化，已取消整个操作，请刷新后重试。")
        for row in rows:
            mid = row["id"]
            current = db.execute(f"SELECT {FIELDS} FROM {source} WHERE id=?", (mid,)).fetchone()
            if not current or any(current[k] != row[k] for k in current.keys()):
                raise ValueError("信件状态有变化，已取消整个操作，请刷新后重试。")
            if action == "trash" and current["acknowledged"] is None and not allow_pending:
                raise ValueError("未处理来信受保护。")
            if action != "purge":
                target = "mail_trash" if action == "trash" else "messages"
                db.execute(f"INSERT INTO {target} ({FIELDS}) SELECT {FIELDS} FROM {source} WHERE id=?", (mid,))
            db.execute(f"DELETE FROM {source} WHERE id=?", (mid,))


def export(path, rows):
    # Never overwrite a database, an earlier export or an unrelated file.
    records = [{k:r[k] for k in FIELDS.split(",")} for r in sorted(rows, key=lambda r:r["id"])]
    if path.suffix.lower() == ".json":
        data = json.dumps(records, ensure_ascii=False, indent=2)
    elif path.suffix.lower() == ".md":
        parts = ["# Agent Workflow 通信记录（UTC）"]
        for r in records:
            meta = f"{r['project']} / {r['thread']} · {r['status'] or '—'} · {r['priority']} · 会话 {r['session_id'] or '—'} · 回复 #{r['reply_to'] or '—'}"
            lines = (meta + "\n\n" + r["body"]).splitlines()
            parts.append(f"## #{r['id']} · {r['sender']} · {r['sent']}\n\n" +
                         "\n".join("    " + line for line in lines))
        data = "\n\n".join(parts)
    else:
        raise ValueError("请选择 .json 或 .md 文件。")
    with path.open("x", encoding="utf-8") as stream:
        stream.write(data + "\n")
