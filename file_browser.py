"""OSS 文件管理页。目录请求、下载和删除串行执行，后台线程不访问 Tk 控件。"""
from datetime import datetime
import queue
import threading
import tkinter as tk
from tkinter import filedialog, font, messagebox, simpledialog, ttk

import ui
from app_errors import log_error
from downloads import DownloadBatch, DownloadDetails
from uploader import DeletePlanError, PaginationError


def format_size(size):
    if not isinstance(size, (int, float)) or size < 0:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if size < 1024 or unit == "PB":
            return f"{size} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024


def format_modified(timestamp):
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, TypeError, ValueError):
        return "—"


def scroll_when_needed(scrollbar, first, last):
    scrollbar.set(first, last)
    if float(first) <= 0 and float(last) >= 1:
        scrollbar.grid_remove()
    else:
        scrollbar.grid()


class DeleteDialog(simpledialog.Dialog):
    """列出删除范围，逐个核对选中的文件夹名称，最后一次性提交。"""
    def __init__(self, parent, keys, *, file_count=None):
        self.paths = tuple(keys)
        self.folders = [(row, key[:-1].rsplit("/", 1)[-1])
                        for row, key in enumerate(self.paths) if key.endswith("/")]
        self.folder_index = 0
        self.file_count = file_count
        super().__init__(parent, title="确认递归删除" if self.folders else "确认批量删除")

    def body(self, master):
        self.configure(background=ui.WHITE)
        master.configure(background=ui.WHITE, padx=14, pady=6)
        if not self.folders:
            heading = f"确定从 OSS 删除以下 {len(self.paths)} 个文件吗？"
        else:
            folders = len(self.folders)
            selected = f"{folders} 个文件夹"
            if len(self.paths) > folders:
                selected += f"和 {len(self.paths) - folders} 个文件"
            heading = f"确认删除选中的 {selected}？"
        ttk.Label(master, text=heading, style="Title.TLabel").pack(anchor="w", pady=10)
        if self.file_count is not None:
            ttk.Label(master, text=f"所有子文件夹和其中的文件将一并删除，共涉及 {self.file_count} 个文件。",
                      foreground=ui.RED).pack(anchor="w", pady=(0, 10))
        box = ttk.Frame(master)
        box.pack(fill="both", expand=True)
        height = min(8 if self.folders else 14, max(4, len(self.paths)))
        paths = tk.Listbox(box, width=72, height=height, exportselection=False,
                           background="#f6f8fd", foreground=ui.INK, font=ui.BODY, relief="flat",
                           highlightbackground=ui.LINE, highlightthickness=1)
        vertical = ttk.Scrollbar(box, command=paths.yview)
        horizontal = ttk.Scrollbar(box, orient="horizontal", command=paths.xview)
        paths.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side="right", fill="y")
        horizontal.pack(side="bottom", fill="x")
        paths.pack(fill="both", expand=True)
        paths.insert("end", *self.paths)
        ttk.Label(master, text="请核对完整路径。此操作无法在本工具中撤销。",
                  foreground="#b42318").pack(anchor="w", pady=8)
        if self.folders:
            self.path_list = paths
            self.prompt = ttk.Label(master, font=ui.BOLD)
            self.prompt.pack(anchor="w", pady=(4, 6))
            self.expected = tk.StringVar(self)
            ttk.Entry(master, textvariable=self.expected, state="readonly", font=ui.BOLD,
                      foreground=ui.BLUE).pack(fill="x")
            self.typed = tk.StringVar(self)
            self.entry = ttk.Entry(master, textvariable=self.typed, font=ui.BODY)
            self.entry.pack(fill="x", pady=(8, 4))
            self.hint = ttk.Label(master)
            self.hint.pack(anchor="w", pady=(0, 8))
            return self.entry

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(20, 0, 20, 18))
        buttons.pack(fill="x")
        cancel = ui.button(buttons, "取消", self.cancel)
        cancel.pack(side="right")
        if self.folders:
            self.confirm = ui.button(buttons, "", self.ok, "delete", "Danger.TButton", state="disabled")
            self.confirm.pack(side="right", padx=8)
            self.name_trace = self.typed.trace_add("write", self.update_match)
            self.show_folder()
        else:
            ui.button(buttons, f"确认删除 {len(self.paths)} 个文件", self.ok,
                      "delete", "Danger.TButton").pack(side="right", padx=8)
            self.initial_focus = cancel
        self.bind("<Escape>", self.cancel)

    def show_folder(self):
        row, name = self.folders[self.folder_index]
        self.path_list.selection_clear(0, "end")
        self.path_list.selection_set(row)
        self.path_list.see(row)
        number = self.folder_index + 1
        self.prompt.configure(text=f"请输入下方文件夹名称以确认删除（{number}/{len(self.folders)}）")
        self.expected.set(name)
        self.confirm.configure(text="确认递归删除" if number == len(self.folders) else "核对下一个文件夹")
        self.typed.set("")

    def name_matches(self):
        name = self.folders[self.folder_index][1]
        return bool(name) and self.typed.get() == name

    def update_match(self, *_):
        matched = self.name_matches()
        self.confirm.configure(state="normal" if matched else "disabled")
        if matched:
            self.hint.configure(text="名称一致", foreground=ui.BLUE)
        elif self.typed.get():
            self.hint.configure(text="名称不一致，请核对大小写和空格。", foreground=ui.RED)
        else:
            self.hint.configure(text="仅输入文件夹名称，区分大小写，不含路径和末尾的 /。", foreground=ui.MUTED)

    def validate(self):
        # 提交时再次精确比较。任何中间步骤都不允许关闭对话框并执行删除。
        if not self.folders:
            return True
        if not self.name_matches():
            return False
        if self.folder_index + 1 < len(self.folders):
            self.folder_index += 1
            self.show_folder()
            return False
        return True

    def apply(self):
        self.result = True

    def destroy(self):
        if hasattr(self, "name_trace"):
            self.typed.trace_remove("write", self.name_trace)
            del self.name_trace
        super().destroy()


