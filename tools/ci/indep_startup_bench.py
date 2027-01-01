#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-1847 / ADR-0E：执行形态选型实测脚本（可复跑）。

测什么（对齐任务卡 T-1847）：

1. 用现有 native 腿（``--backend llvm-typed``）编 hello，然后每个样本 = 一个
   独立子进程从 spawn 到退出的墙钟时间（冷启动），给出 P50 / P95；
   同一台机器上再用当前默认的 ``src`` 后端（``python cli/light.py run hello.light``）
   量一轮，作为阶段 0 启动开销门槛的基线（``P95 ≤ 1.2 × src 同机 P95``）。
2. 包体：hello 原生可执行、runtime_typed 目标文件/源码、stdlib 源码（``.light``）
   的可测字节数；TLS 静态库与独立编译器本体在本机不可得 → 明确记「未测」，
   不给假数字，也不把「未测」写成「通过」。
3. 平台覆盖：linux / win32 / darwin 三平台分列；本次只测得起当前平台，其余标
   「该平台未测」；链接参数差异取自 ``src/llvm/compiler.py``（代码口径，注明非实测）。
4. 决策：按固定规则 ``decide_x()`` 从实测数据机械算出 D3 的 X/Y 与 D7 默认切换
   矩阵，写进 JSON；ADR 文档与它逐项对齐。

口径（写死，复跑必须一致）：

- 冷启动样本 = 独立子进程从 Popen 到 wait4 返回的墙钟毫秒；百分位用 nearest-rank。
- 阶段 0 门槛：``native hello P95 ≤ 1.2 × src hello P95``（同机、同平台、同源文件）。
- 预算初版上限（只收紧不放宽）见 ``BUDGET_CAPS``。
- 缺工具链 / 缺库不是红：脚本照常写完报告并 exit 0，对应字段标「该平台未测」/「未测」。

用法::

    python tools/ci/indep_startup_bench.py                       # 全量 → reports/light_indep/0e_startup_bench.json
    python tools/ci/indep_startup_bench.py --clang /path/clang    # 显式指定 clang（等价 LIGHT_CLANG）
    python tools/ci/indep_startup_bench.py --skip-src             # 跳过 src 基线（只测 native + 包体）
    python tools/ci/indep_startup_bench.py --self-test            # 只跑脚本内部规则自检，不碰工具链
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import math
import os
import platform as _platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO_ROOT / "reports" / "light_indep" / "0e_startup_bench.json"

SCHEMA = "light-indep/0e-startup-bench/v1"
HELLO_SOURCE = '印("你好，世界")\n'
HELLO_EXPECTED_STDOUT = "你好，世界\n"

# D3 选型的三个取值
X_NATIVE = "原生 runner/编译执行"
X_VM = "轻量 VM 字节码"
X_UNDECIDED = "未定（证据不足）"
Y_NATIVE = "原生 llvm-typed/native"

STARTUP_GATE_MULTIPLIER = 1.2

# 发行包体积 / 内存 / 冷启动初版上限（只收紧不放宽）
BUDGET_CAPS = {
    "hello_exe_bytes_max": 1 * 1024 * 1024,            # 1 MiB：hello 单文件原生可执行
    "release_archive_bytes_max": 15 * 1024 * 1024,     # 15 MiB：发行压缩包
    "unpacked_bytes_max": 40 * 1024 * 1024,            # 40 MiB：解压后占用
    "hello_peak_rss_kb_max": 32 * 1024,                # 32 MiB：hello 进程峰值 RSS
    "native_startup_p50_ms_max": 50.0,                 # 50 ms：原生 hello 冷启动 P50
    "native_startup_p95_ms_max": 500.0,                # 500 ms：原生 hello 冷启动 P95
}

PLATFORM_LABELS = {"linux": "Linux", "win32": "Windows", "darwin": "macOS"}

# 链接参数差异：取自 src/llvm/compiler.py 的 get_link_libs() / get_lto_link_flags()
# （代码口径，不是本卡实测；本卡只实测当前平台）
PLATFORM_LINK_FACTS = {
    "linux": {
        "link_args": ["-lm", "-pthread"],
        "lto_flags": "-flto=auto",
        "exe_ext": "",
        "notes": "clang 动态链接 C 运行时；TLS 走 mbedTLS 需 -DLIGHT_TLS_MBEDTLS 并链 -lmbedtls -lmbedx509 -lmbedcrypto（本机缺库，未启用，TLS 走 stub）",
    },
    "win32": {
        "link_args": ["-lws2_32", "-lsecur32", "-lcrypt32", "-lshell32"],
        "lto_flags": "-flto -fuse-ld=lld",
        "exe_ext": ".exe",
        "notes": "另由 _windows_msvc_flags() 探测 Windows SDK / MSVC 头与库路径（代码口径，非实测）；TLS 用系统 Schannel（secur32/crypt32）",
    },
    "darwin": {
        "link_args": ["-lm", "-pthread"],
        "lto_flags": "-flto=full",
        "exe_ext": "",
        "notes": "无后缀可执行；libm/pthread 为 no-op 兼容旗标（代码口径，非实测）",
    },
}

