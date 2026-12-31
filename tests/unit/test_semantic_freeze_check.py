# -*- coding: utf-8 -*-
"""tools/ci/semantic_freeze_check.py 的单元测试。

* 正例：对当前仓跑 check → exit 0；baseline 字段齐全（数量/ sha256 / 来源 / commit）。
* 反例（临时夹具）：删一个 L0 核心字 / 新增一个关键字 / 删一个 stdlib 模块 / 改内建名
  → check exit 1 且差异点被逐项点名。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "ci" / "semantic_freeze_check.py"
BASELINE = REPO / "tools" / "ci" / "semantic_freeze_baseline.json"


def _run(*args: str):
    proc = subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc


def _make_fixture(root: Path) -> Path:
    """造一个最小可抽取的「仓」：l0-core.md / keywords.py / code_generator.py / builtins.py / stdlib。"""
    (root / "docs" / "language").mkdir(parents=True)
    (root / "src" / "linter").mkdir(parents=True)
    (root / "stdlib" / "子").mkdir(parents=True)
    (root / "tools" / "ci").mkdir(parents=True)

    (root / "docs" / "language" / "l0-core.md").write_text(
        "# L0 核心字集\n\n"
        "## 变量（2字）\n\n"
        "| 关键字 | 语义 |\n|--------|------|\n"
        "| `设` | 变量声明 |\n| `为` | 赋值 |\n\n"
        "## 函数（1字）\n\n"
        "| 关键字 | 语义 |\n|--------|------|\n"
        "| `段` | 函数定义 |\n",
        encoding="utf-8", newline="\n",
    )
    (root / "src" / "keywords.py").write_text(
        "KEYWORDS_DEFINE = {'设', '为'}\n"
        "KEYWORDS_CONDITION = {'若'}\n"
        "KEYWORDS_LOOP = {'当'}\n"
        "KEYWORDS_FUNCTION = {'段'}\n"
        "KEYWORDS_TYPE = set()\n"
        "KEYWORDS_EXCEPTION = {'试'}\n"
        "KEYWORDS_CLASS = {'类'}\n"
        "KEYWORDS_MODULE = set()\n"
        "KEYWORDS_ASYNC = set()\n"
        "KEYWORDS_GENERATOR = set()\n"
        "KEYWORDS_MATCH = set()\n"
        "KEYWORDS_CONTEXT = set()\n"
        "KEYWORDS_EMBED = set()\n"
        "KEYWORDS_FFI = set()\n"
        "KEYWORDS_DECORATOR = set()\n"
        "KEYWORDS_LOGIC = {'且'}\n"
        "KEYWORDS_SPECIAL = {'真'}\n"
        "KEYWORDS_RESERVED = {'之'}\n"
        "BUILTIN_TYPES = {'整数', '文本'}\n",
        encoding="utf-8", newline="\n",
    )
    (root / "src" / "code_generator.py").write_text(
        "class PythonCodeGenerator:\n"
        "    def __init__(self):\n"
        "        self.builtin_map = {\n"
        "            '印': 'print',\n"
        "            '列表': 'list',\n"
        "        }\n",
        encoding="utf-8", newline="\n",
    )
    (root / "src" / "linter" / "builtins.py").write_text(
        "_CURATED_BUILTIN_NAMES = frozenset({'印', '整数'})\n"
        "_UNSPELLABLE_NAMES = frozenset({'坏名'})\n"
        "_UNRESOLVABLE_ALIASES = frozenset({'别名'})\n"
        "_CURATED_REMOVED = {'伪名': '不存在'}\n",
        encoding="utf-8", newline="\n",
    )
    (root / "stdlib" / "甲.light").write_text("# 甲\n导出 甲。\n", encoding="utf-8")
    (root / "stdlib" / "子" / "乙.light").write_text("# 乙\n导出 乙。\n", encoding="utf-8")
    return root


def _fixture_with_baseline(tmp_path: Path):
    root = _make_fixture(tmp_path / "repo")
    baseline = tmp_path / "baseline.json"
    p = _run("--root", str(root), "--write-baseline", str(baseline))
    assert p.returncode == 0, p.stdout + p.stderr
    return root, baseline


def test_current_repo_passes():
    p = _run("--root", str(REPO))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "通过" in p.stdout


def test_baseline_fields_complete():
    data = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert data["schema"] == "light.semantic_freeze.baseline/v1"
    assert isinstance(data["generated_from_commit"], str) and data["generated_from_commit"]
    for key in ("l0_core_chars", "builtin_names", "stdlib_modules"):
        face = data[key]
        assert face["count"] > 0, key
        assert len(face["sha256"]) == 64, key
        assert face["source"]["file"] and face["source"]["detail"], key
        assert len(face["items"]) == face["count"], key
    layers = data["keywords_by_layer"]
    assert len(layers) >= 10
    for name, face in layers.items():
        assert face["count"] == len(face["items"]), name
        assert len(face["sha256"]) == 64, name
        assert face["source"]["file"] == "src/keywords.py", name
        assert "行" in face["source"]["detail"], name
    # 实测冻结面数量（由真源决定）
    assert data["l0_core_chars"]["count"] == 44
    assert data["stdlib_modules"]["count"] == 126
    assert data["builtin_names"]["count"] > 300


def test_fixture_positive(tmp_path):
    root, baseline = _fixture_with_baseline(tmp_path)
    p = _run("--root", str(root), "--baseline", str(baseline), "--json")
    assert p.returncode == 0, p.stdout + p.stderr
    out = json.loads(p.stdout)
    assert out["ok"] is True
    assert out["counts"]["l0_core_chars"] == 3
    assert out["counts"]["stdlib_modules"] == 2


def test_remove_l0_char_fails(tmp_path):
    root, baseline = _fixture_with_baseline(tmp_path)
    p = root / "docs" / "language" / "l0-core.md"
    p.write_text(p.read_text(encoding="utf-8").replace("| `段` | 函数定义 |\n", ""),
                 encoding="utf-8", newline="\n")
    r = _run("--root", str(root), "--baseline", str(baseline), "--json")
    assert r.returncode == 1, r.stdout + r.stderr
    out = json.loads(r.stdout)
    assert out["ok"] is False
    l0 = [d for d in out["diffs"] if d["face"] == "l0_core_chars"][0]
    assert "段" in l0["removed"]
    assert "段" in r.stdout


def test_add_keyword_fails(tmp_path):
    root, baseline = _fixture_with_baseline(tmp_path)
    p = root / "src" / "keywords.py"
    p.write_text(p.read_text(encoding="utf-8").replace(
        "KEYWORDS_CONDITION = {'若'}", "KEYWORDS_CONDITION = {'若', '假如'}"),
        encoding="utf-8", newline="\n")
    r = _run("--root", str(root), "--baseline", str(baseline), "--json")
    assert r.returncode == 1, r.stdout + r.stderr
    out = json.loads(r.stdout)
    cond = [d for d in out["diffs"] if d["face"] == "keywords_by_layer.KEYWORDS_CONDITION"][0]
    assert cond["added"] == ["假如"]


def test_delete_stdlib_module_fails(tmp_path):
    root, baseline = _fixture_with_baseline(tmp_path)
    (root / "stdlib" / "子" / "乙.light").rename(root / "stdlib" / "子" / "丙.light")
    r = _run("--root", str(root), "--baseline", str(baseline), "--json")
    assert r.returncode == 1, r.stdout + r.stderr
    out = json.loads(r.stdout)
    mod = [d for d in out["diffs"] if d["face"] == "stdlib_modules"][0]
    assert mod["removed"] == ["子/乙"]
    assert mod["added"] == ["子/丙"]
    assert mod["renamed_candidates"] == ["子/乙 → 子/丙"]


def test_builtin_change_fails(tmp_path):
    root, baseline = _fixture_with_baseline(tmp_path)
    p = root / "src" / "code_generator.py"
    p.write_text(p.read_text(encoding="utf-8").replace(
        "'列表': 'list',", "'列表': 'list',\n            '新内置': 'x',"),
        encoding="utf-8", newline="\n")
    r = _run("--root", str(root), "--baseline", str(baseline), "--json")
    assert r.returncode == 1, r.stdout + r.stderr
    out = json.loads(r.stdout)
    bi = [d for d in out["diffs"] if d["face"] == "builtin_names"][0]
    assert bi["added"] == ["新内置"]


def test_missing_baseline_errors(tmp_path):
    root, _ = _fixture_with_baseline(tmp_path)
    r = _run("--root", str(root), "--baseline", str(tmp_path / "nope.json"))
    assert r.returncode == 2
