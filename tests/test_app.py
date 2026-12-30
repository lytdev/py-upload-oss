"""配置、上传服务和 GUI 的回归测试。

配置测试在临时目录读写，上传测试注入模拟 Bucket，GUI 测试使用隐藏的
真实 Tk 窗口并模拟文件选择及上传结果；整个测试过程不访问真实 OSS。
"""
import base64
from datetime import datetime
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

import oss2
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from config import ConfigError, authenticate, encrypt_config, load_config, validate_config
from uploader import UploadNameError, UploadService

EXAMPLE = Path(__file__).resolve().parent / "fixtures" / "config.toml"


class ConfigTests(unittest.TestCase):
    """验证加密配置可用性、完整性检查以及本地登录和字段校验。"""
    def setUp(self):
        """为每个用例创建独立密钥和临时配置路径，并注册目录清理。"""
        self.plain = EXAMPLE.read_text(encoding="utf-8")
        self.key = AESGCM.generate_key(bit_length=256)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "config.toml"

    def save(self, value):
        """将给定 TOML 文本写入当前用例的临时文件，供加载流程读取。"""
        self.path.write_text(value, encoding="utf-8")

    def test_roundtrip_and_login(self):
        """验证敏感字段不直接出现在密文中，且解密后支持正确、错误及中文登录。"""
        encrypted = encrypt_config(self.plain, self.key)
        self.assertNotIn("change-this-password", encrypted)
        self.assertNotIn("your-access-key-secret", encrypted)
        self.save(encrypted)
        data = load_config(self.path, self.key)
        self.assertTrue(authenticate(data, "admin", "change-this-password"))
        self.assertFalse(authenticate(data, "admin", "wrong"))
        self.assertFalse(authenticate(data, "other", "change-this-password"))
        data["login"] = {"username": "用户", "password": "密码"}
        self.assertTrue(authenticate(data, "用户", "密码"))

    def test_wrong_key_and_tampering_rejected(self):
        """分别使用错误密钥和修改后的密文，确认两者均被认证解密拒绝。"""
        encrypted = encrypt_config(self.plain, self.key)
        self.save(encrypted)
        with self.assertRaises(ConfigError):
            load_config(self.path, AESGCM.generate_key(bit_length=256))
        original = tomllib.loads(encrypted)["ciphertext"]
        damaged = bytearray(base64.b64decode(original))
        # 仅翻转一个比特，再重新编码为合法 Base64，验证的是认证而非编码检查。
        damaged[0] ^= 1
        self.save(encrypted.replace(original, base64.b64encode(damaged).decode()))
        with self.assertRaises(ConfigError):
            load_config(self.path, self.key)

    def test_nonce_is_random(self):
        """验证相同明文和密钥连续加密时，随机 nonce 使输出不同。"""
        self.assertNotEqual(encrypt_config(self.plain, self.key), encrypt_config(self.plain, self.key))

    def test_invalid_upload_naming(self):
        for key, value in (("name_mode", "short"), ("name_length", True),
                           ("name_length", "12"), ("name_length", 7), ("name_length", 65)):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ConfigError, key):
                data = tomllib.loads(self.plain)
                data["upload"][key] = value
                validate_config(data)

    def test_invalid_config(self):
        """检查非法文件夹被拒绝，并确认运行时不会把明文配置当作加密配置接受。"""
        for folders in ([], ["../bad"], ["a//b"], [""], [123]):
            data = tomllib.loads(self.plain)
            data["upload"]["folders"] = folders
            with self.assertRaises(ConfigError):
                validate_config(data)
        self.save(self.plain)
        with self.assertRaises(ConfigError):
            load_config(self.path, self.key)