D3_RULE_ID = "R-D3-0E-v1"
D3_RULE_TEXT = (
    "若已测平台（>=1）原生 hello 冷启动 P95 ≤ 1.2×src 同机同平台 P95（阶段 0 门槛）"
    "且包体实测子合计 ≤ 初版解压上限 40 MiB 与发行压缩包上限 15 MiB（包体预算，实测子合计作下界核对）"
    "且没有任何平台被实测判定工具链不可得，则 X=原生 runner/编译执行；"
    "任一已测平台不达标或任一平台被实测判定工具链不可得，则 X=轻量 VM 字节码；"
    "证据不全（门槛/预算未测）则 X=未定（证据不足）。"
    "未测平台（本卡：Windows/macOS）不伪造数据、不参与否决，按 M1b 分平台门禁："
    "该平台 M1b 通过前不切默认（ADR-1D/2D）。Y 恒定为 原生 llvm-typed/native。"
)

D7_RULE_ID = "D7-0E-v1"
D7_ROWS = [
    {
        "command": "light run <file>",
        "default": "X = 原生 runner/编译执行（编译到临时目录并执行产物，等价 --backend llvm-typed）",
        "default_backend": "llvm-typed",
        "compat_switch": "--backend src",
        "requires_python": False,
        "platform_precondition": "该平台 M1b 通过（ADR-1D），未通过的平台不切换",
        "notes": "阶段 2 由 ADR-2D 落地；默认路径禁止隐式启动 Python",
    },
    {
        "command": "light compile <file>",
        "default": "Y = 原生 llvm-typed：产出原生可执行文件（-o 指定输出）",
        "default_backend": "llvm-typed",
        "compat_switch": "--backend src",
        "requires_python": False,
        "platform_precondition": "该平台 M1b 通过（ADR-1D），未通过的平台不切换",
        "notes": "阶段 2 由 ADR-2D 落地；默认路径禁止隐式启动 Python",
    },
    {
        "command": "light run <file> --backend src",
        "default": "显式兼容路径：Python 转译执行（保持现状）",
        "default_backend": "src",
        "compat_switch": "—（本行命令本身即兼容开关）",
        "requires_python": True,
        "platform_precondition": "任意平台（有 Python 的机器）",
        "notes": "--backend src 永久保留；无 Python 时给明确缺依赖错误，不静默回退",
    },
    {
        "command": "light compile <file> --backend src",
        "default": "显式兼容路径：产出 .py（保持现状）",
        "default_backend": "src",
        "compat_switch": "—（本行命令本身即兼容开关）",
        "requires_python": True,
        "platform_precondition": "任意平台（有 Python 的机器）",
        "notes": "--backend src 永久保留；无 Python 时给明确缺依赖错误，不静默回退",
    },
    {
        "command": "light run <file> --backend llvm-typed|native",
        "default": "显式原生（与阶段 2 默认等价）",
        "default_backend": "llvm-typed",
        "compat_switch": "—",
        "requires_python": False,
        "platform_precondition": "该平台 M1b 通过",
        "notes": "native 是 llvm-typed 的一等别名（B9 S1 2.2）",
    },
    {
        "command": "light compile <file> --backend llvm-typed|native",
        "default": "显式原生（与阶段 2 默认等价）",
        "default_backend": "llvm-typed",
        "compat_switch": "—",
        "requires_python": False,
        "platform_precondition": "该平台 M1b 通过",
        "notes": "native 是 llvm-typed 的一等别名（B9 S1 2.2）",
    },
    {
        "command": "light run <file> --backend antlr",
        "default": "维持现状（ANTLR 路径，需 antlr4 Python 运行时）",
        "default_backend": "antlr",
        "compat_switch": "—",
        "requires_python": True,
        "platform_precondition": "—",
        "notes": "不在阶段 2 切换范围；阶段 3 按 ADR-0G 矩阵处置",
    },
    {
        "command": "light compile <file> --backend antlr",
        "default": "维持现状（ANTLR 路径，需 antlr4 Python 运行时）",
        "default_backend": "antlr",
        "compat_switch": "—",
        "requires_python": True,
        "platform_precondition": "—",
        "notes": "不在阶段 2 切换范围；阶段 3 按 ADR-0G 矩阵处置",
    },
]


def _platform_key() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "win32":
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    return sys.platform


CURRENT_PLATFORM = _platform_key()


# ─────────────────────────── 统计 / 决策（纯函数，可单测） ───────────────────────────

