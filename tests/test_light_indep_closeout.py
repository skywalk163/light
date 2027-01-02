# -*- coding: utf-8 -*-
"""T-1881（ADR-VERIFY）：light-indep 系列收官只读验收与反证。

覆盖：
1. 全系列 38 张卡（T-1843..T-1880 / ADR-0A..4F）的 ADR 文档、可复跑测试与 Hive summary 齐全，
   未验证/pending 项如实登记，不把 blocked/pending 写成通过；
2. 各里程碑出口证据（M0 / M1a / M1b / M2 / M3 / M4a / M4b）与不可砍项证据
   （3C2a/3C2b TLS、3F L4、3G2 依赖清零+D8/D13、3G3 无 Python CI、3H 核心静态注册、D12）；
3. 口径数字（121/126、109/54、96/136、131→133 闭包修订、76/77/163 与旧 154 废止）不混写；
4. 反证：改坏旧 built_from_commit / 降指标被基线门禁拒绝；D8 改一处 hash 漂移检查变红。
本文件只读验收，不修改任何业务代码/文档/报告。
"""
from __future__ import annotations

import copy
import csv
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
REPORTS = REPO / "reports" / "light_indep"
ADR_DIR = REPO / "docs" / "独立化"

# T-号 → ADR 编号（与任务卡一一对应）
TASK_ADR = {
    1843: "0A", 1844: "0B", 1845: "0C", 1846: "0D", 1847: "0E", 1848: "0F", 1849: "0G",
    1850: "1A", 1851: "1B", 1852: "1C", 1853: "1D",
    1854: "2A", 1855: "2B", 1856: "2C", 1857: "2D", 1858: "2E", 1859: "2F",
    1860: "3A", 1861: "3B", 1862: "3C1", 1863: "3D", 1864: "3E1", 1865: "3E2",
    1866: "3E3", 1867: "3C2", 1868: "3C2b", 1869: "3F", 1870: "3G1", 1871: "3G2",
    1872: "3G3", 1873: "3H",
    1874: "4A", 1875: "4B1", 1876: "4B2", 1877: "4C", 1878: "4D", 1879: "4E", 1880: "4F",
}


def _json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _report(name: str):
    return _json(REPORTS / name)


def _text(path: Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def _workspace_candidates():
    out = []
    for env in ("LIGHT_INDEP_WORKSPACE", "LIGHT_INDEP_ROOT"):
        v = os.environ.get(env)
        if v:
            out.append(Path(v))
    try:
        p = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, timeout=30,
        )
        if p.returncode == 0 and p.stdout.strip():
            common = Path(p.stdout.strip())
            repo_root = common.parent if common.name == ".git" else common
            out.append(repo_root.parent)
    except Exception:
        pass
    out += [REPO.parent, Path.home() / "dswork"]
    seen, res = set(), []
    for p in out:
        rp = os.path.realpath(str(p))
        if rp not in seen and os.path.isdir(rp):
            seen.add(rp)
            res.append(Path(rp))
    return res


def _find_repo(name: str, marker: str):
    env_key = "LIGHT_INDEP_" + name.upper().replace("-", "_")
    vals = []
    if os.environ.get(env_key):
        vals.append(Path(os.environ[env_key]))
    vals += [_workspace_candidates()[0] / name] if _workspace_candidates() else []
    vals += [b / name for b in _workspace_candidates()]
    for p in vals:
        if (p / marker).exists():
            return p
    raise AssertionError(f"找不到兄弟仓 {name}（需要 {marker}）")


def _lh() -> Path:
    return _find_repo("lightharness", "docs/独立化/ADR-4E-lightharness无Python验收.md")


def _lp() -> Path:
    return _find_repo("lightplugin", "docs/独立化/ADR-4D-lightplugin回归.md")


def _hive() -> Path:
    return _find_repo("hive", "results/T-1843.json")


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. ADR / 测试 / Hive summary 齐全与诚实性
# ---------------------------------------------------------------------------

