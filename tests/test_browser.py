"""用模拟 Bucket 验证目录边界、分页、链接和删除，不访问真实 OSS。"""
import gc
from pathlib import Path
import time
import tkinter as tk
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import oss2

from config import validate_config
from file_browser import DeleteDialog, FileBrowser
from uploader import DeletePlanError, FileEntry, PaginationError, UploadService


def make_service():
    fixture = Path(__file__).parent / "fixtures" / "config.toml"
    data = validate_config(tomllib.loads(fixture.read_text(encoding="utf-8")))
    data["upload"]["folders"] = ["images", "team/docs"]
    data["oss"]["public_base_url"] = "https://cdn.example.com/files/"
    return UploadService(data, Mock())


def page(*keys, folders=(), marker=""):
    objects = [SimpleNamespace(key=k, size=0, storage_class="Standard", last_modified=1720000000)
               for k in keys]
    return SimpleNamespace(object_list=objects, prefix_list=folders, next_marker=marker,
                           is_truncated=bool(marker))


class BrowserServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.bucket = self.service.bucket

    def test_folder_listing_and_markers(self):
        self.bucket.list_objects.return_value = page("images/", "images/zero.txt", "images-old/file",
                                                     folders=["images/2026/"], marker="next")
        entries, marker = self.service.list_folder("images/")
        self.bucket.list_objects.assert_called_once_with(prefix="images/", delimiter="/", marker="", max_keys=1000)
        self.assertEqual(marker, "next")
        self.assertEqual(entries, [FileEntry("images/2026/"), FileEntry("images/zero.txt", 0, "Standard", 1720000000)])

    def test_recursive_listing_and_encoded_public_url(self):
        key = "team/docs/a/b/图 #1+?.png"
        self.bucket.list_objects.return_value = page("team/docs/a/", key)
        entries, marker = self.service.list_folder("team/docs/", recursive=True, marker="last")
        self.assertEqual(marker, "")
        self.assertEqual([item.key for item in entries], [key])
        self.bucket.list_objects.assert_called_once_with(prefix="team/docs/", delimiter="", marker="last", max_keys=1000)
        self.assertEqual(self.service.file_url(key),
                         "https://cdn.example.com/files/team/docs/a/b/%E5%9B%BE%20%231%2B%3F.png")
        self.bucket.sign_url.assert_not_called()
        self.service.settings["public_base_url"] = ""
        self.service.file_url(key)
        self.bucket.sign_url.assert_called_once_with("GET", key, 3600, slash_safe=True)

    def test_reject_outside_prefixes_and_directory_deletion(self):
        for prefix in ("", "team/", "images-other/", "images/../", "images"):
            with self.assertRaises(ValueError):
                self.service.list_folder(prefix)
        for key in ("images", "images/", "team/docs/2026/", "images2/a", "images/../a", "other/a"):
            with self.assertRaises(ValueError):
                self.service.delete_file(key)
            with self.assertRaises(ValueError):
                self.service.file_url(key)
        self.bucket.list_objects.assert_not_called()
        self.bucket.delete_object.assert_not_called()

    def test_batch_validates_all_keys_before_any_request(self):
        for invalid in ("images/", "team/other/a", "images/../test", "images/file\r.txt"):
            with self.assertRaises(ValueError):
                self.service.delete_files(["images/a", invalid])
        self.bucket.batch_delete_objects.assert_not_called()
        self.bucket.delete_object.assert_not_called()

    def test_batch_chunks_and_keeps_only_confirmed_results(self):
        keys = [f"images/{i}" for i in range(1001)]
        self.bucket.batch_delete_objects.side_effect = [
            SimpleNamespace(status=200, deleted_keys=[keys[0], keys[13], "images/unselected"]),
            oss2.exceptions.RequestError(ConnectionError("offline")),
        ]
        deleted = self.service.delete_files(keys + [keys[0]])
        self.assertEqual(deleted, {keys[0], keys[13]})
        calls = self.bucket.batch_delete_objects.call_args_list
        self.assertEqual([call.args[0] for call in calls], [keys[:1000], keys[1000:]])

    def test_recursive_delete_paginates_and_includes_directory_markers(self):
        folder = "images/网页/"
        keys = [folder, folder + "empty/", folder + "nested/deep/zero.bin"]
        keys.extend(folder + f"nested/{i}.txt" for i in range(998))
        self.bucket.list_objects.side_effect = [page(*keys[:1000], marker="next"), page(*keys[1000:])]
        plan = self.service.prepare_delete([folder])
        self.assertEqual(plan, {folder: tuple(keys)})
        self.bucket.batch_delete_objects.assert_not_called()
        self.bucket.delete_object.assert_not_called()
        self.assertEqual([call.kwargs for call in self.bucket.list_objects.call_args_list], [
            dict(prefix=folder, delimiter="", marker=marker, max_keys=1000) for marker in ("", "next")])
        self.bucket.batch_delete_objects.side_effect = lambda batch: SimpleNamespace(status=200, deleted_keys=batch)
        self.assertEqual(self.service.delete_prepared(plan), {folder})
        self.assertEqual([c.args[0] for c in self.bucket.batch_delete_objects.call_args_list],
                         [keys[:1000], keys[1000:]])
        self.assertEqual(self.bucket.list_objects.call_count, 2)

    def test_protected_roots_and_invalid_targets_cancel_entire_selection(self):
        self.service.folders.append("images/teams/design")
        for invalid in ("images/", "images/teams/", "images/teams/design/", "images/../",
                        "images2/", "images/x\r/", "images/unnamed//", "team/docs/", ""):
            with self.subTest(target=invalid), self.assertRaises(ValueError):
                self.service.prepare_delete(["images/sub/", invalid])
        self.bucket.list_objects.assert_not_called()
        with self.assertRaises(DeletePlanError):
            self.service.delete_prepared({"images/sub/": ("images/sub-old/other",)})
        self.bucket.delete_object.assert_not_called()
        self.bucket.batch_delete_objects.assert_not_called()

    def test_incomplete_or_unscoped_directory_listing_aborts(self):
        for invalid in (page(), page("images/sub-old/evil.txt"), page("images/sub/../x"),
                        page("images/sub/a\nb"), page(folders=["images/sub/partial/"])):
            self.bucket.list_objects.return_value = invalid
            with self.assertRaises(ValueError):
                self.service.prepare_delete(["images/sub/"])
        self.bucket.list_objects.side_effect = [page(marker=m) for m in ("one", "two", "one")]
        with self.assertRaises(PaginationError):
            self.service.prepare_delete(["images/sub/"])
        self.bucket.delete_object.assert_not_called()
        self.bucket.batch_delete_objects.assert_not_called()


