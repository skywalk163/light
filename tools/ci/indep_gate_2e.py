#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-1858 / ADR-2E：启动开销与双轨回归门禁（收敛）。

产出：
  * reports/light_indep/2e_bench.json       — 启动延迟 / 包体 / 内存基准（复用 0E 口径）
  * reports/light_indep/2e_regression.json  — 阶段 2 双轨回归 + 默认切换前后差异 + 修改预算

口径（只收紧不放宽，与 ADR-0E / ADR-2B 对齐）：
  * hello 源固定为 `印("你好，世界")\\n`，期望 stdout `你好，世界\\n`；
  * 冷启动样本 = 独立子进程墙钟毫秒；nearest-rank 百分位；
  * 原生 hello 冷启动 P95 <= 1.2 × 同机同平台 src 后端 P95；
  * 绝对上限：P50 <= 50 ms、P95 <= 500 ms、hello exe <= 1 MiB、峰值 RSS <= 32 MiB；
  * 包体可测子合计 <= 15 MiB（发行）/ 40 MiB（解压），只作 0E 初版口径下界核对；
  * 未测平台固定标「未验证」，不伪造数字，不参与通过判定；
  * 基准可反跑：`--reverse-check` 与 `--check-report` 会在样本被改慢/阈值被放宽时判红。

用法：
  python3 tools/ci/indep_gate_2e.py bench
  python3 tools/ci/indep_gate_2e.py regression
  python3 tools/ci/indep_gate_2e.py all
  python3 tools/ci/indep_gate_2e.py --self-test
  python3 tools/ci/indep_gate_2e.py --reverse-check
  python3 tools/ci/indep_gate_2e.py --check-report
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as _dt
import hashlib
import importlib.util
import json
import math
import os
import platform as _platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BENCH_OUT = REPO / "reports" / "light_indep" / "2e_bench.json"
REG_OUT = REPO / "reports" / "light_indep" / "2e_regression.json"
BASELINE_SNAPSHOT = REPO / "tools" / "ci" / "test_baseline_snapshot.json"
MATRIX_0G = REPO / "reports" / "light_indep" / "0g_cli_matrix.json"
M1_REPORT = REPO / "reports" / "light_indep" / "1d_m1_report.json"

SCHEMA_BENCH = "light.indep.2e_bench/v1"
SCHEMA_REG = "light.indep.2e_regression/v1"
TASK = "T-1858"
ADR = "ADR-2E"

HELLO_SOURCE = '印("你好，世界")\n'
HELLO_EXPECTED = "你好，世界\n"
RELATIVE_FACTOR = 1.2

# 与 ADR-0E 初版上限逐字一致（只收紧不放宽；tests/test_light_indep_2e.py 会与 0E 脚本核对）
THRESHOLDS = {
    "relative_factor": RELATIVE_FACTOR,
    "native_p50_ms_max": 50.0,
    "native_p95_ms_max": 500.0,
    "hello_exe_bytes_max": 1 * 1024 * 1024,
    "hello_peak_rss_kb_max": 32 * 1024,
    "release_archive_bytes_max": 15 * 1024 * 1024,
    "unpacked_bytes_max": 40 * 1024 * 1024,
    "source": "ADR-0E 阶段 0 初版上限（只收紧不放宽）",
}

LIGHTHARNESS_MOD_FILES_MAX = 10
LIGHTHARNESS_MOD_LINES_MAX = 500


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _platform_name() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return sys.platform


CURRENT_PLATFORM = _platform_name()


# ───────────────────────────── 通用纯函数 ─────────────────────────────

def nearest_rank(samples, p: float) -> float:
    if not samples:
        raise ValueError("percentile() 需要非空样本")
    ordered = sorted(float(x) for x in samples)
    rank = max(1, min(len(ordered), math.ceil(p / 100.0 * len(ordered))))
    return ordered[rank - 1]


