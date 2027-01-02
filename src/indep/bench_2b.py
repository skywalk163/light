#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2B（T-1855）启动开销基准：X 原生可执行 vs 当前 src 后端（同机、同平台）。

口径复用 ADR-0E 初版门槛（只收紧不放宽）：
  * 原生 hello 冷启动 P95 <= 1.2 × 同机 src 后端 P95（相对门槛）；
  * 同时记录 0E 绝对上限：P50 <= 50ms、P95 <= 500ms（作为双保险）；
  * nearest-rank 百分位：rank = ceil(p/100*n)，1-based；
  * 每个样本是独立子进程墙钟毫秒；输出/退出码每次都校验。

用法：
  python3 -m src.indep.bench_2b --out reports/light_indep/2b_bench.json
  python3 -m src.indep.bench_2b --self-test
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

SCHEMA = "light.indep.2b_bench/v1"
HELLO_SOURCE = '印("你好，世界")\n'
HELLO_EXPECTED = "你好，世界\n"
RELATIVE_FACTOR = 1.2
ABS_P50_LIMIT_MS = 50.0
ABS_P95_LIMIT_MS = 500.0


def nearest_rank(samples: list[float], p: float) -> float:
    if not samples:
        raise ValueError("样本为空")
    ordered = sorted(samples)
    rank = max(1, min(len(ordered), math.ceil(p / 100.0 * len(ordered))))
    return ordered[rank - 1]