class BrowserGuiTests(unittest.TestCase):
    def setUp(self):
        # 在主线程回收上一个 Tk 实例的循环引用，避免后台线程析构 Tk 变量。
        gc.collect()
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        service = make_service()
        self.bucket = service.bucket
        self.browser = FileBrowser(self.root, service)

    def wait(self):
        deadline = time.monotonic() + 3
        while self.browser.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.browser.busy)
        self.root.update()

    def select(self, index=0):
        tree = self.browser.tree
        row = tree.get_children()[index]
        tree.selection_set(row)
        self.root.update()
        return row

    def test_directory_navigation_and_root_boundary(self):
        b = self.browser
        self.bucket.list_objects.side_effect = [page(folders=["images/2026/"]),
                                                page("images/2026/a.txt"), page(), page()]
        b.reload()
        self.wait()
        self.select()
        self.assertTrue(b.copy.instate(["disabled"]))
        self.assertTrue(b.download.instate(["disabled"]))
        self.assertTrue(b.delete.instate(["!disabled"]))
        self.assertEqual(b.delete.cget("text"), "删除文件夹")
        b.open_selected(SimpleNamespace(type=tk.EventType.KeyPress))
        self.wait()
        self.assertEqual(b.path.get(), "images/2026/")
        self.assertEqual(b.tree.item(self.select(), "text"), "a.txt")
        b.up.invoke()
        self.wait()
        self.assertEqual(b.path.get(), "images/")
        self.assertIn("没有文件", b.status.get())
        b.folder.current(1)
        b.open_root()
        self.wait()
        self.assertEqual(b.path.get(), "team/docs/")
        self.assertTrue(b.up.instate(["disabled"]))
        b.go_up()
        self.assertEqual(self.bucket.list_objects.call_count, 4)

    def test_recursive_pagination_retry_and_clipboard(self):
        b = self.browser
        error = ConnectionError("secret")
        error.status = 403
        self.bucket.list_objects.side_effect = [page("images/a/test.txt", marker="next"), error,
                                                page("images/b/test.txt")]
        b.include.invoke()
        self.wait()
        self.assertTrue(b.more.instate(["!disabled"]))
        b.more.invoke()
        self.wait()
        self.assertIn("403", b.status.get())
        self.assertNotIn("secret", b.status.get())
        b.more.invoke()
        self.wait()
        self.assertEqual(self.bucket.list_objects.call_args.kwargs["marker"], "next")
        self.assertEqual(self.bucket.list_objects.call_args.kwargs["delimiter"], "")
        self.assertEqual(len(b.entries), 2)
        self.assertTrue(b.more.instate(["disabled"]))
        self.assertEqual(b.tree.item(self.select(1), "text"), "b/test.txt")
        with patch.object(b, "clipboard_clear"), patch.object(b, "clipboard_append") as copy:
            b.copy.invoke()
            copy.assert_called_once_with("https://cdn.example.com/files/images/b/test.txt")

    def test_confirm_delete_failure_then_success(self):
        b = self.browser
        self.bucket.list_objects.return_value = page("images/a.txt", "images/b.txt")
        self.bucket.delete_object.side_effect = [SimpleNamespace(status=500), SimpleNamespace(status=204)]
        b.reload()
        self.wait()
        row = self.select()
        with patch("file_browser.messagebox.askyesno", side_effect=[False, True, True]) as confirm:
            b.delete.invoke()
            self.bucket.delete_object.assert_not_called()
            self.assertIn("images/a.txt", confirm.call_args.args[1])
            b.delete.invoke()
            self.wait()
            self.assertIn("删除失败", b.status.get())
            self.assertIn(row, b.entries)
            b.delete.invoke()
            self.assertTrue(b.delete.instate(["disabled"]))
            b.tree.selection_set(b.tree.get_children()[1])
            self.wait()
        self.bucket.delete_object.assert_called_with("images/a.txt")
        self.assertEqual([e.key for e in b.entries.values()], ["images/b.txt"])
        self.assertIn("已删除", b.status.get())

    def test_search_scans_past_empty_page_and_clear_restores_browsing(self):
        b = self.browser
        self.bucket.list_objects.side_effect = [
            page("images/other.pdf", marker="one"),
            page("images/2026/图A.PNG", "images/2026/b.png", marker="two"),
            page("images/sub/deep/图a.png", "images-else/图a.png"),
            page(folders=["images/sub/"]),
        ]
        b.keyword.insert(0, "图a.pNg")
        b.search_button.invoke()
        self.wait()
        self.assertEqual([b.tree.item(row, "text") for row in b.entries], ["2026/图A.PNG", "sub/deep/图a.png"])
        calls = self.bucket.list_objects.call_args_list
        self.assertEqual([call.kwargs["marker"] for call in calls], ["", "one", "two"])
        self.assertTrue(all(call.kwargs["delimiter"] == "" for call in calls))
        self.assertTrue(b.more.instate(["disabled"]))
        b.clear_button.invoke()
        self.wait()
        self.assertEqual(b.keyword.get(), "")
        self.assertEqual(self.bucket.list_objects.call_args.kwargs["delimiter"], "/")
        self.assertEqual([item.key for item in b.entries.values()], ["images/sub/"])

    def test_stop_and_continue_path_search(self):
        b = self.browser
        self.bucket.list_objects.side_effect = [
            page("images/first/a.jpg", marker="more"), page("images/sub/path/b.jpg"), page()
        ]
        b.keyword.insert(0, "sub/path")
        b.search_button.invoke()
        b.search_button.invoke()
        self.wait()
        self.assertEqual(self.bucket.list_objects.call_count, 1)
        self.assertIn("搜索未完成", b.status.get())
        b.more.invoke()
        self.wait()
        self.assertEqual(len(b.entries), 1)
        b.search_button.invoke()
        self.wait()
        self.assertIn("未找到匹配文件", b.status.get())
        self.assertTrue(b.delete.instate(["disabled"]))

    def test_select_all_copy_and_batch_delete_excludes_folders(self):
        b = self.browser
        keys = ["images/a.txt", "images/b.txt"]
        self.bucket.list_objects.return_value = page(*keys, folders=["images/sub/"])
        b.reload()
        self.wait()
        b.select_button.invoke()
        self.root.update()
        self.assertEqual(list(b.selected_files().values()), keys)
        self.assertEqual(len(b.tree.selection()), 2)
        self.assertIn("2", b.count.cget("text"))
        with patch.object(b, "clipboard_clear"), patch.object(b, "clipboard_append") as copy:
            b.copy.invoke()
            copy.assert_called_once_with("\n".join("https://cdn.example.com/files/" + k for k in keys))
        b.select_button.invoke()
        self.root.update()
        self.assertFalse(b.tree.selection())
        b.select_all()
        self.root.update()
        self.bucket.batch_delete_objects.return_value = SimpleNamespace(status=200, deleted_keys=keys)
        with patch("file_browser.DeleteDialog") as dialog:
            dialog.return_value.result = None
            b.delete.invoke()
            dialog.assert_called_once_with(b, keys)
            self.bucket.batch_delete_objects.assert_not_called()
            dialog.return_value.result = True
            b.delete.invoke()
            self.wait()
        self.bucket.batch_delete_objects.assert_called_once_with(keys)
        self.assertEqual([item.key for item in b.entries.values()], ["images/sub/"])
        self.assertIn("已删除 2 个", b.status.get())

    def test_folder_dialog_requires_exact_name_even_on_direct_submit(self):
        def interact(dialog):
            self.assertIs(dialog.initial_focus, dialog.entry)
            self.assertEqual(dialog.expected.get(), "游戏 Ab12")
            for wrong in ("", "游戏 ab12", " 游戏 Ab12", "游戏 Ab12 ", "游戏 Ab12/",
                          "images/parent/游戏 Ab12/", "游戏"):
                dialog.entry.delete(0, "end")
                dialog.entry.insert(0, wrong)
                self.assertTrue(dialog.confirm.instate(["disabled"]))
                dialog.ok()
                self.assertIsNone(dialog.result)
                self.assertTrue(dialog.winfo_exists())
            dialog.entry.delete(0, "end")
            dialog.entry.insert(0, "游戏 Ab12")
            self.assertTrue(dialog.confirm.instate(["!disabled"]))
            dialog.entry.insert("end", "x")
            self.assertTrue(dialog.confirm.instate(["disabled"]))
            dialog.entry.delete(len("游戏 Ab12"), "end")
            dialog.confirm.invoke()

        with patch.object(DeleteDialog, "wait_window", side_effect=interact):
            dialog = DeleteDialog(self.browser, ["images/parent/游戏 Ab12/"], file_count=1)
        self.assertTrue(dialog.result)

    def test_mixed_selection_requires_all_names_before_any_delete(self):
        b = self.browser
        folders = ["images/Site1/", "images/Site2/"]
        objects = [folders[0] + "sub/file", folders[1], "images/file.txt"]
        self.bucket.list_objects.side_effect = [page(objects[-1], folders=folders),
                                                page(objects[0]), page(objects[1]),
                                                page(objects[0]), page(objects[1])]
        self.bucket.batch_delete_objects.return_value = SimpleNamespace(status=200, deleted_keys=objects)
        b.reload()
        self.wait()
        b.tree.selection_set(b.tree.get_children())
        self.root.update()

        def enter_first(dialog):
            dialog.entry.insert(0, "Site1")
            dialog.confirm.invoke()
            self.assertIsNone(dialog.result)
            self.assertEqual(dialog.expected.get(), "Site2")
            self.assertEqual(dialog.entry.get(), "")
            self.assertTrue(dialog.confirm.instate(["disabled"]))
            self.bucket.batch_delete_objects.assert_not_called()
            self.bucket.delete_object.assert_not_called()

        def cancel_second(dialog):
            enter_first(dialog)
            dialog.entry.insert(0, "Site1")
            dialog.ok()
            self.assertIsNone(dialog.result)
            dialog.cancel()

        def complete(dialog):
            enter_first(dialog)
            dialog.entry.insert(0, "Site2")
            self.assertEqual(dialog.confirm.cget("text"), "确认递归删除")
            dialog.confirm.invoke()

        with patch.object(DeleteDialog, "wait_window", side_effect=cancel_second):
            b.delete.invoke()
            self.wait()
        self.assertIn("已取消", b.status.get())
        self.bucket.batch_delete_objects.assert_not_called()
        self.assertEqual(len(b.selected_items()), 3)
        with patch.object(DeleteDialog, "wait_window", side_effect=complete):
            b.delete.invoke()
            self.wait()
        self.bucket.batch_delete_objects.assert_called_once_with(objects)
        self.assertFalse(b.entries)

    def test_files_only_dialog_does_not_require_names(self):
        def interact(dialog):
            self.assertFalse(hasattr(dialog, "entry"))
            dialog.ok()

        with patch.object(DeleteDialog, "wait_window", side_effect=interact):
            dialog = DeleteDialog(self.browser, ["images/a.txt", "images/b.txt"])
        self.assertTrue(dialog.result)

    def test_recursive_delete_cancel_then_confirm_empty_directory(self):
        b = self.browser
        folder = "images/empty/"
        self.bucket.list_objects.side_effect = [page(folders=[folder, "images/empty-old/"]),
                                                page(folder), page(folder)]
        self.bucket.delete_object.return_value.status = 204
        b.reload()
        self.wait()
        self.select()
        with patch("file_browser.DeleteDialog") as dialog:
            dialog.return_value.result = None
            b.delete.invoke()
            self.wait()
            dialog.assert_called_once_with(b, [folder], file_count=0)
            self.bucket.delete_object.assert_not_called()
            self.assertEqual(b.folder_count, 2)
            dialog.return_value.result = True
            b.delete.invoke()
            self.wait()
        self.bucket.delete_object.assert_called_once_with(folder)
        self.assertEqual([e.key for e in b.entries.values()], ["images/empty-old/"])
        self.assertEqual(b.folder_count, 1)
        self.assertEqual(b.file_count, 0)
        self.assertIn("已删除", b.status.get())

    def test_mixed_delete_only_removes_fully_confirmed_rows(self):
        b = self.browser
        targets = ["images/a/", "images/b/", "images/file.txt"]
        objects = ["images/a/1", "images/a/d/2", "images/b/", "images/b/3", targets[-1]]
        self.bucket.list_objects.side_effect = [page(targets[-1], folders=targets[:2]),
                                                page(*objects[:2]), page(*objects[2:4])]
        self.bucket.batch_delete_objects.return_value = SimpleNamespace(status=200, deleted_keys=objects[1:])
        b.reload()
        self.wait()
        b.tree.selection_set(b.tree.get_children())
        self.root.update()
        self.assertEqual(b.delete.cget("text"), "批量删除")
        with patch("file_browser.DeleteDialog") as dialog:
            dialog.return_value.result = True
            b.delete.invoke()
            self.wait()
        dialog.assert_called_once_with(b, targets, file_count=4)
        self.bucket.batch_delete_objects.assert_called_once_with(objects)
        self.assertEqual([e.key for e in b.entries.values()], targets[:1])
        self.assertEqual(list(b.selected_items().values()), targets[:1])
        self.assertEqual(b.folder_count, 1)
        self.assertEqual(b.file_count, 0)
        self.assertIn("未完全确认", b.status.get())

    def test_recursive_scan_failure_never_offers_partial_delete(self):
        b = self.browser
        self.bucket.list_objects.side_effect = [page(folders=["images/a/"]),
                                                page("images/a/file", marker="more"), ConnectionError("private")]
        b.reload()
        self.wait()
        self.select()
        with patch("file_browser.DeleteDialog") as dialog, patch("file_browser.log_error"):
            b.delete.invoke()
            self.wait()
        dialog.assert_not_called()
        self.bucket.delete_object.assert_not_called()
        self.bucket.batch_delete_objects.assert_not_called()
        self.assertIn("未执行删除", b.status.get())
        self.assertNotIn("private", b.status.get())
        self.assertTrue(b.delete.instate(["!disabled"]))

    def test_selection_change_during_scan_aborts_recursive_delete(self):
        b = self.browser
        self.bucket.list_objects.side_effect = [page(folders=["images/a/", "images/b/"]), page("images/a/file")]
        b.reload()
        self.wait()
        self.select()
        with patch("file_browser.DeleteDialog") as dialog:
            b.delete.invoke()
            b.tree.selection_set(b.tree.get_children()[1])
            self.wait()
        dialog.assert_not_called()
        self.assertIn("选择已变化", b.status.get())
        self.bucket.delete_object.assert_not_called()
        self.bucket.batch_delete_objects.assert_not_called()

    def test_partial_delete_of_same_named_search_results(self):
        b = self.browser
        keys = ["images/a/file.txt", "images/b/file.txt", "images/c/file.txt"]
        self.bucket.list_objects.return_value = page(*keys)
        b.keyword.insert(0, "file.txt")
        b.search_button.invoke()
        self.wait()
        rows = list(b.entries)
        b.tree.selection_set(rows[:2])
        self.root.update()
        self.bucket.batch_delete_objects.return_value = SimpleNamespace(status=200, deleted_keys=keys[:1])
        with patch("file_browser.DeleteDialog") as dialog:
            dialog.return_value.result = True
            b.delete.invoke()
            self.assertTrue(b.delete.instate(["disabled"]))
            b.tree.selection_set(rows[2])
            self.wait()
        dialog.assert_called_once_with(b, keys[:2])
        self.bucket.batch_delete_objects.assert_called_once_with(keys[:2])
        self.assertEqual(list(b.entries), rows[1:])
        self.assertEqual(b.tree.selection(), (rows[1],))
        self.assertIn("1 个未确认", b.status.get())
