"""配置管理：读取密钥、校验业务配置，并完成 TOML 的加密与解密。

磁盘上的配置是外层 TOML，记录算法、版本、nonce 和密文；解密后的
内部 TOML 才包含登录信息、OSS 凭证和文件夹列表。GUI 与管理员工具
共用本模块，确保生成配置与加载配置时使用相同的格式和校验规则。
"""
import base64
import hmac
import os
from pathlib import Path
import re
import sys
import tomllib
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# 附加认证数据参与完整性校验，但不加密、不包含秘密。
# 它将密文绑定到本项目的配置格式；修改此值后旧配置将无法解密。
AAD = b"py-upload-oss:config:v1"

# 项目固定密钥：32 个 ASCII 字符直接编码为 32 字节，不进行 Base64 解码。
# 加密工具和 GUI 共用此值；修改后需重新生成配置并重新打包程序。
CONFIG_KEY = '6bnwlxuXwrKwiophR882Ssjz8IYolPnT'


class ConfigError(ValueError):
    """可向用户展示的配置异常，统一描述文件、密钥及配置内容错误。"""
    pass


def app_directory():
    """返回配置所在目录，兼容源码运行和 PyInstaller 打包运行。

    exe 模式使用可执行文件的父目录，而非单文件解压的临时目录；
    源码模式使用本模块目录，因此启动时的工作目录不会影响配置查找。
    """
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent


def read_key():
    """返回项目固定的 AES-256 密钥，不读取参数、文件或环境变量。

    CONFIG_KEY 必须为 32 个 ASCII 字符，以保证字符数与字节数一致。
    保留该入口供加密工具与 GUI 共用，避免两端分别维护密钥而不一致。
    """
    try:
        key = CONFIG_KEY.encode("ascii")
    except (AttributeError, UnicodeEncodeError) as exc:
        raise ConfigError("项目固定密钥必须为 32 个 ASCII 字符。") from exc
    if len(key) != 32:
        raise ConfigError("项目固定密钥必须为 32 个 ASCII 字符。")
    return key


def _validate_oss_url(name, value):
    """urlsplit 会移除部分空白并延迟解析端口，因此同时检查原文与解析结果。"""
    if re.search(r'[\s\x00-\x1f\x7f\\?#<>"\x60{}|^]|%(?![0-9a-fA-F]{2})', value):
        raise ConfigError(f"oss.{name} 含非法字符、空白、查询参数或片段。")
    try:
        url = urlsplit(value)
        port = url.port
        hostname = (url.hostname or "").encode("idna").decode("ascii")
    except ValueError as exc:
        raise ConfigError(f"oss.{name} 的主机名或端口无效。") from exc
    if (url.scheme != "https" or not hostname or url.username is not None
            or url.netloc.endswith(":") or port == 0):
        raise ConfigError(f"oss.{name} 必须是有效的 HTTPS 地址，不能包含认证信息。")
    # 带方括号的 IPv6 地址由 urlsplit 校验。其余主机名允许国际化域名和结尾的根点。
    if ":" not in hostname:
        host = hostname.removesuffix(".")
        if len(host) > 253 or any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
                                  for part in host.split(".")):
            raise ConfigError(f"oss.{name} 的主机名无效。")
    if name == "endpoint" and url.path not in ("", "/"):
        raise ConfigError("OSS endpoint 不能包含路径。")


def upload_naming(upload):
    """旧配置省略命名选项时，普通文件和网页目录都使用 12 位随机名。"""
    mode = upload.get("name_mode", "random")
    length = upload.get("name_length", 12)
    if mode not in ("random", "uuid"):
        raise ConfigError("upload.name_mode 必须是 random 或 uuid。")
    if type(length) is not int or not 8 <= length <= 64:
        raise ConfigError("upload.name_length 必须是 8 到 64 之间的整数。")
    return mode, length


