# -*- coding: utf-8 -*-
"""T-1785 影子清零第 3 批：文件与时间 7 模块验证。

- 文件系统：已有纯光明实现（魔数在首两行）→ 删除冗余 .py，经钩子加载 .light 并对拍核心行为；
- 临时文件 / 日期时间 / 时间管理 / 历法 / 日志 / 文件匹配：逐条申报结构性影子（.py 权威真源 +
  依赖 Python 生态原语，.light 不带魔数），报告逐条列证据，模块仍可正常导入。
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STDLIB_DIR = os.path.join(REPO_ROOT, "stdlib")
REPORT = os.path.join(REPO_ROOT, "docs", "影子清零_第3批.md")

STRUCTURAL = {
    "临时文件": ["tempfile.mkstemp", "tempfile.mkdtemp", "NamedTemporaryFile"],
    "日期时间": ["import datetime", "import time", "datetime."],
    "时间管理": ["threading.Timer", "datetime", "time.perf_counter"],
    "历法": ["lunardate", "LunarDate"],
    "日志": ["日志系统增强", "logging"],
    "文件匹配": ["glob.glob", "fnmatch.fnmatch"],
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


def test_filesystem_is_pure_light():
    assert not os.path.exists(os.path.join(STDLIB_DIR, "文件系统.py"))
    light_path = os.path.join(STDLIB_DIR, "文件系统.light")
    with open(light_path, "r", encoding="utf-8-sig") as fh:
        head = fh.readline() + fh.readline()
    assert "纯光明实现" in head
    import 文件系统 as F
    assert str(getattr(F, "__file__", "")).replace("\\", "/").endswith("文件系统.light")
    assert callable(F.读取文件) and callable(F.写入文件)


def test_filesystem_behavior(tmp_path):
    import 文件系统 as F
    p = str(tmp_path / "a.txt")
    F.写入文件(p, "hello world")
    assert F.文件存在(p) is True
    assert F.读取文件(p) == "hello world"
    assert F.文件大小(p) == len("hello world".encode("utf-8"))
    F.追加文件(p, "!")
    assert F.读取文件(p) == "hello world!"
    assert F.路径存在(str(tmp_path)) is True
    F.删除文件(p)
    assert F.文件存在(p) is False


def test_structural_reported_with_two_conditions():
    assert os.path.isfile(REPORT)
    text = open(REPORT, "r", encoding="utf-8").read()
    assert "结构性影子" in text and "判定条件" in text and "bootstrap_rate.py" in text
    for name in STRUCTURAL:
        assert name in text, name
        assert f"stdlib/{name}.py" in text, name


def test_structural_evidence_in_sources():
    for name, needles in STRUCTURAL.items():
        if name == "日志":
            # 日志.py 从 日志系统增强 导出；日志系统增强.py 用 Python logging
            src = open(os.path.join(STDLIB_DIR, "日志.py"), "r", encoding="utf-8").read()
            assert "日志系统增强" in src
            enh = open(os.path.join(STDLIB_DIR, "日志系统增强.py"), "r", encoding="utf-8").read()
            assert "logging" in enh
            continue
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
        mod = importlib.import_module(name)
        assert str(getattr(mod, "__file__", "")).replace("\\", "/").endswith(name + ".py")