def test_all_card_adr_tests_and_hive_summaries_exist():
    lh, lp, hive = _lh(), _lp(), _hive()
    assert len(TASK_ADR) == 38
    assert len(list(ADR_DIR.glob("ADR-*.md"))) == 32
    assert len(list((lh / "docs/独立化").glob("ADR-*.md"))) == 5
    assert len(list((lp / "docs/独立化").glob("ADR-*.md"))) == 1

    for tid, code in TASK_ADR.items():
        base = lh if tid in (1868, 1871, 1873, 1879, 1880) else (lp if tid == 1878 else REPO)
        docs = sorted((base / "docs" / "独立化").glob(f"ADR-{code}-*.md"))
        assert len(docs) == 1, f"T-{tid} ADR-{code} 文档不唯一: {docs}"
        doc_text = _text(docs[0])
        assert len(doc_text) > 500, f"{docs[0].name} 内容过短"
        assert f"ADR-{code}" in doc_text, f"{docs[0].name} 缺少 ADR 编号"
        assert "pytest" in doc_text or "python" in doc_text.lower(), \
            f"{docs[0].name} 缺少可复跑命令线索"
        # 38 张卡除 0F（成稿未写卡号，按文件名与 ADR 编号核对）外均应在正文写出任务卡号
        if tid != 1848:
            assert f"T-{tid}" in doc_text, f"{docs[0].name} 缺少 T-{tid}"

        # 可复跑测试文件存在
        test_code = "3c2a" if tid == 1867 else code.lower()
        test_path = base / "tests" / f"test_light_indep_{test_code}.py"
        assert test_path.is_file(), f"T-{tid} 缺少可复跑测试 {test_path}"

        # Hive summary 与验证结果存在且 done / verify 0
        res = _json(hive / "results" / f"T-{tid}.json")
        assert res["status"] == "done", f"T-{tid} 状态非 done: {res['status']}"
        assert res["exit_code"] == 0, f"T-{tid} exit_code={res['exit_code']}"
        assert res["verify"], f"T-{tid} 缺少 verify 记录"
        assert all(v.get("code") == 0 for v in res["verify"]), f"T-{tid} verify 非 0"
        s = res.get("summary") or ""
        assert len(s) > 200, f"T-{tid} summary 过短"
        assert f"T-{tid}" in s or f"ADR-{code}" in s, f"T-{tid} summary 未写卡号/ADR"

    # 典型未验证/pending 卡的 summary 如实登记，不把未验证写成通过
    s1853 = _json(hive / "results/T-1853.json")["summary"]
    assert "M1a" in s1853 and "未验证" in s1853 and "M1a 通过" not in s1853
    s1859 = _json(hive / "results/T-1859.json")["summary"]
    assert "full_coverage=false" in s1859 and "不写“完整通过”" in s1859
    s1868 = _json(hive / "results/T-1868.json")["summary"]
    assert "未验证" in s1868 and "xfail" in s1868
    s1871 = _json(hive / "results/T-1871.json")["summary"]
    assert "degraded" in s1871 and "synced 29" in s1871 and "132" in s1871 and "129" in s1871
    s1872 = _json(hive / "results/T-1872.json")["summary"]
    assert "partial" in s1872 and "untested" in s1872
    s1873 = _json(hive / "results/T-1873.json")["summary"]
    assert "未实现" in s1873 and "不伪装成功" in s1873
    s1878 = _json(hive / "results/T-1878.json")["summary"]
    assert "76/77/163" in s1878 and "未验证" in s1878
    s1879 = _json(hive / "results/T-1879.json")["summary"]
    assert "blocked" in s1879 and "pending" in s1879 and "M4a 通过" not in s1879
    assert "M4a passed" not in s1879
    s1880 = _json(hive / "results/T-1880.json")["summary"]
    assert "未验证" in s1880


# ---------------------------------------------------------------------------
# 2. 反证：基线过期/降指标必须判红；D8 改一处 hash 必须判红
# ---------------------------------------------------------------------------

def test_counterproof_stale_baseline_and_metric_regression_rejected():
    m = _load_module(REPO / "tools" / "ci" / "indep_baseline_compare.py",
                     "indep_baseline_compare_closeout")
    res = m.evaluate_stored(REPO)
    assert res["ok"] is True, res.get("violations")
    assert res["violations"] == []
    for bid in ("llvm_stdlib_readiness", "native_run_readiness", "bootstrap_rate", "native_product"):
        ck = res["baseline_checks"][bid]
        assert ck["commit_reachable"] is True
        assert ck["built_from_commit"]
        assert ck["violations"] == []

    stored = m.load_stored(REPO)
    # 反证 1：改坏旧 built_from_commit（不存在的 sha）必须被拒
    bad_commit = copy.deepcopy(stored)
    bad_commit["llvm_stdlib_readiness"]["built_from_commit"] = "0" * 40
    r1 = m.evaluate_snapshot(bad_commit, stored, REPO)
    assert r1["ok"] is False
    v1 = [x for x in r1["violations"] if x["baseline"] == "llvm_stdlib_readiness" and x["rule"] == "commit"]
    assert len(v1) == 1 and "不存在或不可解析" in v1[0]["message"]
    assert r1["baseline_checks"]["llvm_stdlib_readiness"]["commit_reachable"] is False

    # 反证 2：降指标/劣化指标必须逐项判红
    mutations = [
        ("llvm_stdlib_readiness", "ready", lambda v: v - 1),
        ("native_run_readiness", "runnable", lambda v: v - 1),
        ("bootstrap_rate", "shadow_count", lambda v: v + 1),
        ("bootstrap_rate", "file_dim_rate", lambda v: v - 0.01),
        ("native_product", "matrix_passed", lambda v: v - 1),
        ("native_product", "cli_broken", lambda v: v + 1),
    ]
    for bid, key, fn in mutations:
        snap = copy.deepcopy(stored)
        snap[bid][key] = fn(snap[bid][key])
        r = m.evaluate_snapshot(snap, stored, REPO)
        assert r["ok"] is False, f"{bid}.{key} 劣化应判红"
        hits = [x for x in r["violations"] if x["baseline"] == bid and x["key"] == key]
        assert len(hits) == 1, (bid, key, r["violations"])