def percentile(samples, p):
    """nearest-rank 百分位（P0..P100）；空样本/越界抛 ValueError。"""
    values = [float(x) for x in samples]
    if not values:
        raise ValueError("percentile() 需要非空样本")
    if not (0.0 <= p <= 100.0):
        raise ValueError(f"percentile() 的 p 越界: {p}")
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def summarize(samples):
    """样本（毫秒）→ 统计字典（3 位小数）。"""
    values = [float(x) for x in samples]
    if not values:
        raise ValueError("summarize() 需要非空样本")
    return {
        "n": len(values),
        "min_ms": round(min(values), 3),
        "p50_ms": round(percentile(values, 50), 3),
        "p95_ms": round(percentile(values, 95), 3),
        "max_ms": round(max(values), 3),
        "mean_ms": round(sum(values) / len(values), 3),
    }


def decide_x(inputs):
    """D3 决策规则 R-D3-0E-v1：机械判定 X。

    inputs 字段：
      - startup_gate_passed: True / False / None（未测）
      - package_budget_passed: True / False / None（未测）
      - toolchain_unavailable_platforms: 被实测判定工具链不可得的平台列表
    """
    gate = inputs.get("startup_gate_passed")
    pkg = inputs.get("package_budget_passed")
    unavailable = list(inputs.get("toolchain_unavailable_platforms") or [])
    if gate is False or pkg is False or unavailable:
        return X_VM
    if gate is None or pkg is None:
        return X_UNDECIDED
    return X_NATIVE


def evaluate_budget(measured):
    """预算核对：把实测值与初版上限逐项比对（只收紧不放宽）。"""
    checks = []

    def add(item, cap_key, actual):
        cap = BUDGET_CAPS[cap_key]
        checks.append({
            "item": item,
            "cap": cap,
            "actual": actual,
            "passed": bool(actual <= cap),
        })

    if measured.get("hello_peak_rss_kb") is not None:
        add("hello_peak_rss_kb", "hello_peak_rss_kb_max", measured["hello_peak_rss_kb"])
    if measured.get("hello_exe_bytes") is not None:
        add("hello_exe_bytes", "hello_exe_bytes_max", measured["hello_exe_bytes"])
    stats = measured.get("native_stats") or {}
    if "p50_ms" in stats:
        add("native_startup_p50_ms", "native_startup_p50_ms_max", stats["p50_ms"])
    if "p95_ms" in stats:
        add("native_startup_p95_ms", "native_startup_p95_ms_max", stats["p95_ms"])
    subtotal = measured.get("package_measured_subtotal_bytes")
    if subtotal is not None:
        # 压缩包/解压后都还没产出成品（1D 才打包）：以「可测组件子合计」作下界核对
        add("package_release_bytes_known_subtotal", "release_archive_bytes_max", subtotal)
        add("package_unpacked_bytes_known_subtotal", "unpacked_bytes_max", subtotal)

    return {"caps": dict(BUDGET_CAPS), "checks": checks,
            "all_passed": bool(checks) and all(c["passed"] for c in checks)}


# ─────────────────────────── 子进程测量 ───────────────────────────

_HAS_WAIT4 = hasattr(os, "wait4")


def _clean_env():
    """子进程环境：剔除 LD_LIBRARY_PATH。

    宿主运行时自带的旧 libstdc++ 会遮蔽系统库，clang-15 一启动就报
    ``GLIBCXX_3.4.29 not found``；剔除后正常（详见报告 env.env_notes）。
    """
    env = os.environ.copy()
    env.pop("LD_LIBRARY_PATH", None)
    return env


def _rss_kb_from_ru(ru):
    if ru is None:
        return None
    raw = int(getattr(ru, "ru_maxrss", 0) or 0)
    if raw <= 0:
        return None
    if sys.platform == "darwin":
        return raw // 1024  # macOS 单位是字节
    return raw  # Linux/BSD 单位 KiB


def measure_proc(cmd, cwd=None, env=None, timeout=None):
    """跑一个子进程并计时，返回 dict(wall_ms, rss_kb, exit_code, timed_out)。

    posix 用 os.wait4 取峰值 RSS；没有 os.wait4 的平台（win32）退化为
    subprocess.run 计时，rss_kb=None（不伪造内存数）。
    stdout/stderr 一律丢弃；内容正确性由调用方单独 subprocess.run 校验。
    """
    t0 = time.perf_counter()
    if not _HAS_WAIT4:
        try:
            r = subprocess.run(cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=timeout)
            return {
                "wall_ms": (time.perf_counter() - t0) * 1000.0,
                "rss_kb": None,
                "exit_code": r.returncode,
                "timed_out": False,
            }
        except subprocess.TimeoutExpired:
            return {
                "wall_ms": (time.perf_counter() - t0) * 1000.0,
                "rss_kb": None,
                "exit_code": None,
                "timed_out": True,
            }

    if timeout is None:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        pid, status, ru = os.wait4(p.pid, 0)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        p.returncode = os.waitstatus_to_exitcode(status)
        return {"wall_ms": wall_ms, "rss_kb": _rss_kb_from_ru(ru),
                "exit_code": p.returncode, "timed_out": False}

    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out_f, stderr=err_f)
        deadline = t0 + timeout
        timed_out = False
        while True:
            pid, status, ru = os.wait4(p.pid, os.WNOHANG)
            if pid != 0:
                break
            if time.perf_counter() > deadline:
                timed_out = True
                p.kill()
                pid, status, ru = os.wait4(p.pid, 0)
                break
            time.sleep(0.01)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        p.returncode = os.waitstatus_to_exitcode(status) if not timed_out else None
    return {"wall_ms": wall_ms, "rss_kb": _rss_kb_from_ru(ru),
            "exit_code": p.returncode, "timed_out": timed_out}


