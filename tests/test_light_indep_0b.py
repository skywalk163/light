# -*- coding: utf-8 -*-
"""T-1844（ADR-0B）验收：盘点交付物、基线重跑产物与比较门禁自检。"""
from __future__ import annotations

import copy
import csv
import importlib.util
import json
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REPORTS = REPO / "reports" / "light_indep"
ADR = REPO / "docs" / "独立化" / "ADR-0B-盘点与基线重跑.md"


def _mod():
    path = REPO / "tools" / "ci" / "indep_baseline_compare.py"
    spec = importlib.util.spec_from_file_location("indep_baseline_compare_mod", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _csv(name):
    with (REPORTS / name).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _closure():
    return json.loads((REPORTS / "0b_closure_lang_usage.json").read_text(encoding="utf-8"))


def _report():
    return json.loads((REPORTS / "0b_baseline_compare.json").read_text(encoding="utf-8"))


# ─────────────────────────── 基线比较门禁 ───────────────────────────

def test_存档基线自检全绿且四份commit均可达():
    m = _mod()
    res = m.evaluate_stored(REPO)
    assert res["ok"] is True, res["violations"]
    assert res["violations"] == []
    for bid in ("llvm_stdlib_readiness", "native_run_readiness", "bootstrap_rate", "native_product"):
        ck = res["baseline_checks"][bid]
        assert ck["commit_reachable"] is True, ck["commit_detail"]
        assert ck["violations"] == []
        assert ck["built_from_commit"]


def test_不存在的commit判红():
    m = _mod()
    stored = m.load_stored(REPO)
    snap = copy.deepcopy(stored)
    snap["llvm_stdlib_readiness"]["built_from_commit"] = "0" * 40
    res = m.evaluate_snapshot(snap, stored, REPO)
    assert res["ok"] is False
    v = [x for x in res["violations"] if x["baseline"] == "llvm_stdlib_readiness" and x["rule"] == "commit"]
    assert len(v) == 1 and "不存在或不可解析" in v[0]["message"]
    assert res["baseline_checks"]["llvm_stdlib_readiness"]["commit_reachable"] is False


def test_临时仓库校验祖先与非祖先commit(tmp_path):
    m = _mod()
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "master")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-q", "-m", "A")
    sha_a = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "feat")
    (repo / "b.txt").write_text("b", encoding="utf-8")
    git("add", "b.txt")
    git("commit", "-q", "-m", "B")
    sha_b = git("rev-parse", "HEAD")
    git("checkout", "-q", "master")

    assert m.commit_reachable(repo, sha_a, "HEAD")[0] is True
    ok_b, detail_b = m.commit_reachable(repo, sha_b, "HEAD")
    assert ok_b is False and "不是当前 HEAD/祖先" in detail_b

    stored = m.load_stored(REPO)
    snap_a = copy.deepcopy(stored)
    for bid in snap_a:
        snap_a[bid]["built_from_commit"] = sha_a
    res_a = m.evaluate_snapshot(snap_a, stored, repo, head="HEAD")
    assert all(c["commit_reachable"] for c in res_a["baseline_checks"].values())
    assert [v for v in res_a["violations"] if v["rule"] == "commit"] == []

    snap_b = copy.deepcopy(stored)
    snap_b["bootstrap_rate"]["built_from_commit"] = sha_b
    res_b = m.evaluate_snapshot(snap_b, stored, repo, head="HEAD")
    assert res_b["ok"] is False
    v = [x for x in res_b["violations"] if x["baseline"] == "bootstrap_rate" and x["rule"] == "commit"]
    assert len(v) == 1 and "不是当前 HEAD/祖先" in v[0]["message"]


def test_逐项降指标篡改必须判红():
    m = _mod()
    stored = m.load_stored(REPO)
    # (baseline_id, 字段, 新值/变换)
    mutations = [
        ("llvm_stdlib_readiness", "ready", lambda v: v - 1),
        ("native_run_readiness", "runnable", lambda v: v - 1),
        ("bootstrap_rate", "shadow_count", lambda v: v + 1),
        ("bootstrap_rate", "file_dim_rate", lambda v: v - 0.01),
        ("native_product", "module_untested", lambda v: v + 1),
        ("native_product", "matrix_untested", lambda v: v + 1),
        ("native_product", "matrix_passed", lambda v: v - 1),
        ("native_product", "cli_broken", lambda v: v + 1),
    ]
    for bid, key, fn in mutations:
        snap = copy.deepcopy(stored)
        snap[bid][key] = fn(snap[bid][key])
        res = m.evaluate_snapshot(snap, stored, REPO)
        assert res["ok"] is False, f"{bid}.{key} 回退应判红"
        hits = [v for v in res["violations"] if v["baseline"] == bid and v["key"] == key]
        assert len(hits) == 1, (bid, key, res["violations"])


