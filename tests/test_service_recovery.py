"""配置和 OSS 异常回归。只用本地测试配置和模拟 Bucket。"""
from pathlib import Path
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from xml.etree.ElementTree import ParseError

import oss2
from requests.exceptions import ChunkedEncodingError

from config import ConfigError, validate_config
from uploader import PaginationError, UploadService


def fixture():
    path = Path(__file__).parent / "fixtures" / "config.toml"
    return tomllib.loads(path.read_text(encoding="utf-8"))


class UrlTests(unittest.TestCase):
    def test_invalid_address_rejected_on_both_fields(self):
        for name in ("endpoint", "public_base_url"):
            for address in (
                "https://host:abc", "https://host:65536", "https://host:0", "https://host:",
                "https://host?", "https://host/#", "https://@host", "https://:password@host",
                "https://host/with space", "https://host\n", " https://host", "https://ho\tst",
                "https://host\\other", "https://host/%ZZ", "https://[bad", "https://bad..host",
            ):
                with self.subTest(name=name, address=address):
                    cfg = fixture()
                    cfg["oss"][name] = address
                    with self.assertRaises(ConfigError):
                        validate_config(cfg)

    def test_valid_cdn_prefix_survives_and_endpoint_disallows_path(self):
        cfg = fixture()
        cfg["oss"]["endpoint"] = "https://oss.example.com:443/"
        for base in ("https://cdn.example.com:8443/images%20assets/%23",
                     "https://[2001:db8::1]/cdn", "https://测试.example/目录"):
            with self.subTest(base=base):
                cfg["oss"]["public_base_url"] = base + "/"
                service = UploadService(validate_config(cfg), Mock())
                self.assertEqual(service.file_url("images/a b"), base + "/images/a%20b")
        cfg["oss"]["endpoint"] = "https://oss.example.com/path"
        with self.assertRaises(ConfigError):
            validate_config(cfg)


class ServiceRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.bucket = Mock()
        self.service = UploadService(validate_config(fixture()), self.bucket)

    def test_truncated_result_requires_new_marker(self):
        for fields in ({}, {"next_marker": ""}, {"next_marker": None}, {"next_marker": "same"}):
            with self.subTest(fields=fields):
                self.bucket.list_objects.return_value = SimpleNamespace(
                    is_truncated=True, object_list=[], prefix_list=[], **fields)
                with self.assertRaises(PaginationError):
                    self.service.search_files("images/", "test", marker="same")
        self.bucket.list_objects.side_effect = RuntimeError(
            "parse xml: NextMarker could not be found under ListBucketResult")
        with self.assertRaises(PaginationError):
            self.service.list_folder("images/")

    def test_final_page_does_not_require_next_marker(self):
        self.bucket.list_objects.return_value = SimpleNamespace(
            is_truncated=False, object_list=[], prefix_list=[])
        self.assertEqual(self.service.list_folder("images/", marker="last"), ([], ""))

    def test_interrupted_second_batch_keeps_previous_confirmations(self):
        keys = [f"images/{n}.txt" for n in range(1001)]
        first = SimpleNamespace(status=200, deleted_keys=keys[:1000])
        for error in (ChunkedEncodingError(), ParseError(), TimeoutError()):
            with self.subTest(error=type(error)):
                self.bucket.reset_mock()
                self.bucket.batch_delete_objects.side_effect = [first, error]
                self.assertEqual(self.service.delete_files(keys), set(keys[:1000]))
                self.assertEqual(self.bucket.batch_delete_objects.call_count, 2)

    def test_unconfirmed_initial_batch_not_retried(self):
        keys = [f"images/{n}.txt" for n in range(1001)]
        self.bucket.batch_delete_objects.side_effect = [
            ChunkedEncodingError(), SimpleNamespace(status=200, deleted_keys=[keys[-1], keys[0]])]
        self.assertEqual(self.service.delete_files(keys), {keys[-1]})
        self.assertEqual(self.bucket.batch_delete_objects.call_count, 2)

    def test_interrupted_only_batch_and_single_object_are_unconfirmed(self):
        self.bucket.batch_delete_objects.side_effect = ChunkedEncodingError()
        self.assertEqual(self.service.delete_files(["images/a", "images/b"]), set())
        self.bucket.delete_object.side_effect = oss2.exceptions.RequestError(TimeoutError())
        self.assertEqual(self.service.delete_files(["images/a"]), set())
        self.bucket.delete_object.assert_called_once_with("images/a")

    def test_definite_rejection_preserves_http_status(self):
        self.bucket.batch_delete_objects.side_effect = oss2.exceptions.ServerError(403, {}, "", {})
        with self.assertRaises(oss2.exceptions.ServerError) as error:
            self.service.delete_files(["images/a", "images/b"])
        self.assertEqual(error.exception.status, 403)
