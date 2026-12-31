# -*- coding: utf-8 -*-
"""T-1791 DAP 断点/单步/变量 3 例实测：判定函数正反例 + 真跑集成分支。"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "dap_e2e_check.py"
REPORT = REPO / "docs" / "DAP实测报告_2027Q1.md"


def _load_tool():
    spec = importlib.util.spec_from_file_location("dap_e2e_check_tool", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------- 单元分支：判定函数正反例 ----------------
def test_judge_stopped_negative_and_positive():
    mod = _load_tool()
    # 未收到 stopped → 判红
    r = mod.judge_stopped([{"type": "event", "event": "initialized"}])
    assert r["ok"] is False and "未收到 stopped" in r["reason"]
    assert mod.judge_stopped([])["ok"] is False
    ev = {"type": "event", "event": "stopped", "body": {"reason": "breakpoint", "threadId": 1}}
    r2 = mod.judge_stopped([ev])
    assert r2["ok"] is True and r2["event"] is ev


def test_judge_breakpoint_hit():
    mod = _load_tool()
    ev = [{"type": "event", "event": "stopped"}]
    assert mod.judge_breakpoint_hit(ev, 9, 9)["ok"] is True
    assert mod.judge_breakpoint_hit(ev, 8, 9)["ok"] is False
    assert mod.judge_breakpoint_hit([], 9, 9)["ok"] is False
    assert mod.judge_breakpoint_hit(ev, None, 9)["ok"] is False


def test_judge_line_advanced_negative_and_positive():
    mod = _load_tool()
    # 行号未推进 → 判红
    r = mod.judge_line_advanced(9, 9)
    assert r["ok"] is False and "未推进" in r["reason"]
    assert mod.judge_line_advanced(9, 8)["ok"] is False
    assert mod.judge_line_advanced(None, 10)["ok"] is False
    assert mod.judge_line_advanced(9, 10)["ok"] is True


def test_judge_variables_negative_and_positive():
    mod = _load_tool()
    empty = {"body": {"variables": []}}
    assert mod.judge_variables(empty, "甲")["ok"] is False
    missing = {"body": {"variables": [{"name": "乙", "value": "4"}]}}
    r = mod.judge_variables(missing, "甲")
    assert r["ok"] is False and "未包含预期变量" in r["reason"]
    good = {"body": {"variables": [{"name": "甲", "value": "15"}, {"name": "乙", "value": "4"}]}}
    r2 = mod.judge_variables(good, "甲")
    assert r2["ok"] is True and r2["count"] == 2


def test_encode_parse_frames_roundtrip():
    mod = _load_tool()
    msgs = [{"seq": 1, "type": "request", "command": "initialize", "arguments": {}},
            {"type": "event", "event": "stopped", "body": {"reason": "breakpoint", "说明": "中文"}}]
    raw = b"".join(mod.encode_message(m) for m in msgs)
    assert mod.parse_frames(raw) == msgs
    assert mod.parse_frames(raw.replace(b"\r\n", b"\r\r\n"))[0]["seq"] == 1


# ---------------- 集成分支：真跑 3 例 ----------------
def test_integration_runs_three_cases():
    adapter = REPO / "debug-adapter" / "light_debug_adapter.py"
    if not adapter.is_file():
        pytest.skip("环境缺少 debug-adapter/light_debug_adapter.py，集成分支跳过")
    p = subprocess.run([sys.executable, str(SCRIPT), "--json"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    if p.returncode == 2:
        pytest.skip("DAP 集成环境不可用: " + (p.stdout + p.stderr)[:200])
    assert p.returncode in (0, 1), p.stdout[-1000:] + p.stderr[-500:]
    data = json.loads(p.stdout)
    assert data["schema"] == "light.dap_e2e_check/v1"
    assert data["summary"]["total"] == 3
    assert len(data["cases"]) == 3
    names = [c["name"] for c in data["cases"]]
    assert names == ["断点命中", "单步推进", "变量查看"]
    for c in data["cases"]:
        assert set(["sequence", "events", "responses", "checks", "failure_reasons", "passed"]).issubset(c.keys())
        # 每例真实启动了适配器并完成 initialize
        assert "initialize" in c["sequence"]
        assert c["responses"].get("initialize") is True
        # 通过与否必须与判定字段一致（诚实：当前实现缺口下 passed=False）
        assert c["passed"] in (True, False)
        if c["passed"]:
            assert c["checks"]["stopped_seen"]["ok"] is True


def test_report_exists_with_three_cases_and_gaps():
    assert REPORT.is_file(), "docs/DAP实测报告_2027Q1.md 缺失"
    text = REPORT.read_text(encoding="utf-8")
    for c in ("断点命中", "单步推进", "变量查看",
              "examples/L0_core/02_设_变量.light", "examples/L1_baihua/02_计算.light"):
        assert c in text, c
    assert "0/3" in text or "3/3" in text
    assert "诚实边界" in text and "VS Code" in text
    assert "缺口" in text and "debug-adapter/light_debug_adapter.py" in text
    assert "LightOutputCapture" in text and "RecursionError" in text