def summarize(samples) -> dict:
    if not samples:
        raise ValueError("summarize() 需要非空样本")
    values = [round(float(x), 3) for x in samples]
    ordered = sorted(values)
    return {
        "n": len(values),
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(nearest_rank(values, 50), 3),
        "p95_ms": round(nearest_rank(values, 95), 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(sum(values) / len(values), 3),
        "samples_ms": values,
    }


def _load_0e_module():
    path = REPO / "tools" / "ci" / "indep_startup_bench.py"
    spec = importlib.util.spec_from_file_location("light_indep_0e_bench", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 0E 基准脚本: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git_head(repo: Path) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                           capture_output=True, text=True, timeout=15)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def _loadavg():
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except Exception:
        return None


def _clean_env() -> dict:
    env = os.environ.copy()
    env.pop("LD_LIBRARY_PATH", None)
    return env


# ───────────────────────────── 基准测量 ─────────────────────────────

def evaluate_gate(native_summary: dict, src_summary: dict, exe_bytes: int,
                  peak_rss_kb: int | None, package_checks: list | None = None,
                  thresholds: dict | None = None,
                  pre_switch_threshold_ms: float | None = None) -> dict:
    """按固定阈值机械判定启动/内存/包体/门槛未放宽（纯函数，可用于反跑）。"""
    th = dict(thresholds or THRESHOLDS)
    factor = th["relative_factor"]
    relative_limit = round(src_summary["p95_ms"] * factor, 3)
    relative_pass = native_summary["p95_ms"] <= relative_limit
    p50_pass = native_summary["p50_ms"] <= th["native_p50_ms_max"]
    p95_pass = native_summary["p95_ms"] <= th["native_p95_ms_max"]
    exe_pass = exe_bytes is not None and exe_bytes <= th["hello_exe_bytes_max"]
    rss_pass = peak_rss_kb is not None and peak_rss_kb <= th["hello_peak_rss_kb_max"]
    pkg_checks = list(package_checks or [])
    package_pass = all(bool(c.get("passed")) for c in pkg_checks) if pkg_checks else True
    # 门槛只收紧不放宽：与 ADR-0E 初版逐项相同才算未放宽
    not_relaxed = (
        _isclose(th.get("relative_factor"), THRESHOLDS["relative_factor"])
        and _isclose(th.get("native_p50_ms_max"), THRESHOLDS["native_p50_ms_max"])
        and _isclose(th.get("native_p95_ms_max"), THRESHOLDS["native_p95_ms_max"])
        and _isclose(th.get("hello_exe_bytes_max"), THRESHOLDS["hello_exe_bytes_max"])
        and _isclose(th.get("hello_peak_rss_kb_max"), THRESHOLDS["hello_peak_rss_kb_max"])
        and _isclose(th.get("release_archive_bytes_max"), THRESHOLDS["release_archive_bytes_max"])
        and _isclose(th.get("unpacked_bytes_max"), THRESHOLDS["unpacked_bytes_max"])
    )
    threshold_vs_pre = None
    if pre_switch_threshold_ms is not None:
        threshold_vs_pre = bool(relative_limit <= float(pre_switch_threshold_ms) + 1e-9)
    passed = bool(relative_pass and p50_pass and p95_pass and exe_pass and rss_pass
                  and package_pass and not_relaxed
                  and (threshold_vs_pre is not False))
    return {
        "relative_factor": factor,
        "src_p95_ms": src_summary["p95_ms"],
        "relative_limit_ms": relative_limit,
        "native_p50_ms": native_summary["p50_ms"],
        "native_p95_ms": native_summary["p95_ms"],
        "relative_pass": bool(relative_pass),
        "absolute_p50_limit_ms": th["native_p50_ms_max"],
        "absolute_p95_limit_ms": th["native_p95_ms_max"],
        "absolute_p50_pass": bool(p50_pass),
        "absolute_p95_pass": bool(p95_pass),
        "absolute_pass": bool(p50_pass and p95_pass),
        "exe_bytes": exe_bytes,
        "exe_bytes_limit": th["hello_exe_bytes_max"],
        "exe_bytes_pass": bool(exe_pass),
        "peak_rss_kb": peak_rss_kb,
        "peak_rss_kb_limit": th["hello_peak_rss_kb_max"],
        "peak_rss_pass": bool(rss_pass),
        "package_pass": bool(package_pass),
        "thresholds_not_relaxed": bool(not_relaxed),
        "pre_switch_threshold_ms": pre_switch_threshold_ms,
        "threshold_not_higher_than_pre_switch": threshold_vs_pre,
        "passed": passed,
        "rule": "native P95 <= 1.2*src P95 且 P50<=50ms 且 P95<=500ms 且 exe<=1MiB 且 RSS<=32MiB "
                "且包体可测子合计<=0E 初版上限 且门槛未放宽/不高于切换前实测",
    }


def _isclose(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) <= 1e-9
    except Exception:
        return False


def measure_peak_rss_time(cmd: list[str], cwd: Path, env: dict,
                          timeout: int = 300) -> dict | None:
    """用 /usr/bin/time 取子进程峰值 RSS（稳定口径；跨平台处理字节/KB 差异）。"""
    time_bin = None
    for cand in ("/usr/bin/time", "/bin/time"):
        if os.path.exists(cand):
            time_bin = cand
            break
    if not time_bin:
        return None
    flag = "-l" if sys.platform == "darwin" else "-v"
    try:
        r = subprocess.run([time_bin, flag, *cmd], cwd=str(cwd), env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except Exception:
        return None
    err = r.stderr or ""
    m = re.search(r"(\d+)\s+maximum resident set size", err, re.I)
    value_kb = None
    if m:
        raw = int(m.group(1))
        value_kb = raw // 1024 if sys.platform == "darwin" else raw
    else:
        m2 = re.search(r"maximum resident set size[^0-9]*(\d+)", err, re.I)
        if m2:
            raw = int(m2.group(1))
            # macOS 的 BSD time 若输出 "N maximum resident set size"（字节）已在上分支；
            # Linux GNU time 为 KB
            value_kb = raw if sys.platform != "darwin" else raw // 1024
    return {
        "exit_code": r.returncode,
        "stdout": (r.stdout or "").replace("\r\n", "\n"),
        "peak_rss_kb": value_kb,
        "method": "time -l (darwin, bytes->KiB)" if sys.platform == "darwin" else "time -v (KiB)",
    }


def _measure_samples(bench0e, cmd: list[str], cwd: Path, env: dict,
                     warmup: int, samples: int, timeout: int = 300) -> dict:
    # 先校验输出（一次），再预热丢弃，再采样墙钟（0E/2B 同口径）
    head = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    ok = head.returncode == 0 and (head.stdout or "").replace("\r\n", "\n") == HELLO_EXPECTED
    if not ok:
        raise RuntimeError(f"hello 输出校验失败: cmd={cmd} rc={head.returncode} "
                           f"stdout={head.stdout!r} stderr={head.stderr!r}")
    for _ in range(max(0, warmup)):
        bench0e.measure_proc(cmd, cwd=str(cwd), env=env, timeout=timeout)
    wall_ms = []
    rss_fallback = []
    exit_codes = set()
    for _ in range(samples):
        m = bench0e.measure_proc(cmd, cwd=str(cwd), env=env, timeout=timeout)
        if m.get("timed_out"):
            raise RuntimeError(f"样本超时: cmd={cmd}")
        wall_ms.append(round(m["wall_ms"], 3))
        exit_codes.add(m.get("exit_code"))
        if m.get("rss_kb"):
            rss_fallback.append(int(m["rss_kb"]))
    if exit_codes != {0}:
        raise RuntimeError(f"样本退出码非 0: cmd={cmd} codes={sorted(exit_codes)}")
    stats = summarize(wall_ms)
    stats["warmup"] = warmup
    stats["output_ok"] = bool(ok)
    stats["exit_codes"] = sorted(exit_codes)
    stats["fallback_rss_kb_max"] = max(rss_fallback) if rss_fallback else None
    return stats


def measure_package_size(repo: Path, hello_exe_bytes: int) -> dict:
    runtime_source = repo / "src" / "llvm" / "runtime_typed.c"
    runtime_source_bytes = runtime_source.stat().st_size if runtime_source.is_file() else None
    manifest_path = repo / "reports" / "light_indep" / "1b_manifest.json"
    runtime_obj_bytes = None
    tls_bytes = None
    tls_files = []
    if manifest_path.is_file():
        try:
            mf = json.loads(manifest_path.read_text(encoding="utf-8"))
            files = mf.get("files") or []
            for item in files:
                p = str(item.get("path", ""))
                sz = item.get("size")
                if p.endswith("runtime_typed.o") and isinstance(sz, int):
                    runtime_obj_bytes = sz
            tls_files = [i for i in files if str(i.get("path", "")).endswith(".a")
                         and any(n in str(i.get("path", "")) for n in
                                 ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a"))
                         and isinstance(i.get("size"), int)]
            if tls_files:
                tls_bytes = sum(int(i["size"]) for i in tls_files)
        except Exception:
            pass
    stdlib_files = sorted((repo / "stdlib").glob("*.light"))
    stdlib_bytes = sum(p.stat().st_size for p in stdlib_files if p.is_file())
    components = {
        "hello_exe_bytes": hello_exe_bytes,
        "runtime_object_bytes": runtime_obj_bytes,
        "runtime_source_bytes": runtime_source_bytes,
        "stdlib_light_files": len(stdlib_files),
        "stdlib_light_bytes": stdlib_bytes,
        "tls_static_lib_bytes": tls_bytes,
        "tls_static_lib_files": [i.get("path") for i in tls_files],
        "compiler_binary_bytes": None,
    }
    known = [v for k, v in components.items()
             if isinstance(v, int) and k not in ("stdlib_light_files",)]
    subtotal = sum(known)
    missing = []
    if runtime_obj_bytes is None:
        missing.append({"component": "runtime_object_bytes", "status": "未验证",
                        "reason": "reports/light_indep/1b_manifest.json 缺失/无 runtime_typed.o 大小"})
    if tls_bytes is None:
        missing.append({"component": "tls_static_lib_bytes", "status": "未验证",
                        "reason": "1B 清单无 mbedTLS 静态库大小"})
    if components["compiler_binary_bytes"] is None:
        missing.append({"component": "compiler_binary_bytes", "status": "未验证",
                        "reason": "独立编译器本体在 1D 构建产物目录，未随当前工作树；以 1D 归档报告为参考，不伪造大小"})
    checks = [
        {"item": "hello_exe_bytes", "cap": THRESHOLDS["hello_exe_bytes_max"],
         "actual": hello_exe_bytes, "passed": bool(hello_exe_bytes <= THRESHOLDS["hello_exe_bytes_max"])},
        {"item": "package_release_bytes_known_subtotal", "cap": THRESHOLDS["release_archive_bytes_max"],
         "actual": subtotal, "passed": bool(subtotal <= THRESHOLDS["release_archive_bytes_max"])},
        {"item": "package_unpacked_bytes_known_subtotal", "cap": THRESHOLDS["unpacked_bytes_max"],
         "actual": subtotal, "passed": bool(subtotal <= THRESHOLDS["unpacked_bytes_max"])},
    ]
    # 1D 归档参考（口径不同于 0E 可测子合计：含私有 clang 工具链与独立编译器；受 1D D9 上限约束）
    reference_1d = None
    m1 = repo / "reports" / "light_indep" / "1d_m1_report.json"
    if m1.is_file():
        try:
            d = json.loads(m1.read_text(encoding="utf-8"))
            for a in (d.get("artifacts") or {}).get("built") or []:
                if a.get("platform") == CURRENT_PLATFORM:
                    reference_1d = {
                        "source": "reports/light_indep/1d_m1_report.json",
                        "archive_name": a.get("archive_name"),
                        "archive_size_bytes": a.get("archive_size_bytes"),
                        "uncompressed_size_bytes": a.get("uncompressed_size_bytes"),
                        "within_d9_archive_limit": a.get("within_d9_archive_limit"),
                        "within_d9_uncompressed_limit": a.get("within_d9_uncompressed_limit"),
                        "note": "1D 独立包含私有 clang 工具链，口径非 0E hello/组件子合计；"
                                "此处仅记录参考，不用于放宽 0E 初版上限",
                    }
                    break
        except Exception:
            reference_1d = None
    return {
        "method": "复用 ADR-0E 可测组件口径（hello exe + runtime 对象/源码 + stdlib .light + mbedTLS 静态库）",
        "components": components,
        "missing": missing,
        "complete": len(missing) == 0,
        "measured_subtotal_bytes": subtotal,
        "checks": checks,
        "all_passed": all(c["passed"] for c in checks),
        "reference_1d_archive": reference_1d,
    }


def _pre_switch_reference() -> dict | None:
    """0A 启动门槛快照作为切换前实测参考（门槛不得高于它）。"""
    if not BASELINE_SNAPSHOT.is_file():
        return None
    try:
        snap = json.loads(BASELINE_SNAPSHOT.read_text(encoding="utf-8"))
        sg = (snap.get("startup_gate") or {}).get("platforms", {})
        row = sg.get(CURRENT_PLATFORM) or {}
        if row.get("status") == "measured" and row.get("threshold_ms") is not None:
            return {
                "source": "tools/ci/test_baseline_snapshot.json#startup_gate.platforms." + CURRENT_PLATFORM,
                "threshold_ms": row.get("threshold_ms"),
                "src_p95_ms": row.get("src_hello_cold_p95_ms"),
                "samples": row.get("samples"),
                "rule": "2E 相对门槛 1.2×当前 src P95 不得高于切换前 0A 实测门槛",
            }
    except Exception:
        return None
    return None


def run_bench_live(repo: Path = REPO, native_samples: int = 30, src_samples: int = 20,
                   native_warmup: int = 3, src_warmup: int = 1) -> dict:
    """当前平台实测：原生 hello vs src（同机同平台），写齐原始样本。"""
    repo = Path(repo).resolve()
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    from src.indep import native_runner as nr
    bench0e = _load_0e_module()
    # 阈值对齐 0E 脚本（只收紧不放宽）
    caps = getattr(bench0e, "BUDGET_CAPS", {})
    adapted = {
        **THRESHOLDS,
        "native_p50_ms_max": float(caps.get("native_startup_p50_ms_max", THRESHOLDS["native_p50_ms_max"])),
        "native_p95_ms_max": float(caps.get("native_startup_p95_ms_max", THRESHOLDS["native_p95_ms_max"])),
        "hello_exe_bytes_max": int(caps.get("hello_exe_bytes_max", THRESHOLDS["hello_exe_bytes_max"])),
        "hello_peak_rss_kb_max": int(caps.get("hello_peak_rss_kb_max", THRESHOLDS["hello_peak_rss_kb_max"])),
        "release_archive_bytes_max": int(caps.get("release_archive_bytes_max", THRESHOLDS["release_archive_bytes_max"])),
        "unpacked_bytes_max": int(caps.get("unpacked_bytes_max", THRESHOLDS["unpacked_bytes_max"])),
    }
    env = _clean_env()
    start_load = _loadavg()
    with tempfile.TemporaryDirectory(prefix="light_2e_bench_") as td:
        tmp = Path(td)
        src_file = tmp / "hello.light"
        src_file.write_text(HELLO_SOURCE, encoding="utf-8", newline="\n")
        exe_path = tmp / ("hello_2e" + (".exe" if sys.platform == "win32" else ""))
        try:
            build = nr.compile_native(src_file, exe_path, write_descriptor=False)
        except TypeError:
            build = nr.compile_native(src_file, exe_path)
        exe = Path(build.get("exe_path", exe_path))
        exe_bytes = int(build.get("exe_bytes") or exe.stat().st_size)
        native_stats = _measure_samples(bench0e, [str(exe)], repo, env,
                                        native_warmup, native_samples)
        native_stats["compile_seconds"] = round(float(build.get("compile_seconds", 0.0)), 3)
        native_stats["exe_bytes"] = exe_bytes
        native_stats["backend"] = "llvm-typed"
        native_stats["command"] = "<temp>/hello_2e"

        # 更稳的内存口径：/usr/bin/time 单独测峰值 RSS（原生 5 次、src 1 次）
        rss_samples = []
        for _ in range(5):
            m = measure_peak_rss_time([str(exe)], repo, env, timeout=60)
            if m and m["peak_rss_kb"]:
                rss_samples.append({"kb": m["peak_rss_kb"], "exit_code": m["exit_code"]})
        native_peak_rss_kb = max(x["kb"] for x in rss_samples) if rss_samples else native_stats.get("fallback_rss_kb_max")

        src_cmd = [sys.executable, str(repo / "cli" / "light.py"), "run",
                   "--backend", "src", str(src_file)]
        src_stats = _measure_samples(bench0e, src_cmd, repo, env, src_warmup, src_samples,
                                     timeout=300)
        src_stats["backend"] = "src"
        src_stats["command"] = "python cli/light.py run --backend src hello.light"
        src_rss = measure_peak_rss_time(src_cmd, repo, env, timeout=300)
        if src_rss and src_rss.get("stdout") == HELLO_EXPECTED and src_rss.get("exit_code") == 0:
            src_stats["peak_rss_kb"] = src_rss.get("peak_rss_kb")
            src_stats["peak_rss_method"] = src_rss.get("method")
        else:
            src_stats["peak_rss_kb"] = src_stats.get("fallback_rss_kb_max")
            src_stats["peak_rss_method"] = "fallback:wait4 (0E口径，抖动已注明)"
        src_stats.pop("fallback_rss_kb_max", None)
        native_stats.pop("fallback_rss_kb_max", None)

        package = measure_package_size(repo, exe_bytes)
        pre = _pre_switch_reference()
        gate = evaluate_gate(
            native_stats, src_stats, exe_bytes, native_peak_rss_kb,
            package_checks=package["checks"], thresholds=adapted,
            pre_switch_threshold_ms=(pre or {}).get("threshold_ms"),
        )
        host_result = {
            "status": "measured",
            "platform": CURRENT_PLATFORM,
            "target": _platform.machine(),
            "os": sys.platform,
            "python": _platform.python_version(),
            "hello_source_sha256": hashlib.sha256(HELLO_SOURCE.encode("utf-8")).hexdigest(),
            "expected_stdout": HELLO_EXPECTED,
            "sampling": {
                "native_n": native_stats["n"], "native_warmup": native_warmup,
                "src_n": src_stats["n"], "src_warmup": src_warmup,
                "fixed": True,
                "note": "沿用 ADR-0E 口径 + 0E §7 修订：2E src 样本量提升到 >=20，原生 30",
            },
            "native": native_stats,
            "src": src_stats,
            "memory": {
                "native_peak_rss_kb": native_peak_rss_kb,
                "native_rss_samples": rss_samples,
                "src_peak_rss_kb": src_stats.get("peak_rss_kb"),
                "method": " /usr/bin/time -l/-v 稳定峰值 RSS（修正 0E wait4 抖动）",
                "limit_kb": THRESHOLDS["hello_peak_rss_kb_max"],
                "passed": bool(native_peak_rss_kb is not None
                               and native_peak_rss_kb <= THRESHOLDS["hello_peak_rss_kb_max"]),
            },
            "package_size": package,
            "pre_switch_reference": pre,
            "gate": gate,
        }
        platforms = {CURRENT_PLATFORM: host_result}
        for key, label in (("macos", "macOS"), ("windows", "Windows"), ("linux", "Linux")):
            if key == CURRENT_PLATFORM:
                continue
            platforms[key] = {
                "status": "未验证",
                "platform": key,
                "label": label,
                "reason": f"当前宿主为 {CURRENT_PLATFORM}，无 {key} 实机；不伪造性能数字",
            }
        report = {
            "schema": SCHEMA_BENCH,
            "task": TASK,
            "adr": ADR,
            "generated_at": _now_iso(),
            "platform": CURRENT_PLATFORM,
            "env": {
                "system": _platform.system(),
                "release": _platform.release(),
                "machine": _platform.machine(),
                "python": _platform.python_version(),
                "python_executable": sys.executable,
                "cpu_count": os.cpu_count(),
                "loadavg_at_start": start_load,
                "loadavg_at_end": _loadavg(),
                "repo_head": _git_head(repo),
            },
            "hello": {
                "source": HELLO_SOURCE,
                "expected_stdout": HELLO_EXPECTED,
                "sha256": hashlib.sha256(HELLO_SOURCE.encode("utf-8")).hexdigest(),
            },
            "thresholds": {
                **THRESHOLDS,
                "thresholds_not_relaxed": True,
                "pre_switch_reference": pre,
            },
            "platforms": platforms,
            "gate": gate,
            "passed": gate["passed"],
            "unverified": [
                f"{k}: 该平台未验证（无 {k} 实机），不伪造数据"
                for k in ("macos", "windows", "linux") if k != CURRENT_PLATFORM
            ] + [
                "compiler_binary_bytes: 独立编译器本体未随当前工作树，包体子合计不含该组件（已列 missing，不写完整通过）",
            ],
            "raw_data_policy": "每个平台保留原始 samples_ms / rss 样本，百分比用 nearest-rank 可复算；门禁用固定阈值，未放宽",
        }
        return report


# ─────────────────────────── 报告复算 / 反跑 ───────────────────────────

def recompute_bench_report(report: dict) -> dict:
    """从原始样本复算 host 平台统计与门禁；用于 check-report 与反跑判红。"""
    platform = report.get("platform")
    platforms = report.get("platforms") or {}
    host = platforms.get(platform)
    if not isinstance(host, dict) or host.get("status") != "measured":
        return {"ok": False, "errors": ["host 平台未 measured"], "passed": False}
    errors = []
    try:
        native_raw = host["native"]["samples_ms"]
        src_raw = host["src"]["samples_ms"]
        native = summarize(native_raw)
        src = summarize(src_raw)
    except Exception as e:
        return {"ok": False, "errors": [f"样本不可复算: {e}"], "passed": False}
    for name, recomputed, stored in (
        ("native", native, host["native"]), ("src", src, host["src"]),
    ):
        for key in ("n", "min_ms", "p50_ms", "p95_ms", "max_ms", "mean_ms"):
            if key in stored and not _isclose(recomputed[key], stored[key]):
                errors.append(f"{name}.{key} 与原始样本复算不一致: {stored[key]} != {recomputed[key]}")
    exe_bytes = host.get("native", {}).get("exe_bytes")
    peak_rss_kb = (host.get("memory") or {}).get("native_peak_rss_kb")
    if peak_rss_kb is None:
        peak_rss_kb = host.get("native", {}).get("fallback_rss_kb_max")
    package = host.get("package_size") or {}
    gate = evaluate_gate(native, src, exe_bytes, peak_rss_kb,
                         package_checks=package.get("checks"),
                         thresholds=report.get("thresholds"),
                         pre_switch_threshold_ms=(report.get("thresholds") or {}).get(
                             "pre_switch_reference", {}).get("threshold_ms")
                         if isinstance((report.get("thresholds") or {}).get("pre_switch_reference"), dict)
                         else None)
    if report.get("passed") is True and gate["passed"] is False:
        errors.append("报告声称 passed=true 但按原始样本复算门禁未通过")
    if report.get("passed") is False and gate["passed"] is True:
        errors.append("报告 passed=false 但复算通过（状态不一致）")
    # 阈值不得被放宽
    if not gate.get("thresholds_not_relaxed"):
        errors.append("阈值相较 ADR-0E 初版被放宽")
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "recomputed_native": native,
        "recomputed_src": src,
        "gate": gate,
        "passed": bool(gate["passed"]),
    }


def reverse_check_bench(report: dict) -> dict:
    """反跑：把原生样本改慢到超过阈值，门禁必须判红（正常通过 + 反跑红 = 有牙）。"""
    platform = report.get("platform")
    host = (report.get("platforms") or {}).get(platform) or {}
    native_raw = host.get("native", {}).get("samples_ms") or []
    src_raw = host.get("src", {}).get("samples_ms") or []
    exe_bytes = host.get("native", {}).get("exe_bytes")
    peak_rss_kb = (host.get("memory") or {}).get("native_peak_rss_kb")
    package = host.get("package_size") or {}
    th = report.get("thresholds") or THRESHOLDS
    pre = th.get("pre_switch_reference") if isinstance(th.get("pre_switch_reference"), dict) else {}
    normal_n = summarize(native_raw)
    normal_s = summarize(src_raw)
    normal = evaluate_gate(normal_n, normal_s, exe_bytes, peak_rss_kb,
                           package_checks=package.get("checks"), thresholds=th,
                           pre_switch_threshold_ms=pre.get("threshold_ms"))
    # 变异 1：所有原生样本加 100000ms（必超 P50/P95 与相对门槛）
    slow_raw = [float(x) + 100000.0 for x in native_raw]
    slow_n = summarize(slow_raw)
    slow = evaluate_gate(slow_n, normal_s, exe_bytes, peak_rss_kb,
                         package_checks=package.get("checks"), thresholds=th,
                         pre_switch_threshold_ms=pre.get("threshold_ms"))
    # 变异 2：峰值 RSS 超限
    rss_over = evaluate_gate(normal_n, normal_s, exe_bytes,
                             (THRESHOLDS["hello_peak_rss_kb_max"] + 1),
                             package_checks=package.get("checks"), thresholds=th,
                             pre_switch_threshold_ms=pre.get("threshold_ms"))
    # 变异 3：放宽阈值（改大 P95 上限）必须判红（thresholds_not_relaxed=false）
    relaxed_th = dict(th)
    relaxed_th["native_p95_ms_max"] = 99999.0
    relaxed = evaluate_gate(normal_n, normal_s, exe_bytes, peak_rss_kb,
                            package_checks=package.get("checks"), thresholds=relaxed_th,
                            pre_switch_threshold_ms=pre.get("threshold_ms"))
    out = {
        "normal_passed": bool(normal["passed"]),
        "mutated_slow_passed": bool(slow["passed"]),
        "mutated_slow_relative_pass": bool(slow["relative_pass"]),
        "mutated_slow_absolute_pass": bool(slow["absolute_pass"]),
        "mutated_rss_over_passed": bool(rss_over["passed"]),
        "mutated_relaxed_threshold_passed": bool(relaxed["passed"]),
        "normal_native_p50_ms": normal_n["p50_ms"],
        "mutated_native_p50_ms": slow_n["p50_ms"],
        "normal_native_p95_ms": normal_n["p95_ms"],
        "mutated_native_p95_ms": slow_n["p95_ms"],
        "relative_limit_ms": normal["relative_limit_ms"],
    }
    out["turned_red"] = bool(out["normal_passed"] and not out["mutated_slow_passed"]
                             and not out["mutated_rss_over_passed"]
                             and not out["mutated_relaxed_threshold_passed"])
    return out


# ─────────────────────────── 修改预算核对 ───────────────────────────

def check_modification_budget(files: int, lines: int,
                              files_max: int = LIGHTHARNESS_MOD_FILES_MAX,
                              lines_max: int = LIGHTHARNESS_MOD_LINES_MAX,
                              review_record: str | None = None) -> dict:
    over_files = files > files_max
    over_lines = lines > lines_max
    over = over_files or over_lines
    reviewed = bool(over and review_record)
    return {
        "files": files,
        "lines": lines,
        "files_max": files_max,
        "lines_max": lines_max,
        "over_files": bool(over_files),
        "over_lines": bool(over_lines),
        "over_budget": bool(over),
        "review_required": bool(over),
        "review_record": review_record if over else None,
        "passed": bool(not over or reviewed),
        "rule": "0G D10：lightharness 修改预算 <=10 文件 / <=500 行（不含生成的标准库同步）；超则另立 ADR 评审并记录",
    }


def measure_modification_budget(lightharness_dir: Path) -> dict:
    """核对 0G 计划预算 + lightharness 实际相对基线 commit 改动（只读 git，不改兄弟仓）。"""
    planned = {"files": None, "lines": None, "files_max": LIGHTHARNESS_MOD_FILES_MAX,
               "lines_max": LIGHTHARNESS_MOD_LINES_MAX}
    if MATRIX_0G.is_file():
        try:
            g0 = json.loads(MATRIX_0G.read_text(encoding="utf-8"))
            b = g0.get("lightharness_modification_budget") or {}
            planned = {
                "files": b.get("planned_files_count", len(b.get("planned_files") or [])),
                "lines": b.get("planned_lines_total"),
                "files_max": b.get("files_max", LIGHTHARNESS_MOD_FILES_MAX),
                "lines_max": b.get("lines_max", LIGHTHARNESS_MOD_LINES_MAX),
                "decision_ref": b.get("decision_ref"),
            }
        except Exception:
            pass
    planned_check = None
    if isinstance(planned.get("files"), int) and isinstance(planned.get("lines"), (int, float)):
        planned_check = check_modification_budget(int(planned["files"]), int(planned["lines"]),
                                                 files_max=int(planned.get("files_max") or 10),
                                                 lines_max=int(planned.get("lines_max") or 500))
    actual = None
    if lightharness_dir.is_dir() and (lightharness_dir / ".git").exists():
        base_commit = None
        if BASELINE_SNAPSHOT.is_file():
            try:
                snap = json.loads(BASELINE_SNAPSHOT.read_text(encoding="utf-8"))
                base_commit = (snap.get("lightharness") or {}).get("commit")
            except Exception:
                base_commit = None
        if base_commit:
            try:
                r = subprocess.run(["git", "-C", str(lightharness_dir), "-c", "core.quotepath=false",
                                    "diff", "--numstat", base_commit],
                                   capture_output=True, text=True, timeout=30)
                files_changed = 0
                lines_changed = 0
                per_file = []
                if r.returncode == 0:
                    for line in r.stdout.splitlines():
                        parts = line.split("\t")
                        if len(parts) >= 3:
                            add = 0 if parts[0] == "-" else int(parts[0])
                            dele = 0 if parts[1] == "-" else int(parts[1])
                            files_changed += 1
                            lines_changed += max(add, dele)
                            per_file.append({"path": parts[2], "added": add, "deleted": dele})
                # 未跟踪文件（不伪造忽略；记录并计入）
                r2 = subprocess.run(["git", "-C", str(lightharness_dir), "-c", "core.quotepath=false",
                                     "ls-files", "--others", "--exclude-standard", "-z"],
                                    capture_output=True, timeout=30)
                if r2.returncode == 0:
                    raw_untracked = r2.stdout.decode("utf-8", errors="replace")
                    for rel in [x for x in raw_untracked.split("\0") if x.strip()]:
                        p = lightharness_dir / rel
                        if p.is_file():
                            try:
                                n = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
                            except Exception:
                                n = 0
                            files_changed += 1
                            lines_changed += max(0, n)
                            per_file.append({"path": rel, "added": n, "deleted": 0, "untracked": True})
                actual_check = check_modification_budget(files_changed, lines_changed)
                actual = {
                    "repo": str(lightharness_dir),
                    "baseline_commit": base_commit,
                    "head": _git_head(lightharness_dir),
                    "files": files_changed,
                    "lines": lines_changed,
                    "per_file": per_file,
                    "check": actual_check,
                    "note": "统计相对 0A 基线 commit 的已跟踪 diff（按单文件 max(add,del) 计）+ 未跟踪文件行数；"
                            "不含生成的标准库同步文件；当前工作区既有无关 docs 改动如实计入，未修改它们",
                }
            except Exception as e:
                actual = {"repo": str(lightharness_dir), "status": "未验证",
                          "reason": f"git 统计失败: {e}"}
    combined = {
        "decision_ref": "D10",
        "files_max": LIGHTHARNESS_MOD_FILES_MAX,
        "lines_max": LIGHTHARNESS_MOD_LINES_MAX,
        "planned": planned,
        "planned_check": planned_check,
        "actual": actual,
        "within_budget": bool(planned_check and planned_check["passed"]
                              and (actual is None or actual.get("status") == "未验证"
                                   or (actual.get("check") or {}).get("passed", False))),
        "review_required": bool(planned_check and planned_check["review_required"]
                                or (actual and (actual.get("check") or {}).get("review_required"))),
        "review_record": None,
    }
    if combined["review_required"]:
        combined["review_record"] = "未提供评审记录；按 0G D10 需另立 ADR 评审，本卡不越过预算修改业务代码"
        combined["within_budget"] = False
    return combined


# ─────────────────────────── 无 Python 路径冒烟 ───────────────────────────

def _write_python_shims(shim_dir: Path, hits_log: Path) -> None:
    shim_dir.mkdir(parents=True, exist_ok=True)
    for name in ("python", "python3", "py"):
        p = shim_dir / name
        p.write_text("#!/bin/sh\n"
                     f'printf "%s %s\\n" "$0" "$*" >> "{hits_log}"\n'
                     "exit 127\n", encoding="utf-8")
        p.chmod(0o755)


def run_no_python_smoke(repo: Path = REPO) -> dict:
    """无 Python 路径冒烟：显式原生 X/Y + 产物执行，干净 PATH 下 Python shim 0 命中。

    若当前工作树含 ADR-2D 的默认切换 helper 且该平台 M1b 允许，则额外验证默认 run/compile。
    """
    repo = Path(repo).resolve()
    cli = repo / "cli" / "light.py"
    cli_text = cli.read_text(encoding="utf-8") if cli.is_file() else ""
    platform = _platform_name()
    policy = {}
    if M1_REPORT.is_file():
        try:
            data = json.loads(M1_REPORT.read_text(encoding="utf-8"))
            policy = ((data.get("m1b") or {}).get("release_policy") or {}).get(
                "per_platform_default_switch_allowed") or {}
        except Exception:
            policy = {}
    has_switch = "def default_backend_for" in cli_text and "def m1b_default_switch_allowed" in cli_text
    default_switch_allowed = bool(policy.get(platform, False))
    cases = []
    with tempfile.TemporaryDirectory(prefix="light_2e_nopy_") as td:
        tmp = Path(td)
        work = tmp / "work"
        work.mkdir()
        (work / "hello.light").write_text(HELLO_SOURCE, encoding="utf-8", newline="\n")
        shim = tmp / "shim"
        hits = tmp / "hits.log"
        _write_python_shims(shim, hits)
        env = os.environ.copy()
        env["PATH"] = str(shim)
        env["HOME"] = str(tmp)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        for k in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(k, None)

        def run_case(name: str, argv: list[str], expect_stdout: str | None = None):
            r = subprocess.run(argv, cwd=str(work), env=env, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=180)
            out = (r.stdout or "").replace("\r\n", "\n")
            ok = r.returncode == 0 and (expect_stdout is None or out == expect_stdout)
            cases.append({
                "name": name,
                "argv": argv,
                "exit_code": r.returncode,
                "stdout_ok": bool(expect_stdout is None or out == expect_stdout),
                "passed": bool(ok),
                "stderr_tail": (r.stderr or "")[-500:],
            })
            return r

        run_case("run_explicit_native", [sys.executable, str(cli), "run",
                                         "--backend", "llvm-typed", "hello.light"],
                 HELLO_EXPECTED)
        run_case("compile_explicit_native", [sys.executable, str(cli), "compile",
                                             "--backend", "llvm-typed", "hello.light"])
        exe = work / ("hello.exe" if sys.platform == "win32" else "hello")
        if exe.is_file():
            r3 = subprocess.run([str(exe)], cwd=str(work), env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=60)
            out3 = (r3.stdout or "").replace("\r\n", "\n")
            cases.append({
                "name": "execute_native_artifact_without_python",
                "argv": [str(exe)],
                "exit_code": r3.returncode,
                "stdout_ok": out3 == HELLO_EXPECTED,
                "passed": bool(r3.returncode == 0 and out3 == HELLO_EXPECTED),
                "stderr_tail": (r3.stderr or "")[-500:],
            })
        else:
            cases.append({
                "name": "execute_native_artifact_without_python",
                "passed": False,
                "reason": "compile 未产出可执行文件",
            })
        default_case = {
            "name": "default_path_without_python",
            "status": "未验证",
            "tested": False,
        }
        if has_switch and default_switch_allowed:
            r4 = run_case("default_run_without_python",
                          [sys.executable, str(cli), "run", "hello.light"], HELLO_EXPECTED)
            r5 = run_case("default_compile_without_python",
                          [sys.executable, str(cli), "compile", "hello.light"])
            default_case = {
                "name": "default_path_without_python",
                "status": "passed" if (r4.returncode == 0 and r5.returncode == 0) else "failed",
                "tested": True,
                "cases": ["default_run_without_python", "default_compile_without_python"],
            }
        elif not has_switch:
            default_case["reason"] = ("当前工作树基线尚未包含 ADR-2D 默认切换 helper（depends T-1857 未合入该基线）；"
                                      "脚本已用显式 --backend llvm-typed 验证无 Python 路径，默认切换后由同一 X/Y 入口执行")
        else:
            default_case["reason"] = f"该平台 {platform} 的 M1b 门禁未允许默认切换（policy={policy.get(platform)}），保持 src"
        hits_lines = []
        if hits.is_file():
            hits_lines = [x for x in hits.read_text(encoding="utf-8").splitlines() if x.strip()]
        passed = all(c.get("passed") for c in cases) and len(hits_lines) == 0
        return {
            "status": "passed" if passed else "failed",
            "passed": bool(passed),
            "command": "python3 tools/ci/indep_gate_2e.py regression （内部执行 run_no_python_smoke）",
            "shim_hits": len(hits_lines),
            "shim_hits_log": hits_lines[:20],
            "cases": cases,
            "default_path": default_case,
            "has_2d_default_switch_in_worktree": bool(has_switch),
            "platform": platform,
            "m1b_default_switch_allowed": default_switch_allowed,
        }


# ─────────────────────────── 双轨回归 ───────────────────────────

def _tail(text: str, n: int = 800) -> str:
    return (text or "")[-n:]


def _run_simple(cmd: list[str], cwd: Path, env: dict, timeout: int = 600) -> dict:
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return {
            "command": cmd,
            "cwd": str(cwd),
            "exit_code": r.returncode,
            "timed_out": False,
            "seconds": round(time.perf_counter() - t0, 3),
            "stdout": r.stdout or "",
            "stderr": r.stderr or "",
        }
    except subprocess.TimeoutExpired as e:
        return {
            "command": cmd,
            "cwd": str(cwd),
            "exit_code": None,
            "timed_out": True,
            "seconds": round(time.perf_counter() - t0, 3),
            "stdout": (e.stdout or "") if isinstance(e.stdout, str) else "",
            "stderr": f"TIMEOUT after {timeout}s",
        }


def _make_sibling_env(light_repo: Path, lightharness_dir: Path) -> dict:
    env = os.environ.copy()
    env["LIGHT_MERGE"] = str(light_repo)
    env["LIGHTHARNESS"] = str(lightharness_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _parse_lightharness_subset_pytest(stdout: str) -> dict:
    text = stdout or ""
    m = re.search(r"(\d+)\s+passed", text)
    mf = re.search(r"(\d+)\s+failed", text)
    me = re.search(r"(\d+)\s+error", text)
    return {
        "passed": int(m.group(1)) if m else 0,
        "failed": int(mf.group(1)) if mf else 0,
        "errors": int(me.group(1)) if me else 0,
    }


def _run_lightplugin_regression(light_repo: Path, lightharness_dir: Path,
                                lightplugin_dir: Path,
                                baseline_snapshot: dict) -> dict:
    env = _make_sibling_env(light_repo, lightharness_dir)
    tests = sorted(lightplugin_dir.glob("插件/*/测试_*.light"))
    baseline_plugin = baseline_snapshot.get("lightplugin") or {}
    baseline_known = {str(x.get("file")) for x in (baseline_plugin.get("known_red") or [])
                      if isinstance(x, dict)}
    runner = lightplugin_dir / "运行.py"

    def one(rel: Path):
        t0 = time.perf_counter()
        r = subprocess.run([sys.executable, str(runner), str(rel.relative_to(lightplugin_dir))],
                           cwd=str(lightplugin_dir), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=180)
        return {
            "file": str(rel.relative_to(lightplugin_dir)),
            "exit_code": r.returncode,
            "seconds": round(time.perf_counter() - t0, 3),
            "stdout_tail": _tail(r.stdout, 300),
            "stderr_tail": _tail(r.stderr, 300),
        }

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(one, p) for p in tests]
        for f in concurrent.futures.as_completed(futs):
            results.append(f.result())
    results.sort(key=lambda x: x["file"])
    failed = [r["file"] for r in results if r["exit_code"] != 0]
    new_red = sorted(set(failed) - baseline_known)
    fixed_known = sorted(baseline_known - set(failed))
    smoke = _run_simple(["bash", "smoke.sh"], lightplugin_dir, env, timeout=180)
    return {
        "status": "passed" if (not new_red and smoke["exit_code"] == 0) else "failed",
        "runner": "lightplugin/运行.py",
        "test_files": len(tests),
        "passed_count": sum(1 for r in results if r["exit_code"] == 0),
        "failed_count": len(failed),
        "failed_files": failed,
        "baseline_known_red_files": sorted(baseline_known),
        "new_red_files": new_red,
        "resolved_known_red_files": fixed_known,
        "no_new_red": len(new_red) == 0,
        "results": results,
        "smoke": {
            "command": "cd <lightplugin> && LIGHT_MERGE=<light> LIGHTHARNESS=<lightharness> bash smoke.sh",
            "exit_code": smoke["exit_code"],
            "passed": smoke["exit_code"] == 0,
            "stdout_tail": _tail(smoke["stdout"], 1200),
            "stderr_tail": _tail(smoke["stderr"], 400),
            "seconds": smoke["seconds"],
        },
    }


def _run_lightharness_regression(light_repo: Path, lightharness_dir: Path,
                                 baseline_snapshot: dict) -> dict:
    env = _make_sibling_env(light_repo, lightharness_dir)
    runner = lightharness_dir / "运行.py"
    smoke_src = _run_simple([sys.executable, str(runner), "examples/冒烟.light",
                             "--backend", "src"], lightharness_dir, env, timeout=180)
    smoke_ok = smoke_src["exit_code"] == 0 and "自包含 stdlib 冒烟测试通过" in smoke_src["stdout"]
    # 旧路径代表性子集：0G 复跑口径中的 T-1247 入口契约测试（8 项）
    subset = _run_simple(
        [sys.executable, "-m", "pytest", "-q", "-o", "addopts=--timeout=300 -n 4",
         "tests/unit/test_native_distribution_entry.py"],
        lightharness_dir, env, timeout=600)
    parsed = _parse_lightharness_subset_pytest(subset["stdout"] + subset["stderr"])
    subset_ok = subset["exit_code"] == 0 and parsed["failed"] == 0 and parsed["errors"] == 0
    base_lh = baseline_snapshot.get("lightharness") or {}
    return {
        "status": "passed" if (smoke_ok and subset_ok) else "failed",
        "runner": "lightharness/运行.py",
        "smoke": {
            "command": "cd <lightharness> && LIGHT_MERGE=<light> python3 运行.py "
                       "examples/冒烟.light --backend src",
            "exit_code": smoke_src["exit_code"],
            "passed": bool(smoke_ok),
            "stdout_tail": _tail(smoke_src["stdout"], 800),
            "stderr_tail": _tail(smoke_src["stderr"], 400),
            "seconds": smoke_src["seconds"],
        },
        "subset_t1247": {
            "command": "cd <lightharness> && LIGHT_MERGE=<light> python3 -m pytest -q "
                       "-o addopts=--timeout=300 -n 4 tests/unit/test_native_distribution_entry.py",
            "exit_code": subset["exit_code"],
            "passed": bool(subset_ok),
            "parsed": parsed,
            "stdout_tail": _tail(subset["stdout"], 1200),
            "stderr_tail": _tail(subset["stderr"], 400),
            "seconds": subset["seconds"],
        },
        "new_red": [] if (smoke_ok and subset_ok) else ["lightharness legacy src subset/smoke failed"],
        "no_new_red": bool(smoke_ok and subset_ok),
        "scope_note": "2E 自动门禁重跑 lightharness 旧路径 smoke + T-1247 代表性子集（8 项）；"
                      "0A 全量基线 4403 collected / 4250 passed / 120 failed+7 errors known_red 耗时约 39 分钟，"
                      "本卡未重跑全量（不写全量通过），known_red 清单沿用基线快照",
        "baseline_full": {
            "collected": base_lh.get("collected"),
            "passed": base_lh.get("passed"),
            "failed": base_lh.get("failed"),
            "errors": base_lh.get("errors"),
            "known_red_count": len(base_lh.get("known_red") or []),
            "rerun": False,
            "status": "未验证（全量未重跑）",
        },
    }


def _observe_default_switch_differences(light_repo: Path, lightharness_dir: Path,
                                        baseline_snapshot: dict) -> dict:
    cli_text = (light_repo / "cli" / "light.py").read_text(encoding="utf-8")
    has_2d = "def default_backend_for" in cli_text and "def m1b_default_switch_allowed" in cli_text
    policy = {}
    if M1_REPORT.is_file():
        try:
            d = json.loads(M1_REPORT.read_text(encoding="utf-8"))
            policy = ((d.get("m1b") or {}).get("release_policy") or {}).get(
                "per_platform_default_switch_allowed") or {}
        except Exception:
            policy = {}
    platform = _platform_name()
    expected_after = "llvm-typed" if policy.get(platform) else "src"
    env = _make_sibling_env(light_repo, lightharness_dir)
    runner = lightharness_dir / "运行.py"
    diff_cases = []
    if runner.is_file():
        src_run = _run_simple([sys.executable, str(runner), "examples/冒烟.light",
                               "--backend", "src"], lightharness_dir, env, timeout=180)
        # 完整原生冒烟限时 60s：阶段 2 基线可能编译闭包超时；超时如实记为未完成，
        # 另用最小诊断直接观察 lightharness 自带 stdlib 的原生缺口（快速、确定性）。
        nat_run = _run_simple([sys.executable, str(runner), "examples/冒烟.light",
                               "--backend", "llvm-typed"], lightharness_dir, env, timeout=60)
        diag = None
        stdlib_dir = lightharness_dir / "stdlib"
        if stdlib_dir.is_dir():
            with tempfile.TemporaryDirectory(prefix="light_2e_diag_") as td:
                diag_file = Path(td) / "diag.light"
                diag_file.write_text("从 字符串处理 导入 拼接\n打印(拼接(\"a\", \"b\"))\n",
                                     encoding="utf-8", newline="\n")
                d = _run_simple([sys.executable, str(light_repo / "cli" / "light.py"), "run",
                                 "--stdlib-dir", str(stdlib_dir), "--backend", "llvm-typed",
                                 str(diag_file)], Path(td), env, timeout=30)
                diag = {
                    "command": "cli/light.py run --stdlib-dir <lightharness>/stdlib --backend llvm-typed diag.light",
                    "exit_code": d["exit_code"],
                    "timed_out": d.get("timed_out", False),
                    "passed": d["exit_code"] == 0,
                    "stdout_tail": _tail(d["stdout"], 200),
                    "stderr_tail": _tail(d["stderr"], 500),
                }
        if src_run["exit_code"] == 0 and nat_run["exit_code"] == 0:
            difference = "显式 src 与显式 llvm-typed 冒烟均通过，未见差异"
        elif src_run["exit_code"] == 0 and nat_run.get("timed_out"):
            difference = ("显式 src 冒烟通过；显式 llvm-typed 全量冒烟在 60s 内未完成（如实记为超时，不伪造报错文案）；"
                          "差异原因为 lightharness 自带 stdlib 与当前工作树原生闭包/最小集不匹配，"
                          "旧路径以显式 --backend src 守住回归，默认原生闭包覆盖交 2F 继续收敛；"
                          "最小诊断见 diagnostic")
        elif src_run["exit_code"] == 0 and nat_run["exit_code"] != 0:
            err_line = (nat_run["stderr"] or nat_run["stdout"] or "").strip().splitlines()
            last = err_line[-1][:200] if err_line else ""
            difference = ("显式 src 冒烟通过；显式 llvm-typed 失败（rc=%s）：%s；"
                          "说明旧路径必须显式 --backend src 保持兼容，"
                          "默认切换后的原生闭包覆盖由 2F 继续收敛") % (nat_run["exit_code"], last)
        else:
            difference = "见前后退出码/输出"
        diff_cases.append({
            "case": "lightharness 运行.py examples/冒烟.light",
            "legacy_src": {
                "exit_code": src_run["exit_code"],
                "passed": src_run["exit_code"] == 0,
                "stdout_tail": _tail(src_run["stdout"], 300),
                "stderr_tail": _tail(src_run["stderr"], 300),
            },
            "native_llvm_typed": {
                "exit_code": nat_run["exit_code"],
                "timed_out": bool(nat_run.get("timed_out")),
                "passed": nat_run["exit_code"] == 0,
                "stdout_tail": _tail(nat_run["stdout"], 300),
                "stderr_tail": _tail(nat_run["stderr"], 500),
                "timeout_seconds": 60,
            },
            "diagnostic": diag,
            "difference": difference,
        })
        default_path = None
        if has_2d and policy.get(platform):
            dflt = _run_simple([sys.executable, str(runner), "examples/冒烟.light"],
                               lightharness_dir, env, timeout=180)
            default_path = {
                "exit_code": dflt["exit_code"],
                "passed": dflt["exit_code"] == 0,
                "stderr_tail": _tail(dflt["stderr"], 400),
            }
    else:
        default_path = None
    return {
        "decision_ref": "D7 / ADR-2D / ADR-1D M1b",
        "worktree_has_2d_default_switch": bool(has_2d),
        "note": ("当前工作树基线尚未合入 ADR-2D 默认切换代码（T-1857）；before/after 口径按已冻结 D7 + 1D 报告，"
                 "显式 src/llvm-typed 对照已实测") if not has_2d else "已检测到 ADR-2D 默认切换 helper",
        "platform": platform,
        "m1b_default_switch_policy": policy,
        "before": {
            "default_run": "src",
            "default_compile": "src",
            "requires_python_for_default": True,
            "note": "阶段 2 切换前（0A/0E 基线）run/compile 默认均 src",
        },
        "after": {
            "by_platform": {
                "macos": {"run": "llvm-typed", "compile": "llvm-typed"},
                "windows": {"run": "src", "compile": "src"},
                "linux": {"run": "src", "compile": "src"},
            },
            "policy_per_platform": policy,
            "expected_on_current_platform": expected_after,
            "rule": "仅该平台 M1b 通过才切默认；未通过/未验证保持 src（ADR-1D/2D）",
        },
        "observed_differences": diff_cases,
        "default_runner_observation": default_path,
        "recorded": True,
    }


def run_regression_live(repo: Path = REPO, bench_report: dict | None = None,
                        lightharness_dir: Path | None = None,
                        lightplugin_dir: Path | None = None) -> dict:
    repo = Path(repo).resolve()
    siblings_root = Path(os.environ.get("LIGHT_SIBLINGS_DIR") or (Path.home() / "dswork"))
    if not siblings_root.is_dir():
        siblings_root = repo.parent
    lightharness_dir = Path(lightharness_dir) if lightharness_dir else (siblings_root / "lightharness")
    lightplugin_dir = Path(lightplugin_dir) if lightplugin_dir else (siblings_root / "lightplugin")
    baseline_snapshot = {}
    if BASELINE_SNAPSHOT.is_file():
        try:
            baseline_snapshot = json.loads(BASELINE_SNAPSHOT.read_text(encoding="utf-8"))
        except Exception:
            baseline_snapshot = {}
    if bench_report is None and BENCH_OUT.is_file():
        try:
            bench_report = json.loads(BENCH_OUT.read_text(encoding="utf-8"))
        except Exception:
            bench_report = None
    bench_pass = bool(bench_report and bench_report.get("passed") and
                      recompute_bench_report(bench_report).get("ok"))
    bench_gate = (bench_report or {}).get("gate") if bench_report else None

    if lightharness_dir.is_dir():
        lh = _run_lightharness_regression(repo, lightharness_dir, baseline_snapshot)
    else:
        lh = {"status": "blocked", "no_new_red": False,
              "reason": f"lightharness 仓不存在: {lightharness_dir}"}
    if lightplugin_dir.is_dir():
        lp = _run_lightplugin_regression(repo, lightharness_dir, lightplugin_dir, baseline_snapshot)
    else:
        lp = {"status": "blocked", "no_new_red": False,
              "reason": f"lightplugin 仓不存在: {lightplugin_dir}"}

    old_path_no_new_red = bool(lh.get("no_new_red") and lp.get("no_new_red"))
    no_python = run_no_python_smoke(repo)
    budget = measure_modification_budget(lightharness_dir)
    default_switch = _observe_default_switch_differences(repo, lightharness_dir, baseline_snapshot)

    gates = {
        "startup_bench": "passed" if bench_pass else "failed",
        "legacy_src_no_new_red": old_path_no_new_red,
        "lightharness_legacy": lh.get("status"),
        "lightplugin_legacy": lp.get("status"),
        "no_python_smoke": no_python.get("status"),
        "modification_budget_within": bool(budget.get("within_budget")),
        "default_switch_differences_recorded": bool(default_switch.get("recorded")),
    }
    passed = bool(bench_pass and old_path_no_new_red and no_python.get("passed")
                  and budget.get("within_budget") and default_switch.get("recorded"))
    unverified = [
        "windows / linux：当前宿主非该平台，2E 基准与回归均未实机验证（不伪造通过）",
        "lightharness 全量 pytest（0A 基线 4403 collected / 127 known_red，约 39 分钟）：2E 未重跑，仅重跑 T-1247 代表子集 8 项 + smoke；全量标未验证",
        "lightharness 默认原生（X）路径：旧运行器在显式 llvm-typed 下冒烟遇到 stdlib 导入 Python re 的 NativeImportError；默认切换后的闭包覆盖交 2F，旧路径以 --backend src 兼容开关守住无新增红",
        "compiler_binary_bytes：独立编译器本体大小未随当前工作树，0E 包体子合计不含该项",
    ]
    return {
        "schema": SCHEMA_REG,
        "task": TASK,
        "adr": ADR,
        "generated_at": _now_iso(),
        "platform": CURRENT_PLATFORM,
        "light_head": _git_head(repo),
        "env": {
            "system": _platform.system(),
            "release": _platform.release(),
            "machine": _platform.machine(),
            "python": _platform.python_version(),
            "python_executable": sys.executable,
            "lightharness_dir": str(lightharness_dir),
            "lightplugin_dir": str(lightplugin_dir),
            "lightharness_head": _git_head(lightharness_dir) if lightharness_dir.is_dir() else None,
            "lightplugin_head": _git_head(lightplugin_dir) if lightplugin_dir.is_dir() else None,
        },
        "baseline_snapshot": {
            "path": "tools/ci/test_baseline_snapshot.json",
            "lightharness": {
                "commit": (baseline_snapshot.get("lightharness") or {}).get("commit"),
                "collected": (baseline_snapshot.get("lightharness") or {}).get("collected"),
                "passed": (baseline_snapshot.get("lightharness") or {}).get("passed"),
                "failed": (baseline_snapshot.get("lightharness") or {}).get("failed"),
                "errors": (baseline_snapshot.get("lightharness") or {}).get("errors"),
                "known_red_count": len((baseline_snapshot.get("lightharness") or {}).get("known_red") or []),
            },
            "lightplugin": {
                "commit": (baseline_snapshot.get("lightplugin") or {}).get("commit"),
                "test_files": (baseline_snapshot.get("lightplugin") or {}).get("test_files"),
                "passed": (baseline_snapshot.get("lightplugin") or {}).get("passed"),
                "failed": (baseline_snapshot.get("lightplugin") or {}).get("failed"),
                "known_red_count": len((baseline_snapshot.get("lightplugin") or {}).get("known_red") or []),
            },
        },
        "tracks": {
            "legacy_src": {
                "description": "轨道 A 旧路径（显式 --backend src，与阶段 0 基线同口径）——要求无新增红",
                "lightharness": lh,
                "lightplugin": lp,
                "no_new_red": old_path_no_new_red,
            },
            "default_switch": default_switch,
            "no_python_smoke": no_python,
        },
        "modification_budget": budget,
        "startup_bench_reference": {
            "report": "reports/light_indep/2e_bench.json",
            "recomputed_ok": bool(bench_report and recompute_bench_report(bench_report).get("ok")),
            "passed": bench_pass,
            "gate": bench_gate,
        },
        "gates": gates,
        "passed": passed,
        "unverified": unverified,
        "automation": {
            "bench_command": "python3 tools/ci/indep_gate_2e.py bench",
            "regression_command": "python3 tools/ci/indep_gate_2e.py regression",
            "all_command": "python3 tools/ci/indep_gate_2e.py all",
            "self_test_command": "python3 tools/ci/indep_gate_2e.py --self-test",
            "reverse_check_command": "python3 tools/ci/indep_gate_2e.py --reverse-check",
            "check_report_command": "python3 tools/ci/indep_gate_2e.py --check-report",
            "pytest_command": "python3 -m pytest -q tests/test_light_indep_2e.py",
        },
    }


# ─────────────────────────── 自检 ───────────────────────────

def self_test() -> int:
    # 1) 统计口径（nearest-rank）
    s = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert nearest_rank(s, 50) == 3.0 and nearest_rank(s, 95) == 5.0
    sm = summarize(s)
    assert sm["n"] == 5 and sm["p50_ms"] == 3.0 and sm["p95_ms"] == 5.0

    # 2) 正常通过
    native = {"p50_ms": 1.0, "p95_ms": 10.0}
    src = {"p50_ms": 100.0, "p95_ms": 1000.0}
    pkg_ok = [{"item": "hello_exe_bytes", "cap": 1048576, "actual": 348520, "passed": True}]
    g = evaluate_gate(native, src, 348520, 1200, pkg_ok, pre_switch_threshold_ms=12015.4)
    assert g["passed"] is True and g["threshold_not_higher_than_pre_switch"] is True

    # 3) 改慢 / 内存超 / exe 超 / 放宽阈值均判红
    slow = evaluate_gate({"p50_ms": 60.0, "p95_ms": 600.0}, src, 348520, 1200)
    assert slow["passed"] is False and slow["absolute_pass"] is False
    rss_bad = evaluate_gate(native, src, 348520, THRESHOLDS["hello_peak_rss_kb_max"] + 1)
    assert rss_bad["passed"] is False and rss_bad["peak_rss_pass"] is False
    exe_bad = evaluate_gate(native, src, THRESHOLDS["hello_exe_bytes_max"] + 1, 1200)
    assert exe_bad["passed"] is False and exe_bad["exe_bytes_pass"] is False
    relaxed = dict(THRESHOLDS)
    relaxed["native_p95_ms_max"] = 99999.0
    g_relaxed = evaluate_gate(native, src, 348520, 1200, thresholds=relaxed)
    assert g_relaxed["passed"] is False and g_relaxed["thresholds_not_relaxed"] is False
    pre_bad = evaluate_gate(native, src, 348520, 1200, pre_switch_threshold_ms=5.0)
    assert pre_bad["passed"] is False

    # 4) 修改预算
    okb = check_modification_budget(9, 460)
    assert okb["passed"] is True and okb["over_budget"] is False
    overb = check_modification_budget(11, 10)
    assert overb["passed"] is False and overb["review_required"] is True
    overb2 = check_modification_budget(2, 501)
    assert overb2["passed"] is False and overb2["over_lines"] is True
    assert check_modification_budget(11, 10, review_record="ADR-review")["passed"] is True

    print("2e gate self-test: OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ADR-2E 启动开销与双轨回归门禁")
    ap.add_argument("mode", nargs="?", choices=["all", "bench", "regression"],
                    default="all")
    ap.add_argument("--out-bench", default=str(BENCH_OUT))
    ap.add_argument("--out-regression", default=str(REG_OUT))
    ap.add_argument("--native-samples", type=int, default=30)
    ap.add_argument("--src-samples", type=int, default=20)
    ap.add_argument("--lightharness-dir", default=None)
    ap.add_argument("--lightplugin-dir", default=None)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--reverse-check", action="store_true")
    ap.add_argument("--check-report", action="store_true")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()
    if args.check_report:
        if not BENCH_OUT.is_file():
            print(json.dumps({"ok": False, "errors": ["2e_bench.json 不存在"]}, ensure_ascii=False))
            return 1
        report = json.loads(BENCH_OUT.read_text(encoding="utf-8"))
        res = recompute_bench_report(report)
        print(json.dumps({"ok": res["ok"], "passed": res["passed"],
                          "errors": res["errors"], "gate": res["gate"]},
                         ensure_ascii=False, indent=2))
        return 0 if (res["ok"] and res["passed"]) else 1
    if args.reverse_check:
        if not BENCH_OUT.is_file():
            print(json.dumps({"turned_red": False, "error": "2e_bench.json 不存在"}, ensure_ascii=False))
            return 1
        report = json.loads(BENCH_OUT.read_text(encoding="utf-8"))
        res = reverse_check_bench(report)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["turned_red"] else 1

    if args.mode in ("all", "bench"):
        report = run_bench_live(REPO, native_samples=args.native_samples,
                                src_samples=args.src_samples)
        out = Path(args.out_bench)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8", newline="\n")
        print(json.dumps({"bench_out": str(out), "passed": report["passed"],
                          "gate": report["gate"]}, ensure_ascii=False, indent=2))
        if not report["passed"]:
            return 1
    if args.mode in ("all", "regression"):
        bench_report = None
        bp = Path(args.out_bench)
        if bp.is_file():
            bench_report = json.loads(bp.read_text(encoding="utf-8"))
        reg = run_regression_live(REPO, bench_report=bench_report,
                                  lightharness_dir=args.lightharness_dir,
                                  lightplugin_dir=args.lightplugin_dir)
        out = Path(args.out_regression)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8", newline="\n")
        print(json.dumps({"regression_out": str(out), "passed": reg["passed"],
                          "gates": reg["gates"]}, ensure_ascii=False, indent=2))
        if not reg["passed"]:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