def _probe_clang(path, source):
    """验证一个 clang 路径能跑起来；返回 dict 或 None。"""
    if not path or not Path(path).exists():
        return None
    try:
        r = subprocess.run([str(path), "--version"], capture_output=True, text=True,
                           timeout=30, env=_clean_env(), encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    text = (r.stdout or "") + "\n" + (r.stderr or "")
    first = next((ln.strip() for ln in text.splitlines() if "clang version" in ln.lower()), "")
    return {"path": str(Path(path)), "version": first or "unknown", "source": source}


def detect_clang(explicit=None):
    """找 clang：--clang > LIGHT_CLANG > 常见绝对路径 > PATH。找不到返回 None。"""
    if explicit:
        return _probe_clang(explicit, "arg:--clang")
    env_clang = (os.environ.get("LIGHT_CLANG") or "").strip()
    if env_clang:
        info = _probe_clang(env_clang, "env:LIGHT_CLANG")
        if info:
            return info
    candidates = [
        "/usr/bin/clang",
        "/usr/local/bin/clang",
        r"C:\Program Files\LLVM\bin\clang.exe",
        r"E:\Program Files\LLVM\bin\clang.exe",
        r"D:\Program Files\LLVM\bin\clang.exe",
    ]
    for c in candidates:
        info = _probe_clang(c, "candidate")
        if info:
            return info
    which = shutil.which("clang") or shutil.which("clang.exe")
    if which:
        info = _probe_clang(which, "PATH")
        if info:
            return info
    return None


def _clang_on_path():
    return bool(shutil.which("clang") or shutil.which("clang.exe"))


# ─────────────────────────── 各项实测 ───────────────────────────

def build_native_hello(workdir, clang_info, timeout):
    """用 --backend llvm-typed 编 hello.light，返回构建结果字典。"""
    workdir = Path(workdir)
    hello = workdir / "hello.light"
    hello.write_text(HELLO_SOURCE, encoding="utf-8")
    out_base = workdir / "hello"
    cmd = [sys.executable, str(REPO_ROOT / "cli" / "light.py"), "compile",
           str(hello), "--backend", "llvm-typed", "-o", str(out_base)]
    env = _clean_env()
    env["LIGHT_CLANG"] = clang_info["path"]
    t0 = time.perf_counter()
    timed_out = False
    try:
        r = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout)
        rc, stdout, stderr = r.returncode, r.stdout or "", r.stderr or ""
    except subprocess.TimeoutExpired:
        timed_out = True
        rc, stdout, stderr = None, "", f"timeout after {timeout}s"
    build_s = time.perf_counter() - t0
    exe = out_base.with_suffix(".exe") if sys.platform == "win32" else out_base
    ll_path = out_base.with_suffix(".ll")
    info = {
        "command": "python cli/light.py compile <hello.light> --backend llvm-typed -o <hello>",
        "backend": "llvm-typed",
        "seconds": round(build_s, 2),
        "timed_out": timed_out,
        "exit_code": rc,
        "exe_path_found": bool(exe.exists()),
        "exe_bytes": int(exe.stat().st_size) if exe.exists() else None,
        "ll_bytes": int(ll_path.stat().st_size) if ll_path.exists() else None,
        "stderr_tail": "\n".join((stderr or "").strip().splitlines()[-5:]),
    }
    ok = rc == 0 and exe.exists()
    return {"ok": ok, "exe": exe if ok else None, "ll": ll_path if ll_path.exists() else None,
            "hello": hello, "info": info}


