#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-0A（T-1843）契约冻结：CLI 可观察行为快照 + 共享验收门禁工具。

功能：
  1. `snapshot`：采集当前可观察契约（子命令、中文别名、--backend 取值/默认、--stdlib-dir、
     L4 开关现状、诊断码、退出码/探针、启动门槛基线）。
  2. `check`：把当前契约与冻结基线逐项比对并跑 hello/IO/JSON/模块导入验收探针；
     任何偏离或探针不绿 → 退出码 1。
  3. `install-shims`：生成客户机镜像 Python 命中即失败 PATH 垫片（薄包装 python_shim.py）。
  4. `validate-client-image --path <目录或路径列表>`：校验客户机镜像无 python/python3/py/clang。
  5. `measure-startup`：测 hello 冷启动 P95（用于刷新基线，写入 test_baseline_snapshot.json）。
  6. `check-startup-gate --platform macos --value-ms <ms>`：按「≤1.2× 同机同平台 src 基线」判绿/红。

基线数据在 tools/ci/test_baseline_snapshot.json（含 lightharness/lightplugin 测试基线与
startup_gate 分平台基线；未实测平台标「未验证」）。

用法：
    python tools/ci/contract_freeze.py snapshot
    python tools/ci/contract_freeze.py check [--probes hello,json,io,module,parse_error,missing_file]
    python tools/ci/contract_freeze.py validate-client-image --path /tmp/clean_bin
    python tools/ci/contract_freeze.py check-startup-gate --platform macos --value-ms 5000
