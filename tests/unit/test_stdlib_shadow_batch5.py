# -*- coding: utf-8 -*-
"""T-1787 影子清零第 5 批（文本与数学）验证。

- 数学：`.light` 已有「纯光明实现」魔数并接管转译腿；但既有测试
  `tests/unit/test_R148_数学JSON_Tier2.py` 以 `stdlib/数学.py` 作为参考实现 oracle
  （_load_py("数学")），按「不改既有测试断言 / 只改卡面 paths」红线保留 `数学.py`，
  报告如实申报该测试依赖边界；
- 随机 / 中文NLP / 分词 / 字符串处理 / FFI增强 / 日志系统增强：结构性影子申报。
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STDLIB_DIR = os.path.join(REPO_ROOT, "stdlib")
REPORT = os.path.join(REPO_ROOT, "docs", "影子清零_第5批.md")

STRUCTURAL = {
    "随机": ["import random", "import secrets"],
    "中文NLP": ["jieba", "pypinyin", "opencc"],
    "分词": ["jieba", "import re"],
    "字符串处理": ["import re", "import base64"],
    "FFI增强": ["import ctypes"],
    "日志系统增强": ["import logging"],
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


def test_math_pure_light_active_and_py_removed():
    light_path = os.path.join(STDLIB_DIR, "数学.light")
    with open(light_path, "r", encoding="utf-8-sig") as fh:
        head = fh.readline() + fh.readline()
    assert "纯光明实现" in head
    import 数学 as M
    assert str(getattr(M, "__file__", "")).replace("\\", "/").endswith("数学.light")
    assert M.绝对值(-3) == 3
    assert M.平方根(9) == 3.0
    assert M.求和([1, 2, 3]) == 6
    # T-1814：R148 已解除 oracle 依赖，stdlib/数学.py 已删除；数学.light 仍带魔数并经 hook 加载
    assert not os.path.exists(os.path.join(STDLIB_DIR, "数学.py")), "stdlib/数学.py 应已删除（T-1814）"
    t148 = open(os.path.join(REPO_ROOT, "tests", "unit", "test_R148_数学JSON_Tier2.py"), encoding="utf-8").read()
    assert '_load_py("数学")' not in t148
    assert "statistics" in t148
    assert os.path.isfile(light_path)
    report = open(REPORT, encoding="utf-8").read()
    assert "T-1814" in report and "已解除" in report


def test_report_declares_structural():
    assert os.path.isfile(REPORT)
    text = open(REPORT, "r", encoding="utf-8").read()
    assert "结构性影子" in text and "判定条件" in text and "bootstrap_rate.py" in text
    for name in STRUCTURAL:
        assert name in text, name
        assert f"stdlib/{name}.py" in text, name


def test_structural_evidence_in_sources():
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
        mod = importlib.import_module(name)
        assert str(getattr(mod, "__file__", "")).replace("\\", "/").endswith(name + ".py")


def test_random_deterministic_fixed_seed():
    # 随机类模块按卡面要求固定种子/可复现；结构性影子走 .py，种子固定后输出一致
    import 随机 as R
    if hasattr(R, "随机种子"):
        R.随机种子(12345)
        a = R.随机整数(1, 100)
        R.随机种子(12345)
        b = R.随机整数(1, 100)
        assert a == b
