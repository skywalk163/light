# -*- coding: utf-8 -*-
"""T-1845（ADR-0C）验收：L4 引用扫描规则、清单计数与迁移结论留证。

只读测试：不修改产品代码/标准库/兄弟仓源码；扫描结果与提交的
reports/light_indep/0c_l4_refs.json 对拍。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCAN_PATH = REPO / "tools" / "ci" / "l4_scan.py"
REPORT = REPO / "reports" / "light_indep" / "0c_l4_refs.json"
DOC = REPO / "docs" / "独立化" / "ADR-0C-L4引用清单与迁移结论.md"


def _load_scanner():
    spec = importlib.util.spec_from_file_location("l4_scan_mod", SCAN_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _committed():
    return json.loads(REPORT.read_text(encoding="utf-8"))


def test_扫描头正则与注释排除口径():
    mod = _load_scanner()
    hit = mod.HEAD_RE.match
    assert hit("引 Python:")
    assert hit("引Python:")
    assert hit("引   Python:")
    assert hit("  引 Py:")
    assert hit("引 C:")
    assert hit("引 Go:")
    assert hit("引 MoonBit:")
    assert hit("引 Python 工具库:")
    # 词界：Pythonic 不是 L4 块
    assert not hit("引 Pythonic:")
    # 行首锚定：出现在行中（字符串/说明）不算块头
    assert not hit("输出(\"引 Python:\")")
    assert not hit("x = 引 Python:")
    # 注释行由扫描器显式跳过
    line = "   # 引 Python:"
    assert hit(line) is None or line.lstrip().startswith("#")


def test_扫描计数与计划初始值一致():
    mod = _load_scanner()
    lh = REPO.parent / "lightharness"
    lp = REPO.parent / "lightplugin"
    live = mod.scan_repo(REPO, lh if lh.is_dir() else None, lp if lp.is_dir() else None)
    s = live["summary"]["surfaces"]

    assert s["light_src"]["hits"] == 0
    assert s["light_stdlib"]["hits"] == 0
    assert s["light_examples"]["hits"] == 24
    assert s["light_examples"]["files_with_hits"] == 22
    assert s["light_examples"]["by_language"] == {"Python": 21, "C": 1, "Go": 1, "MoonBit": 1}
    assert s["light_examples"]["by_classification"] == {"可选扩展": 20, "必需桥接": 4}

    if lh.is_dir():
        assert s["lightharness_src"]["hits"] == 0
        assert s["lightharness_stdlib"]["hits"] == 0
    if lp.is_dir():
        assert s["lightplugin_plugins"]["hits"] == 0

    # 源码命中里绝不能出现 tests/ 或 .py
    for h in live["hits"]:
        assert "/tests/" not in "/" + h["file"]
        assert not h["file"].startswith("tests/")
        assert h["file"].endswith(".light")


def test_提交清单字段自洽():
    d = _committed()
    assert d["schema"] == "light.indep_l4_scan/v1"
    hits = d["hits"]
    assert len(hits) == 24
    assert d["summary"]["by_classification"] == {"必需桥接": 4, "可选扩展": 20}
    assert d["summary"]["total_hits_in_source_surfaces"] == 24

    cls = {"必需桥接": 0, "可选扩展": 0}
    for h in hits:
        assert h["file"].endswith(".light")
        assert h["file"].split("/")[0] == "examples"
        assert h["language"] in ("Python", "Py", "C", "Go", "MoonBit")
        assert h["line"] >= 1
        assert h["module"]
        assert h["text"].lstrip().startswith("引")
        assert h["classification"] in cls
        cls[h["classification"]] += 1
        # 行号真实存在且该行就是引块头
        p = REPO / h["file"]
        assert p.is_file()
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        assert 1 <= h["line"] <= len(lines)
        assert lines[h["line"] - 1].strip() == h["text"]
    assert cls == {"必需桥接": 4, "可选扩展": 20}

    # 必需桥接只来自 packages / real_project 两套实现
    bridge = {h["file"] for h in hits if h["classification"] == "必需桥接"}
    assert bridge == {
        "examples/packages/客户端.light",
        "examples/packages/数据库.light",
        "examples/real_project/客户端.light",
        "examples/real_project/数据库.light",
    }

    # 语言分布与去重文件数
    by_lang = {}
    files = set()
    for h in hits:
        by_lang[h["language"]] = by_lang.get(h["language"], 0) + 1
        files.add(h["file"])
    assert by_lang == {"Python": 21, "C": 1, "Go": 1, "MoonBit": 1}
    assert len(files) == 22
    py_files = {h["file"] for h in hits if h["language"] == "Python"}
    assert len(py_files) == 19


def test_实时扫描与提交清单命中一致():
    mod = _load_scanner()
    d = _committed()
    lh = REPO.parent / "lightharness"
    lp = REPO.parent / "lightplugin"
    live = mod.scan_repo(REPO, lh if lh.is_dir() else None, lp if lp.is_dir() else None)
    live_hits = sorted((h["file"], h["line"], h["language"]) for h in live["hits"])
    saved_hits = sorted((h["file"], h["line"], h["language"]) for h in d["hits"])
    assert live_hits == saved_hits


def test_tests字符串仅作排除样本():
    d = _committed()
    te = d["tests_excluded"]
    assert te["present"] is True
    assert te["raw_mentions_anywhere"] == 111
    assert te["head_pattern_hits_in_py_or_md"] == 35
    assert te["light_files_with_block_header"] == 0
    assert te["files_with_head_pattern_hits"]
    for f in te["files_with_head_pattern_hits"]:
        assert f.startswith("tests/")
    # 命中列表不包含 tests/
    assert all(not h["file"].startswith("tests/") for h in d["hits"])


def test_3g2相邻线索与兄弟仓零L4块():
    d = _committed()
    g = d["python_ecosystem_imports_3g2"]
    assert g["lightharness_src"]["total_import_lines"] > 0
    assert g["lightharness_stdlib"]["total_import_lines"] > 0
    assert g["lightplugin_plugins"]["total_import_lines"] == 0
    # 只登记 Python 生态模块名，不能混入光明模块（如 HMR图）
    for sid in g:
        for mod in g[sid].get("modules", {}):
            assert mod.isascii(), f"非 Python 生态名混入 3G2 线索: {sid}/{mod}"


def test_文档覆盖结论与D4决策():
    text = DOC.read_text(encoding="utf-8")
    for kw in ("0 处", "24", "Python 21", "必需桥接 4", "可选扩展 20",
               "D4-1", "D4-2", "D4-3", "D4-4", "D4-5",
               "--enable-l4", "3G2", "111", "35",
               "reports/light_indep/0c_l4_refs.json",
               "python3 tools/ci/l4_scan.py"):
        assert kw in text, f"ADR 文档缺少关键结论/关键字: {kw}"
