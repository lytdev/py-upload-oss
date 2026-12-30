"""用真实压缩包和模拟 OSS 验证资源发布，测试不会向线上写入数据。"""
from datetime import datetime
import gc
from io import BytesIO
from pathlib import Path
import stat
import tarfile
import tempfile
import tkinter as tk
import tomllib
import unittest
from unittest.mock import Mock, patch
import zipfile

import oss2

from config import validate_config
from main import UploadApp
from uploader import UploadNameError, UploadService
from web_package import PackageError, extract_package


class WebPackageTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("tempfile.tempdir", str(self.directory)))
        self.enterContext(patch("uploader.datetime")).now.return_value = datetime(2026, 2, 1)
        self.archive = self.directory / "网页.ZIP"
        cfg = Path(__file__).parent / "fixtures" / "config.toml"
        self.config = validate_config(tomllib.loads(cfg.read_text(encoding="utf-8")))
        self.config["oss"].update(link_mode="public", public_base_url="https://cdn.example.com/files/")
        self.bucket = Mock()
        self.bucket.list_objects.return_value = Mock(object_list=[], prefix_list=[])
        self.bucket.put_object.return_value.status = 200
        self.service = UploadService(self.config, self.bucket)
        self.uploaded = {}
        self.bucket.put_object_from_file.side_effect = self.save
        self.assets = {
            "index.html": b'<script src="./js/main.js"></script>',
            "js/main.js": b"console.log('ok');",
            "css/a.css": b"body{}",
            "images/deep/图 片.png": b"\x89PNG",
            "nested/index.html": b"subpage",
            "empty.bin": b"",
        }
        self.write_zip(self.assets)

    def write_zip(self, assets):
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in assets.items():
                z.writestr(name, data)

    def save(self, key, path, headers):
        self.uploaded[key] = (Path(path).read_bytes(), headers)
        return Mock(status=200)

    def assert_clean(self):
        self.assertFalse(list(self.directory.glob("oss-web-*")))
        self.assertTrue(self.archive.is_file())

    def test_preserves_paths_content_and_index_last(self):
        progress = Mock()
        result = self.service.upload(self.archive, "images", progress=progress)
        prefix = result.object_key.removesuffix("index.html")
        self.assertTrue(prefix.startswith("images/2026/02/"))
        name = prefix.split("/")[3]
        self.assertRegex(name, r"^[a-z0-9]{12}$")
        self.assertRegex(name, "[a-z]")
        self.assertRegex(name, "[0-9]")
        self.bucket.list_objects.assert_called_once_with(prefix=prefix, max_keys=1)
        self.bucket.put_object.assert_called_once_with(prefix, b"", headers={
            "Content-Type": "application/x-directory", "x-oss-forbid-overwrite": "true",
        })
        self.assertEqual(result.url, "https://cdn.example.com/files/" + prefix + "index.html")
        self.assertEqual(result.resource_count, len(self.assets))
        self.assertEqual(list(self.uploaded)[-1], result.object_key)
        self.assertEqual({key.removeprefix(prefix): v[0] for key, v in self.uploaded.items()}, self.assets)
        for name, mime in (("index.html", "text/html"), ("js/main.js", "application/javascript"),
                           ("css/a.css", "text/css"), ("images/deep/图 片.png", "image/png")):
            headers = self.uploaded[prefix + name][1]
            self.assertEqual(headers["Content-Type"], mime)
            self.assertEqual(headers["x-oss-forbid-overwrite"], "true")
        self.assertEqual(self.uploaded[result.object_key][1]["Content-Disposition"], "inline")
        self.assertEqual(progress.call_args.args, ("上传", len(self.assets), len(self.assets), "index.html"))
        self.assertNotEqual(self.service.upload(self.archive, "images").object_key, result.object_key)
        self.assert_clean()

    def test_existing_prefix_and_concurrent_reservation_retry_before_upload(self):
        empty = Mock(object_list=[], prefix_list=[])
        self.bucket.list_objects.side_effect = [Mock(object_list=[Mock()]), empty, empty]
        conflict = oss2.exceptions.ServerError(409, {}, b"", {"Code": "FileAlreadyExists"})
        self.bucket.put_object.side_effect = [conflict, Mock(status=200)]
        names = ["abc123abc123", "def456def456", "ghi789ghi789"]
        with patch.object(self.service, "_new_name", side_effect=names), \
                patch("uploader.extract_package", wraps=extract_package) as extract:
            result = self.service.upload(self.archive, "images")
        extract.assert_called_once()
        prefixes = [f"images/2026/02/{name}/" for name in names]
        self.assertEqual([c.args[0] for c in self.bucket.put_object.call_args_list], prefixes[1:])
        self.assertEqual(result.object_key, prefixes[-1] + "index.html")
        self.assertEqual(set(self.uploaded), {prefixes[-1] + key for key in self.assets})
        self.assert_clean()

    def test_no_free_prefix_cleans_temp_and_does_not_upload(self):
        self.bucket.list_objects.return_value.object_list = [Mock()]
        with self.assertRaises(UploadNameError):
            self.service.upload(self.archive, "images")
        self.assertEqual(self.bucket.list_objects.call_count, 6)
        self.bucket.put_object.assert_not_called()
        self.bucket.put_object_from_file.assert_not_called()
        self.assert_clean()

    def test_only_exact_root_index_is_accepted(self):
        for name in ("dist/index.html", "Index.html", "index.htm", "index.html/", "index.html.txt"):
            with self.subTest(entry=name):
                self.write_zip({name: b""})
                with self.assertRaisesRegex(PackageError, "压缩包格式不正确.*index.html"):
                    self.service.upload(self.archive, "images")
                self.assert_clean()
        self.bucket.list_objects.assert_not_called()
        self.bucket.put_object.assert_not_called()
        self.bucket.put_object_from_file.assert_not_called()

    def test_reject_unsafe_entries_and_duplicate_before_upload(self):
        link = zipfile.ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ("../outside", "/absolute", "C:\\escape.txt", "nested/../../outside",
                     "./index.html", "index.html/other", link):
            with self.subTest(entry=name):
                self.write_zip({"index.html": b"ok", name: b"data"})
                with self.assertRaises(PackageError):
                    self.service.upload(self.archive, "images")
                self.assert_clean()
        self.bucket.put_object_from_file.assert_not_called()

    def test_bad_zip_and_extraction_limits(self):
        with patch("web_package.MAX_BYTES", 2), self.assertRaises(PackageError):
            self.service.upload(self.archive, "images")
        with patch("web_package.MAX_ENTRIES", 1), self.assertRaises(PackageError):
            self.service.upload(self.archive, "images")
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("index.html", b"entry")
            z.writestr("last.txt", b"original data")
        self.archive.write_bytes(self.archive.read_bytes().replace(b"original data", b"modified data"))
        with self.assertRaises(PackageError):
            self.service.upload(self.archive, "images")
        self.archive.write_bytes(b"not a zip")
        with self.assertRaises(PackageError):
            self.service.upload(self.archive, "images")
        self.bucket.put_object_from_file.assert_not_called()
        self.assert_clean()

    def test_network_failure_cleans_temp_without_publishing_index(self):
        self.bucket.put_object_from_file.side_effect = [Mock(status=200), ConnectionError("secret")]
        with self.assertRaises(PackageError) as error:
            self.service.upload(self.archive, "images")
        self.assertNotIn("secret", str(error.exception))
        self.assertIn("images/2026/02/", str(error.exception))
        for call in self.bucket.put_object_from_file.call_args_list:
            self.assertFalse(call.args[0].endswith("/index.html"))
            self.assertFalse(Path(call.args[1]).exists())
        self.assert_clean()

    def test_tar_gz_relative_root_and_signed_mode(self):
        archive = self.directory / "app.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name, data in self.assets.items():
                item = tarfile.TarInfo("./" + name)
                item.size = len(data)
                tar.addfile(item, BytesIO(data))
        self.config["oss"]["link_mode"] = "private"
        self.bucket.sign_url.return_value = "https://example.com/signed"
        result = self.service.upload(archive, "images")
        self.assertTrue(result.object_key.endswith("/index.html"))
        self.assertEqual(len(self.uploaded), len(self.assets))
        self.bucket.sign_url.assert_called_once_with("GET", result.object_key, 3600, slash_safe=True)
        self.assert_clean()

    def test_original_zip_can_still_be_uploaded(self):
        result = self.service.upload(self.archive, "images", publish_archives=False)
        self.assertRegex(result.object_key, r"/[a-z0-9]{12}\.ZIP$")
        self.bucket.list_objects.assert_not_called()
        self.assertEqual(self.uploaded[result.object_key][0], self.archive.read_bytes())
        self.assertEqual(result.resource_count, 0)

    def test_mixed_batch_reports_invalid_package_and_copies_only_successes(self):
        gc.collect()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.enterContext(patch.object(root, "after"))
        with patch("main.UploadService", return_value=self.service):
            app = UploadApp(root, self.config)
        app.username.set(self.config["login"]["username"])
        app.password.set(self.config["login"]["password"])
        app.login()
        bad = self.directory / "bad.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("site/index.html", b"wrong")
        text = self.directory / "file.txt"
        text.write_bytes(b"hello")
        paths = tuple(map(str, [bad, self.archive, text]))
        with patch("main.filedialog.askopenfilenames", return_value=paths), patch("main.threading.Thread"):
            app.select_file()
        self.assertTrue(app.publish_toggle.instate(["disabled"]))
        app.worker(paths, "images")
        with patch("main.messagebox.showwarning") as warn:
            app.process_events()
        warn.assert_called_once()
        self.assertIn("压缩包格式不正确", warn.call_args.args[1])
        self.assertEqual(app.failed_files, 1)
        self.assertTrue(app.publish_toggle.instate(["!disabled"]))
        self.assertEqual(len(app.upload_urls), 2)
        self.assertTrue(app.upload_urls[0].endswith("/index.html"))
        self.assertTrue(app.upload_urls[1].endswith(".txt"))
        for url in app.upload_urls:
            self.assertIn(url, app.output.get("1.0", "end"))
        with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as copy, \
                patch("main.messagebox.showinfo"):
            app.copy_button.invoke()
        copy.assert_called_once_with("\n".join(app.upload_urls))
        self.assert_clean()
