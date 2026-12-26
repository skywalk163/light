# -*- coding: utf-8 -*-
"""光明（Light）语言的 ``python -m light`` 入口包。

安装 guangming 后可直接通过模块方式调用与 ``light`` 控制台脚本等价的命令行：

    python -m light --version
    python -m light repl
    python -m light run hello.light

实际命令行实现在 ``cli.light``（与 ``[project.scripts]`` 的 ``light`` 同一入口）。
"""

from src.version import VERSION as __version__

__all__ = ["__version__"]