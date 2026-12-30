"""模拟 OSS 和上传消息，检查 Tk 界面异常恢复及交错操作。"""
import gc
from pathlib import Path
import time
import tkinter as tk
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from config import validate_config
from main import UploadApp
from uploader import UploadResult, UploadService


def page(*keys, marker=""):
    objects = [SimpleNamespace(key=key, size=1, last_modified=1720000000, storage_class="Standard")
               for key in keys]
    return SimpleNamespace(prefix_list=[], object_list=objects,
                           is_truncated=bool(marker), next_marker=marker)


class GuiRecoveryTests(unittest.TestCase):
    def setUp(self):
        gc.collect()  # 在主线程中回收旧窗口引用。
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.callbacks = self.enterContext(patch.object(self.root, "report_callback_exception"))
        self.addCleanup(self.callbacks.assert_not_called)
        # 上传队列手动驱动，文件管理页保留其独立的真实 after 回调。
        self.enterContext(patch.object(self.root, "after"))
        for target in ("main.log_error", "file_browser.log_error", "tkinter.messagebox.showerror",
                       "tkinter.messagebox.showwarning", "tkinter.messagebox.showinfo"):
            self.enterContext(patch(target))
        fixture = Path(__file__).parent / "fixtures" / "config.toml"
        cfg = validate_config(tomllib.loads(fixture.read_text(encoding="utf-8")))
        self.bucket = Mock()
        self.bucket.list_objects.return_value = page("images/test.png")
        with patch("main.UploadService", return_value=UploadService(cfg, self.bucket)):
            self.app = UploadApp(self.root, cfg)
        self.app.username.set(cfg["login"]["username"])
        self.app.password.set(cfg["login"]["password"])
        self.app.login()
        self.b = self.app.browser
        # 允许上传完成时走可见页面的自动刷新逻辑，不将测试窗口显示在桌面上。
        self.enterContext(patch.object(self.b, "winfo_ismapped", return_value=True))

    def wait(self):
        deadline = time.monotonic() + 3
        while self.b.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.root.update()
        self.assertFalse(self.b.busy)
        self.assertTrue(self.b.refresh.instate(["!disabled"]))

    def finish_upload(self):
        result = UploadResult("images/new.png", "https://example.com/new.png", None)
        self.app.total_files = 1
        self.app.events.put(("result", ("new.png", True, result)))
        self.app.events.put(("done", None))
        self.app.poll()

    def test_upload_thread_start_failure_keeps_previous_results(self):
        self.finish_upload()
        self.wait()
        previous = self.app.output.get("1.0", "end")
        with patch("main.filedialog.askopenfilenames", return_value=("fake.png",)), \
                patch("threading.Thread.start", side_effect=RuntimeError("cannot start thread")):
            self.app.upload_button.invoke()
        self.assertFalse(self.app.busy)
        self.assertTrue(self.app.upload_button.instate(["!disabled"]))
        self.assertTrue(self.app.folder.instate(["readonly", "!disabled"]))
        self.assertTrue(self.app.copy_button.instate(["!disabled"]))
        self.assertEqual(self.app.output.get("1.0", "end"), previous)
        self.assertIn("失败", self.app.status.get())
        self.bucket.put_object_from_file.assert_not_called()

    def test_list_thread_start_failure_can_retry(self):
        b = self.b
        b.keyword.insert(0, "test")
        with patch("threading.Thread.start", side_effect=OSError("resource unavailable")):
            b.search_button.invoke()
        self.assertFalse(b.busy)
        self.assertFalse(b.searching)
        self.assertTrue(b.refresh.instate(["!disabled"]))
        self.assertIn("失败", b.status.get())
        self.bucket.list_objects.assert_not_called()
        b.refresh.invoke()
        self.wait()
        self.assertEqual(b.file_count, 1)

    def test_delete_thread_start_failure_releases_close_guard(self):
        b = self.b
        b.reload()
        self.wait()
        b.select_all()
        self.root.update()
        with patch("file_browser.messagebox.askyesno", return_value=True), \
                patch("threading.Thread.start", side_effect=RuntimeError("cannot start thread")):
            b.delete.invoke()
        self.assertFalse(b.busy)
        self.assertFalse(b.deleting)
        self.assertTrue(b.delete.instate(["!disabled"]))
        self.assertIn("失败", b.status.get())
        self.bucket.delete_object.assert_not_called()
        with patch.object(self.root, "destroy") as destroy:
            self.app.close()
            destroy.assert_called_once()

    def test_invalid_time_does_not_skip_remaining_rows(self):
        data = page("images/old.png", "images/current.png")
        data.object_list[0].last_modified = 10 ** 18
        self.bucket.list_objects.return_value = data
        self.b.reload()
        self.wait()
        first, second = self.b.tree.get_children()
        self.assertEqual(self.b.tree.set(first, "modified"), "—")
        self.assertRegex(self.b.tree.set(second, "modified"), r"^\d{4}-\d\d-\d\d ")

    def test_rendering_error_allows_manual_refresh(self):
        b = self.b
        with patch.object(b.tree, "insert", side_effect=tk.TclError("invalid row")):
            b.reload()
            self.wait()
        self.assertIn("失败", b.status.get())
        b.refresh.invoke()
        self.wait()
        self.assertEqual(b.file_count, 1)

    def test_marker_cycle_stops_without_duplicate_rows_and_refresh_resets_history(self):
        b = self.b
        self.bucket.list_objects.side_effect = [
            page("images/a.png", marker="a"), page("images/b.png", marker="b"),
            page("images/a.png", marker="a"),
            page("images/a.png", marker="a"), page("images/b.png"),
        ]
        b.keyword.insert(0, ".png")
        b.search_button.invoke()
        self.wait()
        self.assertEqual(self.bucket.list_objects.call_count, 3)
        self.assertFalse(b.searching)
        self.assertTrue(b.more.instate(["disabled"]))
        self.assertIn("分页", b.status.get())
        self.assertEqual(b.file_count, 2)
        b.refresh.invoke()
        self.wait()
        self.assertEqual(self.bucket.list_objects.call_count, 5)
        self.assertEqual(b.file_count, 2)

    def test_refresh_uses_edited_query_and_empty_input_restores_browsing(self):
        b = self.b
        self.bucket.list_objects.return_value = page("images/old.png", "images/new.png")
        b.keyword.insert(0, "old")
        b.search_button.invoke()
        self.wait()
        b.keyword.delete(0, "end")
        b.keyword.insert(0, "new")
        b.refresh.invoke()
        self.wait()
        self.assertEqual([item.key for item in b.entries.values()], ["images/new.png"])
        b.keyword.delete(0, "end")
        b.refresh.invoke()
        self.wait()
        self.assertEqual(self.bucket.list_objects.call_args.kwargs["delimiter"], "/")
        self.assertEqual(b.file_count, 2)

    def test_upload_during_delete_confirmation_preserves_targets(self):
        b = self.b
        keys = ["images/a.png", "images/b.png"]
        self.bucket.list_objects.return_value = page(*keys)
        self.bucket.batch_delete_objects.return_value = SimpleNamespace(status=200, deleted_keys=keys)
        b.reload()
        self.wait()
        b.select_all()
        self.root.update()

        def confirm(parent, targets):
            self.finish_upload()
            return SimpleNamespace(result=True)

        with patch("file_browser.DeleteDialog", side_effect=confirm) as dialog:
            b.delete.invoke()
            self.wait()
        dialog.assert_called_once_with(b, keys)
        self.bucket.batch_delete_objects.assert_called_once_with(keys)
        self.bucket.list_objects.assert_called_once()
        self.assertEqual(b.file_count, 0)

    def test_second_delete_response_interrupted_keeps_only_unconfirmed_file(self):
        b = self.b
        keys = [f"images/{i:04}.png" for i in range(1001)]
        self.bucket.list_objects.side_effect = [page(*keys[:1000], marker="more"), page(keys[-1])]
        self.bucket.batch_delete_objects.side_effect = [
            SimpleNamespace(status=200, deleted_keys=keys[:1000]),
            ConnectionResetError("response interrupted"),
        ]
        b.keyword.insert(0, ".png")
        b.search_button.invoke()
        self.wait()
        b.select_all()
        self.root.update()
        with patch("file_browser.DeleteDialog") as dialog:
            dialog.return_value.result = True
            b.delete.invoke()
            self.wait()
        self.assertEqual(self.bucket.batch_delete_objects.call_count, 2)
        self.assertEqual(b.file_count, 1)
        self.assertEqual(list(b.selected_files().values()), keys[-1:])
        self.assertIn("已删除 1000 个", b.status.get())
        self.assertIn("1 个未确认", b.status.get())

    def test_stopped_search_stays_paused_after_upload_until_user_continues(self):
        b = self.b
        self.bucket.list_objects.side_effect = [
            page("images/a.png", marker="next"), page("images/b.png")
        ]
        b.keyword.insert(0, ".png")
        b.search_button.invoke()
        b.search_button.invoke()
        self.finish_upload()
        self.wait()
        self.bucket.list_objects.assert_called_once()
        self.assertTrue(b.more.instate(["!disabled"]))
        b.more.invoke()
        self.wait()
        self.assertEqual(self.bucket.list_objects.call_args.kwargs["marker"], "next")
        self.assertEqual(b.file_count, 2)
