#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2B（T-1855）测试：X 原生 runner 核心、内建分派、双路径对拍、启动开销报告。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import bench_2b as bench  # noqa: E402
from src.indep import native_runner as nr  # noqa: E402

BENCH_REPORT = REPO / "reports" / "light_indep" / "2b_bench.json"

# 与 ADR-2A 共用用例集相同的 id/源码/期望（2A 未合入时本文件本地定义，语义不变）
CORE_CASES = [
    {
        "id": "hello",
        "source": '印("你好，世界")\n',
        "expected": "你好，世界\n",
    },
    {
        "id": "functions_loops",
        "source": (
            "段落 求和 接收 数：\n"
            "    设 总 为 0\n"
            "    设 i 为 0\n"
            "    当 i 小于 长度(数)：\n"
            "        设 总 为 总 + 数[i]\n"
            "        设 i 为 i + 1\n"
            "    返回 总\n"
            "\n"
            "打印(求和([1, 2, 3, 4]))\n"
        ),
        "expected": "10\n",
    },
    {
        "id": "strings_unicode",
        "source": (
            '打印("你好，" + "世界")\n'
            '打印("abc" + "def")\n'
            '打印("你好" == "你好")\n'
        ),
        "expected": "你好，世界\nabcdef\n真\n",
    },
    {
        "id": "lists_dicts",
        "source": (
            "设 列表 为 [10, 20, 30]\n"
            "打印(长度(列表))\n"
            "打印(列表[1])\n"
            '设 字典 为 {"甲": 1, "乙": "二"}\n'
            "打印(长度(字典))\n"
            '打印(字典["甲"])\n'
            '打印(字典["乙"])\n'
        ),
        "expected": "3\n20\n2\n1\n二\n",
    },
]


def _make_shim_dir(tmp_path: Path):
    shim = tmp_path / "shims"
    shim.mkdir()
    log = tmp_path / "shim_hits.log"
    for name in ("python", "python3", "py"):
        p = shim / name
        p.write_text(
            "#!/bin/sh\n"
            'log="${LIGHT_SHIM_LOG:-/tmp/light_shim.log}"\n'
            'printf "%s %s\\n" "$0" "$*" >> "$log"\n'
            "exit 97\n",
            encoding="utf-8", newline="\n",
        )
        os.chmod(p, 0o755)
    return shim, log


def test_builtin_dispatch_and_core_feature_symbols_exist():
    runtime = (REPO / "src" / "llvm" / "runtime_typed.c").read_text(
        encoding="utf-8", errors="replace")
    for name, info in nr.BUILTIN_DISPATCH.items():
        assert info["runtime_symbols"], f"{name} 缺少 runtime 符号"
        for sym in info["runtime_symbols"]:
            assert sym in runtime, f"内建 {name} 的 runtime 符号 {sym} 不存在"
        assert info["category"]
    for feature, info in nr.CORE_FEATURES.items():
        assert info["entry"]
        for sym in info["runtime_symbols"]:
            assert sym in runtime, f"核心特性 {feature} 的符号 {sym} 不存在"
    assert "hello" in nr.CORE_FEATURES and "loops" in nr.CORE_FEATURES
    assert "lists" in nr.CORE_FEATURES and "dicts" in nr.CORE_FEATURES
    # 内建分派表不得包含 Python 运行时调用
    flat = json.dumps(nr.BUILTIN_DISPATCH, ensure_ascii=False).lower()
    assert "python" not in flat


