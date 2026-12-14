# -*- coding: utf-8 -*-
"""T-0850 · `印`（print 的 L0 规范主形式）解析缺口验收。

背景（spec/light.spec.json）：`印` 是 print 的 L0 规范主形式，`打印` 是别名。
修复前 `印` 只靠 code_generator.builtin_map 在调用点映射，词法层把它发成
IDENTIFIER，不具备 KEYWORD 的元数信息，导致尾随表达式被切走；`打印` 全绿。

本卡要求下列 15 个形态在 src 后端（`light run` 默认腿）全部跑通且输出正确：
算术 / 关键字名内置调用 / 长度 / 下标 / 字典下标 / 一元负号 / 字面量 /
方法调用 / 段落调用 / 括号式 / 括号调用式。

harness 与 tests/unit/test_LH08_内置名与语义.py 同口径：LightParser +
PythonCodeGenerator（legacy 后端），进程内 exec 并捕获 stdout，不走子进程，
避免全量并行负载下的启动抖动。

红线（任务书）：
  * 不许为了让 `印` 通过而改坏 `打印`（1067 处存量用法零回归）；
  * 本卡只负责让代码真能跑，ai check 诊断由 T-0853 补；
  * 不动 `输出` / `打印输出` / `打印错误` 的语义。
"""
import contextlib
import io
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (_ROOT, os.path.join(_ROOT, 'src'), os.path.join(_ROOT, 'stdlib')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from light_parser_v3 import LightParser  # noqa: E402
from code_generator import PythonCodeGenerator  # noqa: E402


def _run(src: str) -> tuple[int, str, str]:
    """进程内跑一段光明源码，返回 (退出码, stdout, stderr)。

    编译/运行抛错时退出码记 1，stderr 带回原始异常，断言信息里便于定位。
    """
    module = LightParser().parse(src)
    py = PythonCodeGenerator(stdlib_dir=os.path.join(_ROOT, 'stdlib')).generate(
        module, is_main=True)
    buf = io.StringIO()
    err = io.StringIO()
    g = {'__name__': '__main__',
         '__file__': os.path.join(_ROOT, 'tests', 't0850.light')}
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            exec(compile(py, '<t0850>', 'exec'), g, g)
        return 0, buf.getvalue().strip(), err.getvalue().strip()
    except Exception as exc:  # noqa: BLE001 - 验收用例要把原始异常带进断言
        return 1, buf.getvalue().strip(), f'{type(exc).__name__}: {exc}'


# ── 15 个必跑形态 ──────────────────────────────────────────────────────────
# 每条：(用例名, 源码, 期望 stdout)。setup 行（设/段/类）与被测 `印` 行放在同一源里。

_LIST_SETUP = '设 列表 为 [1, 2, 3]\n'
_DICT_SETUP = '设 字典 为 {"键": 9}\n'
_PARA_SETUP = ('段 求值 接收 甲:\n'
               '    返回 甲*2\n')
_CLASS_SETUP = ('类 学生：\n'
                '  属性 姓名。\n'
                '  构造(姓名)：\n'
                '    己姓名 为 姓名。\n'
                '  段落 介绍：\n'
                '    返回 己姓名\n'
                '学生 等于 新建 学生("张三")\n')

_CASES = [
    ('算术表达式', '印 1+1', '2'),
    ('关键字名内置调用', '印 转整数("5")', '5'),
    ('关键字名内置_长度', '印 长("abc")', '3'),
    ('长度_列表', _LIST_SETUP + '印 长(列表)', '3'),
    ('调用后接运算', '印 转整数("5")+1', '6'),
    ('下标访问', _LIST_SETUP + '印 列表[0]', '1'),
    ('字典下标', _DICT_SETUP + '印 字典["键"]', '9'),
    ('一元负号', '印 -1', '-1'),
    ('小数字面量', '印 1.5', '1.5'),
    ('布尔字面量', '印 真', 'True'),
    ('字符串字面量', '印 "字面量"', '字面量'),
    ('方法调用', _CLASS_SETUP + '印 学生.介绍()', '张三'),
    ('用户段落调用', _PARA_SETUP + '印 求值(3)', '6'),
    ('括号式表达式', '印 (转整数("5")+1)', '6'),
    ('括号调用式', _LIST_SETUP + '印(长(列表))', '3'),
]


@pytest.mark.parametrize('name, source, expected', _CASES,
                         ids=[c[0] for c in _CASES])
def test_印主形式各形态(name, source, expected):
    rc, out, err = _run(source)
    assert rc == 0, f'`{name}` 运行失败（rc={rc}）：\n{out}\n{err}'
    assert out == expected, f'`{name}` 输出不符：期望 {expected!r}，实际 {out!r}'


# ── `打印` 存量回归对照（别名不得被提升主形式的改动带坏）──────────────────
# 任务书 1067 处 `打印` 用法零回归；这里钉住与 印 同型的四条形态。
_PRINT_CASES = [
    ('打印_长度', '打印 长("abc")', '3'),
    ('打印_下标', _LIST_SETUP + '打印 列表[0]', '1'),
    ('打印_调用后运算', '打印 转整数("5")+1', '6'),
    ('打印_负号', '打印 -1', '-1'),
]


@pytest.mark.parametrize('name, source, expected', _PRINT_CASES,
                         ids=[c[0] for c in _PRINT_CASES])
def test_打印别名不回归(name, source, expected):
    rc, out, err = _run(source)
    assert rc == 0, f'`{name}` 运行失败（rc={rc}）：\n{out}\n{err}'
    assert out == expected, f'`{name}` 输出不符：期望 {expected!r}，实际 {out!r}'
