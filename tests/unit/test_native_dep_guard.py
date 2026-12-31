# -*- coding: utf-8 -*-
"""tools/ci/native_dep_guard.py 夹具测试（不依赖真实仓状态）。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "ci" / "native_dep_guard.py"


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def _write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def _fixture_a(tmp_path):
    """入口 → 本地模块 甲.light（导入 re）。"""
    root = tmp_path / "root"
    entry = tmp_path / "proj" / "入口.light"
    _write(entry, "从 甲 导入 运行。\n运行()。\n")
    _write(entry.parent / "甲.light", "导入 re\n段落 运行():\n  返回 1\n")
    return root, entry


def _fixture_b(tmp_path):
    root = tmp_path / "root"
    entry = tmp_path / "proj" / "入口.light"
    _write(entry, "从 甲 导入 运行。\n运行()。\n")
    _write(entry.parent / "甲.light", "从 乙 导入 值\n段落 运行():\n  返回 值()\n")
    _write(entry.parent / "乙.light", "段落 值():\n  返回 2\n")
    return root, entry


def test_fixture_a_python_dep_detected(tmp_path):
    root, entry = _fixture_a(tmp_path)
    p = _run("--entry", str(entry), "--root", str(root))
    assert p.returncode == 1, p.stdout + p.stderr
    assert "re" in p.stdout
    assert "甲.light:1" in p.stdout
    j = _run("--entry", str(entry), "--root", str(root), "--json")
    assert j.returncode == 1
    d = json.loads(j.stdout)
    assert d["ok"] is False
    dep = [x for x in d["python_dependencies"] if x["module"] == "re"][0]
    assert dep["allowed"] is False and dep["points"] == 1
    assert dep["references"][0]["line"] == 1
    assert d["closure_light_count"] == 2


def test_fixture_b_pure_light_pass(tmp_path):
    root, entry = _fixture_b(tmp_path)
    p = _run("--entry", str(entry), "--root", str(root))
    assert p.returncode == 0, p.stdout + p.stderr
    j = _run("--entry", str(entry), "--root", str(root), "--json")
    d = json.loads(j.stdout)
    assert d["ok"] is True
    assert d["closure_light_count"] == 3
    assert set(d["closure_modules"]) == {"入口.light", "甲.light", "乙.light"}
    assert d["python_dependencies"] == []


def test_fixture_c_allow_whitelist(tmp_path):
    root, entry = _fixture_a(tmp_path)
    allow = tmp_path / "allow.txt"
    _write(allow, "# 允许的 Python 依赖\nre\n")
    p = _run("--entry", str(entry), "--root", str(root), "--allow", str(allow))
    assert p.returncode == 0, p.stdout + p.stderr
    j = _run("--entry", str(entry), "--root", str(root), "--allow", str(allow), "--json")
    assert j.returncode == 0
    d = json.loads(j.stdout)
    assert d["ok"] is True
    assert d["allow"] == ["re"]
    dep = [x for x in d["python_dependencies"] if x["module"] == "re"][0]
    assert dep["allowed"] is True


def test_json_schema_fields(tmp_path):
    root, entry = _fixture_a(tmp_path)
    j = _run("--entry", str(entry), "--root", str(root), "--json")
    d = json.loads(j.stdout)
    for key in ("schema", "ok", "entry", "root", "closure_light_count",
                "closure_modules", "python_dependencies", "unresolved", "allow"):
        assert key in d, key
    assert d["schema"] == "light.native_dep_guard/v1"
    dep = d["python_dependencies"][0]
    for key in ("module", "allowed", "points", "spec", "references"):
        assert key in dep, key
    ref = dep["references"][0]
    for key in ("file", "line", "text"):
        assert key in ref, key


def test_missing_entry_returns_2(tmp_path):
    p = _run("--entry", str(tmp_path / "不存在.light"), "--root", str(tmp_path))
    assert p.returncode == 2
    j = _run("--entry", str(tmp_path / "不存在.light"), "--root", str(tmp_path), "--json")
    assert j.returncode == 2
    d = json.loads(j.stdout)
    assert d["ok"] is False and "error" in d
