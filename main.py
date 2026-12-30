"""桌面程序入口及中文 GUI：配置加载、登录、批量上传和 OSS 文件管理。

线程约定：所有 Tk 控件操作均在主线程执行。后台线程执行 OSS 请求并向
线程安全队列写入结果，主线程通过 after 定期读取，避免网络请求阻塞界面。
"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import ui
from app_errors import install_error_handler, log_error
from config import ConfigError, app_directory, authenticate, load_config, read_key
from file_browser import FileBrowser
from uploader import UploadNameError, UploadService
from web_package import PackageError, is_archive

def resource_path(relative_path):
    """获取内置资源路径：exe 使用解包目录，源码使用脚本目录，不依赖工作目录。"""
    base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, relative_path)

class UploadApp:
    """管理登录、上传、文件管理页，以及批量上传任务的界面状态与消息传递。"""
    def __init__(self, root, config):
        """绑定 Tk 根窗口和已解密配置，初始化客户端并显示登录页。

        root 由入口函数创建；config 已通过配置校验。events 中的消息
        为 (事件类型, 数据)，区分开始文件、文件结果和批次结束。
        busy 用于禁止重复上传，并在任务完成前阻止正常关闭窗口。
        """
        self.root = root
        self.config = config
        self.service = UploadService(config)
        self.browser = None
        self.events = queue.Queue()
        self.busy = False
        self.upload_urls = []
        self.package_error = None
        self.package_labels = {}
        self.total_files = 0
        self.finished_files = 0
        self.failed_files = 0
        favicon_icon_path = resource_path("favicon.ico")
        # 图标属于装饰资源，缺失或损坏时保留系统默认图标，不阻断登录和上传。
        try:
            root.iconbitmap(favicon_icon_path)
        except tk.TclError:
            pass
        root.title("OSS 文件管理工具 @刘元涛 lytdev@163.com")
        ui.setup(root)
        root.geometry("792x456")
        root.minsize(680, 406)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.show_login()
        root.after(100, self.poll)

    def clear(self):
        """销毁根窗口中的页面控件，保留根窗口及其事件循环以便切换页面。"""
        for child in self.root.winfo_children():
            child.destroy()

    def show_login(self):
        """创建账号密码表单、错误提示和登录按钮，并绑定回车提交。

        StringVar 保存输入值；密码输入框使用星号遮蔽显示。表单只负责
        收集输入，实际账号校验交给 login 方法和配置模块。
        """
        panel = tk.Frame(self.root, background="#194bd0")
        panel.place(x=0, y=0, relheight=1, relwidth=.46)
        tk.Label(panel, background="#194bd0", image=ui.illustration(panel, 300, dark=True)).place(
            relx=.5, rely=.42, anchor="center")
        tk.Label(panel, text="OSS 文件助手", font=(ui.FAMILY, 20, "bold"),
                 fg=ui.WHITE, bg="#194bd0").place(relx=.5, rely=.76, anchor="center")
        tk.Label(panel, text="批量上传   ·   文件管理", font=ui.BODY,
                 fg="#d4e6ff", bg="#194bd0").place(relx=.5, rely=.85, anchor="center")
        right = ttk.Frame(self.root)
        right.place(relx=.46, y=0, relheight=1, relwidth=.54)
        frame = ttk.Frame(right)
        frame.place(relx=.5, rely=.5, anchor="center", relwidth=.72)
        ttk.Label(frame, text="账号登录", font=(ui.FAMILY, 17, "bold")).pack(anchor="w", pady=(0, 20))
        self.username = tk.StringVar()
        self.password = tk.StringVar()
        for row, (label, variable) in enumerate((("用户名", self.username), ("密码", self.password)), 1):
            ttk.Label(frame, text=label).pack(anchor="w", pady=(10, 5))
            entry = ttk.Entry(frame, textvariable=variable, font=ui.BODY, show="●" if row == 2 else "")
            entry.pack(fill="x")
            if row == 1:
                entry.focus_set()
        self.login_message = ttk.Label(frame, foreground=ui.RED, font=ui.SMALL)
        self.login_message.pack(anchor="w", pady=7)
        ui.button(frame, "登  录", self.login, style="Primary.TButton", padding=10).pack(fill="x")
        self.root.bind("<Return>", lambda event: self.login())

    def login(self):
        """校验账号密码；成功切换上传页，失败留在登录页显示统一提示。

        两种结果都会清空密码输入。成功时解绑回车事件，避免切换页面后
        仍触发针对已销毁登录控件的操作。
        """
        if authenticate(self.config, self.username.get(), self.password.get()):
            self.password.set("")
            self.root.unbind("<Return>")
            self.clear()
            self.root.geometry("1024x660")
            self.root.minsize(760, 510)
            header = ttk.Frame(self.root, padding=(22, 0), height=64)
            header.pack(fill="x")
            header.pack_propagate(False)
            ttk.Label(header, image=ui.icon(header, "logo", size=34),
                      text=" OSS 文件助手", compound="left", font=(ui.FAMILY, 13, "bold")).pack(
                          side="left", padx=(0, 35))
            ttk.Label(header, text=" " + self.username.get(), image=ui.icon(header, "user"),
                      compound="left", foreground=ui.MUTED).pack(side="right")
            tk.Frame(self.root, bg=ui.LINE, height=1).pack(fill="x")
            self.tabs = ttk.Notebook(self.root, style="Main.TNotebook")
            self.tabs.pack(fill="both", expand=True)
            self.show_upload()
            self.browser = FileBrowser(self.tabs, self.service)
            self.tabs.add(self.browser, text="文件管理")
            self.build_navigation(header)
        else:
            self.password.set("")
            self.login_message.configure(text="用户名或密码错误")

    def build_navigation(self, header):
        """页签和标题共用顶栏，保留 Notebook 的页面切换与延迟加载行为。"""
        nav = []
        for index, glyph in enumerate(("upload", "files")):
            cell = ttk.Frame(header)
            cell.pack(side="left", fill="y", padx=6)
            bar = tk.Frame(cell, height=3)
            bar.pack(side="bottom", fill="x")
            tab = tk.Button(cell, text=" " + self.tabs.tab(index, "text"), font=ui.BOLD,
                            command=lambda i=index: self.tabs.select(i), compound="left",
                            bg=ui.WHITE, activebackground=ui.SOFT, activeforeground=ui.BLUE,
                            relief="flat", bd=0, highlightthickness=0, padx=13, cursor="hand2")
            tab.pack(fill="both", expand=True)
            nav.append((glyph, tab, bar))

        def highlight(event=None):
            for index, (glyph, tab, bar) in enumerate(nav):
                current = index == self.tabs.index("current")
                color = ui.BLUE if current else ui.MUTED
                tab.configure(fg=color, image=ui.icon(header, glyph, color, 20))
                bar.configure(bg=ui.BLUE if current else ui.WHITE)

        self.tabs.enable_traversal()
        self.tabs.bind("<<NotebookTabChanged>>", highlight)
        highlight()

    def show_upload(self):
        """创建上传页：配置文件夹下拉框、选择按钮、状态和只读结果框。

        下拉框禁止手工输入，默认选中第一个文件夹。进度条按已处理文件数
        占总文件数的比例显示，成功和失败均计入已处理数，不代表字节百分比。
        """
        page = ttk.Frame(self.tabs, style="Page.TFrame", padding=(22, 18))
        self.tabs.add(page, text="上传文件")
        frame = ttk.Frame(page, style="Card.TFrame", padding=(22, 18))
        frame.pack(fill="x")
        title = ttk.Frame(frame)
        title.pack(fill="x", pady=(0, 16))
        ttk.Label(title, text="批量上传", style="Title.TLabel").pack(side="left")
        ttk.Label(title, text="文件按上传年月自动归档", style="Muted.TLabel").pack(side="left", padx=16)
        toolbar = ttk.Frame(frame)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="目标文件夹").pack(side="left")
        self.folder = ttk.Combobox(toolbar, font=ui.BODY, state="readonly", values=self.config["upload"]["folders"])
        self.folder.current(0)
        self.folder.pack(side="left", fill="x", expand=True, padx=14)
        self.upload_button = ui.button(toolbar, "选择文件并上传", self.select_file, "upload", "Primary.TButton")
        self.upload_button.pack(side="right")
        options = ttk.Frame(frame)
        options.pack(fill="x", pady=(10, 0))
        self.publish_archives = tk.BooleanVar(self.root, value=True)
        self.publish_toggle = ttk.Checkbutton(options, text="自动解压并发布网页压缩包",
                                              variable=self.publish_archives)
        self.publish_toggle.pack(side="left")
        ttk.Label(options, text="支持 ZIP、TAR 系列，根目录须有 index.html",
                  style="Muted.TLabel").pack(side="left", padx=12)
        self.status = tk.StringVar(value="等待选择文件")
        progress_info = ttk.Frame(frame)
        progress_info.pack(fill="x", pady=(10, 8))
        self.percent = ttk.Label(progress_info, text="0%", foreground=ui.BLUE, font=ui.BOLD)
        self.percent.pack(side="right")
        self.progress_text = ttk.Label(progress_info, textvariable=self.status, style="Muted.TLabel")
        self.progress_text.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(frame, mode="determinate", maximum=1, value=0)
        self.progress.pack(fill="x")

        results = ttk.Frame(page, style="Card.TFrame", padding=(22, 16))
        results.pack(fill="both", expand=True, pady=(16, 0))
        actions = ttk.Frame(results)
        actions.pack(fill="x", pady=(0, 12))
        ttk.Label(actions, text="上传结果", style="Title.TLabel").pack(side="left")
        self.copy_button = ui.button(actions, "复制全部链接", self.copy_link, "copy", state="disabled")
        self.copy_button.pack(side="right")
        tk.Frame(results, bg=ui.LINE, height=1).pack(fill="x")
        body = ttk.Frame(results)
        body.pack(fill="both", expand=True)
        self.output = tk.Text(body, wrap="word", height=3, width=10, state="disabled", font=ui.BODY,
                              borderwidth=0, highlightthickness=0, pady=12, spacing1=3,
                              foreground=ui.INK, background=ui.WHITE, selectbackground=ui.BLUE)
        self.output.pack(side="left", fill="both", expand=True)
        self.scroll = ttk.Scrollbar(body, command=self.output.yview)
        self.output.configure(yscrollcommand=self.scroll.set)
        self.empty = ttk.Frame(body)
        self.empty.place(relx=.5, rely=.5, anchor="center")
        art = ttk.Label(self.empty)
        art.pack()
        body.bind("<Configure>", lambda e: art.configure(
            image=ui.illustration(art, 118 if e.height > 170 else 44) if e.height > 105 else ""))
        ttk.Label(self.empty, text="暂无上传记录", font=ui.BOLD).pack(pady=(8, 4))
        ttk.Label(self.empty, text="上传完成后，可在这里查看和复制访问地址", style="Muted.TLabel").pack()

    def append(self, text):
        """在结果框末尾追加一条消息并滚动到底部，仅允许主线程调用。

        临时解除只读以写入，写完立即恢复，防止用户误修改上传记录。
        """
        self.output.configure(state="normal")
        try:
            self.output.insert("end", text + "\n\n")
            self.output.see("end")
        finally:
            self.output.configure(state="disabled")

    def copy_link(self):
        """复制本批次全部成功上传的完整链接，每行一个地址，仅在主线程操作系统剪贴板。

        直接使用上传结果中的 URL，不从文本框提取，避免复制说明文字或旧记录。
        公共模式复制公共访问链接，私有模式保留完整签名参数。
        """
        if not self.upload_urls:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(self.upload_urls))
        except tk.TclError:
            messagebox.showerror("复制失败", "无法写入剪贴板，请重试或在文本框中手动复制链接。", parent=self.root)
            return
        messagebox.showinfo("复制成功", f"已复制 {len(self.upload_urls)} 个访问链接。", parent=self.root)

    def select_file(self):
        """多选文件后启动一个批次；取消选择保留原结果，新批次清空旧结果。

        文件路径和目标前缀在主线程中获取，后台逐个上传。整个批次完成前
        锁定上传和复制按钮，避免重复提交或误复制不完整的链接集合。
        """
        if self.busy:
            return
        paths = filedialog.askopenfilenames(parent=self.root, title="选择要上传的文件（支持多选）")
        if not paths:
            return
        folder = self.folder.get()
        args = (tuple(paths), folder)
        if not self.publish_archives.get():
            args += (False,)
        # 启动失败时保留上个批次。Tk 下一轮事件循环才会处理队列中的结果。
        try:
            threading.Thread(target=self.worker, args=args, daemon=True).start()
        except (RuntimeError, OSError, MemoryError) as exc:
            self.status.set("上传任务启动失败，尚未上传文件。请稍后重试。")
            self.progress_text.configure(foreground=ui.RED)
            log_error("upload_start", exc)
            return
        self.busy = True
        self.upload_urls = []
        self.package_error = None
        self.package_labels.clear()
        self.total_files = len(paths)
        self.finished_files = 0
        self.failed_files = 0
        self.upload_button.configure(state="disabled")
        self.publish_toggle.configure(state="disabled")
        self.folder.configure(state="disabled")
        self.copy_button.configure(state="disabled")
        self.empty.place_forget()
        self.scroll.pack(side="right", fill="y")
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")
        self.progress.configure(maximum=self.total_files, value=0)
        self.update_progress()

    def update_progress(self, current_file="", complete=False, fraction=0):
        """刷新文件数量进度，分别显示总数、已处理、成功、失败和当前文件。"""
        successful = len(self.upload_urls)
        prefix = "批次完成" if complete else "正在上传"
        text = (f"{prefix}     已处理 {self.finished_files}/{self.total_files} 个"
                f"     成功 {successful} 个     失败 {self.failed_files} 个")
        if current_file:
            text += f"\n当前文件：{current_file}"
        self.status.set(text)
        processed = self.finished_files + fraction
        self.percent.configure(text=f"{int(processed * 100 / max(1, self.total_files))}%")
        self.progress_text.configure(foreground=ui.RED if self.failed_files else ui.MUTED)
        self.progress.configure(value=processed)

    def worker(self, paths, folder, publish_archives=True):
        """后台按选择顺序上传全部文件，单个失败不影响其余文件。

        每个文件产生开始与结果事件，最后发送批次结束事件；所有控件和
        进度计数由主线程更新。错误提示不包含 SDK 异常中的凭证或签名。
        """
        last_update = 0

        def progress(stage, number, total, resource):
            nonlocal last_update
            now = time.monotonic()
            if number <= 1 or number == total or now - last_update >= .1:
                self.events.put(("package_progress", (stage, number, total, resource)))
                last_update = now

        try:
            for path in paths:
                name = os.path.basename(path)
                self.events.put(("started", name))
                try:
                    if is_archive(path):
                        result = self.service.upload(path, folder, publish_archives=publish_archives,
                                                     progress=progress)
                    else:
                        result = self.service.upload(path, folder)
                    self.events.put(("result", (name, True, result)))
                except PackageError as exc:
                    self.events.put(("result", (name, False, PackageError(str(exc)))))
                except UploadNameError as exc:
                    self.events.put(("result", (name, False, str(exc))))
                except Exception as exc:
                    code = getattr(exc, "status", None)
                    message = "上传或链接生成失败，请检查网络、OSS 权限和配置。"
                    if isinstance(code, int) and code > 0:
                        message += f" HTTP 状态：{code}。"
                    self.events.put(("result", (name, False, message)))
        except Exception as exc:
            log_error("upload", exc)
        finally:
            self.events.put(("done", None))

    def poll(self):
        """主线程处理批量上传事件，批次结束后才恢复按钮并汇总全部链接。

        每轮最多处理 100 条消息，防止大量小文件使事件处理长时间占用界面。
        失败文件记录原因但不产生链接；复制内容只包含本批次成功结果。
        """
        try:
            self.process_events()
        finally:
            self.root.after(100, self.poll)

    def process_events(self):
        for _ in range(100):
            try:
                event, data = self.events.get_nowait()
            except queue.Empty:
                break
            if event == "started":
                self.update_progress(data)
            elif event == "package_progress":
                stage, number, total, resource = data
                label = f"{stage} {number}/{total}" if total else f"{stage}压缩包"
                fraction = 0
                if total:
                    # 每包在批次中占一个文件的进度，解压占 10%，上传占 90%。
                    part = (number - 1) / total
                    fraction = .1 * part if stage == "解压" else .1 + .9 * part
                self.update_progress(f"{label}    {resource}", fraction=fraction)
            elif event == "result":
                name, success, result = data
                self.finished_files += 1
                if success:
                    if result.resource_count:
                        self.package_labels[len(self.upload_urls)] = (
                            f"网页入口  {name}（共 {result.resource_count} 个文件）\n")
                    self.upload_urls.append(result.url)
                else:
                    self.failed_files += 1
                    if isinstance(result, PackageError) and self.package_error is None:
                        self.package_error = str(result)
                    self.append(f"失败文件：{name}\n{result}")
                self.update_progress()
            elif event == "done":
                self.busy = False
                self.upload_button.configure(state="normal")
                self.publish_toggle.configure(state="normal")
                self.folder.configure(state="readonly")
                self.update_progress(complete=True)
                if self.finished_files < self.total_files:
                    self.status.set(f"上传中断，已处理 {self.finished_files}/{self.total_files} 个文件，请核对结果。")
                    self.progress_text.configure(foreground=ui.RED)
                if self.upload_urls:
                    self.copy_button.configure(state="normal")
                    mode = self.config["oss"].get("link_mode", "private")
                    note = ("公共访问链接" if mode == "public" else
                            f"签名访问链接（有效期 {self.config['oss'].get('link_expire_seconds', 3600)} 秒）")
                    links = [self.package_labels.get(i, "") + url for i, url in enumerate(self.upload_urls)]
                    self.append(f"上传成功 {len(links)} 项，{note}：\n" + "\n".join(links))
                    if self.package_labels and mode == "private":
                        self.append("入口签名仅适用于 index.html，页面引用的子资源也需要具备读取权限。")
                    if self.failed_files:
                        self.output.yview_moveto(0)
                    self.browser.dirty = True
                    self.browser.refresh_if_needed()
                else:
                    self.append("本批次没有成功上传的文件，请检查失败原因后重试。")
                if self.package_error:
                    messagebox.showwarning("网页压缩包发布失败", self.package_error, parent=self.root)

    def close(self):
        """处理窗口关闭事件：上传中提示等待，空闲时销毁根窗口退出。

        当前没有实现取消上传；阻止正常关闭可避免用户误中断正在传输的文件。
        """
        if self.busy:
            messagebox.showinfo("正在上传", "请等待本次上传结束后关闭程序。", parent=self.root)
            return
        if self.browser and self.browser.deleting:
            messagebox.showinfo("正在删除", "请等待文件删除结束后关闭程序。", parent=self.root)
            return
        if self.browser and self.browser.downloading:
            messagebox.showinfo("正在下载", "请等待下载完成，或在文件管理页取消下载后再关闭。", parent=self.root)
            return
        self.root.destroy()


def main():
    """启动应用：先隐藏窗口加载配置，初始化成功后显示界面并进入事件循环。

    配置错误展示明确提示，其他初始化异常使用通用提示；失败时销毁隐藏
    窗口并返回，避免出现无内容的窗口或把底层敏感异常直接展示给用户。
    """
    root = tk.Tk()
    root.withdraw()
    install_error_handler(root)
    try:
        config = load_config(app_directory() / "config.toml", read_key())
        UploadApp(root, config)
    except ConfigError as exc:
        messagebox.showerror("配置错误", str(exc), parent=root)
        root.destroy()
        return
    except Exception as exc:
        log_error("startup", exc)
        messagebox.showerror("启动失败", "无法初始化上传工具，请检查配置和依赖。", parent=root)
        root.destroy()
        return
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
