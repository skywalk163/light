"""光明 REPL 核心类测试

回归保护（0.4.4 起必崩，0.4.5 修复）：`python -m light repl` 必崩 ——
`LightREPL.__init__` 在给 `self._debug_engine` 赋值**之前**，就把它作为
`debug_engine` 参数传给 `CommandHandler`，于是抛
`AttributeError: 'LightREPL' object has no attribute '_debug_engine'`。
"""

import sys
import os

# 添加 src 目录到路径
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from repl.core import LightREPL
from debug_engine import DebugEngine


def test_构造REPL不抛属性错误():
    """回归：构造 LightREPL 不再抛 AttributeError"""
    repl = LightREPL()
    assert repl.command_handler is not None


def test_命令处理器与REPL共享同一调试引擎():
    """CommandHandler 拿到的必须是 REPL 自己的那个 DebugEngine 实例"""
    repl = LightREPL()
    assert isinstance(repl._debug_engine, DebugEngine)
    assert repl.command_handler._debug_engine is repl._debug_engine


def test_调试命令接入执行器():
    """:debug on 后执行器接到同一引擎（共享链路，而非各自 new 一个）"""
    repl = LightREPL()
    assert repl.command_handler.handle(':debug on') == '调试模式已开启'
    assert repl.executor.get_debug_engine() is repl._debug_engine


def test_单行代码可执行():
    """REPL 基本执行通路未被构造顺序改动破坏"""
    repl = LightREPL()
    assert repl.execute('1+1。') == 2


def test_banner_版本读真源():
    """banner 版本号必须来自 src/version.py，不得写死（原硬编码 1.0.0）"""
    import contextlib
    import io

    from repl.core import _display_width
    from version import VERSION

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        LightREPL().print_banner()
    art = buf.getvalue()

    assert f'版本: {VERSION}' in art
    assert '1.0.0' not in art, 'banner 又写死了版本字面量'
    # 边框对齐：所有内容行显示宽度必须一致（'╔' + 46 个 '═' + '╗' = 48 列）
    assert {_display_width(ln) for ln in art.splitlines() if ln.strip()} == {48}
