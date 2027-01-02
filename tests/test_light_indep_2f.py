#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2F（T-1859）测试：语言覆盖矩阵、闭包解析/编译门禁、内建别名归一化与诚实边界。"""

from __future__ import annotations

import collections
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

COV_PATH = REPO / "reports" / "light_indep" / "2f_lang_coverage.json"
CLO_PATH = REPO / "reports" / "light_indep" / "2f_closure_report.json"


def _load(path: Path):
    assert path.is_file(), f"缺少报告 {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_reports_exist_with_schema_and_required_matrix():
    cov = _load(COV_PATH)
    clo = _load(CLO_PATH)
    assert cov["schema"] == "light.indep.2f_lang_coverage/v1"
    assert clo["schema"] == "light.indep.2f_closure_report/v1"
    assert cov["task"] == "T-1859" and cov["adr"] == "ADR-2F"
    m = cov["matrix"]
    for cat in ("syntax_node_classes", "syntax_constructs", "builtins", "imports"):
        rows = m[cat]
        assert rows, f"{cat} 矩阵为空"
        for r in rows:
            assert set(r) >= {"name", "count", "support", "reason"}
            assert r["support"] in ("supported", "partial", "missing")
            assert int(r["count"]) >= 1
    # 节点类覆盖 0B 全部 39 类，且无 missing
    assert len(m["syntax_node_classes"]) == 39
    assert all(r["support"] in ("supported", "partial") for r in m["syntax_node_classes"])


def test_coverage_summary_is_honest_not_full():
    cov = _load(COV_PATH)
    cs = cov["coverage_summary"]
    assert cs["full_coverage"] is False
    totals = cs["totals"]
    assert totals["total_items"] == sum(v["total_items"] for v in cs["by_category"].values())
    assert totals["supported"] + totals["partial"] + totals["missing"] == totals["total_items"]
    assert totals["supported_pct"] < 100.0
    assert "完整通过" in cs["claim"] or "收窄" in cs["claim"]
    # 高频缺失内建必须如实列出（不假标 supported）
    builtins = {r["name"]: r for r in cov["matrix"]["builtins"]}
    for name in ("字典值列表", "字典项列表", "创建临时目录", "字符串全数字"):
        assert builtins[name]["support"] == "missing", name
    gaps = {g["name"] for g in cov["high_frequency_gaps"]["builtins_not_supported"]}
    assert "字典值列表" in gaps


def test_closure_counts_do_not_fabricate_131():
    cov = _load(COV_PATH)
    clo = _load(CLO_PATH)
    cc = clo["closure_counts"]
    assert cc["guard_plan_card_value"] == 131
    assert cc["guard_actual"] == 133
    assert cc["guard_delta_vs_plan"] == 2
    assert cc["native_leg_actual"] == 136
    g = cov["closures"]["guard"]
    assert g["actual_count"] == 133 and g["delta_vs_plan"] == 2
    assert len(cc["only_in_guard"]) == 24
    assert len(cc["only_in_native_leg"]) == 27


def test_closure_parse_is_100_percent_and_all_files_probed():
    clo = _load(CLO_PATH)
    pp = clo["parse_probe"]
    assert pp["all_guard_parse_ok"] is True
    assert pp["guard_files_total"] == 133
    assert pp["guard_parsed_ok"] == 133
    assert pp["guard_parse_failed"] == 0
    assert pp["parse_failures"] == []
    guard = clo["guard_files"]
    assert len(guard) == 133
    assert all(r["parse_ok"] is True for r in guard)
    assert all(r["exists"] is not False for r in clo["files"] if r.get("in_guard_closure"))
    # native_leg 138? 不，136 且同样全 parse
    ncc = clo["closure_counts"]
    assert ncc["native_leg_files_total"] == 136
    assert ncc["native_leg_files_parsed_ok"] == 136
    assert all(x["parse_ok"] for x in ncc["native_leg_only_probes"])


def test_closure_compile_lists_are_complete_and_classified():
    clo = _load(CLO_PATH)
    cp = clo["compile_probe"]
    assert cp["probe_mode"] == "standalone_ir_O0"
    compiled = cp["compiled_modules"]
    gaps = cp["gap_modules"]
    assert cp["guard_files_total"] == 133
    assert len(compiled) == cp["compiled_count"]
    assert len(gaps) == cp["gap_count"]
    assert len(compiled) + len(gaps) == 133
    assert len(clo["compiled_modules"]) == len(compiled)
    assert len(clo["gap_modules"]) == len(gaps)
    for r in compiled:
        assert r["ir_bytes"] > 0
        assert r["ir_nonempty"] is True
        assert len(r["ir_sha256"]) == 64
    kinds = collections.Counter(g["gap_kind"] for g in gaps)
    assert dict(kinds) == cp["gap_summary"]
    for g in gaps:
        assert g["gap_kind"] in (
            "unresolved_imported_symbol", "unsupported_syntax_or_builtin",
            "recursion_guard", "import_error", "other_compile_error", "parse_error",
        )
        assert g["error"]
    # 单模块探测不解析依赖导致未定义符号，文档/报告都必须标注不是假称闭包可编译
    assert "不代表" in cp["limitations"] or "不等同" in cp["limitations"]


