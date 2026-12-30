"""串行下载任务与下载记录。后台只发布进度快照，界面按自己的频率读取。"""
from dataclasses import dataclass
import os
from pathlib import Path
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import ui
from app_errors import log_error
from uploader import DownloadCancelled


@dataclass(frozen=True)
class DownloadRecord:
    key: str
    saved: Path | None
    error: str = ""


def failure_reason(exc):
    code = getattr(exc, "status", None)
    if code == 403:
        return "没有读取权限（403）"
    if code == 404:
        return "文件不存在（404）"
    if isinstance(code, int) and code > 0:
        return f"OSS 请求失败（HTTP {code}）"
    if isinstance(exc, PermissionError):
        return "没有本地写入权限"
    if isinstance(exc, FileNotFoundError):
        return "保存目录不存在"
    if isinstance(exc, OSError) and exc.errno == 28:
        return "本地磁盘空间不足"
    return "请检查网络、文件路径或磁盘空间"


class DownloadBatch:
    def __init__(self, entries, directory):
        self.entries = tuple(entries)
        self.directory = Path(directory)
        self.cancel = threading.Event()
        self.progress = (0, 0, self.entries[0].size)
        self.records = []

    def run(self, service):
        for index, entry in enumerate(self.entries):
            if self.cancel.is_set():
                break

            def report(consumed, total):
                # 单次赋值，避免高速下载时每个分块都产生一条待处理的界面消息。
                self.progress = (index, consumed, total if total is not None else entry.size)

            report(0, entry.size)
            try:
                path = service.download_file(entry.key, self.directory, report, self.cancel)
            except DownloadCancelled:
                break
            except Exception as exc:
                log_error("download", exc)
                self.records.append(DownloadRecord(entry.key, None, failure_reason(exc)))
            else:
                self.records.append(DownloadRecord(entry.key, path))
        return self

    def summary(self):
        success = sum(item.saved is not None for item in self.records)
        failed = len(self.records) - success
        pending = len(self.entries) - len(self.records)
        prefix = "已取消下载" if pending else "下载结束"
        text = f"{prefix}，成功 {success} 个，失败 {failed} 个"
        return text + (f"，未完成 {pending} 个" if pending else "")


class DownloadDetails(simpledialog.Dialog):
    """展示最新一次下载中的文件来源、实际本地名称和失败原因。"""
    def __init__(self, parent, batch):
        self.batch = batch
        super().__init__(parent, title="下载记录")

    def body(self, master):
        self.configure(background=ui.WHITE)
        master.configure(background=ui.WHITE, padx=14, pady=8)
        ttk.Label(master, text=self.batch.summary(), style="Title.TLabel").pack(anchor="w", pady=8)
        ttk.Label(master, text=f"保存目录  {self.batch.directory}", wraplength=560,
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 10))
        box = ttk.Frame(master)
        box.pack(fill="both", expand=True)
        rows = tk.Text(box, wrap="char", width=72, height=14, font=ui.BODY, padx=10, pady=8,
                       borderwidth=0, background="#f6f8fd", foreground=ui.INK)
        scroll = ttk.Scrollbar(box, command=rows.yview)
        rows.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        rows.pack(fill="both", expand=True)
        rows.tag_configure("error", foreground=ui.RED)
        rows.tag_configure("saved", foreground=ui.BLUE)
        for item in self.batch.records:
            rows.insert("end", item.key + "\n")
            if item.saved:
                rows.insert("end", f"已保存为  {item.saved.name}\n\n", "saved")
            else:
                rows.insert("end", f"下载失败  {item.error}\n\n", "error")
        for entry in self.batch.entries[len(self.batch.records):]:
            rows.insert("end", f"未完成  {entry.key}\n")
        rows.configure(state="disabled")

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(20, 0, 20, 16))
        buttons.pack(fill="x")
        ui.button(buttons, "关闭", self.cancel).pack(side="right")
        if os.name == "nt":
            ui.button(buttons, "打开保存目录", self.open_directory, "files",
                      "Primary.TButton").pack(side="right", padx=8)
        self.bind("<Escape>", self.cancel)

    def open_directory(self):
        try:
            if not self.batch.directory.is_dir():
                raise FileNotFoundError()
            os.startfile(self.batch.directory, "explore")
        except OSError:
            messagebox.showerror("打开失败", "请检查保存目录是否仍然存在。", parent=self)