def _measure_samples(cmd, cwd, env, warmup, samples, timeout=None, check_output=True):
    """预热 + 采样；返回 samples_ms / rss_kb_samples / output_ok / exit_codes。

    check_output=True 时，第一次预热运行会真正捕获 stdout 并比对预期输出
    （不额外多跑一轮；src 一轮约 30s，多跑一轮会白等）。
    """
    output_ok = None
    first_exit = None
    warm_left = max(0, warmup)
    if check_output:
        try:
            r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True,
                               timeout=timeout or 600)
            out = (r.stdout or b"").decode("utf-8", "replace")
            output_ok = (r.returncode == 0 and out == HELLO_EXPECTED_STDOUT)
            first_exit = r.returncode
        except subprocess.SubprocessError:
            output_ok = False
        warm_left = max(0, warm_left - 1)
    for _ in range(warm_left):
        measure_proc(cmd, cwd=cwd, env=env, timeout=timeout)
    durations, rss_values = [], []
    exit_codes = []
    timed_out_any = False
    for _ in range(max(0, samples)):
        m = measure_proc(cmd, cwd=cwd, env=env, timeout=timeout)
        if m["timed_out"]:
            timed_out_any = True
            continue
        durations.append(round(m["wall_ms"], 3))
        if m["rss_kb"] is not None:
            rss_values.append(m["rss_kb"])
        exit_codes.append(m["exit_code"])
    if first_exit is None and exit_codes:
        first_exit = exit_codes[0]
    return {
        "samples_ms": durations,
        "rss_kb_samples": rss_values,
        "output_ok": output_ok,
        "exit_codes": sorted(set(exit_codes)),
        "first_exit_code": first_exit,
        "timed_out": timed_out_any,
    }


def probe_tls_static_lib():
    """找 mbedTLS 静态库（TLS 静态库组件）。找不到返回 (None, 原因)。"""
    exts = (".a",)
    search_dirs = []
    env_dir = (os.environ.get("LIGHT_MBEDTLS_DIR") or "").strip()
    if env_dir:
        search_dirs.append(Path(env_dir))
    search_dirs += [Path("/usr/lib/x86_64-linux-gnu"), Path("/usr/lib64"),
                    Path("/usr/lib"), Path("/usr/local/lib")]
    found = []
    for d in search_dirs:
        if not d.is_dir():
            continue
        for name in ("libmbedtls", "libmbedx509", "libmbedcrypto"):
            for p in sorted(d.glob(name + "*")):
                if p.suffix in exts and p.stat().st_size > 0:
                    found.append(p)
    if not found:
        return None, ("本机无 mbedTLS 静态库（libmbedtls/libmbedx509/libmbedcrypto 的 .a 未找到）；"
                      "runtime_typed.c 未定义 LIGHT_TLS_MBEDTLS，TLS 走 stub → 该组件未测")
    # 去重同名（不同目录）不期待出现；直接累加找到的 3 个库
    total = sum(p.stat().st_size for p in found)
    return total, [str(p) for p in found]


def measure_package_sizes(exe_bytes, clang_info, workdir, timeout):
    """包体盘点：只填实测到的字节数，缺的组件明确记 UNMEASURED。"""
    workdir = Path(workdir)
    components = {
        "hello_exe_bytes": exe_bytes,
        "runtime_object_bytes": None,
        "runtime_source_bytes": None,
        "stdlib_light_files": None,
        "stdlib_light_bytes": None,
        "tls_static_lib_bytes": None,
        "compiler_binary_bytes": None,
    }
    missing = []

    runtime_c = REPO_ROOT / "src" / "llvm" / "runtime_typed.c"
    if runtime_c.exists():
        components["runtime_source_bytes"] = int(runtime_c.stat().st_size)
    else:
        missing.append({"component": "runtime_source_bytes", "status": "未测",
                        "reason": f"文件不存在: {runtime_c}"})

    if clang_info:
        runtime_o = workdir / "runtime_typed.o"
        try:
            r = subprocess.run([clang_info["path"], "-c", "-O2", str(runtime_c),
                                "-o", str(runtime_o)],
                               capture_output=True, text=True, timeout=timeout,
                               env=_clean_env(), encoding="utf-8", errors="replace")
            if r.returncode == 0 and runtime_o.exists():
                components["runtime_object_bytes"] = int(runtime_o.stat().st_size)
            else:
                missing.append({"component": "runtime_object_bytes", "status": "未测",
                                "reason": "runtime_typed.c 目标文件编译失败（详见 stderr）"})
        except subprocess.SubprocessError:
            missing.append({"component": "runtime_object_bytes", "status": "未测",
                            "reason": "runtime_typed.c 目标文件编译超时/异常"})
    else:
        missing.append({"component": "runtime_object_bytes", "status": "未测",
                        "reason": "本机无可用 clang"})

    stdlib_dir = REPO_ROOT / "stdlib"
    light_files = sorted(stdlib_dir.rglob("*.light")) if stdlib_dir.is_dir() else []
    components["stdlib_light_files"] = len(light_files)
    components["stdlib_light_bytes"] = int(sum(p.stat().st_size for p in light_files))

    tls_bytes, tls_info = probe_tls_static_lib()
    components["tls_static_lib_bytes"] = tls_bytes
    if tls_bytes is None:
        missing.append({"component": "tls_static_lib_bytes", "status": "未测", "reason": tls_info})

    missing.append({
        "component": "compiler_binary_bytes",
        "status": "未测",
        "reason": "独立原生编译器本体属阶段 1（ADR-1A/1D）交付物，本卡（阶段 0）尚未构建；"
                  "当前原生腿编译器是 Python 版 src 编译器，不计入发行包口径",
    })

    measured_values = [components[k] for k in
                       ("hello_exe_bytes", "runtime_object_bytes",
                        "runtime_source_bytes", "stdlib_light_bytes")
                       if isinstance(components[k], int)]
    subtotal = int(sum(measured_values))
    return {
        "components": components,
        "missing": missing,
        "measured_subtotal_bytes": subtotal,
        "complete": False,
        "subtotal_note": "实测可口子合计（hello exe + runtime 目标/源码 + stdlib .light 源码）；"
                         "不含未测的 TLS 静态库与独立编译器本体",
    }