class FileBrowser(ttk.Frame):
    def __init__(self, parent, service):
        ui.setup(parent)
        super().__init__(parent, style="Page.TFrame", padding=(22, 18))
        self.service = service
        self.results = queue.SimpleQueue()
        self.busy = False
        self.confirming = False
        self.preparing_delete = None
        self.deleting = None
        self.downloading = None
        self.last_download = None
        self.dirty = True
        self.entries = {}
        self.folder_count = 0
        self.marker = ""
        self.seen_markers = set()
        self.query = ""
        self.searching = False
        self.recursive = tk.BooleanVar(self)
        self.path = tk.StringVar(self)
        self.status = tk.StringVar(self)

        self.build_filters()
        panel = ttk.Frame(self, style="Card.TFrame", padding=(18, 14))
        panel.pack(fill="both", expand=True, pady=(14, 0))
        self.build_actions(panel)
        self.build_table(panel)
        self.update_buttons()
        self.bind("<Map>", lambda event: self.refresh_if_needed())

    def build_filters(self):
        filters = ttk.Frame(self, style="Card.TFrame", padding=(18, 14))
        filters.pack(fill="x")
        toolbar = ttk.Frame(filters)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="根目录", font=ui.BOLD).pack(side="left")
        self.folder = ttk.Combobox(toolbar, state="readonly", font=ui.BODY, values=self.service.folders, width=18)
        self.folder.current(0)
        self.folder.pack(side="left", fill="x", expand=True, padx=(12, 18))
        self.folder.bind("<<ComboboxSelected>>", lambda event: self.open_root())
        ttk.Label(toolbar, text="搜索（含子文件夹）", style="Muted.TLabel").pack(side="left")
        self.keyword = ttk.Entry(toolbar, width=14, font=ui.BODY)
        self.keyword.pack(side="left", fill="x", expand=True, padx=(5, 8))
        self.keyword.bind("<Return>", lambda event: self.search())
        self.keyword.bind("<Escape>", lambda event: self.clear_search())
        self.search_button = ui.button(toolbar, "搜索", self.search, "search", "Primary.TButton")
        self.search_button.pack(side="left")
        self.clear_button = ui.button(toolbar, "清除", self.clear_search)
        self.clear_button.pack(side="left", padx=(8, 0))

        nav = ttk.Frame(filters)
        nav.pack(fill="x", pady=(12, 0))
        self.up = ui.button(nav, "返回上级", self.go_up, "up")
        self.up.pack(side="left")
        self.path.set(self.folder.get() + "/")
        self.address = ttk.Entry(nav, textvariable=self.path, font=ui.BODY, state="readonly", width=10)
        self.address.pack(side="left", fill="x", expand=True, padx=10)
        self.refresh = ui.button(nav, "刷新", self.search, "refresh")
        self.refresh.pack(side="left", padx=(0, 10))
        self.include = ttk.Checkbutton(nav, text="包含子文件夹", variable=self.recursive, command=self.reload)
        self.include.pack(side="left")

    def build_actions(self, panel):
        actions = ttk.Frame(panel)
        actions.pack(fill="x", pady=(0, 12))
        ttk.Label(actions, text="文件列表", style="Title.TLabel").pack(side="left")
        self.count = ttk.Label(actions, text="已选 0 个", foreground=ui.BLUE)
        self.count.pack(side="left", padx=14)
        self.delete = ui.button(actions, "删除文件", self.delete_selected, "delete", "Danger.TButton")
        self.delete.pack(side="right")
        self.download = ui.button(actions, "下载文件", self.download_selected, "download", "Primary.TButton")
        self.download.pack(side="right", padx=(0, 8))
        self.copy = ui.button(actions, "复制访问地址", self.copy_selected, "copy")
        self.copy.pack(side="right", padx=8)
        self.select_button = ui.button(actions, "全选文件", self.toggle_all)
        self.select_button.pack(side="right")
        footer = ttk.Frame(panel)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        self.more = ui.button(footer, "加载更多", self.load_more)
        self.shortcuts = ttk.Label(footer, text="Ctrl 多选    Shift 连选    Ctrl+A 全选", style="Muted.TLabel")
        self.shortcuts.pack(side="right")
        self.feedback = ttk.Label(footer, textvariable=self.status, style="Muted.TLabel")
        self.feedback.pack(side="left", fill="x", expand=True)
        self.details = ui.button(footer, "下载记录", lambda: DownloadDetails(self, self.last_download))
        self.transfer = ttk.Frame(panel)
        self.cancel_button = ui.button(self.transfer, "取消下载", self.cancel_download)
        self.cancel_button.pack(side="right", padx=(14, 0))
        self.transfer_label = ttk.Label(self.transfer, style="Muted.TLabel")
        self.transfer_label.pack(side="top", fill="x", pady=(0, 5))
        self.progress = ttk.Progressbar(self.transfer, maximum=100)
        self.progress.pack(fill="x")

    def set_status(self, text, color=ui.MUTED):
        self.feedback.configure(foreground=color)
        self.status.set(text)

    def build_table(self, panel):
        table = ttk.Frame(panel)
        table.pack(fill="both", expand=True)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.folder_icon = ui.icon(self, "folder", size=21)
        self.file_icon = ui.icon(self, "file", size=19)
        self.name_font = font.Font(root=self, font=ui.BODY)
        ttk.Style(self).configure("Files.Treeview", rowheight=max(36, self.name_font.metrics("linespace") + 10))
        self.tree = ttk.Treeview(table, columns=("size", "storage", "modified"),
                                 selectmode="extended", style="Files.Treeview")
        for col, label, width, anchor in (("#0", "名称", 260, "w"), ("size", "大小", 100, "e"),
                                          ("storage", "存储类型", 120, "center"),
                                          ("modified", "最后修改时间", 182, "center")):
            self.tree.heading(col, text=label, anchor=anchor)
            self.tree.column(col, width=width, minwidth=width, stretch=col == "#0", anchor=anchor)
        vertical = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=lambda *v: scroll_when_needed(vertical, *v),
                            xscrollcommand=lambda *v: scroll_when_needed(horizontal, *v))
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.tag_configure("folder", foreground="#1556cc")
        self.tree.tag_configure("alternate", background="#f8faff")
        self.tree.bind("<<TreeviewSelect>>", self.update_buttons)
        self.tree.bind("<Double-1>", self.open_selected)
        self.tree.bind("<Return>", self.open_selected)
        self.tree.bind("<BackSpace>", lambda event: self.go_up())
        self.tree.bind("<Control-c>", lambda event: self.copy_selected())
        self.tree.bind("<Control-d>", lambda event: self.download_selected())
        self.tree.bind("<Control-a>", self.select_all)
        self.tree.bind("<Delete>", lambda event: self.delete_selected())

    def refresh_if_needed(self):
        if not self.dirty or not self.winfo_ismapped():
            return
        # 上传完成不能打断确认、选中、输入关键词或暂停搜索等操作。
        if (self.confirming or self.tree.selection() or self.query or self.keyword.get()
                or self.deleting or self.downloading):
            self.refresh.configure(text="刷新 •")
        elif not self.busy:
            self.reload()

    def selected_items(self):
        return {row: self.entries[row].key for row in self.tree.selection() if row in self.entries}

    def selected_files(self):
        return {row: key for row, key in self.selected_items().items() if not key.endswith("/")}

    def select_all(self, event=None):
        if not self.busy:
            self.tree.selection_set([row for row, item in self.entries.items() if not item.is_folder])
        return "break"

    def toggle_all(self):
        if len(self.selected_files()) == self.file_count:
            self.tree.selection_set(())
        else:
            self.select_all()

    @property
    def file_count(self):
        return len(self.entries) - self.folder_count

    def update_buttons(self, event=None):
        selected = self.selected_items()
        folders = sum(key.endswith("/") for key in selected.values())
        count = len(selected) - folders
        total = self.file_count
        self.count.configure(text=f"已选 {len(selected)} 项", foreground=ui.BLUE if selected else ui.MUTED)
        self.select_button.configure(text="取消全选" if count and count == total else "全选文件",
                                     state="normal" if total and not self.busy else "disabled")
        label = "删除文件夹" if folders else "删除文件"
        self.delete.configure(text="批量删除" if len(selected) > 1 else label,
                              state="normal" if selected and not self.busy else "disabled")
        self.download.configure(text="批量下载" if count > 1 else "下载文件")
        active = not self.busy and count
        for button in (self.copy, self.download):
            button.configure(state="normal" if active else "disabled")
        self.folder.configure(state="disabled" if self.busy else "readonly")
        self.include.configure(state="disabled" if self.busy or self.query else "normal")
        # 搜索总会包含子目录，清除后恢复原来的浏览选项。
        self.include.state(["selected" if self.query or self.recursive.get() else "!selected"])
        self.search_button.configure(text="停止" if self.searching else "搜索",
                                     state="normal" if self.searching or not self.busy else "disabled")
        for button in (self.keyword, self.clear_button, self.refresh):
            button.configure(state="disabled" if self.busy else "normal")
        at_root = self.path.get() == self.folder.get() + "/"
        self.up.configure(state="disabled" if self.busy or at_root else "normal")
        self.more.configure(state="normal" if self.marker and not self.busy else "disabled")
        for widget, visible in ((self.more, self.marker), (self.details, self.last_download),
                                (self.shortcuts, not self.marker and not self.last_download)):
            if visible and not self.downloading:
                if not widget.winfo_manager():
                    widget.pack(side="right", before=self.feedback, padx=(8, 0))
            else:
                widget.pack_forget()

    def open_root(self):
        self.path.set(self.folder.get() + "/")
        self.clear_search()

    def open_selected(self, event):
        if self.busy:
            return
        if event.type == tk.EventType.ButtonPress:
            item = self.entries.get(self.tree.identify_row(event.y))
        else:
            rows = self.tree.selection()
            item = self.entries.get(rows[0]) if len(rows) == 1 else None
        if item and item.is_folder:
            self.path.set(item.key)
            self.clear_search()
        return "break"

    def go_up(self):
        path = self.path.get()
        if not self.busy and path != self.folder.get() + "/":
            self.path.set(path[:-1].rpartition("/")[0] + "/")
            self.clear_search()

    def search(self):
        if self.searching:
            self.searching = False
            self.set_status("正在停止搜索…")
            self.update_buttons()
        elif not self.busy:
            self.query = self.keyword.get().strip()
            self.reload()

    def clear_search(self):
        if not self.busy:
            self.keyword.delete(0, "end")
            self.query = ""
            self.reload()

    def reload(self):
        if self.busy or self.confirming:
            return
        self.dirty = False
        self.refresh.configure(text="刷新")
        self.tree.delete(*self.tree.get_children())
        self.tree.yview_moveto(0)
        self.tree.xview_moveto(0)
        self.tree.column("#0", minwidth=260, width=260)
        heading = f"相对路径（搜索 “{self.query}”）" if self.query else (
            "相对路径" if self.recursive.get() else "名称")
        self.tree.heading("#0", text=heading)
        self.entries.clear()
        self.folder_count = 0
        self.marker = ""
        self.seen_markers.clear()
        self.address.xview_moveto(1)
        self.load_more()

    def load_more(self):
        if self.busy:
            return
        if self.query:
            self.searching = True
            self.set_status(f"正在搜索子文件夹，已找到 {len(self.entries)} 个文件…", ui.BLUE)
            self.start(self.service.search_files, self.path.get(), self.query, self.marker)
        else:
            self.set_status("正在读取文件列表…", ui.BLUE)
            self.start(self.service.list_folder, self.path.get(), self.recursive.get(), self.marker)

    def add_page(self, page):
        entries, next_marker = page
        if next_marker and next_marker in self.seen_markers:
            raise PaginationError("分页标记重复")
        prefix = self.path.get()
        name_width = self.tree.column("#0", "minwidth")
        for item in entries:
            name = item.key[len(prefix):]
            name_width = max(name_width, self.name_font.measure(name) + 58)
            tags = ("alternate",) if len(self.entries) % 2 else ()
            if item.is_folder:
                self.folder_count += 1
                row = self.tree.insert("", "end", text=name, image=self.folder_icon,
                                       tags=tags + ("folder",), values=("—", "—", "—"))
            else:
                modified = format_modified(item.last_modified)
                row = self.tree.insert("", "end", text=name, image=self.file_icon, tags=tags,
                                       values=(format_size(item.size), item.storage_class, modified))
            self.entries[row] = item
        self.marker = next_marker
        if next_marker:
            self.seen_markers.add(next_marker)
        self.tree.column("#0", minwidth=name_width, width=name_width)
        self.set_status(self.summary())

    def summary(self):
        if self.query:
            info = f"找到 {len(self.entries)} 个文件" if self.entries else "未找到匹配文件"
            return info + ("，搜索未完成" if self.marker else "")
        if not self.entries and not self.marker:
            return "此目录下没有文件"
        info = f"{self.folder_count} 个文件夹，{self.file_count} 个文件"
        return info + ("，还有更多" if self.marker else "")

    def copy_selected(self):
        files = self.selected_files()
        if not self.busy and files:
            try:
                urls = [self.service.file_url(key) for key in files.values()]
                self.clipboard_clear()
                self.clipboard_append("\n".join(urls))
                self.set_status(f"已复制 {len(urls)} 个访问地址", ui.BLUE)
            except Exception as exc:
                self.set_status("复制失败，请检查链接配置和剪贴板。", ui.RED)
                log_error("copy", exc)
        return "break"

    def download_selected(self):
        files = self.selected_files()
        if self.busy or self.confirming or not files:
            return
        options = {}
        if self.last_download:
            options["initialdir"] = str(self.last_download.directory)
        self.confirming = True
        try:
            directory = filedialog.askdirectory(parent=self, title="选择下载保存目录",
                                                mustexist=True, **options)
        finally:
            self.confirming = False
        if not directory:
            return
        if self.busy or files != self.selected_files():
            self.set_status("选择已变化，请重新选择要下载的文件。", ui.RED)
            return
        batch = DownloadBatch((self.entries[row] for row in files), directory)
        self.downloading = batch
        self.cancel_button.configure(state="normal", text="取消下载")
        self.transfer.pack(side="bottom", fill="x", before=self.tree.master, pady=(10, 0))
        self.show_progress()
        self.start(batch.run, self.service)

    def show_progress(self):
        batch = self.downloading
        index, done, size = batch.progress
        count = len(batch.entries)
        name = batch.entries[index].key[len(self.path.get()):]
        known = isinstance(size, int) and size > 0
        fraction = min(1, done / size) if known else 0
        percent = min(99, int(100 * (index + fraction) / count))
        volume = format_size(done)
        if known:
            volume += f" / {format_size(size)}  ({int(fraction * 100)}%)"
        self.progress.configure(value=percent)
        self.transfer_label.configure(text=f"总进度 {percent}%      当前文件  {volume}")
        state = "正在取消" if batch.cancel.is_set() else "正在下载"
        self.set_status(f"{state}  {index + 1}/{count}    {name}", ui.BLUE)

    def cancel_download(self):
        if self.downloading:
            self.downloading.cancel.set()
            self.cancel_button.configure(state="disabled", text="正在取消")
            self.show_progress()

    def finish_download(self, batch):
        self.last_download = batch
        incomplete = {r.key for r in batch.records if not r.saved}
        incomplete.update(entry.key for entry in batch.entries[len(batch.records):])
        self.progress.configure(value=100 * len(batch.records) / len(batch.entries))
        if incomplete:
            self.tree.selection_set([row for row, item in self.entries.items() if item.key in incomplete])
        self.set_status(batch.summary(), ui.RED if incomplete else ui.BLUE)

    def delete_selected(self):
        items = self.selected_items()
        if self.busy or self.confirming or not items:
            return
        if any(key.endswith("/") for key in items.values()):
            self.preparing_delete = items
            self.set_status("正在统计所选文件夹及子目录中的文件…", ui.BLUE)
            self.start(self.service.prepare_delete, tuple(items.values()))
        else:
            self.confirm_delete(items)

    def confirm_delete(self, items, plan=None):
        if items != self.selected_items():
            self.set_status("选择已变化，未执行删除。请重新核对。", ui.RED)
            return
        keys = list(items.values())
        self.confirming = True
        try:
            if plan is not None:
                file_count = sum(not key.endswith("/") for group in plan.values() for key in group)
                confirmed = DeleteDialog(self, keys, file_count=file_count).result
            elif len(keys) == 1:
                prompt = f"确定从 OSS 删除以下文件吗？\n\n{keys[0]}\n\n此操作无法在本工具中撤销。"
                confirmed = messagebox.askyesno("确认删除文件", prompt, icon="warning", default="no", parent=self)
            else:
                confirmed = DeleteDialog(self, keys).result
        finally:
            self.confirming = False
        if not confirmed:
            self.set_status("已取消删除 · " + self.summary())
            return
        if self.busy or self.selected_items() != items:
            self.set_status("选择已变化，未执行删除。请重新核对。", ui.RED)
            return
        self.deleting = items
        if plan is not None:
            self.set_status(f"正在递归删除所选目录和文件，共 {file_count} 个文件…", ui.RED)
            self.start(self.service.delete_prepared, plan)
        else:
            self.set_status(f"正在删除 {len(keys)} 个文件…", ui.RED)
            self.start(self.service.delete_files, keys)

    def finish_delete(self, items, deleted):
        removed = [row for row, key in items.items() if key in deleted]
        remaining = [row for row, key in items.items() if key not in deleted]
        has_folders = any(key.endswith("/") for key in items.values())
        if removed:
            self.tree.delete(*removed)
            for row in removed:
                if self.entries.pop(row).is_folder:
                    self.folder_count -= 1
        self.tree.selection_set(remaining)
        if remaining:
            self.tree.see(remaining[0])
            if has_folders:
                self.set_status(f"{len(remaining)} 项未完全确认，部分内容可能已删除，请刷新核对。", ui.RED)
            else:
                self.set_status(f"已删除 {len(removed)} 个，{len(remaining)} 个未确认，请刷新核对。", ui.RED)
        else:
            unit = "项" if has_folders else "个文件"
            self.set_status(f"已删除 {len(removed)} {unit} · " + self.summary(), ui.BLUE)

    def start(self, operation, *args):
        self.busy = True
        self.update_buttons()
        results = self.results

        def worker():
            try:
                result = operation(*args)
                results.put((result, None))
            except DeletePlanError as exc:
                results.put((None, DeletePlanError(str(exc))))
            except PaginationError as exc:
                log_error("list", exc)
                results.put((None, PaginationError))
            except Exception as exc:
                log_error("browser", exc)
                code = getattr(exc, "status", None)
                results.put((None, f"（HTTP {code}）" if isinstance(code, int) and code > 0 else ""))

        try:
            threading.Thread(target=worker, daemon=True).start()
        except (RuntimeError, OSError, MemoryError) as exc:
            self.busy = self.searching = False
            self.preparing_delete = None
            self.deleting = None
            self.downloading = None
            self.transfer.pack_forget()
            self.update_buttons()
            self.set_status("后台任务启动失败，请稍后重试。", ui.RED)
            log_error("browser_start", exc)
            return
        self.after(60, self.poll)

    def poll(self):
        try:
            result, error = self.results.get_nowait()
        except queue.Empty:
            self.after(60, self.poll)
            if self.downloading:
                self.show_progress()
            return
        preparing = self.preparing_delete
        deleting = self.deleting
        downloading = self.downloading
        self.busy = False
        self.preparing_delete = None
        self.deleting = None
        self.downloading = None
        try:
            if isinstance(error, DeletePlanError):
                self.set_status(f"未执行删除。{error}", ui.RED)
            elif preparing:
                if error is PaginationError:
                    self.set_status("子目录分页异常，未执行删除。请刷新后重试。", ui.RED)
                elif error is not None:
                    self.set_status(f"读取子目录失败{error}，未执行删除。请检查网络和 OSS 权限。", ui.RED)
                else:
                    self.confirm_delete(preparing, result)
            elif error is PaginationError:
                raise PaginationError("无效的分页标记")
            elif error is not None:
                if downloading:
                    self.set_status("下载中断，请检查保存目录。", ui.RED)
                elif deleting:
                    self.set_status(f"删除失败或结果未确认{error}，请刷新核对。", ui.RED)
                else:
                    self.set_status(f"读取列表失败{error}，请检查网络和 OSS 权限。", ui.RED)
            elif deleting:
                self.finish_delete(deleting, result)
            elif downloading:
                self.finish_download(result)
            else:
                self.add_page(result)
                if self.searching and self.marker:
                    self.load_more()
                else:
                    self.refresh_if_needed()
        except PaginationError:
            self.marker = ""
            self.set_status("分页标记异常，已停止加载。请刷新后重试。", ui.RED)
        except Exception as exc:
            self.marker = ""
            self.set_status("显示结果失败，请刷新核对。", ui.RED)
            log_error("browser_poll", exc)
        finally:
            if downloading:
                self.transfer.pack_forget()
            if not self.busy:
                self.searching = False
                self.update_buttons()
