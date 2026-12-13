"""Local read-only history. No MCP calls, browser, exports or network."""
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

ROOT = Path(__file__).resolve().parents[1]


def mailbox():
    if os.getenv("AGENT_WORKFLOW_HOME"):
        home = Path(os.environ["AGENT_WORKFLOW_HOME"])
    elif (ROOT / ".workflow-home").exists():
        home = ROOT / (ROOT / ".workflow-home").read_text(encoding="utf-8-sig").strip()
    elif (ROOT / ".git").is_file():
        raise ValueError("请从主仓库打开，或设置 AGENT_WORKFLOW_HOME")
    else:
        home = Path.home() / ".agent-workflow"
    return home.resolve() / "messages.sqlite"


def read(path, project="", thread="", search=""):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        projects = [r[0] for r in db.execute("SELECT DISTINCT project FROM messages ORDER BY project")]
        topics = [r[0] for r in db.execute(
            "SELECT DISTINCT thread FROM messages WHERE (?='' OR project=?) ORDER BY thread",
            (project, project))]
        rows = db.execute("""
            SELECT id,project,thread,sender,body,datetime(sent,'localtime') AS time,
                   status,reply_to,acknowledged
            FROM messages WHERE (?='' OR project=?) AND (?='' OR thread=?)
              AND (?='' OR instr(lower(body),lower(?)) > 0 OR CAST(id AS TEXT)=?)
            ORDER BY id DESC LIMIT 1000
        """, (project, project, thread, thread, search, search, search)).fetchall()
    return projects, topics, rows


class Viewer:
    def __init__(self, root):
        self.root = root
        root.title("Agent Workflow  ·  通信记录（只读）")
        root.geometry("1100x710")
        root.minsize(840, 500)
        bar = ttk.Frame(root, padding=10)
        bar.pack(fill="x")
        self.filters = []
        for label in ("项目", "主题"):
            ttk.Label(bar, text=label).pack(side="left")
            box = ttk.Combobox(bar, width=20, state="readonly")
            box.pack(side="left", padx=(4, 12))
            self.filters.append(box)
            box.bind("<<ComboboxSelected>>", self.filter)
        self.search = ttk.Entry(bar, width=22)
        self.search.pack(side="left", padx=4)
        self.search.bind("<Return>", self.filter)
        ttk.Button(bar, text="查正文或编号", command=self.filter).pack(side="left")
        ttk.Button(bar, text="重置", command=self.reset).pack(side="left", padx=4)
        self.live = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="自动刷新", variable=self.live).pack(side="right")
        panel = ttk.PanedWindow(root, orient="vertical")
        panel.pack(fill="both", expand=True, padx=10)
        frame = ttk.Frame(panel)
        panel.add(frame, weight=3)
        cols = ("编号", "本地时间", "发件方", "项目", "主题", "状态", "已确认", "摘要")
        self.table = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        for k, w in zip(cols, (52, 150, 70, 115, 150, 110, 62, 290)):
            self.table.heading(k, text=k, anchor="w")
            self.table.column(k, width=w, minwidth=36)
        scroll = ttk.Scrollbar(frame, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.show)
        self.table.tag_configure("codex", foreground="#1256a0")
        self.table.tag_configure("gemini", foreground="#087351")
        self.body = ScrolledText(panel, height=12, wrap="word", padx=12, pady=10,
                                 font=("Microsoft YaHei UI", 11), state="disabled")
        panel.add(self.body, weight=2)
        self.note = ttk.Label(root, padding=8)
        self.note.pack(fill="x")
        self.rows = {}
        self.key = ""
        self.tick()

    def reset(self):
        for box in self.filters:
            box.set("")
        self.search.delete(0, "end")
        self.filter()

    def filter(self, event=None):
        if event and event.widget == self.filters[0]:
            self.filters[1].set("")
        self.key = self.search.get().strip()
        self.refresh()

    def tick(self):
        if self.live.get():
            self.refresh()
        self.root.after(3000, self.tick)

    def refresh(self):
        args = [b.get() if b.current() > 0 else "" for b in self.filters]
        try:
            projects, topics, result = read(mailbox(), *args, self.key)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.note.configure(text=f"刷新失败，当前内容可能已过期。{exc}")
            return
        for box, options, chosen in zip(self.filters, (projects, topics), args):
            box["values"] = ["（全部）", *options]
            box.current(options.index(chosen)+1 if chosen in options else 0)
        self.note.configure(text=f"最近 {len(result)} 条匹配记录 · 上限 1000 · 最新在上 · 只读 · 每 3 秒自动检查一次")
        rows = {str(r["id"]): r for r in result}
        if list(rows.values()) == list(self.rows.values()):
            return
        picked = self.table.focus()
        pos = self.table.yview()[0]
        self.rows = rows
        self.table.delete(*self.table.get_children())
        for i, r in rows.items():
            vals = (i, r["time"], r["sender"], r["project"], r["thread"], r["status"] or "—",
                    "是" if r["acknowledged"] else "否", " ".join(r["body"][:100].split()))
            self.table.insert("", "end", iid=i, values=vals, tags=(r["sender"],))
        if rows:
            target = picked if picked in rows else next(iter(rows))
            self.table.focus(target)
            self.table.selection_set(target)
            self.table.yview_moveto(pos if target == picked else 0)
        self.show()

    def show(self, event=None):
        r = self.rows.get(self.table.focus())
        content = ""
        if r:
            parent = f"  ·  回复 #{r['reply_to']}" if r["reply_to"] else ""
            content = f"#{r['id']}  {r['sender']}  ·  {r['project']} / {r['thread']}{parent}\n\n{r['body']}"
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("1.0", content)
        self.body.configure(state="disabled")


if __name__ == "__main__":
    window = tk.Tk()
    Viewer(window)
    window.mainloop()
