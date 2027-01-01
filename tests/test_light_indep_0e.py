# -*- coding: utf-8 -*-
"""T-1847 验收：ADR-0E 执行形态选型实测（D3）+ D7 默认切换矩阵定稿。

只做「有据可查 + 自洽 + 与 ADR 对齐」的检查，不在 pytest 里重跑长测量
（原生构建 ~34s、src 一轮 ~30s）：

1. 报告 ``reports/light_indep/0e_startup_bench.json`` 在、schema 对、三平台分列；
2. 报告里的每个汇总数（min/p50/p95/max/mean、门槛、差额、包体子合计、预算核对）
   都用脚本内的纯函数从原始样本/原始文件复算一遍，编不出来就红；
3. D3 决策规则 ``decide_x()`` 的通过与四类否决分支都有单测，报告里的 X 与输入一致；
4. D7 矩阵逐命令写明 默认 / 兼容开关 / 是否需 Python，run/compile 默认必须是不需 Python 的原生；
5. ADR 文档在，关键结论、数字、未测声明与 JSON 一致；
6. 缺工具链时脚本 exit 0 且标「该平台未测」（不依赖未安装工具链导致整卡红）。

真实复跑（需要 clang）默认跳过：``LIGHT_INDEP_0E_LIVE=1 python -m pytest -q tests/test_light_indep_0e.py``。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "tools" / "ci" / "indep_startup_bench.py"
REPORT = ROOT / "reports" / "light_indep" / "0e_startup_bench.json"
ADR = ROOT / "docs" / "独立化" / "ADR-0E-执行形态选型与D7矩阵.md"
CLI = ROOT / "cli" / "light.py"

PLATFORMS = ("linux", "win32", "darwin")
HELLO_SOURCE = '印("你好，世界")\n'


def _load_bench():
    spec = importlib.util.spec_from_file_location("indep_startup_bench_0e", BENCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bench():
    assert BENCH.is_file(), f"测量脚本不存在: {BENCH}"
    return _load_bench()


@pytest.fixture(scope="module")
def report():
    assert REPORT.is_file(), f"测量报告不存在: {REPORT}（应由 tools/ci/indep_startup_bench.py 生成）"
    return json.loads(REPORT.read_text(encoding="utf-8"))


def _current(report):
    cur = report["current_platform"]
    return cur, report["platforms"][cur]


def _others(report):
    return [k for k in PLATFORMS if k != report["current_platform"]]


# ───────────────────────────── 报告结构与平台分列 ─────────────────────────────

def test_report_schema_and_hello(report):
    assert report["schema"] == "light-indep/0e-startup-bench/v1"
    assert report["task"] == "T-1847"
    assert report["adr"] == "ADR-0E"
    assert report["generated_at"]
    assert set(report["platforms"]) == set(PLATFORMS)
    assert report["current_platform"] in PLATFORMS

    hello = report["hello"]
    assert hello["source"] == HELLO_SOURCE
    assert hello["expected_stdout"] == "你好，世界\n"
    assert hello["sha256"] == hashlib.sha256(HELLO_SOURCE.encode("utf-8")).hexdigest()

    env = report["env"]
    assert env["python"] and env["system"] and env["machine"]
    assert env["repo_head"] and len(env["repo_head"]) >= 7


def test_platform_split_no_fabrication(report):
    cur, blk = _current(report)
    assert blk["status"] == "measured", f"{cur} 应为实测平台"

    for other in _others(report):
        ob = report["platforms"][other]
        assert ob["status"] == "该平台未测", f"{other} 未测平台必须明确标未测（不伪造数据）"
        assert ob.get("reason"), f"{other} 未测平台必须写原因"
        assert "未测" in ob["reason"]

    cov = report["platform_coverage"]
    assert set(cov) == set(PLATFORMS)
    assert cov[cur]["measured"] is True
    for other in _others(report):
        assert cov[other]["measured"] is False
        assert cov[other]["status"] == "该平台未测"
        assert cov[other]["toolchain"] and "未测" in cov[other]["toolchain"]
    # 三平台链接参数差异都有登记（代码口径），且不再为空
    for key in PLATFORMS:
        assert isinstance(cov[key]["link_args"], list) and cov[key]["link_args"]
        assert cov[key]["lto_flags"]
    assert "-lws2_32" in cov["win32"]["link_args"]
    assert cov["win32"]["exe_ext"] == ".exe"
    assert "-lm" in cov["linux"]["link_args"] and "-pthread" in cov["linux"]["link_args"]
    assert "-lm" in cov["darwin"]["link_args"]
    assert "-fuse-ld=lld" in cov["win32"]["lto_flags"]
    assert cov["darwin"]["lto_flags"] == "-flto=full"
    assert cov["linux"]["lto_flags"] == "-flto=auto"


# ───────────────────────────── 测量数据可复算 ─────────────────────────────

def test_native_measurement_recomputable(bench, report):
    _, blk = _current(report)
    nat = blk["native"]
    samples = nat["samples_ms"]
    stats = nat["stats"]

    assert nat["backend"] == "llvm-typed"
    assert len(samples) == stats["n"] >= 20, "冷启动要多次采样（>=20）"
    assert nat["warmup"] >= 1
    # 汇总数必须能从原始样本复算出来（编的 / 手改的数会红）
    assert bench.summarize(samples) == stats
    assert stats["min_ms"] <= stats["p50_ms"] <= stats["p95_ms"] <= stats["max_ms"]
    assert all(x >= 0 for x in samples)

    assert nat["output_ok"] is True
    assert nat["exit_codes"] == [0]
    assert nat["build_exit_code"] == 0
    assert nat["build_seconds"] > 0
    assert nat["exe_bytes"] > 0
    assert nat["ll_bytes"] > 0
    assert nat["rss_kb_samples"] and nat["peak_rss_kb"] == max(nat["rss_kb_samples"])
    assert nat["peak_rss_kb"] > 0


def test_src_baseline_recomputable(bench, report):
    _, blk = _current(report)
    src = blk["src"]
    assert src["status"] == "measured"
    samples = src["samples_ms"]
    stats = src["stats"]
    assert len(samples) == stats["n"] >= 5
    assert bench.summarize(samples) == stats
    assert stats["min_ms"] <= stats["p50_ms"] <= stats["p95_ms"] <= stats["max_ms"]
    assert src["output_ok"] is True
    assert src["exit_codes"] == [0]
    assert src["peak_rss_kb"] and src["peak_rss_kb"] > 0


def test_stage0_startup_gate(bench, report):
    _, blk = _current(report)
    gate = blk["threshold"]
    nat = blk["native"]
    src = blk["src"]

    assert gate["multiplier"] == 1.2
    assert gate["src_p95_ms"] == src["stats"]["p95_ms"]
    assert gate["native_p95_ms"] == nat["stats"]["p95_ms"]
    assert gate["p95_limit_ms"] == round(1.2 * gate["src_p95_ms"], 3)
    assert gate["margin_ms"] == round(gate["p95_limit_ms"] - gate["native_p95_ms"], 3)
    assert gate["passed"] is (nat["stats"]["p95_ms"] <= gate["p95_limit_ms"])
    assert gate["passed"] is True, "阶段 0 初版门槛（P95 <= 1.2×src）未通过"
    assert "1.2" in gate["rule"] and "P95" in gate["rule"]


def test_package_size_and_budget(bench, report):
    _, blk = _current(report)
    nat = blk["native"]
    pkg = blk["package_size"]
    comp = pkg["components"]

    # 能用真实文件复算的组件逐项对齐
    assert comp["hello_exe_bytes"] == nat["exe_bytes"]
    runtime_c = ROOT / "src" / "llvm" / "runtime_typed.c"
    assert comp["runtime_source_bytes"] == runtime_c.stat().st_size
    assert comp["runtime_object_bytes"] > 0

    stdlib_files = sorted((ROOT / "stdlib").rglob("*.light"))
    assert comp["stdlib_light_files"] == len(stdlib_files)
    assert comp["stdlib_light_bytes"] == sum(p.stat().st_size for p in stdlib_files)

    # 未测的组件必须为 null 且逐条列「未测」，不得填 0 或写通过
    assert comp["tls_static_lib_bytes"] is None
    assert comp["compiler_binary_bytes"] is None
    missing = {m["component"]: m for m in pkg["missing"]}
    assert {"tls_static_lib_bytes", "compiler_binary_bytes"} <= set(missing)
    for name in ("tls_static_lib_bytes", "compiler_binary_bytes"):
        assert missing[name]["status"] == "未测"
        assert missing[name]["reason"]
    assert pkg["complete"] is False

    # 子合计 = 可测字节组件之和（不含文件数）
    byte_keys = ("hello_exe_bytes", "runtime_object_bytes",
                 "runtime_source_bytes", "stdlib_light_bytes")
    assert pkg["measured_subtotal_bytes"] == sum(comp[k] for k in byte_keys)
    assert pkg["measured_subtotal_bytes"] <= bench.BUDGET_CAPS["unpacked_bytes_max"]
    assert pkg["measured_subtotal_bytes"] <= bench.BUDGET_CAPS["release_archive_bytes_max"]

    # 预算核对整块可由脚本纯函数从报告实测值复算
    budget = blk["budget"]
    assert budget["caps"] == bench.BUDGET_CAPS
    measured_inputs = {
        "hello_peak_rss_kb": nat["peak_rss_kb"],
        "hello_exe_bytes": nat["exe_bytes"],
        "native_stats": nat["stats"],
        "package_measured_subtotal_bytes": pkg["measured_subtotal_bytes"],
    }
    assert bench.evaluate_budget(measured_inputs) == budget
    assert budget["all_passed"] is True
    for c in budget["checks"]:
        assert c["passed"] is (c["actual"] <= c["cap"]), f"预算项判据不一致: {c}"

    # 初版上限有数字（包体/内存/冷启动三项都必须有）
    caps = budget["caps"]
    for key in ("hello_exe_bytes_max", "release_archive_bytes_max", "unpacked_bytes_max",
                "hello_peak_rss_kb_max", "native_startup_p50_ms_max", "native_startup_p95_ms_max"):
        assert isinstance(caps[key], (int, float)) and caps[key] > 0


# ───────────────────────────── D3 决策规则 ─────────────────────────────

def test_decision_consistent_with_measurements(bench, report):
    cur, blk = _current(report)
    d = report["decision"]
    inputs = d["inputs"]

    assert d["id"] == "D3"
    assert d["rule_id"] == "R-D3-0E-v1"
    assert "1.2" in d["rule"] and "轻量 VM 字节码" in d["rule"] and "未测" in d["rule"]

    assert inputs["measured_platforms"] == [cur]
    assert sorted(inputs["unmeasured_platforms"]) == sorted(_others(report))
    # 输入必须与实测数据一致
    assert inputs["startup_gate_passed"] == blk["threshold"]["passed"]
    assert inputs["package_budget_passed"] == blk["budget"]["all_passed"]
    assert inputs["toolchain_unavailable_platforms"] == []
    assert inputs["three_platform_toolchain_verified"] is False

    assert d["X"] == bench.decide_x(inputs)
    assert d["X"] == "原生 runner/编译执行"
    assert d["Y"] == "原生 llvm-typed/native"


def test_decide_x_branches(bench):
    ok = {"startup_gate_passed": True, "package_budget_passed": True,
          "toolchain_unavailable_platforms": []}
    assert bench.decide_x(ok) == "原生 runner/编译执行"
    assert bench.decide_x({**ok, "startup_gate_passed": False}) == "轻量 VM 字节码"
    assert bench.decide_x({**ok, "package_budget_passed": False}) == "轻量 VM 字节码"
    assert bench.decide_x({**ok, "toolchain_unavailable_platforms": ["win32"]}) == "轻量 VM 字节码"
    assert bench.decide_x({"startup_gate_passed": None,
                           "package_budget_passed": True}) == "未定（证据不足）"
    assert bench.decide_x({"startup_gate_passed": True,
                           "package_budget_passed": None}) == "未定（证据不足）"


# ───────────────────────────── D7 默认切换矩阵 ─────────────────────────────

def test_d7_matrix_covers_commands(report):
    d7 = report["d7_matrix"]
    assert d7["rule_id"] == "D7-0E-v1"
    rows = d7["rows"]
    assert len(rows) >= 8

    by_cmd = {r["command"]: r for r in rows}
    required = ("light run <file>", "light compile <file>",
                "light run <file> --backend src", "light compile <file> --backend src")
    for cmd in required:
        assert cmd in by_cmd, f"D7 矩阵缺少命令: {cmd}"

    for r in rows:
        for key in ("command", "default", "default_backend", "compat_switch",
                    "requires_python", "platform_precondition", "notes"):
            assert key in r and r[key] not in (None, ""), f"D7 行缺字段 {key}: {r}"
        assert isinstance(r["requires_python"], bool)
        # 不变式：默认后端只有 llvm-typed 才「不需要 Python」
        assert r["requires_python"] is (r["default_backend"] != "llvm-typed")

    run_row = by_cmd["light run <file>"]
    assert run_row["requires_python"] is False
    assert run_row["default_backend"] == "llvm-typed"
    assert run_row["compat_switch"] == "--backend src"
    assert "原生 runner/编译执行" in run_row["default"] and "X" in run_row["default"]
    assert "M1b" in run_row["platform_precondition"]

    comp_row = by_cmd["light compile <file>"]
    assert comp_row["requires_python"] is False
    assert comp_row["default_backend"] == "llvm-typed"
    assert comp_row["compat_switch"] == "--backend src"
    assert "原生 llvm-typed" in comp_row["default"] and "Y" in comp_row["default"]
    assert "M1b" in comp_row["platform_precondition"]

    for cmd in ("light run <file> --backend src", "light compile <file> --backend src"):
        row = by_cmd[cmd]
        assert row["requires_python"] is True
        assert row["default_backend"] == "src"
    for cmd in ("light run <file> --backend antlr", "light compile <file> --backend antlr"):
        row = by_cmd[cmd]
        assert row["requires_python"] is True
        assert row["default_backend"] == "antlr"


def test_cli_defaults_not_switched_in_phase0():
    """D7 只冻结矩阵：阶段 0 不改 CLI 默认（切默认归 ADR-2D / T-1857）。"""
    text = CLI.read_text(encoding="utf-8")
    needle = "choices=['antlr', 'src', 'native', 'llvm-typed'], default='src'"
    assert text.count(needle) >= 2, "run/compile 的 --backend 默认应仍是 src（矩阵冻结、阶段 2 才切）"


# ───────────────────────────── ADR 文档对齐 ─────────────────────────────

def test_adr_document_aligned_with_report(report):
    assert ADR.is_file(), f"ADR 文档不存在: {ADR}"
    adr = ADR.read_text(encoding="utf-8")
    assert len(adr) > 3000

    for token in ("ADR-0E", "T-1847", "原生 runner/编译执行", "轻量 VM 字节码",
                  "原生 llvm-typed/native", "R-D3-0E-v1", "D7", "--backend src",
                  "该平台未测", "只收紧不放宽", "1.2", "P95",
                  "reports/light_indep/0e_startup_bench.json",
                  "tools/ci/indep_startup_bench.py"):
        assert token in adr, f"ADR 缺少关键内容: {token}"

    _, blk = _current(report)
    nat_stats = blk["native"]["stats"]
    gate = blk["threshold"]
    pkg = blk["package_size"]
    budget = blk["budget"]

    # 关键数字与 JSON 一致（格式化后逐项能对上，防止文档和报告两张皮）
    expect_numbers = [
        f"{blk['native']['exe_bytes']:,}",       # 334,352
        f"{pkg['measured_subtotal_bytes']:,}",   # 2,928,860
        f"{gate['p95_limit_ms']:,}",             # 46,649.072
        str(nat_stats["p50_ms"]),                # 1.535
        str(nat_stats["p95_ms"]),                # 180.563
        str(blk["src"]["stats"]["p95_ms"]),      # 38874.227
        f"{nat_stats['p95_ms']} ms",
    ]
    for num in expect_numbers:
        assert num in adr, f"ADR 数字与测量报告不一致，缺: {num}"

    # 预算上限数字必须写进 ADR
    assert "15 MiB" in adr and "40 MiB" in adr
    assert "32 MiB" in adr and "500 ms" in adr and "50 ms" in adr
    assert str(budget["caps"]["hello_exe_bytes_max"]) not in ("", None)

    # D7 矩阵逐行都能在 ADR 里找到（含转义后的竖线写法）
    for row in report["d7_matrix"]["rows"]:
        cmd_md = row["command"].replace("|", "\\|")
        assert cmd_md in adr, f"ADR 的 D7 矩阵缺少命令行: {row['command']}"
    assert "| 是否需 Python |" in adr, "ADR 的 D7 矩阵必须有「是否需 Python」列"

    # 未测平台不得被写成已测
    for other in _others(report):
        label = report["platforms"][other]["label"]
        assert label in adr
        assert "该平台未测" in adr


# ───────────────────────────── 脚本行为（不碰长测量） ─────────────────────────────

def test_script_self_test_runs():
    r = subprocess.run([sys.executable, str(BENCH), "--self-test"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "self-test ok" in r.stdout


def test_missing_toolchain_degrades_not_red(tmp_path):
    """缺工具链不整卡红：照常写报告并 exit 0，平台标未测、决策标证据不足。"""
    out = tmp_path / "no_toolchain.json"
    r = subprocess.run(
        [sys.executable, str(BENCH), "--clang", "/nonexistent/definitely-no-clang-0e",
         "--skip-src", "--native-samples", "1", "--out", str(out)],
        capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"缺工具链不应导致脚本失败:\n{r.stderr}"
    assert "status=该平台未测" in r.stdout
    assert "X=未定（证据不足）" in r.stdout
    rep = json.loads(out.read_text(encoding="utf-8"))
    cur = rep["current_platform"]
    assert rep["platforms"][cur]["status"] == "该平台未测"
    assert rep["decision"]["X"] == "未定（证据不足）"
    # 未测平台绝不能伪造出测量数据
    assert "native" not in rep["platforms"][cur]


@pytest.mark.skipif(os.environ.get("LIGHT_INDEP_0E_LIVE") != "1",
                    reason="真实复跑需 clang 且耗时（原生构建 ~34s）；设 LIGHT_INDEP_0E_LIVE=1 开启")
@pytest.mark.timeout(600)
def test_live_rerun_native(tmp_path, bench):
    """可选的真实复跑（有 clang 才跑）：验证脚本能在本机重新测出 hello 原生冷启动。"""
    if bench.detect_clang(None) is None:
        pytest.skip("本机无可用 clang（--clang / LIGHT_CLANG / 候选路径 / PATH 均未命中）")
    out = tmp_path / "live.json"
    r = subprocess.run(
        [sys.executable, str(BENCH), "--skip-src", "--native-samples", "3",
         "--native-warmup", "1", "--out", str(out)],
        capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    rep = json.loads(out.read_text(encoding="utf-8"))
    cur = rep["current_platform"]
    blk = rep["platforms"][cur]
    assert blk["status"] == "measured"
    assert blk["native"]["output_ok"] is True
    assert blk["native"]["stats"]["n"] == 3
    # 跳过 src 基线 → 门槛未测 → 决策只能是「未定（证据不足）」，不得冒充通过
    assert rep["decision"]["X"] == "未定（证据不足）"
