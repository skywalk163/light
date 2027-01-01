# -*- coding: utf-8 -*-
"""T-1790 LSP 补全/跳转 3 例实测：判定函数正反例 + 真实 LSP 集成分支。"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "lsp_e2e_check.py"
REPORT = REPO / "docs" / "LSP实测报告_2027Q1.md"


def _load_tool():
    spec = importlib.util.spec_from_file_location("lsp_e2e_check_tool", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------- 单元分支：分帧解析与判定函数正反例 ----------------
def test_encode_and_parse_frames_roundtrip():
    mod = _load_tool()
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "result": {"ok": True, "中文": "值"}},
        {"jsonrpc": "2.0", "id": 2, "result": {"items": [{"label": "印"}]}},
    ]
    raw = b"".join(mod.encode_message(m) for m in msgs)
    parsed = mod.parse_frames(raw)
    assert parsed == msgs


def test_parse_frames_tolerates_windows_crlf():
    mod = _load_tool()
    raw = mod.encode_message({"jsonrpc": "2.0", "id": 1, "result": None})
    raw_crlf = raw.replace(b"\r\n", b"\r\r\n")
    assert mod.parse_frames(raw_crlf)[0]["id"] == 1


def test_unwrap_response_nested():
    mod = _load_tool()
    inner = {"jsonrpc": "2.0", "id": 2, "result": {"items": [{"label": "a"}]}}
    outer = {"jsonrpc": "2.0", "id": 2, "result": inner}
    assert mod.unwrap_response(outer) is inner
    assert mod.unwrap_response({"jsonrpc": "2.0", "id": 3, "result": None})["id"] == 3


def test_judge_completion_positive_and_negative():
    mod = _load_tool()
    ok = mod.judge_completion({"result": {"isIncomplete": False, "items": [{"label": "印"}]}})
    assert ok["ok"] is True and ok["items_count"] == 1 and ok["labels_sample"] == ["印"]
    # 空补全 → 判红
    empty = mod.judge_completion({"result": {"isIncomplete": False, "items": []}})
    assert empty["ok"] is False and "0 项" in empty["reason"]
    # 缺 label → 判红
    nolabel = mod.judge_completion({"result": [{"kind": 1}]})
    assert nolabel["ok"] is False
    # 响应缺失 → 判红
    assert mod.judge_completion(None)["ok"] is False


def test_judge_definition_positive_and_negative():
    mod = _load_tool()
    uri = "file:///G:/proj/examples/a.light"
    good = {"result": {"uri": uri, "range": {"start": {"line": 1, "character": 0}, "end": {"line": 1, "character": 2}}}}
    r = mod.judge_definition(good, uri, 10)
    assert r["ok"] is True
    # definition 为空 → 判红
    r2 = mod.judge_definition({"result": None}, uri, 10)
    assert r2["ok"] is False and "返回空" in r2["reason"]
    # 行号越界 → 判红
    bad_line = {"result": {"uri": uri, "range": {"start": {"line": 12, "character": 0}, "end": {"line": 12, "character": 2}}}}
    r3 = mod.judge_definition(bad_line, uri, 10)
    assert r3["ok"] is False and "越界" in r3["reason"]
    # URI 不一致 → 判红
    other = {"result": {"uri": "file:///G:/proj/examples/b.light", "range": {"start": {"line": 1, "character": 0}, "end": {"line": 1, "character": 2}}}}
    assert mod.judge_definition(other, uri, 10)["ok"] is False


# ---------------- 集成分支：真跑 3 例 ----------------
def _require_lsp():
    lsp_main = REPO / "lsp" / "light_lsp_main.py"
    if not lsp_main.is_file():
        pytest.skip("环境缺少 lsp/light_lsp_main.py，集成分支跳过")
    return lsp_main


def test_integration_three_cases():
    _require_lsp()
    p = subprocess.run([sys.executable, str(SCRIPT), "--json"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    if p.returncode == 2 and "错误" in (p.stdout + p.stderr):
        pytest.skip("LSP 集成环境不可用: " + (p.stdout + p.stderr)[:200])
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-500:]
    data = json.loads(p.stdout)
    assert data["schema"] == "light.lsp_e2e_check/v1"
    # T-1812：原有 3 例 + 新增 1 例非 ASCII 原始载荷用例
    assert data["summary"]["total"] == 4 and data["summary"]["passed"] == 4
    assert len(data["cases"]) == 4
    names = [c["name"] for c in data["cases"]]
    assert names == ["L0_core_设变量", "L1_baihua_计算", "real_project_主程序", "非ASCII载荷"]
    files = {c["file"] for c in data["cases"]}
    assert any("L0_core" in f for f in files) and any("L1_baihua" in f for f in files) and any("real_project" in f or "blog_system" in f for f in files)
    for c in data["cases"]:
        assert c["passed"] is True
        assert c["completion"]["items_count"] > 0
        assert c["definition"]["ok"] is True
        proto = c["protocol"]
        # 交互式真实 UTF-8 传输 + 响应顶层无双重包装 + 帧头无 \r\r\n
        assert proto["interactive"] is True
        assert proto["non_ascii_raw_utf8"] is True
        assert proto["top_level_ok"] is True
        assert proto["init_capabilities_ok"] is True
        assert proto["no_double_crlf"] is True
        assert proto["nested_result"] is False


def test_report_exists_with_three_cases():
    assert REPORT.is_file(), "docs/LSP实测报告_2027Q1.md 缺失"
    text = REPORT.read_text(encoding="utf-8")
    for c in ("L0_core_设变量", "L1_baihua_计算", "real_project_主程序",
              "examples/L0_core/02_设_变量.light", "examples/L1_baihua/02_计算.light",
              "examples/real_project/主程序.light"):
        assert c in text, c
    assert "3/3 通过" in text  # T-1790 原始记录保留
    assert "不等于" in text and "VS Code" in text
