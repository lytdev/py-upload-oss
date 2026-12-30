"""将当前 Python 的 Tcl/Tk 资源导出为普通文件，供 PyInstaller 显式收集。

兼容 Tcl/Tk 9 的 zipfs 嵌入式资源，避免打包后 DLL 中的资源无法定位。
只创建、更新 build 下的文件，不修改 Python 安装目录。
"""
from pathlib import Path
import tkinter as tk


def copy_tree(interpreter, source, target):
    """通过 Tcl 文件接口递归读取目录，兼容磁盘路径与 zipfs 虚拟路径。"""
    target.mkdir(parents=True, exist_ok=True)
    for entry in interpreter.call("glob", "-nocomplain", "-directory", source, "*"):
        name = str(interpreter.call("file", "tail", entry))
        destination = target / name
        if interpreter.call("file", "isdirectory", entry):
            copy_tree(interpreter, entry, destination)
        else:
            interpreter.call("file", "copy", "-force", entry, str(destination))


def main():
    """导出与当前解释器匹配的 Tcl/Tk 脚本；失败时终止打包。"""
    root = tk.Tk()
    root.withdraw()
    try:
        output = Path(__file__).resolve().parent / "build" / "tk-runtime"
        copy_tree(root.tk, root.tk.call("info", "library"), output / "_tcl_data")
        copy_tree(root.tk, root.tk.call("set", "tk_library"), output / "_tk_data")
    finally:
        root.destroy()


if __name__ == "__main__":
    main()
