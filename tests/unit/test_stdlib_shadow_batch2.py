# -*- coding: utf-8 -*-
"""T-1784 影子清零第 2 批：7 个系统/进程类模块的结构性影子申报验证。

本批 7 个模块（环境/信号/线程/进程/外部命令/系统接口/性能）经实测均依赖 Python 生态原语
（os/sys/platform/signal/threading/subprocess/time/tracemalloc），按 bootstrap_rate.py docstring
「结构性影子」两条判定条件申报为结构性影子：保留 .py 权威真身、.light 不带纯光明魔数、
报告 docs/影子清零_第2批.md 逐条列出两条判定条件证据，且模块仍可正常导入。
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STDLIB_DIR = os.path.join(REPO_ROOT, "stdlib")
REPORT = os.path.join(REPO_ROOT, "docs", "影子清零_第2批.md")

STRUCTURAL = {
    "环境": ["os.environ", "platform.system", "platform.node", "os.cpu_count"],
    "信号": ["signal.signal", "signal.alarm", "signal.SIGTERM"],
    "线程": ["threading.Thread", "threading.Lock", "queue.Queue"],
    "进程": ["subprocess.Popen", "subprocess.run", "os.getpid"],
    "外部命令": ["subprocess.run", "subprocess.Popen", "subprocess.PIPE"],
    "系统接口": ["os.getcwd", "os.chdir", "platform.platform"],
    "性能": ["tracemalloc.start", "tracemalloc.get_traced_memory", "functools.wraps"],
}


@pytest.fixture(scope="module", autouse=True)
def _env():
    if os.path.join(REPO_ROOT, "src") not in sys.path:
        sys.path.insert(0, os.path.join(REPO_ROOT, "src"))
    if STDLIB_DIR not in sys.path:
        sys.path.insert(0, STDLIB_DIR)
    yield


def test_all_declared_in_report_with_two_conditions():
    assert os.path.isfile(REPORT)
    text = open(REPORT, "r", encoding="utf-8").read()
    assert "结构性影子" in text
    assert "判定条件" in text
    assert "bootstrap_rate.py" in text
    for name in STRUCTURAL:
        assert name in text, name
        assert f"stdlib/{name}.py" in text, name


def test_evidence_in_py_sources():
    for name, needles in STRUCTURAL.items():
        src = open(os.path.join(STDLIB_DIR, name + ".py"), "r", encoding="utf-8").read()
        for needle in needles:
            mod, attr = needle.split(".")
            assert (f"import {mod}" in src or f"from {mod} " in src), (name, mod)
            assert attr in src, (name, needle)


def test_structural_shadow_shape():
    """两条判定条件落盘：.py 真身仍在、.light 无纯光明魔数（不遮蔽 .py）。"""
    for name in STRUCTURAL:
        py_path = os.path.join(STDLIB_DIR, name + ".py")
        light_path = os.path.join(STDLIB_DIR, name + ".light")
        assert os.path.isfile(py_path), name
        assert os.path.isfile(light_path), name
        with open(light_path, "r", encoding="utf-8-sig") as fh:
            head = fh.readline() + fh.readline()
        assert "纯光明实现" not in head, f"{name}.light 不得带魔数（结构性影子）"


def test_modules_importable():
    import _light_import_hook as hook
    hook.install([STDLIB_DIR])
    for name in STRUCTURAL:
        mod = importlib.import_module(name)
        assert mod is not None
        assert str(getattr(mod, "__file__", "")).replace("\\", "/").endswith(name + ".py")
        assert len([n for n in dir(mod) if not n.startswith("_")]) > 3
