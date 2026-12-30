"""Tk 回调的兜底提示和本地诊断日志，不保存异常正文或请求参数。"""
from datetime import datetime
import os
from pathlib import Path
import threading
from tkinter import messagebox
import traceback


_CONTEXTS = {
    "startup", "gui", "login", "config", "upload", "upload_start", "upload_poll",
    "browser", "browser_start", "browser_poll", "list", "search", "delete", "copy", "download",
}
_MODULES = {"main.py", "file_browser.py", "config.py", "uploader.py", "app_errors.py", "ui.py",
            "downloads.py", "web_package.py"}
_MAX_BYTES = 256 * 1024
_LOCK = threading.Lock()


def log_error(context, exc):
    """仅写入固定上下文、异常类型和应用代码位置，失败时返回 None。"""
    try:
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        path = base / "OssUploader" / "errors.log"
        if context not in _CONTEXTS:
            context = "application"
        # 不格式化整个 traceback，避免记录源码、绝对路径、局部变量和签名链接。
        locations = []
        for frame, line in traceback.walk_tb(exc.__traceback__):
            source = Path(frame.f_code.co_filename).name
            if source in _MODULES:
                locations.append(f"{source}:{line}")
        kind = type(exc).__name__
        if not kind.isidentifier() or len(kind) > 80:
            kind = "Exception"
        record = f"{datetime.now():%Y-%m-%d %H:%M:%S} {context} {kind} {' '.join(locations[-8:])}\n"
        data = record.encode("utf-8")
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size + len(data) > _MAX_BYTES:
                path.replace(path.with_suffix(".log.1"))
            with path.open("ab") as stream:
                stream.write(data)
        return path
    except Exception:
        return None


def install_error_handler(root):
    """将 Tk 未捕获的回调异常转为可见提示，避免弹窗嵌套。"""
    showing = False

    def report(exc_type, exc, tb):
        nonlocal showing
        if showing:
            return
        showing = True
        try:
            path = log_error("gui", exc)
            text = "界面处理遇到异常。若刚刚上传或删除了文件，请刷新列表核对结果后再试。"
            if path:
                text += f"\n\n诊断日志保存在 {path}"
            messagebox.showerror("操作异常", text, parent=root)
        except Exception:
            # 窗口已销毁或系统无法再创建对话框时，避免触发第二次回调异常。
            pass
        finally:
            showing = False

    root.report_callback_exception = report