def summarize(samples: list[float]) -> dict:
    if not samples:
        raise ValueError("样本为空")
    ordered = sorted(samples)
    return {
        "n": len(samples),
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(nearest_rank(samples, 50), 3),
        "p95_ms": round(nearest_rank(samples, 95), 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(sum(samples) / len(samples), 3),
        "samples_ms": [round(x, 3) for x in samples],
    }


def decide_gate(native_summary: dict, src_summary: dict,
                factor: float = RELATIVE_FACTOR) -> dict:
    """阶段 0 初版门槛判定（纯函数，自检可复算）。"""
    relative_limit = src_summary["p95_ms"] * factor
    relative_pass = native_summary["p95_ms"] <= relative_limit
    absolute_p50_pass = native_summary["p50_ms"] <= ABS_P50_LIMIT_MS
    absolute_p95_pass = native_summary["p95_ms"] <= ABS_P95_LIMIT_MS
    return {
        "relative_factor": factor,
        "src_p95_ms": src_summary["p95_ms"],
        "relative_limit_ms": round(relative_limit, 3),
        "native_p95_ms": native_summary["p95_ms"],
        "relative_pass": bool(relative_pass),
        "absolute_p50_limit_ms": ABS_P50_LIMIT_MS,
        "absolute_p95_limit_ms": ABS_P95_LIMIT_MS,
        "absolute_p50_pass": bool(absolute_p50_pass),
        "absolute_p95_pass": bool(absolute_p95_pass),
        "absolute_pass": bool(absolute_p50_pass and absolute_p95_pass),
        "passed": bool(relative_pass and absolute_p50_pass and absolute_p95_pass),
        "rule": "native P95 <= 1.2 * src P95 且 P50<=50ms 且 P95<=500ms（ADR-0E 初版上限，只收紧不放宽）",
    }


def _run_wall_ms(cmd: list[str], cwd: Path, env: dict | None = None,
                 timeout: float = 300) -> tuple[float, int, str, int]:
    """运行一次独立子进程：返回 (墙钟 ms, rc, stdout, ru_maxrss_kib)。"""
    t0 = time.perf_counter()
    usage_before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    r = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    elapsed = (time.perf_counter() - t0) * 1000.0
    usage_after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    rss = max(0, int(usage_after - usage_before)) if usage_after >= usage_before else int(usage_after)
    return elapsed, r.returncode, (r.stdout or "").replace("\r\n", "\n"), rss


def build_native_hello(temp_dir: Path) -> tuple[Path, dict]:
    from src.indep import native_runner as nr
    src = temp_dir / "hello.light"
    src.write_text(HELLO_SOURCE, encoding="utf-8", newline="\n")
    exe = temp_dir / ("hello_2b" + (".exe" if sys.platform == "win32" else ""))
    build = nr.compile_native(src, exe, write_descriptor=False)
    return Path(build["exe_path"]), build


def run_bench(repo: Path = REPO, native_samples: int = 20, src_samples: int = 5,
              warmup_native: int = 3, warmup_src: int = 1) -> dict:
    repo = Path(repo).resolve()
    with tempfile.TemporaryDirectory(prefix="light_2b_bench_") as td:
        tmp = Path(td)
        exe, build = build_native_hello(tmp)
        # 校验产物输出
        r = subprocess.run([str(exe)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        if r.returncode != 0 or (r.stdout or "").replace("\r\n", "\n") != HELLO_EXPECTED:
            raise RuntimeError(f"原生 hello 输出校验失败: rc={r.returncode} stdout={r.stdout!r}")
        for _ in range(warmup_native):
            _run_wall_ms([str(exe)], repo)
        native_samples_ms = []
        native_rss = []
        for _ in range(native_samples):
            ms, rc, out, rss = _run_wall_ms([str(exe)], repo)
            if rc != 0 or out != HELLO_EXPECTED:
                raise RuntimeError(f"native 样本失败: rc={rc} out={out!r}")
            native_samples_ms.append(ms)
            native_rss.append(rss)

        src_file = tmp / "hello_src.light"
        src_file.write_text(HELLO_SOURCE, encoding="utf-8", newline="\n")
        src_cmd = [sys.executable, str(repo / "cli" / "light.py"), "run",
                   "--backend", "src", str(src_file)]
        # 校验 src 输出
        r2 = subprocess.run(src_cmd, cwd=str(repo), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=300)
        if r2.returncode != 0 or (r2.stdout or "").replace("\r\n", "\n") != HELLO_EXPECTED:
            raise RuntimeError(f"src hello 输出校验失败: rc={r2.returncode} stdout={r2.stdout!r}")
        for _ in range(warmup_src):
            _run_wall_ms(src_cmd, repo)
        src_samples_ms = []
        src_rss = []
        for _ in range(src_samples):
            ms, rc, out, rss = _run_wall_ms(src_cmd, repo)
            if rc != 0 or out != HELLO_EXPECTED:
                raise RuntimeError(f"src 样本失败: rc={rc} out={out!r}")
            src_samples_ms.append(ms)
            src_rss.append(rss)

        native_sum = summarize(native_samples_ms)
        src_sum = summarize(src_samples_ms)
        native_sum["peak_rss_kib"] = max(native_rss) if native_rss else 0
        src_sum["peak_rss_kib"] = max(src_rss) if src_rss else 0
        gate = decide_gate(native_sum, src_sum)
        platform_key = "macos" if sys.platform == "darwin" else (
            "windows" if sys.platform == "win32" else "linux")
        host_result = {
            "status": "measured",
            "platform": platform_key,
            "target": platform.machine(),
            "os": sys.platform,
            "python": platform.python_version(),
            "hello_source_sha256": __import__("hashlib").sha256(
                HELLO_SOURCE.encode("utf-8")).hexdigest(),
            "expected_stdout": HELLO_EXPECTED,
            "native": {
                **native_sum,
                "backend": "llvm-typed",
                "exe_bytes": build["exe_bytes"],
                "compile_seconds": round(build["compile_seconds"], 3),
                "warmup": warmup_native,
                "command": "<temp>/hello_2b",
            },
            "src": {
                **src_sum,
                "backend": "src",
                "warmup": warmup_src,
                "command": "python cli/light.py run --backend src hello.light",
            },
            "gate": gate,
        }
        missing = []
        for key in ("windows", "linux", "macos"):
            if key != platform_key:
                missing.append(key)
        return {
            "schema": SCHEMA,
            "generated_at": _dt.datetime.now(_dt.timezone.utc).replace(
                microsecond=0).isoformat().replace("+00:00", "Z"),
            "platform": platform_key,
            "platforms": {
                platform_key: host_result,
                **{
                    k: {"status": "未验证", "platform": k,
                        "reason": f"当前宿主为 {platform_key}，无 {k} 实机；不伪造性能数字"}
                    for k in missing
                },
            },
            "gate": gate,
            "passed": gate["passed"],
            "thresholds": {
                "relative_factor": RELATIVE_FACTOR,
                "abs_p50_limit_ms": ABS_P50_LIMIT_MS,
                "abs_p95_limit_ms": ABS_P95_LIMIT_MS,
                "source": "ADR-0E 阶段 0 初版上限（只收紧不放宽）",
            },
            "unverified": [
                f"{k}: 该平台未测（无 {k} 实机），不伪造数据" for k in missing
            ] + ["内存 RSS 采样受宿主记账抖动影响，2E 将用更稳口径复测"],
        }


def self_test() -> int:
    s = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert nearest_rank(s, 50) == 3.0
    assert nearest_rank(s, 95) == 5.0
    sm = summarize(s)
    assert sm["n"] == 5 and sm["p50_ms"] == 3.0 and sm["p95_ms"] == 5.0
    gate = decide_gate({"p50_ms": 1.0, "p95_ms": 2.0}, {"p50_ms": 10.0, "p95_ms": 100.0})
    assert gate["passed"] is True and gate["relative_limit_ms"] == 120.0
    slow = decide_gate({"p50_ms": 60.0, "p95_ms": 130.0}, {"p50_ms": 10.0, "p95_ms": 100.0})
    assert slow["passed"] is False and slow["relative_pass"] is False and slow["absolute_p50_pass"] is False
    too_slow = decide_gate({"p50_ms": 1.0, "p95_ms": 600.0}, {"p50_ms": 1000.0, "p95_ms": 1000.0})
    assert too_slow["relative_pass"] is True and too_slow["absolute_p95_pass"] is False
    assert too_slow["passed"] is False
    print("2b bench self-test: OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ADR-2B 启动开销基准")
    ap.add_argument("--out", default=str(REPO / "reports" / "light_indep" / "2b_bench.json"))
    ap.add_argument("--native-samples", type=int, default=20)
    ap.add_argument("--src-samples", type=int, default=5)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    report = run_bench(REPO, native_samples=args.native_samples,
                       src_samples=args.src_samples)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8", newline="\n")
    print(json.dumps({"out": str(out), "passed": report["passed"],
                      "gate": report["gate"]}, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