class UploadTests(unittest.TestCase):
    """通过模拟 SDK 验证上传参数、对象命名、链接构造及异常传播。"""
    def setUp(self):
        """准备有效配置、模拟成功响应和中文文件名，不创建真实 OSS 对象。"""
        clock_patch = patch("uploader.datetime")
        self.clock = clock_patch.start()
        self.addCleanup(clock_patch.stop)
        self.clock.now.return_value = datetime(2026, 9, 7, 12, 0)
        self.config = validate_config(tomllib.loads(EXAMPLE.read_text(encoding="utf-8")))
        self.bucket = Mock()
        self.bucket.put_object_from_file.return_value.status = 200
        self.bucket.sign_url.return_value = "https://example.com/signed"
        self.service = UploadService(self.config, self.bucket)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / "测试.txt"
        self.file.write_text("test", encoding="utf-8")

    def test_short_name_private_link_and_original_preserved(self):
        """旧配置自动使用短名，保留扩展名、签名参数及禁止覆盖请求头。"""
        first = self.service.upload(self.file, "images")
        second = self.service.upload(self.file, "images")
        self.assertNotEqual(first.object_key, second.object_key)
        name = Path(first.object_key).stem
        self.assertRegex(name, r"^[a-z0-9]{12}$")
        self.assertRegex(name, "[a-z]")
        self.assertRegex(name, "[0-9]")
        self.bucket.list_objects.assert_not_called()
        self.assertTrue(first.object_key.startswith("images/2026/09/"))
        self.assertTrue(first.object_key.endswith(".txt"))
        self.assertEqual(first.url, "https://example.com/signed")
        self.bucket.sign_url.assert_called_with("GET", second.object_key, 3600, slash_safe=True)
        self.assertEqual(self.bucket.put_object_from_file.call_args.args[0], second.object_key)
        self.assertEqual(self.file.read_text(), "test")
        self.assertEqual(self.bucket.put_object_from_file.call_args.kwargs["headers"]["x-oss-forbid-overwrite"], "true")

    def test_random_name_requires_both_letters_and_digits(self):
        with patch("uploader.secrets.choice", side_effect="a" * 12 + "0" * 12 + "abcd1234efgh"):
            self.assertEqual(self.service._new_name(), "abcd1234efgh")

    def test_naming_overrides(self):
        self.config["upload"]["name_length"] = 16
        result = UploadService(self.config, self.bucket).upload(self.file, "images")
        self.assertRegex(result.object_key, r"/[a-z0-9]{16}\.txt$")
        self.config["upload"]["name_mode"] = "uuid"
        result = UploadService(self.config, self.bucket).upload(self.file, "images")
        self.assertEqual(UUID(Path(result.object_key).stem).version, 4)

    def test_name_conflict_retries_only_the_write(self):
        conflict = oss2.exceptions.ServerError(409, {}, b"", {"Code": "FileAlreadyExists"})
        self.bucket.put_object_from_file.side_effect = [conflict, Mock(status=200)]
        with patch.object(self.service, "_new_name", side_effect=["abc123abc123", "xyz789xyz789"]):
            result = self.service.upload(self.file, "images")
        keys = [call.args[0] for call in self.bucket.put_object_from_file.call_args_list]
        self.assertEqual(keys, ["images/2026/09/abc123abc123.txt", "images/2026/09/xyz789xyz789.txt"])
        self.assertEqual(result.object_key, keys[-1])
        self.bucket.sign_url.assert_called_once_with("GET", keys[-1], 3600, slash_safe=True)

    def test_name_retries_are_bounded(self):
        self.bucket.put_object_from_file.side_effect = oss2.exceptions.ObjectAlreadyExists(
            400, {}, b"", {"Code": "ObjectAlreadyExists"})
        with self.assertRaisesRegex(UploadNameError, "重试 5 次"):
            self.service.upload(self.file, "images")
        self.assertEqual(self.bucket.put_object_from_file.call_count, 6)
        self.bucket.sign_url.assert_not_called()

    def test_unrelated_conflict_is_not_retried(self):
        self.bucket.put_object_from_file.side_effect = oss2.exceptions.ServerError(
            409, {}, b"", {"Code": "OperationAborted"})
        with self.assertRaises(oss2.exceptions.ServerError):
            self.service.upload(self.file, "images")
        self.bucket.put_object_from_file.assert_called_once()

    def test_public_url_encoding(self):
        """验证 CDN 路径前缀和中文空格编码，公共模式不应调用签名接口。"""
        self.config["oss"]["link_mode"] = "public"
        self.config["oss"]["public_base_url"] = "https://cdn.example.com/files/"
        self.config["upload"]["folders"].append("中文 文件")
        result = self.service.upload(self.file, "中文 文件")
        self.assertTrue(result.url.startswith("https://cdn.example.com/files/%E4%B8%AD%E6%96%87%20%E6%96%87%E4%BB%B6/2026/09/"))
        self.assertIsNone(result.expires_in)
        self.bucket.sign_url.assert_not_called()

    def test_default_public_domain(self):
        """公共模式未设置自定义域名时，应按 Bucket 与 endpoint 生成地址。"""
        self.config["oss"]["link_mode"] = "public"
        result = self.service.upload(self.file, "uploads")
        self.assertTrue(result.url.startswith("https://your-bucket.oss-cn-hangzhou.aliyuncs.com/uploads/2026/09/"))

    def test_year_rollover_with_nested_folder(self):
        """同一服务跨年上传使用新的年月，保留配置中的多级文件夹前缀。"""
        self.config["upload"]["folders"].append("team/images")
        self.clock.now.return_value = datetime(2026, 12, 31, 23, 59)
        first = self.service.upload(self.file, "team/images")
        self.clock.now.return_value = datetime(2027, 1, 1)
        second = self.service.upload(self.file, "team/images")
        self.assertTrue(first.object_key.startswith("team/images/2026/12/"))
        self.assertTrue(second.object_key.startswith("team/images/2027/01/"))

    def test_invalid_folder_missing_file_and_network_failure(self):
        """验证参数错误不触发上传，网络异常向上传播且不会继续生成成功链接。"""
        with self.assertRaises(ValueError):
            self.service.upload(self.file, "unconfigured")
        with self.assertRaises(ValueError):
            self.service.upload(self.file.with_name("missing"), "images")
        self.bucket.put_object_from_file.assert_not_called()
        self.bucket.put_object_from_file.side_effect = ConnectionError("offline")
        with self.assertRaises(ConnectionError):
            self.service.upload(self.file, "images")
        self.bucket.sign_url.assert_not_called()


