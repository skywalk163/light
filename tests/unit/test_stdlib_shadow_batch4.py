# -*- coding: utf-8 -*-
"""T-1786 影子清零第 4 批（网络与底层）验证。

本批 7 个模块：HTTP / socket / 网络 / 网络请求 / 分布式/节点网络 / 加密 / FFI。
逐条实测后：
- 6 个申报结构性影子（.py 权威契约真源 + Python 生态/C 扩展原语；.light 不带魔数或为原生腿实现）；
- socket 为平台大小写路由与原生腿纯光明实现的同名共存边界（socket.py 是 R155/L-215 顶层路由，
  删除会让 Windows `导入 Socket` 回归；socket.light 是原生腿纯光明实现带魔数，Python 腿受钩子
  标准库保护仍走 CPython socket）。
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STDLIB_DIR = os.path.join(REPO_ROOT, "stdlib")
REPORT = os.path.join(REPO_ROOT, "docs", "影子清零_第4批.md")

STRUCTURAL = {
    "HTTP": ["urllib.request", "urllib.parse", "urllib.error"],
    "网络": ["urllib.parse", "ipaddress", "socket"],
    "网络请求": ["urllib.request", "http.client"],
    "分布式/节点网络": ["asyncio", "hmac"],
    "加密": ["hashlib", "hmac", "secrets"],
    "FFI": ["ctypes"],
}


@pytest.fixture(scope="module", autouse=True)
def _hook():
    if os.path.join(REPO_ROOT, "src") not in sys.path:
        sys.path.insert(0, os.path.join(REPO_ROOT, "src"))
    if STDLIB_DIR not in sys.path:
        sys.path.insert(0, STDLIB_DIR)
    import _light_import_hook as hook
    hook.install([STDLIB_DIR])
    yield


def test_report_declares_all_seven():
    assert os.path.isfile(REPORT)
    text = open(REPORT, "r", encoding="utf-8").read()
    assert "结构性影子" in text and "判定条件" in text and "bootstrap_rate.py" in text
    for name in list(STRUCTURAL) + ["socket"]:
        assert name in text, name
        assert f"stdlib/{name}.py" in text, name
    assert "L-215" in text and "R155" in text


def test_structural_evidence_in_py_sources():
    for name, needles in STRUCTURAL.items():
        src = open(os.path.join(STDLIB_DIR, name + ".py"), "r", encoding="utf-8").read()
        for needle in needles:
            assert needle in src, (name, needle)


def test_structural_shape_and_importable():
    for name in STRUCTURAL:
        py_path = os.path.join(STDLIB_DIR, name + ".py")
        light_path = os.path.join(STDLIB_DIR, name + ".light")
        assert os.path.isfile(py_path) and os.path.isfile(light_path), name
        with open(light_path, "r", encoding="utf-8-sig") as fh:
            head = fh.readline() + fh.readline()
        assert "纯光明实现" not in head, f"{name}.light 不得带魔数"
        if "/" in name:
            # 子包路径（分布式/节点网络）：断言 .py 在且分布式包可导入
            assert name.split("/")[0] in sys.modules or importlib.import_module(name.split("/")[0]) is not None
            continue
        mod = importlib.import_module(name)
        assert str(getattr(mod, "__file__", "")).replace("\\", "/").endswith(name + ".py")


def test_socket_boundary_intact():
    py_path = os.path.join(STDLIB_DIR, "socket.py")
    light_path = os.path.join(STDLIB_DIR, "socket.light")
    assert os.path.isfile(py_path), "socket.py 是 R155/L-215 顶层路由，不得删除"
    assert os.path.isfile(light_path)
    src = open(py_path, "r", encoding="utf-8").read()
    assert "lightpub.Socket" in src and "SO_REUSEADDR" in src
    lsrc = open(light_path, "r", encoding="utf-8-sig").read()
    assert "纯光明实现" in "\n".join(lsrc.splitlines()[:2])
    assert "socket_create" in lsrc or "socket_常量" in lsrc


def test_offline_imports_do_not_hit_network():
    # 仅断言可导入与代表性纯离线导出存在（不发起任何网络调用）
    import 加密
    import FFI
    import HTTP
    assert callable(getattr(加密, "哈希", None)) or len(dir(加密)) > 10
    assert len(dir(FFI)) > 10
    assert len(dir(HTTP)) > 5