def validate_config(data):
    """校验解析后的配置字典，并返回同一字典对象。

    检查必填字段、HTTPS 地址、链接模式及有效期。文件夹列表会原地
    规范化：去掉首尾空白与斜杠，并保留首次出现的顺序去重。
    可选项在此使用默认值校验，但不会把默认值写入字典；使用方仍需
    提供相同默认值。任何不符合约定的内容会抛出 ConfigError。
    """
    def required(section, name):
        """检查指定配置节下的必填字符串，返回原值而不裁剪其内容。"""
        value = data.get(section, {}).get(name)
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"配置项 {section}.{name} 必须是非空字符串。")
        return value

    for section in ("login", "oss", "upload"):
        if not isinstance(data.get(section), dict):
            raise ConfigError(f"缺少配置节 [{section}]。")
    for name in ("username", "password"):
        required("login", name)
    for name in ("endpoint", "bucket", "access_key_id", "access_key_secret"):
        required("oss", name)
    oss = data["oss"]
    for name in ("security_token", "public_base_url"):
        if not isinstance(oss.get(name, ""), str):
            raise ConfigError(f"oss.{name} 必须是字符串。")
    # endpoint 与公共域名共用协议检查，公共域名允许附带 CDN 路径前缀。
    _validate_oss_url("endpoint", oss["endpoint"])
    if oss.get("public_base_url"):
        _validate_oss_url("public_base_url", oss["public_base_url"])
    if oss.get("link_mode", "private") not in ("private", "public"):
        raise ConfigError("oss.link_mode 必须是 private 或 public。")
    expiry = oss.get("link_expire_seconds", 3600)
    # bool 是 int 的子类，因此用精确类型检查，拒绝 true/false 充当秒数。
    if type(expiry) is not int or not 1 <= expiry <= 604800:
        raise ConfigError("链接有效期必须是 1 到 604800 秒的整数。")
    upload_naming(data["upload"])
    folders = data["upload"].get("folders")
    if not isinstance(folders, list) or not folders:
        raise ConfigError("upload.folders 必须包含至少一个文件夹。")
    # OSS 的“文件夹”实际是对象键前缀，统一使用 /，拒绝含糊的路径段。
    normalized = []
    for folder in folders:
        if not isinstance(folder, str) or not folder.strip().strip("/"):
            raise ConfigError("文件夹必须是非空字符串。")
        folder = folder.strip().strip("/")
        if "\\" in folder or any(p in ("", ".", "..") for p in folder.split("/")) or any(ord(c) < 32 for c in folder):
            raise ConfigError("文件夹不能包含反斜杠、空路径段、相对路径或控制字符。")
        if folder not in normalized:
            normalized.append(folder)
    data["upload"]["folders"] = normalized
    return data


def encrypt_config(plaintext, key):
    """将明文 TOML 字符串加密为外层 TOML 字符串，不直接写入文件。

    plaintext 必须是有效的业务配置，key 应为 32 字节密钥。加密前
    先校验配置，每次生成新的 12 字节 nonce；AESGCM 返回值已包含
    认证标签，解密时可同时验证密文完整性。Base64 仅用于文本存储。
    """
    validate_config(tomllib.loads(plaintext))
    # 同一密钥下不应重复使用 nonce，因此每次加密都重新随机生成。
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), AAD)
    return ('version = 1\nalgorithm = "AES-256-GCM"\n'
            f'nonce = "{base64.b64encode(nonce).decode()}"\n'
            f'ciphertext = "{base64.b64encode(ciphertext).decode()}"\n')


def load_config(path, key):
    """读取加密配置，完成认证解密后返回经过校验的业务字典。

    path 指向外层 TOML 文件，key 为解码后的 AES-256 密钥。先检查
    格式版本和算法，再解码 nonce/密文，最后解析内部 TOML。
    文件读取失败、密钥不匹配、篡改及解析错误统一转换为 ConfigError。
    """
    try:
        envelope = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
        if envelope.get("version") != 1 or envelope.get("algorithm") != "AES-256-GCM":
            raise ConfigError("配置文件格式不支持，请使用配置工具生成加密 TOML。")
        nonce = base64.b64decode(envelope["nonce"], validate=True)
        ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
        if len(nonce) != 12 or len(key) != 32:
            raise ValueError()
        # 认证校验成功前不会将解密内容交给业务层；AAD 必须与加密时一致。
        plain = AESGCM(key).decrypt(nonce, ciphertext, AAD).decode("utf-8")
        return validate_config(tomllib.loads(plain))
    except ConfigError:
        raise
    except OSError as exc:
        raise ConfigError("无法读取 config.toml，请将加密配置放在程序同目录。") from exc
    except (ValueError, KeyError, TypeError, InvalidTag) as exc:
        raise ConfigError("配置解密失败：密钥不正确、配置已损坏或 TOML 格式错误。") from exc


def authenticate(config, username, password):
    """将输入账号密码与已解密配置比较，返回是否全部匹配。

    转为 UTF-8 字节以支持中文，再使用 compare_digest 降低普通字符串
    比较带来的时序差异。这里只做本地登录校验，不会发起 OSS 请求。
    """
    user_ok = hmac.compare_digest(username.encode(), config["login"]["username"].encode())
    password_ok = hmac.compare_digest(password.encode(), config["login"]["password"].encode())
    # 两项比较均已执行，再合并结果，不因用户名错误而跳过密码比较。
    return user_ok & password_ok