"""
from __future__ import annotations

import argparse
import ast
import collections
import datetime
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCHEMA = "light.contract_freeze/v1"
SNAPSHOT_REL = "tools/ci/test_baseline_snapshot.json"

# 冻结基线（2027-01-01，light main 31ef3b7b）
CONTRACT_BASELINE = {
    "entry_points": {"light": "cli.light:main", "lightc": "cli.lightc:main"},
    "subcommands": [
        "run", "harness", "compile", "ast", "tokens", "symbols", "patch", "spec",
        "check", "type-check", "init", "pkg", "ai", "test", "fmt", "doc", "profile",
        "install", "publish", "repl", "tutorial", "py2light", "lsp", "feedback",
    ],
    "aliases": {"运行": "run", "检查": "check", "编译": "compile", "测试": "test", "格式化": "fmt"},
    "run_backend_choices": ["antlr", "src", "native", "llvm-typed"],
    "run_backend_default": "src",
    "compile_backend_choices": ["antlr", "src", "native", "llvm-typed"],
    "compile_backend_default": "src",
    "stdlib_dir_option_commands": ["run"],
    "l4_switch": {
        "cli_flags_present": [],
        "default_behavior": "src 后端默认内联执行 引 Python 等 L4 块（无独立开关）；阶段 3 前维持现行为，阶段 2 默认切换不叠加警告",
        "code_locations": ["src/light_parser_v3.py（L4 块解析/内联）", "cli/light.py::_run_src（src 后端解释执行）"],
    },
    "diagnostics": {"L_codes": 57, "L_families": {"L1": 8, "L2": 3, "L3": 4, "L4": 6, "L5": 36},
                    "D_codes": 22, "fallback": "L4003"},
    "exit_codes": {"run_hello": 0, "run_json": 0, "run_io": 0, "run_module": 0,
                   "run_parse_error": 1, "run_missing_file": 1, "compile_parse_error": 1,
                   "unknown_subcommand": 2},
    "probe_markers": {"hello": "hello", "json": "[]", "io": "MVP_IO_OK", "module": "MVP_MODULE_OK"},
}

FORBIDDEN_CLIENT_BINARIES = ("python", "python3", "py", "python.exe", "python3.exe", "py.exe",
                             "clang", "clang++", "clang.exe", "clang++.exe")


def _root(default: str | None = None) -> Path:
    if default:
        return Path(default).resolve()
    return Path(__file__).resolve().parents[2]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _parse_pyproject_entry_points(root: Path) -> dict:
    text = _read(root / "pyproject.toml")
    m = re.search(r"\[project\.scripts\](.*?)(?:\n\[|\Z)", text, re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            mm = re.match(r'\s*([\w.-]+)\s*=\s*"([^"]+)"', line)
            if mm:
                out[mm.group(1)] = mm.group(2)
    return out


def _parse_aliases(cli_text: str) -> dict:
    m = re.search(r"中文子命令别名\s*=\s*(\{.*?\})", cli_text, re.S)
    if not m:
        return {}
    try:
        return ast.literal_eval(m.group(1))
    except Exception:
        return {}


def _backend_of(cli_text: str, var: str) -> tuple[list, str]:
    m = re.search(
        rf"{var}\.add_argument\(\s*'--backend'\s*,\s*choices=\[([^\]]*)\]\s*,\s*default='([^']+)'",
        cli_text, re.S)
    if not m:
        return [], ""
    choices = [c.strip().strip("'\"") for c in m.group(1).split(",") if c.strip()]
    return choices, m.group(2)


def _top_subcommands(root: Path) -> list:
    r = subprocess.run([sys.executable, "-m", "cli.light", "--help"], cwd=str(root),
                       capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    m = re.search(r"\{([^{}]+)\}\s+\.\.\.", out)
    if not m:
        return []
    return [x.strip() for x in m.group(1).split(",") if x.strip()]


def _diagnostics(root: Path) -> dict:
    src = str(root / "src")
    added = False
    if src not in sys.path:
        sys.path.insert(0, src)
        added = True
    try:
        from diagnostics import DIAGNOSTICS  # type: ignore
        import ai_pyisms  # type: ignore
        l_codes = sorted(DIAGNOSTICS)
        fam = collections.Counter(c[:2] for c in l_codes)
        d_codes = list(getattr(ai_pyisms, "PYISM_CODES", []))
        return {
            "L_codes": len(l_codes),
            "L_families": {k: fam[k] for k in sorted(fam)},
            "D_codes": len(d_codes),
            "fallback": "L4003",
        }
    finally:
        if added and sys.path and sys.path[0] == src:
            sys.path.pop(0)


def observe_surface(root: Path) -> dict:
    cli_text = _read(root / "cli" / "light.py")
    run_choices, run_default = _backend_of(cli_text, "run_p")
    comp_choices, comp_default = _backend_of(cli_text, "comp_p")
    flags = [f for f in ("--enable-l4", "--warn-l4") if f in cli_text]
    # --stdlib-dir 只挂在 run 子命令
    stdlib_opt = []
    if re.search(r"run_p\.add_argument\(\s*'--stdlib-dir'", cli_text, re.S):
        stdlib_opt.append("run")
    return {
        "entry_points": _parse_pyproject_entry_points(root),
        "subcommands": _top_subcommands(root),
        "aliases": _parse_aliases(cli_text),
        "run_backend_choices": run_choices,
        "run_backend_default": run_default,
        "compile_backend_choices": comp_choices,
        "compile_backend_default": comp_default,
        "stdlib_dir_option_commands": stdlib_opt,
        "l4_switch": {
            "cli_flags_present": flags,
            "default_behavior": CONTRACT_BASELINE["l4_switch"]["default_behavior"],
            "code_locations": CONTRACT_BASELINE["l4_switch"]["code_locations"],
        },
        "diagnostics": _diagnostics(root),
    }


def _run_cli(root: Path, args: list, timeout: float = 240) -> tuple[int, str, str, float]:
    t0 = time.perf_counter()
    r = subprocess.run([sys.executable, "-m", "cli.light", *args], cwd=str(root),
                       capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr, round(time.perf_counter() - t0, 2)


def run_probe(root: Path, name: str, workdir: Path) -> dict:
    """跑单个契约探针；返回 {name, rc, ok, marker, stdout_tail, stderr_tail, seconds}。"""
    root = root.resolve()
    if name == "hello":
        p = workdir / "hello.light"
        p.write_text('输出("hello")\n', encoding="utf-8")
        rc, out, err, sec = _run_cli(root, ["run", str(p), "--backend", "src"])
        exp = 0
        ok = rc == exp and "hello" in out
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    if name == "json":
        p = workdir / "json_probe.light"
        p.write_text('导入 JSON。\n打印(JSON.解析JSON("[]"))。\n', encoding="utf-8")
        rc, out, err, sec = _run_cli(root, ["run", str(p), "--backend", "src"])
        exp = 0
        ok = rc == exp and "[]" in out
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    if name == "io":
        rc, out, err, sec = _run_cli(root, ["run", "examples/mvp/01_file_io.light", "--backend", "src"])
        exp = 0
        ok = rc == exp and "MVP_IO_OK" in out
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    if name == "module":
        rc, out, err, sec = _run_cli(root, ["run", "examples/mvp/05_pkg_module.light", "--backend", "src"])
        exp = 0
        ok = rc == exp and "MVP_MODULE_OK" in out
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    if name == "parse_error":
        p = workdir / "bad.light"
        p.write_text("def f():\n    pass\n", encoding="utf-8")
        rc, out, err, sec = _run_cli(root, ["run", str(p)])
        exp = 1
        ok = rc == exp and ("语法错误" in err or "解析错误" in err)
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    if name == "missing_file":
        rc, out, err, sec = _run_cli(root, ["run", str(workdir / "不存在_探针.light")])
        exp = 1
        ok = rc == exp and "文件不存在" in err
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    if name == "compile_parse_error":
        p = workdir / "bad2.light"
        p.write_text("def f():\n    pass\n", encoding="utf-8")
        rc, out, err, sec = _run_cli(root, ["compile", str(p)])
        exp = 1
        ok = rc == exp and ("语法错误" in err or "解析错误" in err)
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    if name == "unknown_subcommand":
        rc, out, err, sec = _run_cli(root, ["不存在的子命令"])
        exp = 2
        ok = rc == exp
        return {"name": name, "rc": rc, "expected_rc": exp, "ok": ok, "seconds": sec,
                "stdout_tail": out[-200:], "stderr_tail": err[-200:]}
    raise ValueError(f"未知探针: {name}")


def _compare_surface(observed: dict, baseline: dict) -> list[str]:
    diffs = []
    for key in ("entry_points", "subcommands", "aliases", "run_backend_choices", "run_backend_default",
                "compile_backend_choices", "compile_backend_default", "stdlib_dir_option_commands"):
        if observed.get(key) != baseline.get(key):
            diffs.append(f"{key} 偏离冻结基线: 当前={observed.get(key)!r} 基线={baseline.get(key)!r}")
    if observed.get("diagnostics") != baseline.get("diagnostics"):
        diffs.append(f"diagnostics 偏离冻结基线: 当前={observed.get('diagnostics')!r} 基线={baseline.get('diagnostics')!r}")
    if observed.get("l4_switch", {}).get("cli_flags_present") != baseline["l4_switch"]["cli_flags_present"]:
        diffs.append(f"l4 开关现状偏离: 当前={observed['l4_switch'].get('cli_flags_present')} 基线={baseline['l4_switch']['cli_flags_present']}")
    return diffs


def check_contract(root: Path, probes: list[str]) -> dict:
    root = root.resolve()
    observed = observe_surface(root)
    diffs = _compare_surface(observed, CONTRACT_BASELINE)
    results = []
    with tempfile.TemporaryDirectory(prefix="light_contract_") as td:
        wd = Path(td)
        for p in probes:
            results.append(run_probe(root, p, wd))
    probe_ok = all(r["ok"] for r in results)
    return {
        "schema": SCHEMA,
        "ok": (not diffs) and probe_ok,
        "surface_ok": not diffs,
        "violations": diffs,
        "probes": results,
        "observed": observed,
    }


# ─────────────────────────── 客户机镜像 / 启动门槛 ───────────────────────────

def validate_client_image(path_entries: list[str]) -> dict:
    """校验目录/路径列表里没有 python/python3/py/clang 等禁用可执行文件。"""
    violations = []
    scanned_dirs = []
    for entry in path_entries:
        p = Path(entry)
        if not p.is_dir():
            violations.append(f"路径不存在或不是目录: {entry}")
            continue
        scanned_dirs.append(str(p.resolve()))
        for name in FORBIDDEN_CLIENT_BINARIES:
            cand = p / name
            if cand.exists():
                violations.append(f"发现禁用可执行文件: {cand}")
            # Windows: 也检查带 PATHEXT 的 .cmd/.bat
            for ext in (".cmd", ".bat", ".exe"):
                cand2 = p / (name + ext)
                if cand2.exists() and str(cand2) not in violations:
                    violations.append(f"发现禁用可执行文件: {cand2}")
    return {
        "schema": SCHEMA,
        "ok": not violations,
        "scanned_dirs": scanned_dirs,
        "forbidden": list(FORBIDDEN_CLIENT_BINARIES),
        "violations": violations,
        "note": "客户机镜像定义：PATH 无 python/python3/py、无 clang、无可导入 PyPI 包；"
                "本检查覆盖可执行文件面，真实镜像另需 `python3 -c \"import requests\"` 必须失败。",
    }


def nearest_rank(values: list[float], pct: float) -> float:
    vals = sorted(values)
    if not vals:
        return 0.0
    import math
    idx = max(0, min(len(vals) - 1, math.ceil(pct / 100.0 * len(vals)) - 1))
    return vals[idx]


def measure_hello_startup(root: Path, samples: int = 12, backend: str = "src") -> dict:
    root = root.resolve()
    with tempfile.TemporaryDirectory(prefix="light_startup_") as td:
        hello = Path(td) / "hello.light"
        hello.write_text('输出("hello")\n', encoding="utf-8")
        times_ms = []
        for _ in range(samples):
            t0 = time.perf_counter()
            r = subprocess.run([sys.executable, "-m", "cli.light", "run", str(hello), "--backend", backend],
                               cwd=str(root), capture_output=True, text=True, timeout=240)
            ms = (time.perf_counter() - t0) * 1000.0
            if r.returncode != 0 or "hello" not in r.stdout:
                raise RuntimeError(f"hello 启动测量失败 rc={r.returncode} stderr={r.stderr[:200]}")
            times_ms.append(round(ms, 1))
    return {
        "schema": SCHEMA,
        "backend": backend,
        "samples": samples,
        "times_ms": times_ms,
        "p50_ms": round(statistics.median(times_ms), 1),
        "p95_ms": round(nearest_rank(times_ms, 95), 1),
        "min_ms": round(min(times_ms), 1),
        "max_ms": round(max(times_ms), 1),
        "platform": {"system": platform.system(), "release": platform.release(),
                     "machine": platform.machine(), "python": platform.python_version()},
        "measured_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def check_startup_gate(snapshot_path: Path, platform_key: str, value_ms: float) -> dict:
    snap = json.loads(_read(snapshot_path))
    gate = snap.get("startup_gate", {})
    plat = gate.get("platforms", {}).get(platform_key)
    if not plat:
        return {"ok": False, "reason": f"platform '{platform_key}' 无基线记录"}
    if plat.get("status") != "measured":
        return {"ok": False, "reason": f"platform '{platform_key}' 状态={plat.get('status')}（未验证平台不能宣称达标）"}
    threshold = gate.get("threshold_factor", 1.2) * plat["src_hello_cold_p95_ms"]
    return {
        "ok": value_ms <= threshold + 1e-9,
        "platform": platform_key,
        "value_ms": value_ms,
        "threshold_ms": round(threshold, 1),
        "src_p95_ms": plat["src_hello_cold_p95_ms"],
        "reason": ("达标：≤1.2× src 同机同平台 P95" if value_ms <= threshold + 1e-9
                   else f"超标：{value_ms}ms > 阈值 {threshold:.1f}ms"),
    }


def snapshot_report(root: Path, with_startup: bool, samples: int) -> dict:
    root = root.resolve()
    obs = observe_surface(root)
    out = {"schema": SCHEMA, "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
           "observed": obs, "baseline": CONTRACT_BASELINE,
           "surface_matches_baseline": not _compare_surface(obs, CONTRACT_BASELINE)}
    if with_startup:
        out["startup_measurement"] = measure_hello_startup(root, samples=samples)
    snap_path = root / SNAPSHOT_REL
    if snap_path.is_file():
        try:
            snap = json.loads(_read(snap_path))
            out["startup_gate"] = snap.get("startup_gate")
        except Exception:
            pass
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ADR-0A 契约冻结与共享验收门禁")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("snapshot", help="打印当前契约快照")
    p_snap.add_argument("--root", default=None)
    p_snap.add_argument("--measure-startup", action="store_true", help="实测 hello 冷启动 P95")
    p_snap.add_argument("--samples", type=int, default=12)

    p_chk = sub.add_parser("check", help="比对冻结契约并跑验收探针")
    p_chk.add_argument("--root", default=None)
    p_chk.add_argument("--probes", default="hello,json,io,module,parse_error,missing_file,compile_parse_error,unknown_subcommand")
    p_chk.add_argument("--json", dest="json_out", default=None)

    p_shim = sub.add_parser("install-shims", help="生成客户机镜像 Python shim")
    p_shim.add_argument("--dir", required=True)
    p_shim.add_argument("--log", default=None)

    p_img = sub.add_parser("validate-client-image", help="校验 PATH 目录无 python/clang")
    p_img.add_argument("--path", action="append", required=True, help="PATH 目录（可重复或冒号分隔）")

    p_ms = sub.add_parser("measure-startup", help="测 hello 冷启动 P95")
    p_ms.add_argument("--root", default=None)
    p_ms.add_argument("--samples", type=int, default=12)

    p_gate = sub.add_parser("check-startup-gate", help="按 1.2× 基线门槛判定")
    p_gate.add_argument("--root", default=None)
    p_gate.add_argument("--platform", required=True, choices=["macos", "linux", "windows"])
    p_gate.add_argument("--value-ms", type=float, required=True)

    args = ap.parse_args(argv)
    root = _root(getattr(args, "root", None)) if args.cmd != "install-shims" else _root(None)

    if args.cmd == "snapshot":
        print(json.dumps(snapshot_report(root, args.measure_startup, args.samples), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "check":
        probes = [p.strip() for p in args.probes.split(",") if p.strip()]
        res = check_contract(root, probes)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[contract_freeze] ok={res['ok']} surface_ok={res['surface_ok']} probes_ok={all(p['ok'] for p in res['probes'])}")
        for p in res["probes"]:
            print(f"[contract_freeze]   probe {p['name']:<22} rc={p['rc']} ok={p['ok']} {p['seconds']}s")
        for v in res["violations"]:
            print("[contract_freeze]   VIOLATION: " + v)
        return 0 if res["ok"] else 1
    if args.cmd == "install-shims":
        script = root / "tools" / "ci" / "python_shim.py"
        cmd = [sys.executable, str(script), "install", "--dir", args.dir]
        if args.log:
            cmd += ["--log", args.log]
        return subprocess.run(cmd, cwd=str(root)).returncode
    if args.cmd == "validate-client-image":
        entries = []
        for x in args.path:
            entries.extend([s for s in x.split(os.pathsep) if s])
        res = validate_client_image(entries)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    if args.cmd == "measure-startup":
        res = measure_hello_startup(root, samples=args.samples)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "check-startup-gate":
        res = check_startup_gate(root / SNAPSHOT_REL, args.platform, args.value_ms)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