def _git_head():
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT),
                           capture_output=True, text=True, timeout=20)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _loadavg():
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except (OSError, AttributeError):
        return None


def _platform_coverage(clang_info, measured):
    """三平台覆盖（工具链可得性 / 链接参数差异）；非当前平台/未测平台标未测。"""
    cov = {}
    for key in ("linux", "win32", "darwin"):
        lab = PLATFORM_LABELS[key]
        facts = dict(PLATFORM_LINK_FACTS[key])
        is_current = (key == CURRENT_PLATFORM)
        if is_current:
            if clang_info:
                toolchain = f"可得：{clang_info['version']}（{clang_info['path']}，来源 {clang_info['source']}）"
            else:
                toolchain = "未找到可用 clang（PATH/LIGHT_CLANG/候选路径均未命中）"
            entry = {"label": lab, "measured": bool(measured), "toolchain": toolchain, **facts}
            if not measured:
                entry["status"] = "该平台未测"
            cov[key] = entry
        else:
            cov[key] = {"label": lab, "measured": False, "status": "该平台未测",
                        "toolchain": "未测（本次实测只在 %s 上执行，无 %s 主机/工具链，不伪造数据）"
                                     % (PLATFORM_LABELS.get(CURRENT_PLATFORM, CURRENT_PLATFORM), lab),
                        **facts}
    return cov


