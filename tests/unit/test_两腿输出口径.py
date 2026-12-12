#!/usr/bin/env python3
"""T-0791 门禁：两腿 `输出` 对八类值逐字节一致。

口径（方案 A）：`输出`/`打印` 一律走光明字面——顶层布尔 `真/假`、空 `空`，
容器内布尔用 `true/false`、字符串带引号，和原生腿 `dv_to_string` 的
depth 口径对齐。本门禁**不做字面归一**，直接比 stdout 原文（只归一 CRLF）。
"""

from __future__ import annotations

import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (_ROOT, os.path.join(_ROOT, 'src'), os.path.join(_ROOT, 'stdlib'), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _对拍helper import 两腿原始输出, 编译运行原生, 跑转译腿  # noqa: E402


def _源码(体: str) -> str:
    return '段落 主:\n' + 体 + '\n\n主()\n'


# 八类值 + 题目里的派生形态
_用例 = {
    '真': '  输出(真)\n',
    '假': '  输出(假)\n',
    '空': '  输出(空)\n',
    '整数': '  输出(42)\n',
    '浮点': '  输出(3.5)\n',
    '字符串': '  输出("abc")\n',
    '列表': '  输出([1, 2])\n',
    '字典': '  输出({"a": 1})\n',
    '比较表达式': '  输出(1 == 1)\n',
    '转字符串真': '  输出(转字符串(真))\n',
    '容器内布尔/空/字符串': '  输出([真, 假, 空, "x"])\n',
    '字典内布尔/空': '  输出({"k": 真, "n": 空})\n',
    '嵌套容器': '  输出([[1, 2], {"a": "b"}])\n',
    '多参数': '  输出(真, 假, 空)\n',
}


@pytest.mark.parametrize('标签,体', list(_用例.items()))
def test_两腿输出逐字节一致(标签, 体):
    code = _源码(体)
    转译, 原生 = 两腿原始输出(code)
    assert 转译 == 原生, (
        f'{标签} 两腿 stdout 不一致:\n'
        f'  转译腿={转译!r}\n  原生腿={原生!r}'
    )


def test_转译腿不再是_Python_字面():
    """防回潮：转译腿不能再吐 True/False/None。"""
    out = 跑转译腿(_源码('  输出(真)\n  输出(假)\n  输出(空)\n'))
    assert [ln for ln in out.replace('\r', '').split('\n') if ln.strip()] == ['真', '假', '空']


def test_原生腿仍是光明字面():
    rc, out, err = 编译运行原生(_源码('  输出(真)\n  输出(假)\n  输出(空)\n'))
    assert rc == 0, f'原生腿 rc={rc}\nstderr={err[-300:]}'
    assert [ln for ln in out.replace('\r', '').split('\n') if ln.strip()] == ['真', '假', '空']


def test_多参数分隔符也一致():
    """`输出(真, 假)` 的默认分隔符必须一致（原生腿逐参数换行还是空格）。"""
    转译, 原生 = 两腿原始输出(_源码('  输出(真, 假)\n'))
    assert 转译 == 原生, f'多参数不一致: 转译={转译!r} 原生={原生!r}'
