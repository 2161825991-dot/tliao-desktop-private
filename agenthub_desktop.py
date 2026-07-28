#!/usr/bin/env python3
import json
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
HUB_URL = "http://127.0.0.1:8765"
TOKEN_PATH = ROOT / ".agent_hub_token"
START_SCRIPT = ROOT / "start.sh"


def read_token():
    if TOKEN_PATH.exists():
        return TOKEN_PATH.read_text(encoding="utf-8").strip()
    return ""


class AgentHubApi:
    def __init__(self, hub_url=HUB_URL, token=None):
        self.hub_url = hub_url.rstrip("/")
        self.token = token or read_token()

    def request(self, method, path, body=None, timeout=12):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = Request(self.hub_url + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=timeout) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code}: {detail[:500]}")
        except URLError as exc:
            raise RuntimeError(str(exc.reason))

    def status(self):
        return self.request("GET", "/status", timeout=4)

    def license_status(self):
        return self.request("GET", "/api/license")

    def license_fingerprint(self):
        return self.request("GET", "/api/license/fingerprint")

    def license_install(self, key):
        return self.request("POST", "/api/license/install", {"key": key})

    def tasks(self):
        return self.request("GET", "/api/tasks")

    def messages(self, task_id):
        return self.request("GET", f"/api/chat/{task_id}/messages")

    def send_chat(self, task_id, content):
        return self.request(
            "POST",
            f"/api/chat/{task_id}/send",
            {"sender": "user", "content": content},
        )

    def create_task(self, title, text, role, priority):
        return self.request(
            "POST",
            "/api/tasks",
            {"title": title, "text": text, "role": role, "priority": priority},
        )


class AgentHubApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("t聊")
        self.geometry("1180x760")
        self.minsize(920, 620)
        self.configure(bg="#d9dde3")

        self.api = AgentHubApi()
        self.tasks_data = []
        self.selected_task_id = None
        self.refreshing = False
        self.auto_refresh = True

        self._build_styles()
        self._build_ui()
        self._ensure_hub_then_refresh()
        self.after(5000, self._tick)

    def _build_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Sidebar.TFrame", background="#ededed")
        style.configure("Chat.TFrame", background="#f5f5f5")
        style.configure("Rail.TFrame", background="#2d3139")
        style.configure("Primary.TButton", background="#07c160", foreground="white", borderwidth=0, padding=8)
        style.map("Primary.TButton", background=[("active", "#06ad56")])
        style.configure("Ghost.TButton", background="#e8e9ec", foreground="#333945", borderwidth=0, padding=7)
        style.configure("TLabel", background="#f5f5f5", foreground="#15181d")

    def _build_ui(self):
        outer = tk.Frame(self, bg="#d9dde3", padx=14, pady=14)
        outer.pack(fill=tk.BOTH, expand=True)

        shell = tk.Frame(outer, bg="#f5f5f5", highlightthickness=1, highlightbackground="#c8cdd5")
        shell.pack(fill=tk.BOTH, expand=True)
        shell.grid_columnconfigure(2, weight=1)
        shell.grid_rowconfigure(0, weight=1)

        rail = tk.Frame(shell, bg="#2d3139", width=64)
        rail.grid(row=0, column=0, sticky="ns")
        rail.grid_propagate(False)
        avatar = tk.Label(rail, text="H", bg="#36c067", fg="white", width=3, height=2, font=("Helvetica", 16, "bold"))
        avatar.pack(pady=(16, 22))
        tk.Label(rail, text="●", bg="#2d3139", fg="#cfd4dc", font=("Helvetica", 20)).pack(pady=6)
        tk.Button(rail, text="+", bg="#2d3139", fg="#cfd4dc", bd=0, font=("Helvetica", 22), command=self._open_new_task).pack(pady=6)
        tk.Button(rail, text="↻", bg="#2d3139", fg="#cfd4dc", bd=0, font=("Helvetica", 18), command=self.refresh_all).pack(side=tk.BOTTOM, pady=18)

        sidebar = tk.Frame(shell, bg="#ededed", width=330)
        sidebar.grid(row=0, column=1, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_rowconfigure(2, weight=1)

        search_row = tk.Frame(sidebar, bg="#ededed", padx=12, pady=12)
        search_row.grid(row=0, column=0, sticky="ew")
        search_row.grid_columnconfigure(0, weight=1)
        self.search_var = tk.StringVar()
        search = tk.Entry(search_row, textvariable=self.search_var, relief=tk.FLAT, bg="#dbdde1", fg="#222831")
        search.grid(row=0, column=0, sticky="ew", ipady=8)
        search.bind("<KeyRelease>", lambda _event: self._render_tasks())
        tk.Button(search_row, text="+", bg="#dbdde1", fg="#222831", bd=0, width=3, command=self._open_new_task).grid(row=0, column=1, padx=(8, 0), ipady=5)

        self.agent_var = tk.StringVar(value="Agents: loading")
        self.agent_label = tk.Label(sidebar, textvariable=self.agent_var, bg="#e9e9e9", fg="#4c5563", anchor="w", padx=12, pady=8)
        self.agent_label.grid(row=1, column=0, sticky="ew")

        self.task_list = tk.Listbox(sidebar, activestyle="none", bd=0, highlightthickness=0, bg="#ededed", fg="#15181d", selectbackground="#d4d6db", selectforeground="#15181d", font=("Helvetica", 13))
        self.task_list.grid(row=2, column=0, sticky="nsew")
        self.task_list.bind("<<ListboxSelect>>", self._on_task_select)

        chat = tk.Frame(shell, bg="#f5f5f5")
        chat.grid(row=0, column=2, sticky="nsew")
        chat.grid_rowconfigure(1, weight=1)
        chat.grid_columnconfigure(0, weight=1)

        header = tk.Frame(chat, bg="#f5f5f5", height=64, highlightthickness=1, highlightbackground="#dddee2")
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(0, weight=1)
        self.title_var = tk.StringVar(value="t聊")
        self.meta_var = tk.StringVar(value="选择一个会话")
        title_box = tk.Frame(header, bg="#f5f5f5")
        title_box.grid(row=0, column=0, sticky="w", padx=20, pady=10)
        tk.Label(title_box, textvariable=self.title_var, bg="#f5f5f5", fg="#15181d", font=("Helvetica", 16, "bold")).pack(anchor="w")
        tk.Label(title_box, textvariable=self.meta_var, bg="#f5f5f5", fg="#858c98", font=("Helvetica", 11)).pack(anchor="w")
        self.status_var = tk.StringVar(value="连接中")
        tk.Label(header, textvariable=self.status_var, bg="#f5f5f5", fg="#858c98").grid(row=0, column=1, padx=12)
        self.license_btn = ttk.Button(header, text="License", style="Ghost.TButton", command=self._open_license)
        self.license_btn.grid(row=0, column=2, padx=4)
        ttk.Button(header, text="新建", style="Ghost.TButton", command=self._open_new_task).grid(row=0, column=3, padx=(0, 18))

        self.messages = tk.Text(chat, wrap=tk.WORD, bd=0, highlightthickness=0, bg="#f5f5f5", fg="#15181d", padx=18, pady=18, state=tk.DISABLED, font=("Helvetica", 13))
        self.messages.grid(row=1, column=0, sticky="nsew")
        self.messages.tag_configure("user", justify="right", background="#95ec69", lmargin1=240, lmargin2=240, rmargin=18, spacing1=8, spacing3=8)
        self.messages.tag_configure("agent", justify="left", background="#ffffff", lmargin1=18, lmargin2=18, rmargin=240, spacing1=8, spacing3=8)
        self.messages.tag_configure("meta", foreground="#858c98", font=("Helvetica", 10))
        self.messages.tag_configure("system", foreground="#737b88", justify="center", spacing1=8, spacing3=8)

        composer = tk.Frame(chat, bg="#ffffff", height=150, highlightthickness=1, highlightbackground="#dddee2")
        composer.grid(row=2, column=0, sticky="ew")
        composer.grid_propagate(False)
        composer.grid_columnconfigure(0, weight=1)
        toolbar = tk.Frame(composer, bg="#ffffff")
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(8, 0))
        tk.Button(toolbar, text="@all", bg="#ffffff", fg="#4c5563", bd=0, command=self._insert_all).pack(side=tk.LEFT)
        tk.Button(toolbar, text="刷新", bg="#ffffff", fg="#4c5563", bd=0, command=self.refresh_all).pack(side=tk.LEFT, padx=12)
        self.input = tk.Text(composer, height=4, wrap=tk.WORD, bd=0, highlightthickness=0, bg="#ffffff", fg="#15181d", font=("Helvetica", 13))
        self.input.grid(row=1, column=0, sticky="ew", padx=(16, 10), pady=(2, 14))
        self.input.bind("<Command-Return>", lambda _event: self.send_message())
        self.input.bind("<Control-Return>", lambda _event: self.send_message())
        ttk.Button(composer, text="发送", style="Primary.TButton", command=self.send_message).grid(row=1, column=1, sticky="se", padx=(0, 16), pady=(0, 14))

    def _ensure_hub_then_refresh(self):
        try:
            self.api.status()
        except Exception:
            self.status_var.set("正在启动 Hub")
            if START_SCRIPT.exists():
                subprocess.Popen([str(START_SCRIPT)], cwd=str(ROOT))
                time.sleep(1.2)
        self.refresh_all()

    def _tick(self):
        if self.auto_refresh:
            self.refresh_all()
        self.after(5000, self._tick)

    def _run_bg(self, fn, callback=None):
        def worker():
            try:
                result = fn()
                self.after(0, lambda: callback(result, None) if callback else None)
            except Exception as exc:
                self.after(0, lambda: callback(None, exc) if callback else self._show_error(exc))
        threading.Thread(target=worker, daemon=True).start()

    def refresh_all(self):
        if self.refreshing:
            return
        self.refreshing = True

        def load():
            return self.api.status(), self.api.tasks(), self.api.license_status()

        def done(result, error):
            self.refreshing = False
            if error:
                self.status_var.set(f"连接失败: {error}")
                return
            status, tasks, lic = result
            self._render_status(status)
            self._render_license_button(lic)
            self.tasks_data = tasks.get("tasks", [])
            self._render_tasks()
            if self.selected_task_id:
                self.refresh_messages()

        self._run_bg(load, done)

    def _render_status(self, status):
        agents = status.get("agents", [])
        chunks = [f"{a['id']}:{a['status']}" for a in agents]
        self.agent_var.set("  ".join(chunks) if chunks else "暂无 agent")
        self.status_var.set(f"待处理 {status.get('pending_deliveries', 0)}")

    def _render_license_button(self, lic):
        if lic and lic.get("valid"):
            self.license_btn.configure(text=f"✅ {lic.get('tier', '')}")
        else:
            self.license_btn.configure(text="⚠️ 未授权")

    def _render_tasks(self):
        keyword = self.search_var.get().strip().lower()
        self.task_list.delete(0, tk.END)
        shown = []
        for task in self.tasks_data:
            haystack = f"{task.get('title','')} {task.get('text','')} {task.get('role','')} {task.get('status','')}".lower()
            if keyword and keyword not in haystack:
                continue
            shown.append(task)
            label = f"#{task['id']} {task['title']}\n  {task.get('role')} · {task.get('status')} · {task.get('priority')}"
            self.task_list.insert(tk.END, label)
        self.shown_tasks = shown
        if self.selected_task_id is None and shown:
            self.selected_task_id = shown[0]["id"]
            self.task_list.selection_set(0)
            self._render_header()
            self.refresh_messages()
        else:
            for idx, task in enumerate(shown):
                if task["id"] == self.selected_task_id:
                    self.task_list.selection_clear(0, tk.END)
                    self.task_list.selection_set(idx)
                    break

    def _on_task_select(self, _event=None):
        selection = self.task_list.curselection()
        if not selection:
            return
        index = selection[0]
        if index >= len(self.shown_tasks):
            return
        self.selected_task_id = self.shown_tasks[index]["id"]
        self._render_header()
        self.refresh_messages()

    def _current_task(self):
        for task in self.tasks_data:
            if task["id"] == self.selected_task_id:
                return task
        return None

    def _render_header(self):
        task = self._current_task()
        if not task:
            self.title_var.set("t聊")
            self.meta_var.set("选择一个会话")
            return
        self.title_var.set(f"#{task['id']} {task['title']}")
        self.meta_var.set(f"{task.get('role')} · {task.get('status')} · {task.get('priority')}")

    def refresh_messages(self):
        task_id = self.selected_task_id
        if not task_id:
            return

        def done(result, error):
            if error:
                self._show_error(error)
                return
            self._render_messages(result.get("messages", []))

        self._run_bg(lambda: self.api.messages(task_id), done)

    def _collapse_messages(self, messages):
        grouped = []
        indexes = {}
        for msg in messages:
            can_group = msg.get("sender") == "user" and msg.get("type") == "chat.message"
            key = "\u0001".join([
                str(msg.get("sender")),
                str(msg.get("type")),
                str(msg.get("content")),
                str(msg.get("created_at")),
                str(msg.get("reply_to")),
            ]) if can_group else None
            if key and key in indexes:
                existing = grouped[indexes[key]]
                recipients = set(filter(None, str(existing.get("to_agent", "")).split(", ")))
                recipients.add(msg.get("to_agent"))
                existing["to_agent"] = ", ".join(sorted(recipients))
            else:
                if key:
                    indexes[key] = len(grouped)
                grouped.append(dict(msg))
        return grouped

    def _render_messages(self, messages):
        self.messages.configure(state=tk.NORMAL)
        self.messages.delete("1.0", tk.END)
        if not messages:
            self.messages.insert(tk.END, "暂无消息\n", "system")
        for msg in self._collapse_messages(messages):
            sender = msg.get("sender", "")
            to_agent = msg.get("to_agent", "")
            msg_type = msg.get("type", "")
            conv = msg.get("conversation_id") or ""
            meta = f"{sender} · {msg_type} · {to_agent}"
            if conv:
                meta += f" · {conv}"
            tag = "user" if sender == "user" else "agent"
            self.messages.insert(tk.END, meta + "\n", "meta")
            self.messages.insert(tk.END, (msg.get("content") or "") + "\n\n", tag)
        self.messages.see(tk.END)
        self.messages.configure(state=tk.DISABLED)

    def _insert_all(self):
        self.input.insert(tk.INSERT, "@all ")
        self.input.focus_set()

    def send_message(self):
        task_id = self.selected_task_id
        content = self.input.get("1.0", tk.END).strip()
        if not task_id or not content:
            return
        self.input.delete("1.0", tk.END)

        def done(_result, error):
            if error:
                self._show_error(error)
            self.refresh_messages()
            self.refresh_all()

        self._run_bg(lambda: self.api.send_chat(task_id, content), done)

    def _open_new_task(self):
        dialog = tk.Toplevel(self)
        dialog.title("新建任务")
        dialog.geometry("420x430")
        dialog.transient(self)
        dialog.grab_set()
        dialog.configure(bg="#ffffff")

        title_var = tk.StringVar(value="新群聊任务")
        role_var = tk.StringVar(value="general")
        priority_var = tk.StringVar(value="normal")

        body = tk.Frame(dialog, bg="#ffffff", padx=18, pady=16)
        body.pack(fill=tk.BOTH, expand=True)
        tk.Label(body, text="标题", bg="#ffffff").pack(anchor="w")
        tk.Entry(body, textvariable=title_var).pack(fill=tk.X, pady=(4, 12), ipady=4)
        tk.Label(body, text="角色", bg="#ffffff").pack(anchor="w")
        ttk.Combobox(body, textvariable=role_var, values=["general", "backend", "frontend", "fullstack"], state="readonly").pack(fill=tk.X, pady=(4, 12))
        tk.Label(body, text="优先级", bg="#ffffff").pack(anchor="w")
        ttk.Combobox(body, textvariable=priority_var, values=["normal", "high", "low"], state="readonly").pack(fill=tk.X, pady=(4, 12))
        tk.Label(body, text="内容", bg="#ffffff").pack(anchor="w")
        text = tk.Text(body, height=8)
        text.insert("1.0", "请收到任务后回复。")
        text.pack(fill=tk.BOTH, expand=True, pady=(4, 12))

        def create():
            title = title_var.get().strip() or "新群聊任务"
            content = text.get("1.0", tk.END).strip()
            role = role_var.get()
            priority = priority_var.get()

            def done(_result, error):
                if error:
                    self._show_error(error)
                    return
                dialog.destroy()
                self.selected_task_id = None
                self.refresh_all()

            self._run_bg(lambda: self.api.create_task(title, content, role, priority), done)

        ttk.Button(body, text="创建", style="Primary.TButton", command=create).pack(fill=tk.X)

    def _show_error(self, error):
        self.status_var.set(str(error))
        messagebox.showerror("t聊", str(error))

    def _open_license(self):
        dialog = tk.Toplevel(self)
        dialog.title("License 管理")
        dialog.geometry("500x480")
        dialog.transient(self)
        dialog.grab_set()
        dialog.configure(bg="#ffffff")

        header_frame = tk.Frame(dialog, bg="#f5f5f5", padx=16, pady=12)
        header_frame.pack(fill=tk.X)
        tk.Label(header_frame, text="License 管理", bg="#f5f5f5", font=("Helvetica", 15, "bold")).pack(anchor="w")

        body = tk.Frame(dialog, bg="#ffffff", padx=16, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        # License 状态
        self.license_status_var = tk.StringVar(value="加载中...")
        tk.Label(body, textvariable=self.license_status_var, bg="#ffffff", fg="#15181d",
                 font=("Helvetica", 12), wraplength=450, justify=tk.LEFT).pack(anchor="w", pady=(0, 12))

        # 设备指纹
        fp_frame = tk.Frame(body, bg="#f8f9fa", padx=10, pady=8)
        fp_frame.pack(fill=tk.X, pady=(0, 12))
        tk.Label(fp_frame, text="设备指纹:", bg="#f8f9fa", fg="#858c98", font=("Helvetica", 10)).pack(anchor="w")
        self.fp_var = tk.StringVar(value="加载中...")
        fp_entry = tk.Entry(fp_frame, textvariable=self.fp_var, state="readonly", relief=tk.FLAT,
                            bg="#f8f9fa", fg="#333", font=("Helvetica", 10), width=50)
        fp_entry.pack(fill=tk.X, pady=(4, 0))

        # License Key 输入
        tk.Label(body, text="输入 License Key:", bg="#ffffff", fg="#15181d", font=("Helvetica", 11)).pack(anchor="w")
        key_entry = tk.Entry(body, width=50, font=("Helvetica", 11))
        key_entry.pack(fill=tk.X, pady=(4, 12))

        btn_frame = tk.Frame(body, bg="#ffffff")
        btn_frame.pack(fill=tk.X)

        def install():
            key = key_entry.get().strip()
            if not key:
                messagebox.showwarning("t聊", "请输入 License Key")
                return
            def done(result, error):
                if error:
                    messagebox.showerror("License", str(error))
                    return
                messagebox.showinfo("License", "License 安装成功！")
                self._refresh_license_dialog()
            self._run_bg(lambda: self.api.license_install(key), done)

        ttk.Button(btn_frame, text="安装 License", style="Primary.TButton", command=install).pack(side=tk.RIGHT)

        def copy_fp():
            dialog.clipboard_clear()
            dialog.clipboard_append(self.fp_var.get())
            messagebox.showinfo("设备指纹", "已复制到剪贴板")

        ttk.Button(btn_frame, text="复制指纹", style="Ghost.TButton", command=copy_fp).pack(side=tk.RIGHT, padx=(0, 8))

        self._refresh_license_dialog()

    def _refresh_license_dialog(self):
        def done(result, error):
            if error:
                self.license_status_var.set("加载失败")
                return
            if result.get("valid"):
                self.license_status_var.set(
                    f"✅ 已授权\n"
                    f"套餐: {result.get('tier', '未知')}\n"
                    f"Agent 上限: {result.get('agent_limit', 0)}\n"
                    f"过期时间: {result.get('expires_at', '永久')}\n"
                    f"组织: {result.get('organization_id', '-')}"
                )
            else:
                reason = result.get("reason", "未知")
                self.license_status_var.set(f"❌ 未授权 ({reason})")

        self._run_bg(self.api.license_status, done)

        def fp_done(result, error):
            if not error and result:
                self.fp_var.set(result.get("fingerprint", "-"))

        self._run_bg(self.api.license_fingerprint, fp_done)


if __name__ == "__main__":
    AgentHubApp().mainloop()