def run_bench(args):
    """跑一套完整实测，返回报告 dict。"""
    key = CURRENT_PLATFORM
    label = PLATFORM_LABELS.get(key, key)
    load_start = _loadavg()
    clang_info = detect_clang(getattr(args, "clang", None))
    workdir = Path(tempfile.mkdtemp(prefix="light_indep_0e_"))
    try:
        platform_block = {"status": "measured", "label": label}
        if clang_info:
            clang_record = dict(clang_info)
            clang_record["on_path"] = _clang_on_path()
            platform_block["clang"] = clang_record
        else:
            platform_block["clang"] = None

        missing_cause = None
        if not clang_info:
            missing_cause = ("本机未找到可用 clang（--clang / LIGHT_CLANG / 常见路径 / PATH 均未命中）；"
                             "该平台未测，不伪造数据")
        else:
            build = build_native_hello(workdir, clang_info, args.timeout)
            if not build["ok"]:
                missing_cause = ("原生编译 hello 失败（exit=%s）：%s"
                                 % (build["info"].get("exit_code"),
                                    (build["info"].get("stderr_tail") or "").splitlines()[-1:]))
            else:
                env = _clean_env()
                native_cmd = [str(build["exe"])]
                native = _measure_samples(
                    native_cmd, cwd=str(workdir), env=env,
                    warmup=args.native_warmup, samples=args.native_samples,
                    timeout=None, check_output=True)
                stats = summarize(native["samples_ms"]) if native["samples_ms"] else None
                platform_block["native"] = {
                    "backend": "llvm-typed",
                    "command": build["info"]["command"],
                    "build_seconds": build["info"]["seconds"],
                    "build_exit_code": build["info"]["exit_code"],
                    "exe_bytes": build["info"]["exe_bytes"],
                    "ll_bytes": build["info"]["ll_bytes"],
                    "warmup": args.native_warmup,
                    "samples_ms": native["samples_ms"],
                    "stats": stats,
                    "exit_codes": native["exit_codes"],
                    "output_ok": native["output_ok"],
                    "peak_rss_kb": max(native["rss_kb_samples"]) if native["rss_kb_samples"] else None,
                    "rss_kb_samples": native["rss_kb_samples"],
                }

                # src 基线（当前默认后端）
                if args.skip_src or args.src_samples <= 0:
                    platform_block["src"] = {
                        "backend": "src", "status": "未测",
                        "reason": "本次以 --skip-src 运行，未测 src 基线",
                    }
                else:
                    src_cmd = [sys.executable, str(REPO_ROOT / "cli" / "light.py"),
                               "run", str(build["hello"])]
                    src = _measure_samples(
                        src_cmd, cwd=str(REPO_ROOT), env=_clean_env(),
                        warmup=args.src_warmup, samples=args.src_samples,
                        timeout=args.timeout, check_output=True)
                    src_stats = summarize(src["samples_ms"]) if src["samples_ms"] else None
                    platform_block["src"] = {
                        "backend": "src",
                        "status": "measured" if src_stats else "未测",
                        "command": "python cli/light.py run <hello.light>",
                        "warmup": args.src_warmup,
                        "samples_ms": src["samples_ms"],
                        "stats": src_stats,
                        "exit_codes": src["exit_codes"],
                        "output_ok": src["output_ok"],
                        "peak_rss_kb": max(src["rss_kb_samples"]) if src["rss_kb_samples"] else None,
                        "rss_kb_samples": src["rss_kb_samples"],
                    }

                # 阶段 0 启动门槛 + 包体 + 预算
                native_p95 = platform_block["native"]["stats"]["p95_ms"] if platform_block["native"].get("stats") else None
                src_stats = (platform_block.get("src") or {}).get("stats")
                src_p95 = src_stats["p95_ms"] if src_stats else None
                if native_p95 is not None and src_p95 is not None:
                    limit = round(STARTUP_GATE_MULTIPLIER * src_p95, 3)
                    gate = {
                        "rule": "阶段 0 启动开销初版门槛（0A 口径）：hello 冷启动 P95 ≤ 1.2 × 当前 src 后端同机同平台实测 P95",
                        "multiplier": STARTUP_GATE_MULTIPLIER,
                        "src_p95_ms": src_p95,
                        "p95_limit_ms": limit,
                        "native_p95_ms": native_p95,
                        "passed": bool(native_p95 <= limit),
                        "margin_ms": round(limit - native_p95, 3),
                    }
                else:
                    gate = {
                        "rule": "阶段 0 启动开销初版门槛（0A 口径）：hello 冷启动 P95 ≤ 1.2 × 当前 src 后端同机同平台实测 P95",
                        "multiplier": STARTUP_GATE_MULTIPLIER,
                        "src_p95_ms": src_p95, "p95_limit_ms": None,
                        "native_p95_ms": native_p95, "passed": None, "margin_ms": None,
                    }
                platform_block["threshold"] = gate

                pkg = measure_package_sizes(build["info"].get("exe_bytes"), clang_info,
                                            workdir, args.timeout)
                platform_block["package_size"] = pkg

                measured_for_budget = {
                    "hello_peak_rss_kb": platform_block["native"].get("peak_rss_kb"),
                    "hello_exe_bytes": build["info"].get("exe_bytes"),
                    "native_stats": platform_block["native"].get("stats"),
                    "package_measured_subtotal_bytes": pkg["measured_subtotal_bytes"],
                }
                platform_block["budget"] = evaluate_budget(measured_for_budget)

        if missing_cause is not None:
            platform_block = {
                "status": "该平台未测",
                "label": label,
                "reason": missing_cause,
                "clang": platform_block.get("clang"),
            }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    measured = (platform_block.get("status") == "measured")
    if measured:
        gate = platform_block["threshold"]
        budget = platform_block["budget"]
        inputs = {
            "measured_platforms": [key],
            "unmeasured_platforms": [k for k in ("linux", "win32", "darwin") if k != key],
            "startup_gate_passed": gate.get("passed"),
            "package_budget_passed": budget.get("all_passed"),
            "toolchain_unavailable_platforms": [],
            "three_platform_toolchain_verified": False,
        }
    else:
        inputs = {
            "measured_platforms": [],
            "unmeasured_platforms": ["linux", "win32", "darwin"],
            "startup_gate_passed": None,
            "package_budget_passed": None,
            "toolchain_unavailable_platforms": [],
            "three_platform_toolchain_verified": False,
        }

    x_value = decide_x(inputs)
    decision = {
        "id": "D3",
        "rule_id": D3_RULE_ID,
        "rule": D3_RULE_TEXT,
        "inputs": inputs,
        "X": x_value,
        "Y": Y_NATIVE,
    }

    platforms = {key: platform_block}
    for other in ("linux", "win32", "darwin"):
        if other == key:
            continue
        platforms[other] = {
            "status": "该平台未测",
            "label": PLATFORM_LABELS[other],
            "reason": "本次实测只在 %s 上执行（本机无 %s 主机/工具链）；不伪造数据，标该平台未测"
                      % (label, PLATFORM_LABELS[other]),
        }

    report = {
        "schema": SCHEMA,
        "task": "T-1847",
        "adr": "ADR-0E",
        "generated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "current_platform": key,
        "hello": {
            "source": HELLO_SOURCE,
            "expected_stdout": HELLO_EXPECTED_STDOUT,
            "sha256": hashlib.sha256(HELLO_SOURCE.encode("utf-8")).hexdigest(),
        },
        "env": {
            "system": _platform.system(),
            "release": _platform.release(),
            "machine": _platform.machine(),
            "python": sys.version.split()[0],
            "python_executable": sys.executable,
            "cpu_count": os.cpu_count(),
            "loadavg_at_start": load_start,
            "loadavg_at_end": _loadavg(),
            "repo_head": _git_head(),
            "env_notes": [
                "子进程环境剔除 LD_LIBRARY_PATH：宿主运行时自带的旧 libstdc++ 会遮蔽系统库，"
                "clang-15 启动报 GLIBCXX_3.4.29 not found；剔除后正常",
                "本机 PATH 无 clang；Linux 实测用 --clang 指向本机解包的 clang-15"
                "（LIGHT_CLANG 等价覆盖，find_clang 的最高优先级入口）",
            ],
        },
        "platforms": platforms,
        "platform_coverage": _platform_coverage(clang_info, measured),
        "decision": decision,
        "d7_matrix": {"rule_id": D7_RULE_ID, "rows": D7_ROWS},
        "commands": {
            "bench": "python tools/ci/indep_startup_bench.py",
            "native_compile": "python cli/light.py compile hello.light --backend llvm-typed -o hello",
            "native_run": "<hello 可执行文件>（每个样本独立子进程）",
            "src_run": "python cli/light.py run hello.light",
        },
    }
    return report


