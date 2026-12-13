from tkinter import messagebox, filedialog, simpledialog
from mail_store import read, change, export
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


class Viewer:
    def __init__(self, root):
        self.root = root
        self.path = mailbox()
        self.trash = False
        self.busy = False
        self.rows = {}
        self.page = 0
        self.query = ("", "", "", "")
        root.title("Agent Workflow  ·  信箱管理器")
        root.geometry("1160x740")
        root.minsize(1000, 520)
        bar = ttk.Frame(root, padding=(12, 12, 12, 6))
        bar.pack(fill="x")
        self.toggle = ttk.Button(bar, text="打开回收站", command=self.switch)
        self.toggle.pack(side="left", padx=(0, 12))
        self.heading = ttk.Label(bar, text="全部信件", font=("Microsoft YaHei UI", 13, "bold"))
        self.heading.pack(side="left")
        self.live = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="每 3 秒刷新", variable=self.live).pack(side="right")
        ttk.Button(bar, text="刷新", command=self.refresh).pack(side="right", padx=6)
        bar = ttk.Frame(root, padding=(12, 6))
        bar.pack(fill="x")
        self.filters = []
        for label in ("项目", "主题"):
            ttk.Label(bar, text=label).pack(side="left")
            box = ttk.Combobox(bar, width=17, state="readonly")
            box.pack(side="left", padx=(4, 10))
            self.filters.append(box)
            box.bind("<<ComboboxSelected>>", self.filter)
        ttk.Label(bar, text="正文或编号").pack(side="left")
        self.search = ttk.Entry(bar, width=16)
        self.search.pack(side="left", padx=4)
        ttk.Label(bar, text="早于 YYYY-MM-DD").pack(side="left")
        self.date = ttk.Entry(bar, width=12)
        self.date.pack(side="left", padx=4)
        for field in (self.search, self.date):
            field.bind("<Return>", self.filter)
        ttk.Button(bar, text="筛选", command=self.filter).pack(side="left")
        ttk.Button(bar, text="重置", command=self.reset).pack(side="left", padx=4)
        bar = ttk.Frame(root, padding=(12, 6))
        bar.pack(fill="x")
        self.actions = []
        for label, fn in [
            ("删除所选", lambda: self.act("trash")),
            ("清理已确认信件", lambda: self.act("trash", True)),
            ("恢复所选", lambda: self.act("restore")),
            ("恢复筛选结果", lambda: self.act("restore", True)),
            ("永久删除所选", lambda: self.act("purge")),
            ("永久清理筛选结果", lambda: self.act("purge", True))]:
            self.actions.append(ttk.Button(bar, text=label, command=fn))
        self.layout()
        for label, all_rows in [("导出筛选结果", True), ("导出所选", False)]:
            ttk.Button(bar, text=label, command=lambda bulk=all_rows: self.act("export", bulk)).pack(side="right", padx=3)
        panel = ttk.PanedWindow(root, orient="vertical")
        panel.pack(fill="both", expand=True, padx=12)
        frame = ttk.Frame(panel)
        panel.add(frame, weight=3)
        cols = ("编号", "本地时间", "发件方", "项目", "主题", "状态", "优先级", "已确认", "摘要")
        self.table = ttk.Treeview(frame, columns=cols, show="headings", selectmode="extended")
        for k, w in zip(cols, (52, 150, 70, 115, 150, 110, 65, 62, 225)):
            self.table.heading(k, text=k, anchor="w")
            self.table.column(k, width=w, minwidth=36)
        scroll = ttk.Scrollbar(frame, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.show)
        self.table.bind("<Control-a>", self.select_page)
        self.table.tag_configure("codex", foreground="#1256a0")
        self.table.tag_configure("gemini", foreground="#087351")
        self.body = ScrolledText(panel, height=12, wrap="word", padx=12, pady=10,
                                 font=("Microsoft YaHei UI", 11), state="disabled")
        panel.add(self.body, weight=2)
        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")
        self.note = ttk.Label(bar)
        self.note.pack(side="left")
        ttk.Button(bar, text="下一页", command=lambda: self.turn(1)).pack(side="right")
        ttk.Button(bar, text="上一页", command=lambda: self.turn(-1)).pack(side="right")
        self.tick()

    def layout(self):
        for i, button in enumerate(self.actions):
            button.pack_forget()
            if (i >= 2) == self.trash:
                button.pack(side="left", padx=(0, 5))

    def switch(self):
        self.trash = not self.trash
        self.toggle.configure(text="返回信箱" if self.trash else "打开回收站")
        self.heading.configure(text="回收站" if self.trash else "全部信件")
        self.layout()
        self.reset()

    def reset(self):
        for box in self.filters:
            box.set("")
        for field in (self.search, self.date):
            field.delete(0, "end")
        self.filter()

    def criteria(self):
        return (*[b.get() if b.current() > 0 else "" for b in self.filters],
                self.search.get().strip(), self.date.get().strip())

    def filter(self, event=None):
        if event and event.widget == self.filters[0]:
            self.filters[1].set("")
        self.query = self.criteria()
        self.page = 0
        self.refresh(True)

    def turn(self, direction):
        if direction > 0 and len(self.rows) < 1000:
            return
        self.page = max(0, self.page + direction)
        self.refresh(True)

    def select_page(self, event):
        self.table.selection_set(self.table.get_children())
        return "break"

    def tick(self):
        if self.live.get() and not self.busy:
            self.refresh()
        self.root.after(3000, self.tick)

    def refresh(self, clear=False):
        try:
            projects, topics, result = read(self.path, *self.query, self.trash, self.page)
            if not result and self.page:
                self.page -= 1
                return self.refresh(True)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.rows = {}
            self.table.delete(*self.table.get_children())
            self.show()
            self.note.configure(text=f"读取失败，请检查日期和信箱。{exc}")
            return
        for box, options, chosen in zip(self.filters, (projects, topics), self.query):
            if chosen and chosen not in options:
                options.append(chosen)
            box["values"] = ["（全部）", *options]
            box.current(options.index(chosen)+1 if chosen else 0)
        rows = {str(r["id"]): r for r in result}
        if not clear and list(rows.values()) == list(self.rows.values()):
            return
        selected = [] if clear else [i for i in self.table.selection() if i in rows]
        picked = self.table.focus()
        pos = self.table.yview()[0]
        self.rows = rows
        self.table.delete(*self.table.get_children())
        for i, r in rows.items():
            vals = (i, r["time"], r["sender"], r["project"], r["thread"], r["status"] or "—", {"urgent":"紧急","low":"低"}.get(r["priority"],"普通"),
                    "是" if r["acknowledged"] else "否", " ".join(r["body"][:100].split()))
            self.table.insert("", "end", iid=i, values=vals, tags=(r["sender"],))
        if selected:
            self.table.selection_set(selected)
            self.table.focus(picked if picked in selected else selected[0])
        self.table.yview_moveto(0 if clear else pos)
        self.show()

    def show(self, event=None):
        ids = self.table.selection()
        r = self.rows.get(self.table.focus() if self.table.focus() in ids else ids[0] if ids else "")
        content = "选择信件查看正文。按 Ctrl 或 Shift 多选，Ctrl+A 选择本页。"
        if r:
            parent = f"  ·  回复 #{r['reply_to']}" if r['reply_to'] else ""
            if r["session_id"] is not None:
                parent += f"  ·  会话 #{r['session_id']}"
            removed = f"  ·  删除于 {r['removed']}" if self.trash else ""
            content = f"#{r['id']}  {r['sender']}  ·  {r['project']} / {r['thread']}{parent}{removed}\n\n{r['body']}"
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("1.0", content)
        self.body.configure(state="disabled")
        self.note.configure(text=f"第 {self.page+1} 页 · 本页 {len(self.rows)} 封 · 已选 {len(ids)} 封 · 每页最多 1000 封")

    def act(self, action, bulk=False):
        self.busy = True
        try:
            if self.criteria() != self.query:
                messagebox.showinfo("筛选条件有变化", "请先点击筛选，核对结果。")
                return
            rows = (read(self.path, *self.query, self.trash, None)[2] if bulk else
                    [self.rows[i] for i in self.table.selection()])
            if bulk and action == "trash":
                rows = [r for r in rows if r["acknowledged"] is not None]
            if not rows:
                messagebox.showinfo("信箱", "没有可操作的信件。批量清理仅处理已确认信件。" if bulk else "请先选择信件。")
                return
            if action == "export":
                path = filedialog.asksaveasfilename(title="另存为新文件", filetypes=[("JSON","*.json"),("Markdown","*.md")], defaultextension=".json", confirmoverwrite=False)
                if path:
                    export(Path(path), rows)
                    messagebox.showinfo("导出完成", f"已导出 {len(rows)} 封。")
                return
            label = {"trash":"移入回收站", "restore":"恢复", "purge":"永久删除"}[action]
            scope = "手动选择" if not bulk else "全部匹配页 · " + " / ".join(
                f"{k}={v}" for k,v in zip(("项目","主题","搜索","早于"), self.query) if v)
            if bulk and not any(self.query):
                scope = "所有项目、所有日期、全部页"
            pending = sum(r["acknowledged"] is None for r in rows)
            msg = f"{scope}\n拟{label} {len(rows)} 封。"
            if pending:
                msg += f"\n其中 {pending} 封尚未确认。删除会中断投递，恢复后会重新进入待办。"
            if action == "purge":
                if simpledialog.askstring(label, msg+"\n无法撤销。请输入 永久删除 确认。") != "永久删除":
                    return
            elif not messagebox.askyesno(label, msg, default="no"):
                return
            change(self.path, action, rows, allow_pending=not bulk)
            self.refresh(True)
        except FileExistsError:
            messagebox.showerror("导出取消", "文件已存在，请使用新文件名。")
        except (OSError, ValueError, sqlite3.Error) as exc:
            messagebox.showerror("操作失败", str(exc))
            self.refresh(True)
        finally:
            self.busy = False


if __name__ == "__main__":
    window = tk.Tk()
    Viewer(window)
    window.mainloop()
