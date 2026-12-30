"""验证无参数加密工具的固定密钥、路径及安全更新行为。"""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import config
import config_tool


class FixedConfigToolTests(unittest.TestCase):
    """使用独立测试配置，避免读取或修改项目中的真实业务配置。"""

    def test_fixed_key_validation(self):
        """固定字符串必须编码为 32 字节，环境变量不会改变密钥来源。"""
        with patch.dict("os.environ", {"UPLOAD_OSS_CONFIG_KEY": "ignored"}):
            self.assertEqual(config.read_key(), config.CONFIG_KEY.encode("ascii"))
            self.assertEqual(len(config.read_key()), 32)
        for invalid in ("short", "中" * 32):
            with patch.object(config, "CONFIG_KEY", invalid):
                with self.assertRaises(config.ConfigError):
                    config.read_key()

    def test_fixed_paths(self):
        """输入输出使用程序目录的固定文件名，而非命令行指定路径。"""
        self.assertEqual(config_tool.PLAINTEXT_PATH, config.app_directory() / "config.plaintext.toml")
        self.assertEqual(config_tool.ENCRYPTED_PATH, config.app_directory() / "dist" / "config.toml")

    def test_roundtrip_update_and_failure_preserves_output(self):
        """无参数运行可更新配置；无效明文、缺失文件或替换失败保留原输出。"""
        fixture = Path(__file__).parent / "fixtures" / "config.toml"
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "config.plaintext.toml"
            target = Path(directory) / "dist" / "config.toml"
            plain = fixture.read_text(encoding="utf-8")
            source.write_text(plain, encoding="utf-8-sig")
            with patch.object(config_tool, "PLAINTEXT_PATH", source), patch.object(config_tool, "ENCRYPTED_PATH", target), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(config_tool.main(), 0)
                self.assertEqual(config.load_config(target, config.read_key())["login"]["username"], "admin")
                first = target.read_bytes()
                self.assertEqual(config_tool.main(), 0)
                self.assertNotEqual(target.read_bytes(), first)
                saved = target.read_bytes()
                with patch.object(Path, "replace", side_effect=PermissionError):
                    self.assertEqual(config_tool.main(), 1)
                self.assertEqual(target.read_bytes(), saved)
                self.assertEqual(list(target.parent.glob(".config-*.tmp")), [])
                source.write_text("invalid toml", encoding="utf-8")
                self.assertEqual(config_tool.main(), 1)
                self.assertEqual(target.read_bytes(), saved)
                source.unlink()
                self.assertEqual(config_tool.main(), 1)
                self.assertEqual(target.read_bytes(), saved)
