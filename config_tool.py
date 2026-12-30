"""无参数配置加密工具：使用项目固定密钥加密固定路径的明文 TOML。

源码运行时读取项目目录的 config.plaintext.toml，生成 dist/config.toml；
打包后输入输出均使用 exe 所在目录，避免生成 dist/dist 子目录。
路径不受启动时的工作目录影响。
密钥统一维护在 config.py 的 CONFIG_KEY 中，GUI 解密使用同一密钥。
"""
import sys
import tempfile
from pathlib import Path

from config import app_directory, encrypt_config, read_key

# 所有输入输出路径在项目中固定，不解析命令行参数。
PLAINTEXT_PATH = app_directory() / "config.plaintext.toml"
# 源码输出到项目 dist；打包后的工具本身已位于发布目录，直接输出到其旁边。
ENCRYPTED_PATH = (app_directory() if getattr(sys, "frozen", False) else app_directory() / "dist") / "config.toml"


def main():
    """读取固定明文配置并加密保存，成功返回 0，失败返回 1。

    每次执行都生成新的随机 nonce，并更新固定的 config.toml。
    先完成配置校验和加密，再写同目录临时文件并替换目标，避免校验失败
    或写入中断时破坏原有配置。不会在控制台输出密钥或明文内容。
    """
    temporary_path = None
    try:
        # 兼容 Windows 编辑器保存的带 BOM 的 UTF-8 文件。
        plaintext = PLAINTEXT_PATH.read_text(encoding="utf-8-sig")
        content = encrypt_config(plaintext, read_key())
        # 首次运行时 dist 可能尚未由打包脚本创建。
        ENCRYPTED_PATH.parent.mkdir(parents=True, exist_ok=True)
        # 临时文件与目标位于同一目录，写完并关闭后再替换，兼容 Windows。
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=ENCRYPTED_PATH.parent,
            prefix=".config-", suffix=".tmp", delete=False,
        ) as output:
            temporary_path = Path(output.name)
            output.write(content)
        temporary_path.replace(ENCRYPTED_PATH)
        print(f"已生成：{ENCRYPTED_PATH}")
        return 0
    except (OSError, ValueError):
        print("生成失败：请检查 config.plaintext.toml、项目固定密钥和文件权限。", file=sys.stderr)
        return 1
    finally:
        # 替换失败时清理残留临时文件；不让清理错误掩盖原始处理结果。
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
