# -*- coding: utf-8 -*-
"""``python -m light`` 模块入口：委托给 ``cli.light:main``。

支持全部 ``light`` 子命令，例如::

    python -m light --version
    python -m light repl
    python -m light run hello.light
"""

import sys

from cli.light import main


if __name__ == "__main__":
    sys.exit(main())