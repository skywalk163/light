"""ADR-2E（T-1858）：启动开销与双轨回归门禁验收测试。"""
from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "tools" / "ci" / "indep_gate_2e.py"
BENCH = REPO / "reports" / "light_indep" / "2e_bench.json"
REG = REPO / "reports" / "light_indep" / "2e_regression.json"


def _load_gate():
    spec = importlib.util.spec_from_file_location("light_indep_gate_2e_test", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE = _load_gate()


def _load_0e():
    path = REPO / "tools" / "ci" / "indep_startup_bench.py"
    spec = importlib.util.spec_from_file_location("light_indep_0e_for_2e_test", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_thresholds_align_with_0e_and_self_test():
    caps = _load_0e().BUDGET_CAPS
    assert GATE.THRESHOLDS["relative_factor"] == 1.2
    assert GATE.THRESHOLDS["native_p50_ms_max"] == caps["native_startup_p50_ms_max"]
    assert GATE.THRESHOLDS["native_p95_ms_max"] == caps["native_startup_p95_ms_max"]
    assert GATE.THRESHOLDS["hello_exe_bytes_max"] == caps["hello_exe_bytes_max"]
    assert GATE.THRESHOLDS["hello_peak_rss_kb_max"] == caps["hello_peak_rss_kb_max"]
    assert GATE.THRESHOLDS["release_archive_bytes_max"] == caps["release_archive_bytes_max"]
    assert GATE.THRESHOLDS["unpacked_bytes_max"] == caps["unpacked_bytes_max"]
    r = subprocess.run([sys.executable, str(SCRIPT), "--self-test"],
                       cwd=str(REPO), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "self-test: OK" in r.stdout


def test_bench_report_schema_raw_samples_and_recompute():
    assert BENCH.is_file(), "缺少 reports/light_indep/2e_bench.json"
    rep = json.loads(BENCH.read_text(encoding="utf-8"))
    assert rep["schema"] == "light.indep.2e_bench/v1"
    assert rep["task"] == "T-1858" and rep["adr"] == "ADR-2E"
    platform = rep["platform"]
    platforms = rep["platforms"]
    host = platforms[platform]
    assert host["status"] == "measured"
    for other in ("macos", "windows", "linux"):
        if other != platform:
            assert platforms[other]["status"] == "未验证"
            assert "samples_ms" not in json.dumps(platforms[other]), "未验证平台不得伪造样本数字"

    native = host["native"]
    src = host["src"]
    assert native["n"] >= 20 and src["n"] >= 20, "固定采样需满足 0E §7：2E src>=20、native 30"
    assert len(native["samples_ms"]) == native["n"]
    assert len(src["samples_ms"]) == src["n"]
    assert native["output_ok"] and src["output_ok"]
    assert native["exit_codes"] == [0] and src["exit_codes"] == [0]

    # 统计可按原始样本复算
    rn = GATE.summarize(native["samples_ms"])
    rs = GATE.summarize(src["samples_ms"])
    for key in ("min_ms", "p50_ms", "p95_ms", "max_ms", "mean_ms"):
        assert rn[key] == native[key]
        assert rs[key] == src[key]

    gate = rep["gate"]
    assert gate["passed"] is True and rep["passed"] is True
    assert gate["thresholds_not_relaxed"] is True
    assert gate["relative_pass"] and gate["absolute_pass"]
    assert gate["relative_limit_ms"] <= gate["pre_switch_threshold_ms"]
    assert gate["threshold_not_higher_than_pre_switch"] is True

    mem = host["memory"]
    assert mem["passed"] is True
    assert 0 < mem["native_peak_rss_kb"] <= GATE.THRESHOLDS["hello_peak_rss_kb_max"]
    assert len(mem["native_rss_samples"]) >= 3
    assert "time" in mem["method"]

    pkg = host["package_size"]
    assert pkg["all_passed"] is True
    assert pkg["complete"] is False
    missing_components = {m["component"] for m in pkg["missing"]}
    assert "compiler_binary_bytes" in missing_components
    assert pkg["reference_1d_archive"]["within_d9_archive_limit"] is True
    assert pkg["reference_1d_archive"]["within_d9_uncompressed_limit"] is True

    res = GATE.recompute_bench_report(rep)
    assert res["ok"] is True, res["errors"]
    assert res["passed"] is True
    assert rep["unverified"], "必须显式列出未验证项"


def test_bench_reverse_check_and_mutation_turns_red(tmp_path: Path):
    rep = json.loads(BENCH.read_text(encoding="utf-8"))
    r = subprocess.run([sys.executable, str(SCRIPT), "--reverse-check"],
                       cwd=str(REPO), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout)
    assert out["normal_passed"] is True
    assert out["mutated_slow_passed"] is False
    assert out["mutated_slow_relative_pass"] is False
    assert out["mutated_slow_absolute_pass"] is False
    assert out["mutated_rss_over_passed"] is False
    assert out["mutated_relaxed_threshold_passed"] is False
    assert out["turned_red"] is True

    r2 = subprocess.run([sys.executable, str(SCRIPT), "--check-report"],
                        cwd=str(REPO), capture_output=True, text=True, timeout=60)
    assert r2.returncode == 0, r2.stdout + r2.stderr
    chk = json.loads(r2.stdout)
    assert chk["ok"] is True and chk["passed"] is True

    # 反跑：把报告里的原生样本改慢，复算必须判红（即使同时伪造修改缓存统计也不行）
    mut = copy.deepcopy(rep)
    host = mut["platforms"][mut["platform"]]
    slow_samples = [float(x) + 100000.0 for x in host["native"]["samples_ms"]]
    host["native"]["samples_ms"] = slow_samples
    slow_stats = GATE.summarize(slow_samples)
    for k in ("min_ms", "p50_ms", "p95_ms", "max_ms", "mean_ms"):
        host["native"][k] = slow_stats[k]
    res = GATE.recompute_bench_report(mut)
    assert res["passed"] is False
    assert res["ok"] is False
    assert any("passed=true" in e or "复算" in e for e in res["errors"])

    # 放宽阈值也必须判红
    mut2 = copy.deepcopy(rep)
    mut2["thresholds"]["native_p95_ms_max"] = 99999.0
    res2 = GATE.recompute_bench_report(mut2)
    assert res2["passed"] is False
    assert res2["ok"] is False


def test_regression_report_gates_tracks_and_budget():
    assert REG.is_file(), "缺少 reports/light_indep/2e_regression.json"
    reg = json.loads(REG.read_text(encoding="utf-8"))
    assert reg["schema"] == "light.indep.2e_regression/v1"
    assert reg["task"] == "T-1858" and reg["adr"] == "ADR-2E"
    assert reg["passed"] is True
    g = reg["gates"]
    assert g["startup_bench"] == "passed"
    assert g["legacy_src_no_new_red"] is True
    assert g["no_python_smoke"] == "passed"
    assert g["modification_budget_within"] is True
    assert g["default_switch_differences_recorded"] is True

    tracks = reg["tracks"]
    legacy = tracks["legacy_src"]
    assert legacy["no_new_red"] is True
    lh = legacy["lightharness"]
    assert lh["status"] == "passed" and lh["no_new_red"] is True
    assert lh["smoke"]["passed"] is True
    assert lh["subset_t1247"]["passed"] is True
    assert lh["baseline_full"]["rerun"] is False
    assert "未验证" in lh["baseline_full"]["status"]

    lp = legacy["lightplugin"]
    assert lp["status"] == "passed" and lp["no_new_red"] is True
    assert lp["new_red_files"] == []
    assert lp["test_files"] >= 80
    assert set(lp["failed_files"]) <= set(lp["baseline_known_red_files"])
    assert lp["smoke"]["passed"] is True

    ds = tracks["default_switch"]
    assert ds["recorded"] is True
    assert ds["before"]["default_run"] == "src"
    assert ds["after"]["by_platform"]["macos"]["run"] == "llvm-typed"
    assert ds["after"]["by_platform"]["windows"]["run"] == "src"
    assert ds["after"]["by_platform"]["linux"]["run"] == "src"
    assert ds["after"]["rule"] and "M1b" in ds["after"]["rule"]
    diffs = ds["observed_differences"]
    assert diffs and any(d["legacy_src"]["passed"] and not d["native_llvm_typed"]["passed"]
                         for d in diffs), "必须实测记录默认切换前后（src vs native）差异"

    nopy = tracks["no_python_smoke"]
    assert nopy["passed"] is True and nopy["status"] == "passed"
    assert nopy["shim_hits"] == 0
    assert nopy["cases"] and all(c["passed"] for c in nopy["cases"])
    if nopy["default_path"].get("tested"):
        assert nopy["default_path"]["status"] == "passed"
    else:
        assert "未验证" in nopy["default_path"]["status"]

    budget = reg["modification_budget"]
    assert budget["within_budget"] is True
    assert budget["review_required"] is False
    assert budget["planned"]["files"] <= 10 and budget["planned"]["lines"] <= 500
    assert budget["planned_check"]["passed"] is True
    assert budget["actual"]["files"] <= 10 and budget["actual"]["lines"] <= 500
    assert budget["actual"]["check"]["passed"] is True

    sb = reg["startup_bench_reference"]
    assert sb["passed"] is True and sb["recomputed_ok"] is True
    assert reg["unverified"]
    assert any("windows" in x.lower() and "linux" in x.lower() for x in reg["unverified"])


def test_budget_over_limit_requires_review():
    over = GATE.check_modification_budget(11, 500)
    assert over["over_budget"] is True
    assert over["over_files"] is True
    assert over["review_required"] is True
    assert over["passed"] is False
    over2 = GATE.check_modification_budget(3, 501)
    assert over2["over_lines"] is True and over2["passed"] is False
    reviewed = GATE.check_modification_budget(11, 501, review_record="ADR-xxx 评审通过")
    assert reviewed["over_budget"] is True and reviewed["passed"] is True


def test_no_python_smoke_script_live_zero_shim_hits():
    res = GATE.run_no_python_smoke(REPO)
    assert res["status"] == "passed", res
    assert res["passed"] is True
    assert res["shim_hits"] == 0
    names = [c["name"] for c in res["cases"]]
    assert "run_explicit_native" in names
    assert "compile_explicit_native" in names
    assert "execute_native_artifact_without_python" in names
    assert all(c["passed"] for c in res["cases"])


def test_docs_and_automation_commands():
    adr = (REPO / "docs" / "独立化" / "ADR-2E-启动开销与双轨回归.md").read_text(encoding="utf-8")
    for needle in (
        "ADR-0E", "1.2", "32 MiB", "反跑", "无 Python", "known_red",
        "修改预算", "Windows", "Linux", "未验证", "NativeImportError",
    ):
        assert needle in adr, f"ADR-2E 缺少 {needle}"
    reg = json.loads(REG.read_text(encoding="utf-8"))
    auto = reg["automation"]
    for key in ("bench_command", "regression_command", "all_command",
                "self_test_command", "reverse_check_command", "check_report_command",
                "pytest_command"):
        assert auto.get(key)
        assert "indep_gate_2e.py" in auto[key] or "pytest" in auto[key]