def test_指标改进不判红():
    m = _mod()
    stored = m.load_stored(REPO)
    snap = copy.deepcopy(stored)
    snap["llvm_stdlib_readiness"]["ready"] += 1
    snap["native_run_readiness"]["runnable"] += 1
    snap["native_run_readiness"]["crashed"] = max(0, snap["native_run_readiness"]["crashed"] - 1)
    snap["bootstrap_rate"]["shadow_count"] -= 1
    snap["native_product"]["matrix_passed"] += 1
    snap["native_product"]["cli_broken"] = max(0, snap["native_product"]["cli_broken"] - 1)
    res = m.evaluate_snapshot(snap, stored, REPO)
    assert res["ok"] is True, res["violations"]


def test_check子命令退出0():
    r = subprocess.run(
        ["python3", str(REPO / "tools" / "ci" / "indep_baseline_compare.py"), "check", "--root", str(REPO)],
        cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


# ─────────────────────────── 重跑报告 ───────────────────────────

def test_重跑报告结构与盘点对齐():
    rep = _report()
    assert rep["schema"] == "light.indep_baseline_compare/v1"
    assert rep["ok"] is True and rep["violations"] == []
    for ck in rep["baseline_checks"].values():
        assert ck["commit_reachable"] is True

    ma = rep["manifest_alignment"]
    assert ma["summary_declared"] == {"可编译": 25, "不可编译": 89, "总数": 114}
    assert ma["matrix_actual"] == {"可编译": 31, "不可编译": 95, "总数": 126}
    assert ma["summary_vs_matrix_delta"] == {"可编译": 6, "不可编译": 6, "总数": 12}
    assert ma["platform_matrix"] == {"total": 16, "passed": 10, "stub": 2, "untested": 4}
    assert ma["cli_rows"] == 9
    cur = ma["current_product_rerun"]
    assert cur["module_total"] == 126 and cur["module_compilable"] == 31

    pa = rep["plan_alignment"]
    for bid, entry in pa.items():
        assert entry["matches_plan"] is True, (bid, entry)

    rr = rep["reruns"]
    br = rr["bootstrap_rate"]
    assert br["matches_baseline"] is True
    bm = br["metrics"]
    assert bm["stdlib_light_total"] == 126
    assert bm["stdlib_light_has_impl"] == 102
    assert abs(bm["file_dim_rate"] - 0.8095238095238095) < 1e-9
    assert bm["shadow_count"] == 26
    assert bm["critical_path_total"] == 24 and bm["critical_path_has_impl"] == 24

    np = rr["native_product"]
    assert np["matches_baseline"] is True
    nm = np["metrics"]
    assert nm["module_total"] == 126 and nm["module_compilable"] == 31
    assert abs(nm["module_rate"] - 31 / 126) < 1e-6

    assert rr["llvm_stdlib_readiness"]["mode"] == "sample"
    assert rr["llvm_stdlib_readiness"]["sample_count"] >= 1
    assert rr["native_run_readiness"]["mode"] == "sample"
    assert rr["native_run_readiness"]["sample_count"] >= 1
    assert rep["rerun_summary"]["bootstrap_rate_matches_baseline"] is True
    assert rep["rerun_summary"]["native_product_matches_baseline"] is True


# ─────────────────────────── 盘点 CSV / 闭包 JSON ───────────────────────────

def test_stdlib盘点126行与分类口径():
    rows = _csv("0b_stdlib_inventory.csv")
    assert len(rows) == 126
    levels = {}
    for r in rows:
        levels[r["层级"]] = levels.get(r["层级"], 0) + 1
    assert levels == {"顶层": 121, "子目录": 5}
    top = [r for r in rows if r["层级"] == "顶层"]
    cat_top = {}
    for r in top:
        cat_top[r["分类"]] = cat_top.get(r["分类"], 0) + 1
    assert cat_top == {"纯光明实现": 96, "薄门面": 23, "需补门面": 1, "明确依赖 Python 生态": 1}
    cat_all = {}
    for r in rows:
        cat_all[r["分类"]] = cat_all.get(r["分类"], 0) + 1
    assert cat_all == {"纯光明实现": 101, "薄门面": 23, "需补门面": 1, "明确依赖 Python 生态": 1}
    loose = sum(1 for r in rows if r["纯光明魔数"] == "是")
    strict = sum(1 for r in rows if r["首2行严格魔数"] == "是")
    strict_top = sum(1 for r in top if r["首2行严格魔数"] == "是")
    assert loose == 101 and strict == 96 and strict_top == 92  # 顶层严格 92 + 子目录 4
    need = {r["模块"]: r["分类"] for r in rows if r["分类"] in ("需补门面", "明确依赖 Python 生态")}
    assert need == {"SSE": "需补门面", "中文文本": "明确依赖 Python 生态"}


def test_lightpub盘点去重114行与五个原生可编():
    rows = _csv("0b_lightpub_inventory.csv")
    assert len(rows) == 114
    cats = {}
    for r in rows:
        cats[r["分类"]] = cats.get(r["分类"], 0) + 1
    assert cats == {"原生可编": 5, "需补门面": 38, "明确拒绝": 7, "仅文档规划、无实现": 59, "待确认": 5}
    native = sorted(r["库名"] for r in rows if r["分类"] == "原生可编")
    assert native == ["JSON", "哈希", "数据结构", "文件系统", "正则表达式"]
    pending = sorted(r["库名"] for r in rows if r["分类"] == "待确认")
    assert pending == ["加密", "单元测试框架", "数学运算", "日期时间", "配置管理"]
    refused = sorted(r["库名"] for r in rows if r["分类"] == "明确拒绝")
    assert refused == ["HTTP客户端", "压缩算法", "异步运行时", "性能分析", "系统信息", "网络工具", "进程管理"]
    statuses = {}
    for r in rows:
        statuses[r["文档状态"]] = statuses.get(r["文档状态"], 0) + 1
    assert statuses.get("✅ 可用", 0) == 50 and statuses.get("🚧 规划中", 0) == 59
    with_impl = sum(1 for r in rows if r["py实现路径"])
    assert with_impl == 54


def test_lh_stdlib盘点96行与D8漂移5项():
    rows = _csv("0b_lh_stdlib_inventory.csv")
    assert len(rows) == 96
    levels = {}
    for r in rows:
        levels[r["层级"]] = levels.get(r["层级"], 0) + 1
    assert levels == {"顶层": 92, "子目录": 4}
    assert sum(1 for r in rows if r["同名py"] == "是") == 53
    assert sum(1 for r in rows if r["含纯光明实现字样"] == "是") == 50
    assert sum(1 for r in rows if r["纯光明魔数(首2行)"] == "是") == 35
    unique = sorted(r["模块"] for r in rows if r["lh独有"] == "是")
    assert unique == ["UTF8增量解码器", "事件循环", "代理运行时", "套接字", "流式TLS"]
    cats = {}
    for r in rows:
        cats[r["分类"]] = cats.get(r["分类"], 0) + 1
    assert cats == {"可编（同名基线证据）": 42, "其它错误（同名基线证据）": 7,
                    "需补门面": 30, "未测（纯光明魔数，本轮未真编）": 17}


def test_闭包语言使用JSON与已知问题():
    d = _closure()
    assert d["schema"] == "light.indep_inventory/v1"
    guard = d["closures"]["guard"]
    assert guard["count"] == 133
    assert guard["official_scan_closure_light_count"] == 133
    assert guard["matches_official"] is True
    assert guard["plan_card_value"] == 131 and guard["delta_vs_plan"] == 2
    assert guard["python_dependencies"] == ["codecs", "ctypes", "shutil", "tempfile"]
    nl = d["closures"]["native_leg_paths"]
    assert nl["count"] == 136
    assert nl["unresolved_modules"] == {"shutil": 2, "tempfile": 1}
    assert d["parse_failures"] == []
    for key in ("guard", "native_leg"):
        u = d["usage"][key]
        assert u["parse_failed"] == 0
        assert u["parsed_ok"] >= 133
        assert len(u["syntax_node_classes"]) >= 38
        assert len(u["builtins"]) >= 171
        assert len(u["imports"]) >= 134
        assert len(u["syntax_constructs"]) >= 19
    ki = d["known_issues"]
    assert ki["semantic_analyzer_v3_node_coverage"] == "67/102"
    assert "21.1%" in ki["v3_false_positive_rate"]
    assert len(d["files"]) >= 136


def test_ADR0B文档关键口径留证():
    text = ADR.read_text(encoding="utf-8")
    for kw in ("126", "121", "101", "109", "54", "114", "96", "92", "136", "50", "87", "133",
               "131", "67/102", "21.1%", "25", "89", "31", "未验证", "采样", "只升不降",
               "built_from_commit", "indep_inventory.py", "indep_baseline_compare.py",
               "0b_stdlib_inventory.csv", "0b_lightpub_inventory.csv", "0b_lh_stdlib_inventory.csv",
               "0b_closure_lang_usage.json", "0b_baseline_compare.json"):
        assert kw in text, f"ADR-0B 缺少关键口径: {kw}"