class GuiTests(unittest.TestCase):
    """用真实 Tk 控件和模拟上传服务验证批次状态，不访问网络或系统剪贴板。"""

    def setUp(self):
        """创建隐藏窗口并登录，图标失效也必须允许启动。"""
        import tkinter as tk
        from main import UploadApp
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        # 这些用例手动驱动 poll，不在销毁窗口后留下定时回调。
        self.enterContext(patch.object(self.root, "after"))
        cfg = validate_config(tomllib.loads(EXAMPLE.read_text(encoding="utf-8")))
        cfg["oss"]["link_mode"] = "public"
        with patch.object(self.root, "iconbitmap", side_effect=tk.TclError("missing icon")):
            self.app = UploadApp(self.root, cfg)
        self.app.username.set("admin")
        self.app.password.set("wrong")
        self.app.login()
        self.assertEqual(self.app.login_message.cget("text"), "用户名或密码错误")
        self.app.password.set("change-this-password")
        self.app.login()
        self.app.service = Mock()

    def select(self, paths):
        """模拟多选并截获线程创建，测试自行驱动工作线程和消息轮询。"""
        with patch("main.filedialog.askopenfilenames", return_value=paths), patch("main.threading.Thread") as thread:
            self.app.select_file()
            return thread

    def test_batch_progress_partial_failure_and_copy_all(self):
        """批次中间失败仍继续，逐步更新进度，只复制成功文件的全部链接。"""
        from uploader import UploadResult
        app = self.app
        paths = ("a.txt", "bad.txt", "c.txt")
        thread = self.select(paths)
        thread.assert_called_once_with(target=app.worker, args=(paths, "images"), daemon=True)
        self.assertTrue(app.busy)
        self.assertTrue(app.copy_button.instate(["disabled"]))
        self.assertEqual(app.total_files, 3)
        first = UploadResult("images/2026/09/a.txt", "https://example.com/a", None)
        last = UploadResult("images/2026/09/c.txt", "https://example.com/c", None)
        # 先验证一个文件完成但批次尚未结束的中间状态。
        app.events.put(("result", ("a.txt", True, first)))
        app.poll()
        self.assertEqual(app.finished_files, 1)
        self.assertEqual(float(app.progress["value"]), 1)
        self.assertTrue(app.busy)
        self.assertTrue(app.copy_button.instate(["disabled"]))
        app.service.upload.side_effect = [RuntimeError("secret-must-not-be-shown"), last]
        app.worker(paths[1:], "images")
        app.poll()
        self.assertEqual(app.service.upload.call_count, 2)
        self.assertFalse(app.busy)
        self.assertEqual(app.finished_files, 3)
        self.assertEqual(app.failed_files, 1)
        self.assertEqual(float(app.progress["value"]), float(app.progress["maximum"]))
        self.assertIn("批次完成", app.status.get())
        self.assertEqual(app.upload_urls, [first.url, last.url])
        output = app.output.get("1.0", "end")
        self.assertIn("bad.txt", output)
        self.assertIn(first.url, output)
        self.assertIn(last.url, output)
        self.assertNotIn("secret-must-not-be-shown", output)
        with patch.object(self.root, "clipboard_clear") as clear, patch.object(self.root, "clipboard_append") as copy, patch("main.messagebox.showinfo"):
            app.copy_button.invoke()
            clear.assert_called_once()
            copy.assert_called_once_with(first.url + "\n" + last.url)

    def test_cancel_all_success_and_new_failed_batch(self):
        """取消保留结果；新批次重置旧链接；全部失败时复制按钮保持禁用。"""
        from uploader import UploadResult
        app = self.app
        self.select(()).assert_not_called()
        self.assertFalse(app.busy)
        paths = ("a.txt", "b.txt")
        self.select(paths)
        app.service.upload.side_effect = [
            UploadResult("a", "https://example.com/a", None),
            UploadResult("b", "https://example.com/b", None),
        ]
        app.worker(paths, "images")
        app.poll()
        self.assertEqual(len(app.upload_urls), 2)
        self.assertFalse(app.copy_button.instate(["disabled"]))
        self.select(())
        self.assertEqual(len(app.upload_urls), 2)
        self.select(("failed.txt",))
        self.assertEqual(app.upload_urls, [])
        self.assertEqual(app.output.get("1.0", "end").strip(), "")
        self.assertEqual(app.finished_files, 0)
        self.assertTrue(app.copy_button.instate(["disabled"]))
        app.service.upload.side_effect = ConnectionError("offline")
        app.worker(("failed.txt",), "images")
        app.poll()
        self.assertFalse(app.busy)
        self.assertEqual(app.failed_files, 1)
        self.assertTrue(app.copy_button.instate(["disabled"]))
        self.assertIn("没有成功上传", app.output.get("1.0", "end"))


if __name__ == "__main__":
    unittest.main()
