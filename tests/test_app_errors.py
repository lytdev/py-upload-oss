"""错误提示和脱敏日志的离线测试。"""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app_errors import install_error_handler, log_error
from uploader import UploadService


class ErrorHandlerTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": directory}))
        self.log = Path(directory) / "OssUploader" / "errors.log"
        self.root = SimpleNamespace()
        install_error_handler(self.root)

    def test_log_keeps_only_application_locations_and_exception_type(self):
        service = UploadService({"oss": {}, "upload": {"folders": ["allowed"]}}, bucket=object())
        try:
            service.file_url("confidential/file.txt")
        except ValueError as exc:
            exc.args = ("secret https://example.org/?Signature=token",)
            path = log_error("confidential/file.txt", exc)
        self.assertEqual(path, self.log)
        record = self.log.read_text(encoding="utf-8")
        self.assertRegex(record, r"application ValueError uploader\.py:\d+")
        for private in ("secret", "Signature", "confidential", "file.txt", "test_app_errors", str(Path.cwd())):
            self.assertNotIn(private, record)

    def test_rotation_keeps_only_latest_backup(self):
        with patch("app_errors._MAX_BYTES", 64):
            for context in ("login", "upload", "search"):
                self.assertEqual(log_error(context, RuntimeError()), self.log)
        self.assertIn("search", self.log.read_text(encoding="utf-8"))
        backup = self.log.with_suffix(".log.1")
        self.assertIn("upload", backup.read_text(encoding="utf-8"))
        self.assertEqual(set(self.log.parent.iterdir()), {self.log, backup})

    def test_callback_reports_without_revealing_exception(self):
        with patch("app_errors.messagebox.showerror") as show:
            self.root.report_callback_exception(RuntimeError, RuntimeError("secret"), None)
            show.assert_called_once()
            self.assertIn(str(self.log), show.call_args.args[1])
            self.assertNotIn("secret", show.call_args.args[1])
        self.assertIn("gui RuntimeError", self.log.read_text(encoding="utf-8"))

    def test_dialog_and_log_failures_are_nonfatal(self):
        self.log.parent.touch()  # 同名普通文件使创建日志目录失败。
        with patch("app_errors.messagebox.showerror") as show:
            show.side_effect = [RuntimeError("no window"), None]
            for _ in range(2):
                self.root.report_callback_exception(ValueError, ValueError(), None)
            self.assertEqual(show.call_count, 2)
            self.assertNotIn("日志", show.call_args.args[1])
