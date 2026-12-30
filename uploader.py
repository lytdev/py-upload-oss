"""阿里云 OSS 文件操作：上传、列举、下载、生成链接和删除。

本模块不依赖 Tkinter，上传为同步调用，由 GUI 的后台线程执行。
异常交给调用方处理；测试可注入模拟 Bucket，无须访问真实存储服务。
"""
from dataclasses import dataclass
from datetime import datetime
import mimetypes
import os
from pathlib import Path
import re
import secrets
import string
import tempfile
from urllib.parse import quote, urlsplit
from uuid import uuid4

import oss2

from config import upload_naming
from web_package import PackageError, extract_package, is_archive


NAME_ALPHABET = string.ascii_lowercase + string.digits
MAX_NAME_RETRIES = 5

WEB_TYPES = {
    ".html": "text/html", ".htm": "text/html", ".css": "text/css",
    ".js": "application/javascript", ".mjs": "application/javascript",
    ".json": "application/json", ".wasm": "application/wasm", ".svg": "image/svg+xml",
    ".woff": "font/woff", ".woff2": "font/woff2", ".webp": "image/webp",
    ".webmanifest": "application/manifest+json",
}


class UploadNameError(RuntimeError):
    """多次生成的名称均已被占用。"""


class PaginationError(RuntimeError):
    """响应声明还有下一页，但没有提供能继续翻页的游标。"""


class DeletePlanError(ValueError):
    """删除清单不完整或包含受保护的目录，错误信息可直接显示。"""


class DownloadCancelled(Exception):
    """下载取消，尚未提交的临时文件将被清理。"""


def _local_name(key):
    """只取 OSS 文件名，不允许对象键决定本地目录或 Windows 设备名。"""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", key.rsplit("/", 1)[-1]).rstrip(" .")
    if not name:
        name = "download"
    if re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                    name.partition(".")[0].rstrip(), re.IGNORECASE):
        name = "_" + name
    return name


def _save_unique(temp, name):
    """同目录原子提交，避免检查重名后恰好出现新文件而被覆盖。"""
    stem, suffix = os.path.splitext(name)
    if len(suffix) > 32:
        stem, suffix = name, ""
    index = 0
    while True:
        tail = (f" ({index})" if index else "") + suffix
        # 为编号和扩展名预留空间，截断过长的对象名。
        short = stem.encode("utf-8")[:255 - len(tail.encode("utf-8"))].decode("utf-8", "ignore")
        target = temp.with_name(short + tail)
        try:
            if os.name == "nt":
                temp.rename(target)  # Windows 的 rename 不替换现有文件。
            else:
                os.link(temp, target)
            return target
        except FileExistsError:
            index += 1


@dataclass(frozen=True)
class UploadResult:
    """不可变的上传结果，供后台线程传递给界面。

    object_key 是包含文件夹前缀的 OSS 对象键；url 是完整访问链接；
    expires_in 是签名链接设置的有效秒数，公共链接用 None 表示。
    """
    object_key: str
    url: str
    expires_in: int | None
    resource_count: int = 0


@dataclass(frozen=True)
class FileEntry:
    """保留完整对象键，显示名称和操作目标分开处理。"""
    key: str
    size: int | None = None
    storage_class: str = ""
    last_modified: int | None = None

    @property
    def is_folder(self):
        return self.key.endswith("/")


