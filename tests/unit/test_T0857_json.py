# -*- coding: utf-8 -*-
"""T-0857 标杆包：JSON核心 解析/序列化/美化/取值/设置值，与 Python json 逐字节对拍。"""

from __future__ import annotations

import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_STDLIB = os.path.join(_ROOT, 'stdlib')
for _p in (os.path.join(_ROOT, 'src'), _STDLIB, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _light_import_hook  # noqa: E402

_light_import_hook.install([_STDLIB])

import JSON核心 as J  # noqa: E402

# 20 组边界：中文 / 嵌套 / null / 大数 / 转义 / 空容器 / 布尔 / 浮点
CASES = [
    {"中文": "你好，世界"},
    {"嵌套": {"a": [1, 2, {"b": None}]}},
    [1, 2, 3, 4],
    [],
    {},
    {"空列表": [], "空字典": {}},
    None,
    True,
    False,
    {"大数": 9007199254740993},
    {"负数": -42, "浮点": 3.5},
    {"科学": 1e-7},
    "纯文本",
    {"转义": '引号"反斜杠\\换行\n制表\t'},
    {"控制": "\x01\x02"},
    {"嵌套数组": [[[[1]]]]},
    {"混合": [None, True, False, 0, "", [], {}]},
    {"unicode": "𠮷野家"},
    {"多键": {"b": 1, "a": 2, "c": 3}},
    [{"id": i, "名": f"第{i}个"} for i in range(3)],
]


@pytest.mark.parametrize('值', CASES, ids=[f'case{i}' for i in range(len(CASES))])
def test_序列化与_json_dumps_逐字节一致(值):
    assert J.序列化(值) == json.dumps(值, ensure_ascii=False)


@pytest.mark.parametrize('值', CASES, ids=[f'case{i}' for i in range(len(CASES))])
def test_解析与_json_loads_等价(值):
    文本 = json.dumps(值, ensure_ascii=False)
    结果 = J.解析(文本)
    assert 结果 == 值
    # 再序列化回字符串，逐字节一致
    assert J.序列化(结果) == 文本


@pytest.mark.parametrize('缩进', [2, 4])
def test_美化与_json_dumps_indent_一致(缩进):
    值 = CASES[1]
    assert J.序列化缩进(值, 缩进) == json.dumps(值, ensure_ascii=False, indent=缩进)


def test_取值_字典与数组路径():
    值 = J.解析('{"用户": [{"名": "张三"}, {"名": "李四"}]}')
    assert J.取值(值, "用户.0.名") == "张三"
    assert J.取值(值, "用户.1.名") == "李四"


def test_设置值_原地修改():
    值 = J.解析('{"a": [1, 2], "b": {"c": "旧"}}')
    同根 = J.设置值(值, "b.c", "新")
    assert 同根 is 值
    J.设置值(值, "a.1", 99)
    assert J.序列化(值) == '{"a": [1, 99], "b": {"c": "新"}}'


def test_错误路径_非法JSON():
    with pytest.raises(Exception):
        J.解析("{不是 json}")


def test_错误路径_取值路径不存在():
    with pytest.raises(Exception):
        J.取值({"a": 1}, "a.b")


def test_错误路径_设置值下标越界():
    with pytest.raises(Exception):
        J.设置值({"a": [1]}, "a.5", 2)