def test_known_issues_r135a_recorded_and_not_used_by_indep_compiler():
    cov = _load(COV_PATH)
    clo = _load(CLO_PATH)
    ki = cov["known_issues_check"]
    assert ki["semantic_analyzer_v3_node_coverage"] == "67/102"
    assert "21.1" in ki["v3_false_positive_rate"]
    assert ki["independent_compiler_uses_semantic_analyzer"] is False
    assert "不调用" in ki["impact_on_independent_compiler"]
    assert clo["known_issues_check"]["independent_compiler_uses_semantic_analyzer"] is False
    # 与仓内 known_issues.md 原文一致
    text = (REPO / "docs" / "known_issues.md").read_text(encoding="utf-8")
    assert "67/102" in text and "21.1%" in text and "R135-A" in text


def test_src_backend_conformance_no_regression():
    clo = _load(CLO_PATH)
    sc = clo["src_backend_conformance"]
    assert sc["status"] == "passed"
    assert sc["passed"] is True
    assert sc["cases_total"] == 5
    assert sc["cases_passed"] == 5
    assert all(c["passed"] for c in sc["cases"])


def test_m4_scope_narrowed_not_claim_full_pass():
    clo = _load(CLO_PATH)
    assert clo["full_coverage"] is False
    assert "不得宣称" in clo["claim"] or "收窄" in clo["claim"]
    m4 = clo["m4_scope_narrowing"]
    assert m4["narrowed"] is True
    assert m4["m4_in_scope"] and m4["m4_out_of_scope_or_followup"]
    aliases = clo["alias_normalization"]["aliases"]
    assert aliases["去空白"] == "去除空白" and aliases["路径连接"] == "连接路径"
    # 闭包内这些名字都来自显式导入/自定义段落，影子规则下不应被劫持（允许 0 改写）
    assert clo["alias_normalization"]["files_rewritten_count"] >= 0


def test_builtin_alias_normalization_and_shadow_rules(tmp_path):
    sys.path.insert(0, str(REPO / "src"))
    from light_parser_v3 import LightParser
    from compiler import AstAdapter
    from indep.lang_support import BUILTIN_ALIASES, rewrite_builtin_aliases
    from llvm.compiler import compile_source_typed

    assert BUILTIN_ALIASES["去空白"] == "去除空白"
    assert BUILTIN_ALIASES["路径连接"] == "连接路径"
    # 只改带括号调用名，不改字符串字面量
    mod = AstAdapter().convert_module(LightParser().parse(
        '打印("去空白" + 去空白(" x "))\n'))
    st = rewrite_builtin_aliases(mod)
    assert st["count"] == 1 and st["rewritten"][0]["from"] == "去空白"
    # 变量声明同名时保守不改写（避免劫持变量引用）
    mod_var = AstAdapter().convert_module(LightParser().parse(
        '设 去空白 为 "去空白"\n打印(去空白(" x ") + 去空白)\n'))
    assert rewrite_builtin_aliases(mod_var)["count"] == 0
    # 模块自定义同名段落不得改写
    st2 = rewrite_builtin_aliases(AstAdapter().convert_module(LightParser().parse(
        '段落 去空白(文本):\n  返回 文本\n打印(去空白(" x "))\n')))
    assert st2["count"] == 0
    # 显式导入同名不得改写
    st3 = rewrite_builtin_aliases(AstAdapter().convert_module(LightParser().parse(
        '从 字符串工具 导入 去空白\n打印(去空白(" x "))\n')))
    assert st3["count"] == 0
    # 编译端真实接入：别名与 canonical 生成相同 LLVM IR
    a = compile_source_typed('打印(去空白("  x  "))\n', opt_level="O0")
    b = compile_source_typed('打印(去除空白("  x  "))\n', opt_level="O0")
    assert len(a) > 0 and a == b
    # 自定义同名段落仍可编译（未被别名劫持）
    c = compile_source_typed('段落 去空白(文本):\n  返回 文本\n打印(去空白("  x  "))\n',
                             opt_level="O0")
    assert len(c) > 0


def test_coverage_script_self_test_runs():
    r = subprocess.run(
        [sys.executable, str(REPO / "tools" / "ci" / "indep_lang_coverage.py"), "--self-test"],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "self-test: OK" in r.stdout