class UploadService:
    """封装一个 Bucket 的文件操作，目标前缀限于配置中的文件夹列表。"""
    def __init__(self, config, bucket=None):
        """使用已校验配置初始化服务，可通过 bucket 注入 SDK 兼容对象。

        未提供 bucket 时，根据 security_token 是否非空选择 STS 临时
        凭证或普通 AccessKey 认证，并设置 SDK 连接超时为 30 秒。
        这里只构造客户端，实际网络请求发生在执行文件操作时。
        """
        self.settings = config["oss"]
        self.folders = config["upload"]["folders"]
        self.name_mode, self.name_length = upload_naming(config["upload"])
        cfg = self.settings
        if bucket is None:
            auth = (oss2.StsAuth(cfg["access_key_id"], cfg["access_key_secret"], cfg["security_token"])
                    if cfg.get("security_token") else oss2.Auth(cfg["access_key_id"], cfg["access_key_secret"]))
            bucket = oss2.Bucket(auth, cfg["endpoint"], cfg["bucket"], connect_timeout=30)
        self.bucket = bucket

    def _check_key(self, key, *, directory=False):
        if (not any(key.startswith(folder + "/") for folder in self.folders)
                or key.endswith("/") != directory
                or any(part in (".", "..") for part in key.split("/"))):
            raise ValueError("请在配置的文件夹内选择有效路径。")

    def _list_page(self, prefix, recursive, marker):
        """读取原始对象，保留目录占位对象供递归删除使用。"""
        self._check_key(prefix, directory=True)
        try:
            page = self.bucket.list_objects(prefix=prefix, delimiter="" if recursive else "/",
                                            marker=marker, max_keys=1000)
        except RuntimeError as exc:
            # oss2 在 XML 中找不到 NextMarker 时，会在返回结果对象前抛错。
            if str(exc).startswith("parse xml: NextMarker "):
                raise PaginationError("OSS 未返回下一页的分页标记。") from exc
            raise
        next_marker = ""
        if page.is_truncated:
            next_marker = getattr(page, "next_marker", None)
            if not isinstance(next_marker, str) or not next_marker or next_marker == marker:
                raise PaginationError("OSS 返回的分页标记无效或重复。")
        return page, next_marker

    def list_folder(self, prefix, recursive=False, marker=""):
        """按页列举目录。带 / 的前缀避免匹配同名开头的其他目录。"""
        page, next_marker = self._list_page(prefix, recursive, marker)
        entries = []
        for key in page.prefix_list:
            if key != prefix and key.startswith(prefix):
                entries.append(FileEntry(key))
        for obj in page.object_list:
            # 跳过 OSS 的目录占位对象，保留真正的零字节文件。
            if obj.key.startswith(prefix) and not obj.key.endswith("/"):
                entries.append(FileEntry(obj.key, obj.size, obj.storage_class, obj.last_modified))
        return entries, next_marker

    def search_files(self, prefix, keyword, marker=""):
        """搜索当前前缀下的一页文件，保留游标以继续扫描无匹配的页面。"""
        entries, marker = self.list_folder(prefix, recursive=True, marker=marker)
        term = keyword.casefold()
        matches = [item for item in entries if not item.is_folder
                   and term in item.key[len(prefix):].casefold()]
        return matches, marker

    def file_url(self, key):
        """浏览器优先使用公共前缀；未配置前缀时沿用上传链接模式。"""
        self._check_key(key)
        base = self.settings.get("public_base_url", "").rstrip("/")
        if not base:
            if self.settings.get("link_mode", "private") == "private":
                return self._signed_url(key)
            endpoint = urlsplit(self.settings["endpoint"])
            base = f"{endpoint.scheme}://{self.settings['bucket']}.{endpoint.netloc}"
        return f"{base}/{quote(key, safe='/')}"

    def _signed_url(self, key):
        expiry = self.settings.get("link_expire_seconds", 3600)
        return self.bucket.sign_url("GET", key, expiry, slash_safe=True)

    def download_file(self, key, directory, progress_callback=None, cancel=None):
        """下载到所选目录，SDK 完成传输校验后才发布正式文件名。"""
        self._check_key(key)
        name = _local_name(key)

        def check_cancel():
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()

        def progress(consumed, total):
            check_cancel()
            if progress_callback:
                progress_callback(consumed, total)

        check_cancel()
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".oss-", suffix=".part", delete=False) as f:
            temp = Path(f.name)
        try:
            result = self.bucket.get_object_to_file(key, str(temp), progress_callback=progress)
            if result.status != 200:
                raise RuntimeError("OSS 未返回完整文件。")
            length = getattr(result, "content_length", None)
            if isinstance(length, int) and length != temp.stat().st_size:
                raise RuntimeError("下载文件长度不符。")
            check_cancel()
            return _save_unique(temp, name)
        finally:
            temp.unlink(missing_ok=True)

    def delete_file(self, key):
        """仅允许删除配置目录中的单个文件，拒绝目录和目录外的对象。"""
        self._check_key(key)
        self._delete_object(key)

    def _delete_object(self, key):
        response = self.bucket.delete_object(key)
        if not 200 <= response.status < 300:
            raise RuntimeError("OSS 未返回删除成功状态。")

    def _check_delete_target(self, key):
        directory = key.endswith("/")
        self._check_key(key, directory=directory)
        if directory and any((root + "/").startswith(key) for root in self.folders):
            raise DeletePlanError("不能删除配置的根目录或包含根目录的文件夹。")
        if any(ord(c) < 32 for c in key):
            raise DeletePlanError("路径含控制字符，无法安全地批量删除。")

    def prepare_delete(self, targets) -> dict[str, tuple[str, ...]]:
        """只读扫描每个选中项，冻结明确的对象键，确认之后不再扩大删除范围。"""
        targets = tuple(dict.fromkeys(targets))
        for key in targets:
            self._check_delete_target(key)
            if key.endswith("//"):
                raise DeletePlanError("所选文件夹名称为空，无法核对名称。")
        plan = {}
        for target in targets:
            if not target.endswith("/"):
                plan[target] = (target,)
                continue
            objects = {}
            marker = ""
            seen = set()
            while True:
                page, marker = self._list_page(target, True, marker)
                if page.prefix_list:
                    raise DeletePlanError("子目录清单不完整，请刷新后重试。")
                for obj in page.object_list:
                    if not obj.key.startswith(target):
                        raise DeletePlanError("列表中包含目录外的对象，已停止删除。")
                    self._check_delete_target(obj.key)
                    objects[obj.key] = None
                if not marker:
                    break
                if marker in seen:
                    raise PaginationError("分页标记重复")
                seen.add(marker)
            if not objects:
                raise DeletePlanError("所选文件夹已不存在，请刷新列表后重试。")
            plan[target] = tuple(objects)
        return plan

    def delete_prepared(self, plan: dict[str, tuple[str, ...]]) -> set[str]:
        """只删除已核对的对象。仅在整个目录均获确认时移除对应行。"""
        for target, keys in plan.items():
            self._check_delete_target(target)
            if not keys or (not target.endswith("/") and keys != (target,)):
                raise DeletePlanError("删除清单与所选路径不符。")
            for key in keys:
                if not key.startswith(target):
                    raise DeletePlanError("删除清单包含所选目录之外的对象。")
                self._check_delete_target(key)
        deleted = self._delete_objects(key for keys in plan.values() for key in keys)
        return {target for target, keys in plan.items() if deleted.issuperset(keys)}

    def delete_files(self, keys):
        """普通文件接口仍拒绝所有目录。"""
        keys = list(keys)
        for key in keys:
            self._check_key(key)
        return self._delete_objects(keys)

    def _delete_objects(self, keys):
        """先校验整个选择，再按 OSS 批量接口上限分组。仅返回已确认删除的键。"""
        keys = list(dict.fromkeys(keys))
        for key in keys:
            # XML 请求中的回车会被规范化，不能让批量接口改变实际目标。
            if len(keys) > 1 and any(ord(c) < 32 for c in key):
                raise ValueError("含控制字符的文件请单独删除。")
        if len(keys) == 1:
            try:
                self._delete_object(keys[0])
            except (oss2.exceptions.RequestError, OSError):
                # 请求可能到达 OSS 后才断开连接，不能断言删除失败。
                return set()
            return set(keys)

        deleted = set()
        for offset in range(0, len(keys), 1000):
            batch = keys[offset:offset + 1000]
            try:
                response = self.bucket.batch_delete_objects(batch)
                if 200 <= response.status < 300:
                    deleted.update(set(batch).intersection(response.deleted_keys))
            except Exception as exc:
                # 读取流和解析 XML 时的异常未必属于 OssError。保留其他批次
                # 已确认的键，本批标为未确认，不自动重新发送删除请求。
                if (len(keys) <= 1000 and isinstance(exc, oss2.exceptions.ServerError)
                        and 400 <= exc.status < 500):
                    raise
        return deleted

    def _new_name(self):
        if self.name_mode == "uuid":
            return uuid4().hex
        while True:
            name = "".join(secrets.choice(NAME_ALPHABET) for _ in range(self.name_length))
            if not name.isalpha() and not name.isdigit():
                return name

    def upload(self, path, folder, *, publish_archives=True, progress=None):
        """按本地年月归档，普通文件保留扩展名，网页包保留内部路径。"""
        path = Path(path)
        if folder not in self.folders:
            raise ValueError("请选择配置中的目标文件夹。")
        if not path.is_file():
            raise ValueError("所选文件不存在或不是普通文件。")
        year_month = datetime.now().strftime("%Y/%m")
        parent = f"{folder}/{year_month}/"
        name = self._new_name()
        if publish_archives and is_archive(path):
            return self._publish_package(path, parent, name, progress)
        key = self._put_unique(parent, name, path)
        return self._upload_result(key)

    def _put_unique(self, parent, name, path=None):
        """写入普通文件或预留网页包目录。只有名称冲突才重新生成。"""
        suffix = path.suffix if path is not None else "/"
        for attempt in range(MAX_NAME_RETRIES + 1):
            if attempt:
                name = self._new_name()
            key = parent + name + suffix
            try:
                if path is not None:
                    self._put_file(key, path)
                else:
                    # 旧目录可能没有占位对象，先检查子路径，再用禁止覆盖的写入处理并发。
                    page = self.bucket.list_objects(prefix=key, max_keys=1)
                    if page.object_list or page.prefix_list:
                        continue
                    response = self.bucket.put_object(key, b"", headers={
                        "Content-Type": "application/x-directory", "x-oss-forbid-overwrite": "true",
                    })
                    if not 200 <= response.status < 300:
                        raise RuntimeError("OSS 未返回目录创建成功状态。")
                return key
            except oss2.exceptions.ServerError as exc:
                if exc.code not in ("FileAlreadyExists", "ObjectAlreadyExists"):
                    raise
        raise UploadNameError(f"上传名称冲突，已重试 {MAX_NAME_RETRIES} 次，请重新上传。")

    def _put_file(self, key, path, *, web=False):
        content_type = WEB_TYPES.get(Path(key).suffix.lower()) if web else None
        if not content_type:
            content_type = mimetypes.guess_type(key if web else path.name)[0] or "application/octet-stream"
        headers = {"Content-Type": content_type, "x-oss-forbid-overwrite": "true"}
        if web and content_type == "text/html":
            headers["Content-Disposition"] = "inline"
        response = self.bucket.put_object_from_file(key, str(path), headers=headers)
        if not 200 <= response.status < 300:
            raise RuntimeError("OSS 未返回上传成功状态。")

    def _publish_package(self, path, parent, name, progress):
        if progress:
            progress("校验", 0, 0, path.name)
        with tempfile.TemporaryDirectory(prefix="oss-web-") as temp:
            # 校验完整路径长度，重试时名称的字节数不变。校验通过后才访问 OSS。
            resources = extract_package(path, temp, parent + name + "/", progress)
            prefix = self._put_unique(parent, name)
            # 入口最后上传，避免其他资源失败时发布残缺的网页。
            entry = resources.pop("index.html")
            resources["index.html"] = entry
            try:
                for number, (name, local) in enumerate(resources.items(), 1):
                    if progress:
                        progress("上传", number, len(resources), name)
                    self._put_file(prefix + name, local, web=True)
                return self._upload_result(prefix + "index.html", len(resources))
            except Exception as exc:
                raise PackageError(f"网页发布未完成，请检查网络和 OSS 权限。"
                                   f"部分文件可能已上传，请核对目录 {prefix}") from exc

    def _upload_result(self, key, resource_count=0):
        expiry = None
        if self.settings.get("link_mode", "private") == "private":
            # 私有对象通过带签名的 GET 链接访问；链接过期或 STS 失效后不可用。
            expiry = self.settings.get("link_expire_seconds", 3600)
            url = self._signed_url(key)
        else:
            url = self.file_url(key)
        return UploadResult(key, url, expiry, resource_count)
