"""下载测试只使用临时目录和离线 OSS 响应。"""
import gc
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import oss2
from requests import Response

from file_browser import FileBrowser
from main import UploadApp
from uploader import FileEntry, UploadService


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bucket = Mock()
        self.service = UploadService({"oss": {}, "upload": {"folders": ["images"]}}, self.bucket)

    def test_sdk_writes_real_chunks_and_zero_length(self):
        bucket = oss2.Bucket(oss2.AnonymousAuth(), "https://oss.example.com", "test-bucket")
        self.service.bucket = bucket
        for payload in (b"abc" * 50000, b""):
            response = Response()
            response.status_code = 200
            response.headers["Content-Length"] = str(len(payload))
            response.raw = BytesIO(payload)
            progress = Mock()
            with patch.object(bucket.session, "do_request", return_value=oss2.http.Response(response)) as get:
                path = self.service.download_file("images/sub/测试 文件.bin", self.dest, progress)
            self.assertEqual(get.call_args.args[0].method, "GET")
            self.assertEqual(path.read_bytes(), payload)
            if payload:
                self.assertGreater(progress.call_count, 1)
                self.assertEqual(progress.call_args.args, (len(payload), len(payload)))
        self.assertEqual(path.name, "测试 文件 (1).bin")

    def test_only_configured_files_and_safe_local_names(self):
        for key in ("outside/a", "images2/a", "images/../a", "images/folder/"):
            with self.assertRaises(ValueError):
                self.service.download_file(key, self.dest)
        self.bucket.get_object_to_file.assert_not_called()
        self.bucket.get_object_to_file.return_value = SimpleNamespace(status=200, content_length=0)
        for key, expected in (("images/con.txt", "_con.txt"), ("images/a:b?.jpg ", "a_b_.jpg"),
                              ("images/sub/..\\escape.txt", ".._escape.txt")):
            self.assertEqual(self.service.download_file(key, self.dest), self.dest / expected)

    def test_incomplete_or_failed_response_never_publishes_file(self):
        for status, length in ((206, 0), (200, 42), (500, 0)):
            self.bucket.get_object_to_file.return_value = SimpleNamespace(status=status, content_length=length)
            with self.assertRaises(RuntimeError):
                self.service.download_file("images/file.bin", self.dest)
            self.assertEqual(list(self.dest.iterdir()), [])


class DownloadGuiTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        errors = self.enterContext(patch.object(self.root, "report_callback_exception"))
        self.addCleanup(errors.assert_not_called)
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.choose = self.enterContext(patch("file_browser.filedialog.askdirectory", return_value=str(self.dest)))
        self.enterContext(patch("downloads.log_error"))
        self.bucket = Mock()
        service = UploadService({"oss": {}, "upload": {"folders": ["images"]}}, self.bucket)
        self.b = FileBrowser(self.root, service)
        self.b.add_page(([FileEntry("images/sub/"), FileEntry("images/a/test.txt", 8, "Standard", 1),
                          FileEntry("images/b/test.txt", 8, "Standard", 1)], ""))
        self.rows = self.b.tree.get_children()
        self.b.tree.selection_set(self.rows)
        self.root.update()

    def wait(self, ready=None):
        ready = ready or (lambda: not self.b.busy)
        deadline = time.monotonic() + 3
        while not ready() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.root.update()
        self.assertTrue(ready())

    def test_cancel_directory_and_folder_only_make_no_requests(self):
        self.choose.return_value = ""
        self.b.download.invoke()
        self.b.tree.selection_set(self.rows[0])
        self.root.update()
        self.assertTrue(self.b.download.instate(["disabled"]))
        self.b.download_selected()
        self.choose.assert_called_once()
        self.bucket.get_object_to_file.assert_not_called()
        self.assertFalse(self.b.busy)

    def test_multiple_files_same_name_no_overwrite(self):
        (self.dest / "test.txt").write_bytes(b"original")

        def transfer(key, filename, progress_callback):
            Path(filename).write_bytes(key.encode())
            progress_callback(len(key), len(key))
            return SimpleNamespace(status=200, content_length=len(key))

        self.bucket.get_object_to_file.side_effect = transfer
        self.assertEqual(self.b.download.cget("text"), "批量下载")
        self.b.download.invoke()
        self.wait()
        self.choose.assert_called_once()
        self.assertEqual(self.bucket.get_object_to_file.call_count, 2)
        self.assertEqual((self.dest / "test.txt").read_bytes(), b"original")
        self.assertEqual((self.dest / "test (1).txt").read_bytes(), b"images/a/test.txt")
        self.assertEqual((self.dest / "test (2).txt").read_bytes(), b"images/b/test.txt")
        self.assertEqual(float(self.b.progress["value"]), 100)
        self.assertIn("成功 2", self.b.status.get())
        self.assertTrue(self.b.details.winfo_manager())

    def test_failure_continues_and_selects_only_failed_file(self):
        def transfer(key, filename, progress_callback):
            Path(filename).write_bytes(b"data")
            if key.startswith("images/a/"):
                raise ConnectionError("private-data")
            return SimpleNamespace(status=200, content_length=4)

        self.bucket.get_object_to_file.side_effect = transfer
        self.b.download.invoke()
        self.wait()
        self.assertEqual(self.b.tree.selection(), (self.rows[1],))
        self.assertIn("失败 1", self.b.status.get())
        self.assertNotIn("private-data", self.b.last_download.records[0].error)
        self.assertEqual(list(self.dest.iterdir()), [self.dest / "test.txt"])

    def test_single_progress_cancel_and_close_guard(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def transfer(key, filename, progress_callback):
            Path(filename).write_bytes(b"half")
            progress_callback(4, 8)
            release.wait(3)
            progress_callback(8, 8)
            return SimpleNamespace(status=200, content_length=8)

        self.bucket.get_object_to_file.side_effect = transfer
        self.b.tree.selection_set(self.rows[2])
        self.root.update()
        self.assertEqual(self.b.download.cget("text"), "下载文件")
        self.b.download.invoke()
        self.wait(lambda: float(self.b.progress["value"]) == 50)
        self.assertTrue(self.b.delete.instate(["disabled"]))
        self.assertIn("b/test.txt", self.b.status.get())
        with patch("main.messagebox.showinfo") as info:
            UploadApp.close(SimpleNamespace(busy=False, browser=self.b, root=self.root))
            info.assert_called_once()
        self.b.cancel_button.invoke()
        release.set()
        self.wait()
        self.assertFalse(self.b.downloading)
        self.assertTrue(self.b.download.instate(["!disabled"]))
        self.assertIn("已取消", self.b.status.get())
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_thread_start_failure_releases_browser(self):
        with patch("file_browser.log_error"), patch("threading.Thread.start", side_effect=RuntimeError()):
            self.b.download.invoke()
        self.assertFalse(self.b.busy)
        self.assertIsNone(self.b.downloading)
        self.assertFalse(self.b.transfer.winfo_manager())
        self.assertTrue(self.b.download.instate(["!disabled"]))
        self.bucket.get_object_to_file.assert_not_called()

    def test_cancel_mid_batch_keeps_completed_and_skips_remaining(self):
        b = self.b
        b.add_page(([FileEntry("images/last.txt", 8, "Standard", 1)], ""))
        b.select_all()
        self.root.update()
        release = threading.Event()
        self.addCleanup(release.set)

        def transfer(key, filename, progress_callback):
            Path(filename).write_bytes(b"data")
            if key == "images/b/test.txt":
                progress_callback(4, 8)
                release.wait(3)
            return SimpleNamespace(status=200, content_length=4)

        self.bucket.get_object_to_file.side_effect = transfer
        b.download.invoke()
        self.wait(lambda: "2/3" in b.status.get())
        self.assertEqual(float(b.progress["value"]), 50)
        b.cancel_button.invoke()
        release.set()
        self.wait()
        self.assertEqual(self.bucket.get_object_to_file.call_count, 2)
        self.assertEqual(list(self.dest.iterdir()), [self.dest / "test.txt"])
        self.assertEqual(list(b.selected_files().values()), ["images/b/test.txt", "images/last.txt"])