def test_x_entry_version_and_compile_command(tmp_path):
    r = subprocess.run([sys.executable, "-m", "src.indep.native_runner", "--version"],
                       cwd=str(REPO), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0
    assert "ADR-2B" in r.stdout and "llvm-typed" in r.stdout
    src = tmp_path / "hello.light"
    src.write_text('印("你好，世界")\n', encoding="utf-8", newline="\n")
    out = tmp_path / "hello_bin"
    r2 = subprocess.run([sys.executable, "-m", "src.indep.native_runner", "compile",
                         str(src), "-o", str(out)],
                        cwd=str(REPO), capture_output=True, text=True, timeout=300)
    assert r2.returncode == 0, r2.stderr
    assert out.is_file()
    run = subprocess.run([str(out)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0
    assert run.stdout.replace("\r\n", "\n") == "你好，世界\n"


def test_x_run_entry_clean_path_zero_python_shim_hits(tmp_path):
    """PATH 仅含记录型 Python shim（无 python/clang 可解析）：X 入口 run hello shim 0 命中。"""
    shim, log = _make_shim_dir(tmp_path)
    source = tmp_path / "hello.light"
    source.write_text('印("你好，世界")\n', encoding="utf-8", newline="\n")
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "PATH": str(shim),
        "TMPDIR": str(tmp_path),
        "LC_ALL": "C",
        "LIGHT_SHIM_LOG": str(log),
    }
    r = subprocess.run([sys.executable, "-m", "src.indep.native_runner",
                        "run", str(source)],
                       cwd=str(REPO), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300)
    assert r.returncode == 0, f"stdout={r.stdout!r} stderr={r.stderr!r}"
    assert r.stdout.replace("\r\n", "\n") == "你好，世界\n"
    hits = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    assert hits == [], f"默认路径出现 Python 子进程命中: {hits}"
    # 干净 PATH 下 python/clang 不可解析（仅 shim 伪 python）
    import shutil
    assert shutil.which("clang", path=str(shim)) is None


@pytest.mark.parametrize("case", CORE_CASES, ids=[c["id"] for c in CORE_CASES])
def test_x_native_runner_matches_src(case, tmp_path):
    src_file = tmp_path / f"{case['id']}.light"
    src_file.write_text(case["source"], encoding="utf-8", newline="\n")
    r_src = subprocess.run(
        [sys.executable, str(REPO / "cli" / "light.py"), "run", "--backend", "src",
         str(src_file)],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300)
    assert r_src.returncode == 0, r_src.stderr
    assert r_src.stdout.replace("\r\n", "\n") == case["expected"]
    res = nr.run_native_file(src_file, capture=True)
    assert res["schema"] == "light.indep.native_runner/v1"
    assert res["backend"] == "llvm-typed"
    assert res["rc"] == r_src.returncode
    assert res["stdout"] == case["expected"]
    assert res["stdout"] == r_src.stdout.replace("\r\n", "\n")
    assert res["temp_dir"] is None  # 默认临时目录已清理


def test_x_native_exit_code_and_argv_passthrough(tmp_path):
    src_file = tmp_path / "exit3.light"
    src_file.write_text('打印("前")\n退出(3)\n', encoding="utf-8", newline="\n")
    res = nr.run_native_file(src_file, argv=[], capture=True)
    assert res["rc"] == 3
    assert res["stdout"] == "前\n"
    # CLI 入口透传退出码 3
    r = subprocess.run([sys.executable, "-m", "src.indep.native_runner",
                        "run", str(src_file)],
                       cwd=str(REPO), capture_output=True, text=True, timeout=300)
    assert r.returncode == 3
    assert r.stdout.replace("\r\n", "\n") == "前\n"


def test_stdlib_dir_invalid_falls_back_without_error(tmp_path):
    src_file = tmp_path / "hello.light"
    src_file.write_text('印("你好，世界")\n', encoding="utf-8", newline="\n")
    res = nr.run_native_file(src_file, stdlib_dir=str(tmp_path / "not_a_dir"),
                             capture=True)
    assert res["rc"] == 0
    assert res["stdout"] == "你好，世界\n"
    assert res["stdlib_dir"] is None


def test_compiled_product_runs_without_python_env(tmp_path):
    src_file = tmp_path / "hello.light"
    src_file.write_text('印("你好，世界")\n', encoding="utf-8", newline="\n")
    res = nr.run_native_file(src_file, capture=True, preserve_temp=True)
    assert res["rc"] == 0
    exe = Path(res["temp_dir"]) / ("hello" + (".exe" if sys.platform == "win32" else ""))
    assert exe.is_file()
    r = subprocess.run([str(exe)], env={"PATH": "", "HOME": str(tmp_path)},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0
    assert r.stdout.replace("\r\n", "\n") == "你好，世界\n"
    import shutil
    shutil.rmtree(res["temp_dir"], ignore_errors=True)


def test_bench_report_matches_gate_and_raw_samples():
    assert BENCH_REPORT.is_file(), f"缺少 {BENCH_REPORT}（先运行 bench_2b）"
    rep = json.loads(BENCH_REPORT.read_text(encoding="utf-8"))
    assert rep["schema"] == "light.indep.2b_bench/v1"
    assert rep["passed"] is True
    assert rep["platform"] == "macos"
    host = rep["platforms"][rep["platform"]]
    assert host["status"] == "measured"
    native = host["native"]
    src = host["src"]
    assert native["backend"] == "llvm-typed"
    assert native["n"] >= 10 and len(native["samples_ms"]) == native["n"]
    assert src["n"] >= 3 and len(src["samples_ms"]) == src["n"]
    assert host["expected_stdout"] == "你好，世界\n"

    # 从原始样本复算 P50/P95/mean，与报告一致
    nsum = bench.summarize(native["samples_ms"])
    ssum = bench.summarize(src["samples_ms"])
    for key in ("min_ms", "p50_ms", "p95_ms", "max_ms", "mean_ms"):
        assert native[key] == nsum[key], f"native {key} 复算不一致"
        assert src[key] == ssum[key], f"src {key} 复算不一致"
    gate = bench.decide_gate(native, src)
    assert host["gate"] == gate
    assert gate["passed"] is True
    assert native["p95_ms"] <= 1.2 * src["p95_ms"]
    assert native["p50_ms"] <= 50.0 and native["p95_ms"] <= 500.0
    assert native["exe_bytes"] <= 1024 * 1024
    assert native["compile_seconds"] > 0

    # 缺失平台标未验证，不伪造
    for key in ("windows", "linux"):
        assert rep["platforms"][key]["status"] == "未验证"
    assert any("未测" in u or "未验证" in u for u in rep["unverified"])


def test_bench_self_test_and_slow_rerun_red():
    r = subprocess.run([sys.executable, "-m", "src.indep.bench_2b", "--self-test"],
                       cwd=str(REPO), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout
    # 反跑：改慢超过阈值即判红
    slow = bench.decide_gate({"p50_ms": 1.0, "p95_ms": 1000.0},
                             {"p50_ms": 100.0, "p95_ms": 100.0})
    assert slow["passed"] is False
    assert slow["relative_pass"] is False
