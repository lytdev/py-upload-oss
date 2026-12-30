"""离线校验网页压缩包，解压到调用方管理的临时目录。"""
from pathlib import Path
import shutil
import stat
import tarfile
import zipfile


ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
MAX_ENTRIES = 50_000
MAX_BYTES = 4 * 1024**3


class PackageError(ValueError):
    """只使用可直接显示的提示，不包含底层请求或解压异常信息。"""


def is_archive(path):
    return str(path).lower().endswith(ARCHIVES + (".7z", ".rar"))


def _member_info(member):
    if isinstance(member, zipfile.ZipInfo):
        mode = stat.S_IFMT(member.external_attr >> 16)
        if member.flag_bits & 1:
            raise PackageError("压缩包格式不正确，请使用未加密的压缩包。")
        if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise PackageError("压缩包格式不正确，不能包含链接或特殊文件。")
        directory = member.is_dir() or mode == stat.S_IFDIR or bool(member.external_attr & 0x10)
        return member.orig_filename, directory, member.file_size
    if not (member.isreg() or member.isdir()):
        raise PackageError("压缩包格式不正确，不能包含链接或特殊文件。")
    return member.name, member.isdir(), member.size


def _validate(members, prefix):
    """先校验整个清单，根目录入口必须为大小写匹配的普通文件。"""
    files = {}
    dirs = set()
    total_size = 0
    for count, member in enumerate(members, 1):
        if count > MAX_ENTRIES:
            raise PackageError(f"压缩包条目超过 {MAX_ENTRIES} 个，请拆分后再试。")
        raw, directory, size = _member_info(member)
        path = raw.replace("\\", "/")
        if (path.startswith("/") or ":" in path or any(ord(c) < 32 for c in path)
                or (not directory and path.endswith("/."))):
            raise PackageError("压缩包格式不正确，包含无效路径。")
        parts = [p for p in path.split("/") if p != "."]
        if directory and parts and not parts[-1]:
            parts.pop()
        if not parts and directory:
            continue
        if not parts or any(p in ("", "..") for p in parts):
            raise PackageError("压缩包格式不正确，包含无效相对路径。")
        name = "/".join(parts)
        if len((prefix + name).encode("utf-8")) > 1023:
            raise PackageError("压缩包内的资源路径过长，请缩短文件名或目录层级。")
        if name in files or (name in dirs and not directory):
            raise PackageError("压缩包格式不正确，文件名重复或与目录冲突。")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if parent in files:
                raise PackageError("压缩包格式不正确，文件与目录路径冲突。")
            dirs.add(parent)
        if directory:
            dirs.add(name)
            continue
        total_size += size
        if size < 0 or total_size > MAX_BYTES:
            raise PackageError("压缩包解压后大小异常或超过 4 GB。")
        files[name] = (member, size)
    if "index.html" not in files:
        raise PackageError("压缩包格式不正确，根目录必须有 index.html 文件，请勿在外层多套一层文件夹。")
    return files, total_size


def extract_package(path, destination, prefix, progress=None):
    """本地只使用数字临时名，OSS 对象键保留原始层级，避免写入包内指定的本地路径。"""
    path = Path(path)
    if not path.name.lower().endswith(ARCHIVES):
        raise PackageError("压缩包格式不正确，请转换为 ZIP 或 TAR 系列压缩包。")
    try:
        # 中文 Windows 上未标注 UTF-8 的旧 ZIP 通常使用 GBK。
        is_zip = path.suffix.lower() == ".zip"
        opener = zipfile.ZipFile(path, metadata_encoding="gbk") if is_zip else tarfile.open(path, "r:*")
        with opener as archive:
            members = archive.infolist() if is_zip else archive
            files, size = _validate(members, prefix)
            if shutil.disk_usage(destination).free < size:
                raise PackageError("本地磁盘空间不足，无法临时解压资源。")
            resources = {}
            for number, (name, (member, length)) in enumerate(files.items(), 1):
                if progress:
                    progress("解压", number, len(files), name)
                target = Path(destination) / str(number)
                stream = archive.open(member) if is_zip else archive.extractfile(member)
                with stream as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                    if output.tell() != length:
                        raise PackageError("压缩包格式不正确，资源内容不完整。")
                resources[name] = target
            return resources
    except PackageError:
        raise
    except OSError as exc:
        if exc.errno:
            raise PackageError("临时解压失败，请检查文件权限和可用磁盘空间。") from exc
        raise PackageError("压缩包格式不正确，无法解压资源。") from exc
    except Exception as exc:
        raise PackageError("压缩包格式不正确，文件已损坏或使用了不支持的压缩方式。") from exc