def test_counterproof_d8_single_hash_mutation_turns_red(tmp_path):
    lh = _lh()
    drift = lh / "scripts" / "check_stdlib_drift.py"
    manifest_path = lh / "native_stubs" / "d8_stdlib_manifest.json"
    manifest = _json(manifest_path)
    assert manifest["summary"] == {"lh_light_files": 119, "synced": 29, "fork": 90, "deferred": 12}

    # 真实快照当前应为绿
    p = subprocess.run([sys.executable, str(drift)], cwd=str(lh),
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "lh=119 synced=29 fork=90 deferred=12" in p.stdout and "OK" in p.stdout

    # 反证：只改 synced 中一处登记 hash → 必红（exit 1，同步漂移）
    synced_rel = sorted(manifest["synced"])[0]
    bad_synced = copy.deepcopy(manifest)
    bad_synced["synced"][synced_rel] = "0" * 64
    ms = tmp_path / "d8_bad_synced.json"
    ms.write_text(json.dumps(bad_synced, ensure_ascii=False), encoding="utf-8")
    r1 = subprocess.run(
        [sys.executable, str(drift), "--lh-stdlib", str(lh / "stdlib"),
         "--manifest", str(ms), "--json"],
        cwd=str(lh), capture_output=True, text=True, timeout=120,
    )
    assert r1.returncode == 1, r1.stdout + r1.stderr
    d1 = json.loads(r1.stdout)
    assert d1["ok"] is False
    assert any("同步漂移" in e and synced_rel in e for e in d1["errors"]), d1["errors"]

    # 反证：只改 fork 中一处登记 hash → 必红（exit 1，fork 漂移）
    fork_rel = sorted(manifest["fork"])[0]
    bad_fork = copy.deepcopy(manifest)
    bad_fork["fork"][fork_rel]["sha256"] = "f" * 64
    mf = tmp_path / "d8_bad_fork.json"
    mf.write_text(json.dumps(bad_fork, ensure_ascii=False), encoding="utf-8")
    r2 = subprocess.run(
        [sys.executable, str(drift), "--lh-stdlib", str(lh / "stdlib"),
         "--manifest", str(mf), "--json"],
        cwd=str(lh), capture_output=True, text=True, timeout=120,
    )
    assert r2.returncode == 1, r2.stdout + r2.stderr
    d2 = json.loads(r2.stdout)
    assert d2["ok"] is False
    assert any("fork 漂移" in e and fork_rel in e for e in d2["errors"]), d2["errors"]


# ---------------------------------------------------------------------------
# 3. 口径数字未被混写
# ---------------------------------------------------------------------------

def test_number_canon_and_revisions_not_conflated():
    lh, lp = _lh(), _lp()

    # 121/126：light stdlib 顶层 121 / 含子目录 126
    light_rows = list(csv.DictReader((REPORTS / "0b_stdlib_inventory.csv").open(encoding="utf-8")))
    lh_rows = list(csv.DictReader((REPORTS / "0b_lh_stdlib_inventory.csv").open(encoding="utf-8")))
    lp_rows = list(csv.DictReader((REPORTS / "0b_lightpub_inventory.csv").open(encoding="utf-8")))
    assert len(light_rows) == 126
    assert sum(1 for r in light_rows if r["层级"] == "顶层") == 121
    assert sum(1 for r in light_rows if r["层级"] == "子目录") == 5
    assert len(lh_rows) == 96
    assert sum(1 for r in lh_rows if r["层级"] == "顶层") == 92
    assert sum(1 for r in lh_rows if r["层级"] == "子目录") == 4
    assert len(lp_rows) == 114
    adr0b = _text(ADR_DIR / "ADR-0B-盘点与基线重跑.md")
    for needle in ("126 行（顶层 121 + 子目录 5）", "96 行（顶层 92 + 子目录 4", "136 个", "guard 闭包 133", "131"):
        assert needle in adr0b, needle

    # 131 初始口径 vs 实测 133（+2）与 native_leg 136 分列
    usage = _report("0b_closure_lang_usage.json")
    g = usage["closures"]["guard"]
    assert g["count"] == 133 and g["plan_card_value"] == 131 and g["delta_vs_plan"] == 2
    assert g["official_scan_closure_light_count"] == 133 and g["matches_official"] is True
    assert usage["closures"]["native_leg_paths"]["count"] == 136
    c2f = _report("2f_closure_report.json")
    cc = c2f["closure_counts"]
    assert cc["guard_actual"] == 133 and cc["guard_plan_card_value"] == 131
    assert cc["guard_delta_vs_plan"] == 2 and cc["native_leg_actual"] == 136

    # 109/54：lightpub 文档 109 篇 / Python 模块 54 个 / 清单 114 行，不相加不混同
    g1 = _report("3g1_lightpub_status.json")
    meth = g1["methodology"]
    assert meth["docs_lightpub_md_count"] == 109
    assert meth["stdlib_lightpub_python_module_count"] == 54
    assert meth["stdlib_lightpub_light_count"] == 0
    assert meth["inventory_rows"] == 114
    assert "109" in meth["disclaimer"] and "54" in meth["disclaimer"] and "!=" in meth["disclaimer"]
    adr3g1 = _text(ADR_DIR / "ADR-3G1-lightpub原生验证.md")
    assert "109" in adr3g1 and "54" in adr3g1 and "不是一一对应" in adr3g1

    # 96/136 旧盘点 → D8 修订值 119=29+90 / deferred 12 / canonical 126
    d8 = _json(lh / "native_stubs/d8_stdlib_manifest.json")
    assert d8["canonical_stdlib_light_count"] == 126
    assert d8["summary"] == {"lh_light_files": 119, "synced": 29, "fork": 90, "deferred": 12}
    assert len(d8["synced"]) == 29 and len(d8["fork"]) == 90 and len(d8["deferred"]) == 12
    assert 29 + 90 == 119
    adr3g2 = _text(lh / "docs/独立化/ADR-3G2-依赖清零与D8D13同步.md")
    for needle in ("原 96 个", "119", "synced", "29", "fork", "90", "deferred", "12", "126"):
        assert needle in adr3g2, needle

    # 76/77/163 冻结口径与旧 154 不再作门禁
    inv = _json(lp / "插件清单.json")
    table = _json(lp / "集成/工具总表.json")
    assert len(inv["plugins"]) == 76 and all(p["status"] == "done" for p in inv["plugins"])
    assert table["plugin_count"] == 77 and table["total_tools_registered"] == 163
    assert table["conflict_count"] == 0 and table["empty_properties_list_count"] == 0
    adr4d = _text(lp / "docs/独立化/ADR-4D-lightplugin回归.md")
    m = re.search(r"```json\n(.*?)\n```", adr4d, re.S)
    assert m, "ADR-4D 缺少内嵌机器可读报告"
    rep4d = json.loads(m.group(1))
    assert rep4d["schema"] == "lightplugin.indep_4d_report/v1"
    assert rep4d["frozen_counts"] == {
        "inventory_plugins": 76, "registered_plugins": 77, "registered_tools": 163,
        "tool_name_conflicts": 0, "empty_properties_list_count": 0,
    }
    assert sum(c["tool_count"] for c in rep4d["python_bridge_compat"]) == 8
    assert len(rep4d["python_bridge_compat"]) == 3
    assert rep4d["no_python_candidates"] == {"plugins": 74, "tools": 155}
    assert rep4d["verification"]["no_python_clean_machine"]["status"] == "未验证"
    for rel in ("README.md", "集成/README.md"):
        txt = _text(lp / rel)
        assert "76/77/163" in txt and "163" in txt and "77" in txt and "76" in txt
        assert "154" not in txt and "74/74" not in txt and "74 个插件" not in txt
    assert "76/77/163" in _text(lp / "集成/生产挂载.light")
    assert 'assert "154" not in text' in _text(lp / "tests/test_light_indep_4d.py")


# ---------------------------------------------------------------------------
# 4. 里程碑出口：M0 / M1a / M1b / M2
# ---------------------------------------------------------------------------

def test_milestones_m0_and_m1_exit_evidence():
    # M0：契约冻结、盘点、D1/D3/D7/D9/D10/D12 决策
    b0 = _report("0b_baseline_compare.json")
    assert b0["ok"] is True and b0["violations"] == []
    assert set(b0["baseline_checks"]) == {
        "llvm_stdlib_readiness", "native_run_readiness", "bootstrap_rate", "native_product"}
    for bid, ck in b0["baseline_checks"].items():
        assert ck["ok"] is True and ck["commit_reachable"] is True and ck["violations"] == [], bid
        assert ck["built_from_commit"]
    d0 = _report("0d_spike_result.json")
    assert d0["verdict"] == "yes" and d0["d1"]
    assert d0["t0"]["passed"] is True and d0["t1"]["passed"] is True
    assert len(d0["gaps"]) == 5
    e0 = _report("0e_startup_bench.json")
    dec = e0["decision"]
    assert dec["X"] == "原生 runner/编译执行" and dec["Y"] == "原生 llvm-typed/native"
    assert dec["inputs"]["startup_gate_passed"] is True
    assert dec["inputs"]["package_budget_passed"] is True
    assert set(dec["inputs"]["unmeasured_platforms"]) == {"win32", "darwin"}
    rows = e0["d7_matrix"]["rows"]
    assert len(rows) == 8
    assert any(r["command"].startswith("light run <file>") and r["default_backend"] == "llvm-typed" for r in rows)
    assert any(r["command"].startswith("light compile <file>") and r["default_backend"] == "llvm-typed" for r in rows)
    assert all(r["platform_precondition"] for r in rows)
    f0 = _report("0f_toolchain_probe.json")
    assert f0["decision"] == "B" and f0["rule"] == "bundle_private_clang_lld"
    assert f0["customer_no_python_no_clang_ok"] is True
    g0 = _report("0g_cli_matrix.json")
    s0 = g0["summary"]
    assert s0["actual_total"] == 24 and s0["card_listed_total"] == 22
    assert s0["by_category"] == {"native_no_python": 14, "python_compat_explicit": 5, "defer_or_delete": 5}
    budget = g0["lightharness_modification_budget"]
    assert budget["files_max"] == 10 and budget["lines_max"] == 500
    assert "build_native_release.py" in g0["release_chain_d12"]["script"]
    assert len(g0["runners"]) == 2
    assert "D12" in _text(ADR_DIR / "ADR-0G-CLI与runner兼容面D10.md")

    # M1a / M1b：macOS 实测 M1b，Windows/Linux 与整体 M1a 如实未验证
    m1 = _report("1d_m1_report.json")
    assert m1["schema"] == "light.indep_m1_report/v1"
    assert m1["validation"] == {"ok": True, "errors": []}
    rp = m1["rebuild_policy"]
    assert rp["rebuilt_with_new_independent_compiler"] is True
    assert rp["reused_old_lightharness_2026_12_24_built_hash"] is False
    assert m1["fresh_rebuild"] is True
    assert m1["m1a"]["status"] == "未验证" and m1["m1a"]["passed"] is False
    assert set(m1["m1a"]["missing_platforms"]) == {"windows", "linux"}
    assert m1["m1a"]["stage2_development_release_allowed"] is False
    m1b = m1["m1b"]
    assert m1b["all_platforms_status"] == "未验证" and m1b["all_platforms_passed"] is False
    assert m1b["platforms"]["macos"]["status"] == "passed"
    for plat in ("windows", "linux"):
        assert m1b["platforms"][plat]["status"] == "未验证"
        assert m1b["platforms"][plat]["passed"] is None
    pol = m1b["release_policy"]
    assert pol["per_platform_default_switch_allowed"] == {"windows": False, "linux": False, "macos": True}
    assert pol["per_platform_release_allowed"] == {"windows": False, "linux": False, "macos": True}
    assert pol["complete_cross_platform_claim_allowed"] is False
    assert m1["unverified"]
    adr1d = _text(ADR_DIR / "ADR-1D-独立包与M1验收.md")
    assert "整体 M1a**：`未验证`" in adr1d
    assert "不得对外宣称 M1a 通过" in adr1d
    assert "M1a 通过" not in adr1d.replace("不得对外宣称 M1a 通过", "")


def test_milestones_m2_exit_and_scope_narrowing():
    # M2：原生执行形态/默认切换/启动开销/双轨回归/语言覆盖与 2F 收窄
    c2f = _report("2f_closure_report.json")
    assert c2f["schema"] == "light.indep.2f_closure_report/v1"
    assert c2f["task"] == "T-1859" and c2f["adr"] == "ADR-2F"
    assert c2f["full_coverage"] is False
    cov = c2f["coverage_summary"]
    assert cov["totals"]["total_items"] == 394
    assert cov["totals"]["supported"] == 354
    assert cov["totals"]["supported_pct"] == 89.85
    assert cov["full_coverage"] is False
    pp = c2f["parse_probe"]
    assert pp["all_guard_parse_ok"] is True
    assert pp["guard_files_total"] == 133 and pp["guard_parsed_ok"] == 133
    assert pp["guard_parse_failed"] == 0 and pp["parse_failures"] == []
    cp = c2f["compile_probe"]
    assert cp["guard_files_total"] == 133
    assert cp["compiled_count"] == 53 and cp["gap_count"] == 80
    assert len(c2f["compiled_modules"]) == 53 and len(c2f["gap_modules"]) == 80
    narr = c2f["m4_scope_narrowing"]
    assert narr["narrowed"] is True
    assert "89.85%" in narr["reason"] and "不写“完整通过”" in narr["reason"]
    adr2f = _text(ADR_DIR / "ADR-2F-语言覆盖与闭包编译门禁.md")
    assert "2F" in adr2f and "89.85" in adr2f and "收窄" in adr2f

    # 2E 双轨回归：本机通过但 Windows/Linux、全量重跑如实未验证
    e2 = _report("2e_regression.json")
    assert e2["schema"] == "light.indep.2e_regression/v1"
    gates = e2["gates"]
    assert gates["startup_bench"] == "passed"
    assert gates["legacy_src_no_new_red"] is True
    assert gates["modification_budget_within"] is True
    assert gates["no_python_smoke"] == "passed"
    assert gates["default_switch_differences_recorded"] is True
    tr = e2["tracks"]["legacy_src"]
    assert tr["no_new_red"] is True
    lht = tr["lightharness"]
    assert lht["no_new_red"] is True and lht["new_red"] == []
    assert lht["smoke"]["passed"] is True and lht["subset_t1247"]["passed"] is True
    bf = lht["baseline_full"]
    assert bf["failed"] == 120 and bf["errors"] == 7 and bf["known_red_count"] == 127
    assert bf["rerun"] is False and "未验证" in bf["status"]
    assert e2["unverified"] and any("windows" in x.lower() for x in e2["unverified"])
    adr2e = _text(ADR_DIR / "ADR-2E-启动开销与双轨回归.md")
    assert "未验证" in adr2e and "2F" in adr2e
    # 2D 默认切换严格由 M1b 平台门禁控制，--backend src 永久兼容
    adr2d = _text(ADR_DIR / "ADR-2D-默认切换与CLI兼容.md")
    for needle in ("per_platform_default_switch_allowed", "--backend src", "M1b"):
        assert needle in adr2d, needle
    assert "default_backend_for" in _text(REPO / "cli/light.py")


# ---------------------------------------------------------------------------
# 5. 不可砍项：3C2a/3C2b TLS、3F L4、3G1、3G2+D8/D13、3G3、3H
# ---------------------------------------------------------------------------

def test_mandatory_items_tls_l4_lightpub_3g2_3g3_3h():
    lh = _lh()
    # 3C2a POSIX mbedTLS 生产接线
    tls = _report("3c2_tls_report.json")
    assert tls["schema"] == "light.indep.3c2_tls_report/v1"
    assert tls["task"] == "T-1867"
    assert tls["backend"] == {"posix": "mbedTLS", "windows": "Schannel"}
    assert tls["compile_define"] == "-DLIGHT_TLS_MBEDTLS"
    for lib in ("-lmbedtls", "-lmbedx509", "-lmbedcrypto"):
        assert lib in tls["link_args"]
    for k, v in tls["checks"].items():
        if k == "windows_schannel":
            assert "未验证" in v["status"]
        else:
            assert v["status"] == "passed", (k, v)
    assert any("Windows Schannel" in x and "未实机" in x for x in tls["unverified"])
    adr3c2 = _text(ADR_DIR / "ADR-3C2-TLS生产接线.md")
    assert "mbedTLS" in adr3c2 and "未验证" in adr3c2 and "Schannel" in adr3c2

    # 3C2b lightharness TLS 门面
    adr3c2b = _text(lh / "docs/独立化/ADR-3C2b-lightharness-TLS门面.md")
    assert "mbedTLS" in adr3c2b and "Schannel" in adr3c2b and "未验证" in adr3c2b
    tls_light = _text(lh / "stdlib/流式TLS.light")
    assert "原生TLS可用" in tls_light and "TLS不可用错误" in tls_light
    assert not re.search(r"(?m)^\s*导入\s+ssl\b", tls_light)
    assert (lh / "tests/test_light_indep_3c2b.py").is_file()

    # 3F L4 默认关闭 + 显式开关
    adr3f = _text(ADR_DIR / "ADR-3F-L4显式开关.md")
    for needle in ("L4 默认关闭", "--enable-l4", "LIGHT_ENABLE_L4=1", "绝不静默回退到 Python"):
        assert needle in adr3f, needle
    assert (REPO / "docs/迁移指南-L4显式开关.md").is_file()
    cli_text = _text(REPO / "cli/light.py")
    assert "--enable-l4" in cli_text and "LIGHT_ENABLE_L4" in cli_text
    l4_helper = _text(REPO / "src/ai_pyisms.py")
    assert "def scan_l4_source" in l4_helper and "def check_l4_source" in l4_helper

    # 3G1 lightpub 原生验证
    g1 = _report("3g1_lightpub_status.json")
    assert g1["schema"] == "light.indep.lightpub_native_status/v1"
    assert g1["counts"]["verified_native"] == 12
    assert g1["counts"]["unverified_or_not_native"] == 102
    assert g1["counts"]["with_native_light"] == 14
    assert g1["counts"]["native_status"]["对拍通过"] == 5
    assert isinstance(g1["unverified_disclosure"], str) and "未验证" in g1["unverified_disclosure"]
    assert len(g1["rows"]) == 114
    adr3g1 = _text(ADR_DIR / "ADR-3G1-lightpub原生验证.md")
    assert "不承诺" in adr3g1 and "100/109 全绿" in adr3g1 and "未验证" in adr3g1

    # 3G2：依赖清零 + D8 快照 + D13 两份闭包清单 + 9 桩 degraded
    man3g2 = _json(lh / "native_stubs/3g2_manifests.json")
    gm = man3g2["guard_manifest"]
    nm = man3g2["native_leg_closure_manifest"]
    assert gm["ok"] is True and gm["closure_light_count"] == 132
    assert gm["python_dependencies"] == [] and gm["unresolved"] == []
    assert nm["closure_light_count"] == 129
    assert nm["python_dependencies"] == [] and nm["unresolved"] == []
    assert nm["search_order"] == ["native_stubs", "src", "stdlib", "light-merge/stdlib"]
    assert nm["include_gate0"] is False
    disp = man3g2["stub_dispositions"]
    assert len(disp) == 9
    for d in disp:
        assert d["m4_normal_run"] is False and d["counted_as_cleared"] is False
        assert "degraded" in d["status"]
        assert (lh / d["file"]).is_file()
    assert set(man3g2["m4_normal_run_excluded"]) == {d["module"] for d in disp}
    d8 = _json(lh / "native_stubs/d8_stdlib_manifest.json")
    assert d8["summary"] == {"lh_light_files": 119, "synced": 29, "fork": 90, "deferred": 12}
    adr3g2 = _text(lh / "docs/独立化/ADR-3G2-依赖清零与D8D13同步.md")
    for needle in ("0 Python 依赖", "degraded", "不计清零", "M4“照常运行”剔除"):
        assert needle in adr3g2, needle
    assert (lh / "tests/test_light_indep_3g2.py").is_file()

    # 3G3 无 Python CI 矩阵（本机 partial，其他平台 untested，真实干净容器未验证）
    g3 = _report("3g3_matrix.json")
    assert g3["schema"] == "light.indep.ci_matrix/v1"
    assert g3["summary"]["overall"] == "partial"
    assert g3["summary"]["tested_platforms"] == ["macos-x86_64"]
    assert g3["summary"]["passed_platforms"] == []
    assert set(g3["summary"]["untested_platforms"]) == {
        "linux-aarch64", "linux-x86_64", "macos-arm64", "windows-x86_64"}
    assert g3["summary"]["unverified_checks"] == ["macos-x86_64:tls"]
    assert g3["host"]["real_clean_container_or_os_verified"] is False
    hc = g3["platforms"][g3["host"]["platform_key"]]["checks"]
    assert hc["anti_run_python"]["status"] == "passed" and hc["anti_run_python"]["rc"] == 97
    assert hc["anti_run_python"]["shim_hits"] >= 1
    assert hc["anti_run_clang"]["status"] == "passed" and hc["anti_run_clang"]["resolved"] is None
    assert hc["shim_zero_hits"]["status"] == "passed" and hc["shim_zero_hits"]["hits"] == 0
    assert hc["native_dep_guard"]["status"] == "passed"
    assert hc["baseline_stale_check"]["status"] == "passed"
    wf = _text(REPO / ".github/workflows/indep-matrix.yml")
    assert "indep_ci_matrix.py anti-run" in wf and "indep_ci_matrix.py run" in wf
    assert "tests/test_light_indep_*.py" in wf
    adr3g3 = _text(ADR_DIR / "ADR-3G3-无PythonCI矩阵.md")
    assert "partial" in adr3g3 and "未验证" in adr3g3 and "反跑" in adr3g3

    # 3H 核心静态注册 + 外部动态加载边界 + JS/TS 明确不支持
    adr3h = _text(lh / "docs/独立化/ADR-3H-动态加载分层.md")
    for needle in ("静态挂载清单", "72 插件 / 153 工具", "未实现完整执行", "JS/TS"):
        assert needle in adr3h, needle
    mount = _text(lh / "src/生产挂载.light")
    assert "# >>> STATIC_PLUGIN_MOUNT_BEGIN" in mount
    assert "静态插件名表" in mount and "原生动态能力声明" in mount
    assert "原生独立产物跳过 lightplugin" not in mount
    assert (lh / "scripts/gen_static_plugin_mount.py").is_file()
    assert (lh / "tests/test_light_indep_3h.py").is_file()


# ---------------------------------------------------------------------------
# 6. 阶段 4（4A..4F）与 M4a / M4b / D12
# ---------------------------------------------------------------------------

def test_stage4_package_parity_and_m4_status():
    lh, lp = _lh(), _lp()

    # 4A/4B1/4B2/4C 交付物与未验证边界
    for rel in ("stdlib/duanpub.light", "stdlib/包索引.light", "registry/duanpub.schema.json",
                "tools/ci/indep_pkg_validate.py", "stdlib/包校验.light", "stdlib/包下载.light",
                "stdlib/包解包.light", "stdlib/包版本.light", "stdlib/包依赖.light",
                "stdlib/包锁文件.light", "stdlib/包命令.light"):
        assert (REPO / rel).is_file(), rel
    a4a = _text(ADR_DIR / "ADR-4A-纯光明包格式与索引.md")
    assert "duanpub/1" in a4a and "duanpub-registry/2" in a4a and "未验证" in a4a
    a4b1 = _text(ADR_DIR / "ADR-4B1-下载校验解包.md")
    assert "duanpub-archive/1" in a4b1 and "路径穿越" in a4b1 and "未验证" in a4b1
    a4b2 = _text(ADR_DIR / "ADR-4B2-依赖图与锁文件.md")
    assert "duanpub-lock/1" in a4b2 and "semver" in a4b2.lower() and "未验证" in a4b2
    a4c = _text(ADR_DIR / "ADR-4C-lightpkg接入与发布.md")
    assert "remote_publish=pending" in a4c and "remote_verified=false" in a4c and "未验证" in a4c

    # 4D lightplugin：76/77/163 + 运行桥分类 + 无 Python 未验证
    adr4d = _text(lp / "docs/独立化/ADR-4D-lightplugin回归.md")
    assert "76/77/163" in adr4d and "74 条插件" in adr4d and "8" in adr4d
    assert "未验证" in adr4d

    # 4E M4a blocked / M4b pending / D10 预算
    m4 = _json(lh / "reports/light_indep/4e_m4_report.json")
    assert m4["schema"] == "light.indep.4e_m4_report/v1"
    assert m4["task"] == "T-1879" and m4["adr"] == "ADR-4E"
    assert m4["self_validation"] == {"ok": True, "errors": []}
    m4a = m4["m4a"]
    assert m4a["status"] == "blocked" and m4a["gate_passed"] is False
    blockers = "\n".join(m4a["blockers"])
    assert "unicodedata" in blockers and "asyncio" in blockers and "事件循环" in blockers
    assert "不伪造通过" in m4a["claim"]
    d12 = m4["d12_native_build"]
    assert d12["status"] == "blocked" and d12["exit_code"] == 2
    assert d12["error_kind"] == "python_ecosystem_import"
    assert d12["blocking_file"] == "会话搜索" and d12["blocking_module"] == "unicodedata"
    assert d12["artifact"] is None and d12["artifact_sha256"] is None
    assert d12["reused_old_artifact_hash"] is False
    assert m4["guard_closure"]["guard_entry"]["closure_light_count"] == 133
    assert m4["guard_closure"]["guard_entry"]["ok"] is True
    assert m4["guard_closure"]["build_entry"]["closure_light_count"] == 175
    assert m4["guard_closure"]["build_entry"]["ok"] is False
    assert m4["guard_closure"]["closure_delta"] == 42
    d10 = m4["d10_budget"]
    assert d10["rule"] == {"files_max": 10, "lines_max": 500,
                           "source": "ADR-0G（D10 定稿），不含生成的标准库同步"}
    assert d10["files_changed"] == 10 and d10["lines_changed"] == 290
    assert d10["added"] == 260 and d10["deleted"] == 30 and d10["within_budget"] is True
    m4b = m4["m4b"]
    assert m4b["status"] == "pending"
    assert set(m4b["missing_environment"]) == {
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "LIGHTHARNESS_API_KEY",
        "HARNESS_API_KEY", "DEEPSEEK_API_KEY"}
    assert m4b["mock_used_as_real_api"] is False and m4b["mock_not_counted_as_real_api"] is True
    assert m4b["signing_notarization"]["signing"] == "blocked"
    assert "pending" in m4b["reason"] and "不用 mock" in m4b["reason"]
    matrix = m4["capability_matrix"]
    assert len(matrix) == 11
    for k, v in matrix.items():
        if k == "command_sandbox":
            assert v["status"] == "degraded"
            assert v["counted_as_normal_run"] is False
            assert v["excluded_from_m4_normal"] is True
        else:
            assert v["status"] == "blocked", k
            assert v["attempted"] is False and v["blocked_by"] == "d12_native_build"
    assert m4["scope_2f"]["supported_pct"] == 89.85
    assert m4["scope_2f"]["full_coverage"] is False
    assert m4["scope_2f"]["m4_scope_narrowed"] is True
    adr4e = _text(lh / "docs/独立化/ADR-4E-lightharness无Python验收.md")
    for needle in ("M4a blocked", "M4b pending", "gate_passed=false", "unicodedata",
                   "asyncio", "175", "133", "89.85%", "10 文件 / 290 行", "未验证"):
        assert needle in adr4e, needle
    assert "M4a 通过" not in adr4e and "M4a passed" not in adr4e
    notes = _text(lh / "docs/native_release_notes.md")
    checklist = _text(lh / "docs/native_release_checklist.md")
    for doc in (notes, checklist):
        assert "ADR-4E" in doc and "T-1879" in doc
        assert ("M4a：blocked" in doc or "M4a（blocked" in doc)
        assert ("M4b：pending" in doc or "M4b 真实 LLM API：pending" in doc)
        assert "degraded" in doc and "未验证" in doc

    # 4F D12 长期目标：光明构建器与旧脚本对拍 + 未验证项如实
    old = lh / "scripts/build_native_release.py"
    new = lh / "scripts/build_native_release.light"
    assert old.is_file() and new.is_file()
    assert b"\r\n" not in new.read_bytes()
    parity = _json(lh / "reports/light_indep/4f_parity.json")
    assert parity["schema"] == "light.indep_4f_parity/v1"
    assert parity["task"] == "T-1880" and parity["adr"] == "ADR-4F"
    assert parity["roles"]["build_native_release.py"]
    assert parity["parity"]["check"]["status"] == "passed"
    assert parity["parity"]["check"]["equal"] is True
    assert parity["parity"]["matrix"]["status"] == "passed"
    assert parity["parity"]["matrix"]["equal"] is True
    prep = parity["parity"]["prepare_layout_manifest"]
    assert prep["status"] == "passed" and prep["equal_after_path_normalization"] is True
    assert prep["old_normalized_sha256"] == prep["light_normalized_sha256"]
    nb = parity["parity"]["native_build_manifest"]
    assert nb["status"] == "未验证"
    assert nb["artifact_sha256_old"] is None and nb["artifact_sha256_light"] is None
    assert parity["migration_status"]["native_build"] == "未验证"
    assert parity["no_python_build_machine"]["status"] == "未验证"
    assert any("无 Python" in x for x in parity["unverified"])
    assert parity["contract_fields"]["secrets_bundled"] is False
    adr4f = _text(lh / "docs/独立化/ADR-4F-发布链光明化.md")
    for needle in ("ADR-4F", "scripts/build_native_release.light", "4f_parity.json",
                   "--check", "--matrix", "--prepare-layout", "--build", "--selftest", "未验证"):
        assert needle in adr4f, needle