def print_summary(report):
    key = report.get("current_platform")
    block = report["platforms"].get(key, {})
    print(f"[0E] platform={key} status={block.get('status')}")
    if block.get("status") == "measured":
        nat = block["native"]
        print("[0E] native  : %s  exe=%s B  build=%ss"
              % (nat.get("stats"), nat.get("exe_bytes"), nat.get("build_seconds")))
        src = block.get("src") or {}
        print("[0E] src     : %s  peak_rss_kb=%s"
              % (src.get("stats"), src.get("peak_rss_kb")))
        print("[0E] gate    : %s" % block.get("threshold"))
        print("[0E] package : subtotal=%s B  missing=%s"
              % (block["package_size"].get("measured_subtotal_bytes"),
                 [m["component"] for m in block["package_size"].get("missing", [])]))
        print("[0E] budget  : all_passed=%s" % block["budget"].get("all_passed"))
    else:
        print("[0E] reason  : %s" % block.get("reason"))
    d = report["decision"]
    print("[0E] D3      : X=%s  Y=%s" % (d["X"], d["Y"]))


def self_test():
    """脚本内部规则自检（不碰工具链）：百分位、汇总、决策四分支。"""
    assert percentile([10, 20, 30, 40, 50], 50) == 30
    assert percentile([10, 20, 30, 40, 50], 95) == 50
    assert percentile([5], 95) == 5
    s = summarize([1.0, 2.0, 3.0, 4.0])
    assert s["n"] == 4 and s["min_ms"] == 1.0 and s["max_ms"] ==4.0
    assert s["p50_ms"] == 2.0 and s["p95_ms"] == 4.0
    ok = {"startup_gate_passed": True, "package_budget_passed": True,
          "toolchain_unavailable_platforms": []}
    assert decide_x(ok) == X_NATIVE
    assert decide_x({**ok, "startup_gate_passed": False}) == X_VM
    assert decide_x({**ok, "package_budget_passed": False}) == X_VM
    assert decide_x({**ok, "toolchain_unavailable_platforms": ["win32"]}) == X_VM
    assert decide_x({"startup_gate_passed": None, "package_budget_passed": True}) == X_UNDECIDED
    print("self-test ok")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="T-1847 / ADR-0E 执行形态选型实测（可复跑）")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="输出 JSON 路径")
    ap.add_argument("--clang", default=None, help="显式指定 clang 路径（最高优先级）")
    ap.add_argument("--native-samples", type=int, default=30, help="原生 hello 冷启动样本数（默认 30）")
    ap.add_argument("--native-warmup", type=int, default=3, help="原生 hello 预热次数（默认 3）")
    ap.add_argument("--src-samples", type=int, default=5, help="src 基线样本数（默认 5）")
    ap.add_argument("--src-warmup", type=int, default=1, help="src 基线预热次数（默认 1）")
    ap.add_argument("--timeout", type=int, default=600, help="单次编译/src 运行超时秒数（默认 600）")
    ap.add_argument("--skip-src", action="store_true", help="跳过 src 基线（门槛记未测）")
    ap.add_argument("--no-write", action="store_true", help="只打印，不写文件")
    ap.add_argument("--self-test", action="store_true", help="只跑脚本内部规则自检")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()
    if args.native_samples < 1:
        print("--native-samples 必须 >= 1", file=sys.stderr)
        return 2

    report = run_bench(args)
    if not args.no_write:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[0E] 已写入 {out}")
    print_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
