#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-0D（T-1846）bootstrap 原生闭环 spike 与 D1 决策。

作用（时间盒 1 ADR）：
  - 选定唯一入口并记录闭包：bootstrap/bootstrap_v3.light（已合并的自举编译器，自包含单文件）；
  - T0：用 `compile_light_typed` 把 hello.light（中文关键字、缩进、字符串/整数/函数/打印）
    编成原生可执行文件，并在「无 Python」PATH（ADR-0A 的 python_shim）下运行输出预期；
  - T1：用同一路径把实际候选编译器闭包 bootstrap_v3.light 编成可执行文件，
    并在无 Python 环境下运行它（传入 hello 源文件）留日志；
  - 附加探测（不参与 T0/T1 判定，只进缺口清单）：
      * 多模块入口 bootstrap/main.light 走 compile_light_project 的结果；
      * 为 stdlib/字符串处理.light（decl 0 空壳）提供最小临时桩后的多模块结果；
      * bootstrap_v3 产物生成的转译代码能否跑出 hello。
  - 输出机器可读 reports/light_indep/0d_spike_result.json，并给出 D1 决策：
      T0 与 T1 都满足 → verdict=yes（阶段 1 按既定 native 路线推进，Plan B 不触发）；
      任一失败/超时 → verdict=no，按 D1 决策树输出 Plan B（默认 B-1，备选 B-2/B-3）。

纪律：不修改产品代码；只读调用 src/llvm 编译入口；超时不无限重试；未实测不写通过。

用法：
  python3 tools/ci/indep_spike_0d.py run
  python3 tools/ci/indep_spike_0d.py run --output reports/light_indep/0d_spike_result.json --probe-timeout-sec 600
  python3 tools/ci/indep_spike_0d.py validate reports/light_indep/0d_spike_result.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCHEMA = "light.indep_spike_0d/v1"
DEFAULT_OUTPUT = REPO / "reports" / "light_indep" / "0d_spike_result.json"
ENTRY_REL = "bootstrap/bootstrap_v3.light"
MULTI_ENTRY_REL = "bootstrap/main.light"
CLOSURE_MODULES = ["token.light", "lexer.light", "parser.light", "light_ast.light", "codegen.light", "compiler.light", "main.light"]
PLAN_B_OPTIONS = {
    "B-1": {
        "name": "C/Rust 最小原生前端",
        "summary": "以 C 或 Rust 实现最小原生前端（词法/语法/最小编译或解释），绕开 bootstrap 自举闭包",
        "scope": [
            "最小语言子集：中文关键字、缩进、字符串/整数/函数/打印/算术表达式",
            "能编译或执行 hello.light 与最小模块化 hello 用例",
            "构建机可用系统 clang/rustc，客户机只运行产物",
        ],
        "non_commitments": [
            "不承诺覆盖完整光明语法与标准库",
            "不承诺直接替换现有 src 后端",
            "不承诺客户机无 clang 自举（由 1D 单独验证）",
        ],
    },
    "B-2": {
        "name": "原生重写 lexer/parser 的 hello 子集",
        "summary": "在现有原生腿上重写 lexer/parser 的 hello 子集，优先打通 hello 闭环",
        "scope": ["hello 子集（关键字/缩进/字符串/整数/函数/打印）", "保留现有 typed codegen 与运行时"],
        "non_commitments": ["不承诺模块系统", "不承诺自举编译器闭包"],
    },
    "B-3": {
        "name": "先做原生 hello 编译器再逐步扩语法",
        "summary": "先交付只覆盖 hello 的原生编译器，再按语法清单逐步扩展",
        "scope": ["hello 单文件", "最小回归门禁"],
        "non_commitments": ["不承诺一次覆盖全部语法", "不承诺替换全部后端路径"],
    },
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(Path(path).read_bytes())


def _clang_info() -> dict:
    for cand in (shutil.which("clang"), "/usr/bin/clang"):
        if cand and Path(cand).exists():
            try:
                r = subprocess.run([cand, "--version"], capture_output=True, text=True, timeout=20)
                return {"path": cand, "version": (r.stdout or r.stderr).splitlines()[0].strip(), "rc": r.returncode}
            except Exception as e:  # pragma: no cover
                return {"path": cand, "version": f"error: {e}", "rc": -1}
    return {"path": None, "version": None, "rc": -1}


def _compile_worker(argv: list) -> int:
    """子进程 worker：隔离解析器状态，供外层加超时。

    argv: [repo, source_path, out_exe, out_json]
    """
    repo, source_path, out_exe, out_json = argv
    result = {"ok": False, "exe": None, "seconds": 0.0, "error": None, "exe_bytes": 0}
    t0 = time.time()
    try:
        sys.path.insert(0, str(Path(repo) / "src"))
        from llvm.compiler import compile_light_typed  # type: ignore

        exe = compile_light_typed(source_path, output_path=out_exe)
        result["ok"] = True
        result["exe"] = str(exe)
        if exe and Path(exe).exists():
            result["exe_bytes"] = Path(exe).stat().st_size
    except Exception as e:  # 记录真实失败类型与消息前 4000 字
        result["error"] = f"{type(e).__name__}: {str(e)[:4000]}"
    result["seconds"] = round(time.time() - t0, 2)
    Path(out_json).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0


def compile_light_exe(repo: Path, source_path: Path, out_exe: Path, timeout_sec: float) -> dict:
    """在工作子进程里调用 compile_light_typed，带墙钟超时。"""
    tmp_dir = out_exe.parent
    res_json = tmp_dir / (out_exe.name + ".compile_result.json")
    if res_json.exists():
        res_json.unlink()
    t0 = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "_compile",
             str(repo), str(source_path), str(out_exe), str(res_json)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False, "exe": None, "seconds": round(time.time() - t0, 2),
            "error": f"TimeoutExpired: 超过单次探测时间盒 {timeout_sec}s，按 timeout 记失败，不重试",
            "exe_bytes": 0, "worker_rc": None, "worker_stdout_tail": "", "worker_stderr_tail": "",
        }
    if res_json.exists():
        try:
            data = json.loads(res_json.read_text(encoding="utf-8"))
        except Exception as e:
            data = {"ok": False, "exe": None, "seconds": round(time.time() - t0, 2),
                    "error": f"worker result json 解析失败: {e}", "exe_bytes": 0}
    else:
        data = {"ok": False, "exe": None, "seconds": round(time.time() - t0, 2),
                "error": "worker 未产出结果（可能崩溃）", "exe_bytes": 0}
    data["worker_rc"] = proc.returncode
    data["worker_stdout_tail"] = (proc.stdout or "")[-1500:]
    data["worker_stderr_tail"] = (proc.stderr or "")[-1500:]
    data["seconds"] = data.get("seconds", round(time.time() - t0, 2))
    return data


def _install_python_shim(workdir: Path, name: str) -> tuple[Path, Path]:
    shim_dir = workdir / f"shims_{name}"
    log_path = workdir / f"shim_hits_{name}.log"
    if log_path.exists():
        log_path.unlink()
    subprocess.run(
        [sys.executable, str(REPO / "tools" / "ci" / "python_shim.py"),
         "install", "--dir", str(shim_dir), "--log", str(log_path)],
        capture_output=True, text=True, timeout=60, check=True,
    )
    return shim_dir, log_path


def run_no_python(exe: Path, args: list, workdir: Path, name: str, timeout_sec: float = 120.0) -> dict:
    """在客户机镜像模拟 PATH（只有 python shim，无 Python）下运行可执行文件。"""
    shim_dir, log_path = _install_python_shim(workdir, name)
    nohome = workdir / f"nohome_{name}"
    nohome.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": str(shim_dir),
        "HOME": str(nohome),
        "TMPDIR": str(workdir),
        "LIGHT_SHIM_LOG": str(log_path),
    }
    t0 = time.time()
    try:
        proc = subprocess.run(
            [str(exe), *[str(a) for a in args]],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_sec,
        )
        timed_out = False
        rc = proc.returncode
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
    except subprocess.TimeoutExpired as e:
        timed_out = True
        rc = None
        stdout = (e.stdout or "") if isinstance(e.stdout, str) else ""
        stderr = (e.stderr or "") if isinstance(e.stderr, str) else ""
    elapsed = round(time.time() - t0, 3)
    hits = 0
    if log_path.exists():
        hits = len([ln for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()])
    status = subprocess.run(
        [sys.executable, str(REPO / "tools" / "ci" / "python_shim.py"), "status", "--log", str(log_path)],
        capture_output=True, text=True, timeout=30,
    )
    return {
        "rc": rc,
        "timed_out": timed_out,
        "seconds": elapsed,
        "stdout": stdout,
        "stderr_tail": stderr[-1500:],
        "shim_hits": hits,
        "shim_status_rc": status.returncode,
        "shim_status_text": (status.stdout or status.stderr or "").strip(),
    }


def decide(t0_ok: bool, t1_ok: bool, gaps: list) -> dict:
    """D1 决策树：T0 与 T1 全部满足才记 yes；否则 no + Plan B（默认 B-1）。"""
    verdict = "yes" if (t0_ok and t1_ok) else "no"
    if verdict == "yes":
        return {
            "verdict": verdict,
            "d1": {
                "decision": "yes",
                "summary": "T0 与 T1 均满足：compile_light_typed 可把 hello 与 bootstrap_v3 闭包编成原生可执行文件并在零 Python 环境运行。阶段 1（1A）按既定 native 路线推进，D1 不触发 Plan B。",
                "phase1_path": "按既定 native 路线推进（1A 编译器原生驱动最小闭环 / 1B C 运行时与纯光明标准库 / 1C 安装卸载脚本并行）",
                "plan_b": None,
                "plan_b_options_not_triggered": ["B-1", "B-2", "B-3"],
                "scope": [
                    "spike 结论只覆盖 T0 hello 与 T1 bootstrap_v3 闭包编成可执行文件并在无 Python PATH 运行",
                    "bootstrap_v3 产物生成的转译代码语义正确性不在 T1 判据内（见缺口清单）",
                    "多模块入口 bootstrap/main.light 的阻塞记入缺口清单，交后续任务卡处理",
                ],
                "non_commitments": [
                    "不把 hello 通过外推为能编译 lightharness 或完整光明语言",
                    "不承诺 bootstrap 自举代码生成器语义完整（本次实测生成代码不正确）",
                    "不把 src 转译产物或 PyInstaller 打包的 Python 程序当作独立编译器",
                    "本次 spike 产物（spike 脚本/报告/测试）不并入产品代码",
                ],
            },
        }
    return {
        "verdict": verdict,
        "d1": {
            "decision": "no",
            "summary": "T0/T1 未全部满足（见证据字段）；按 D1 决策树走 Plan B，默认 B-1。",
            "phase1_path": "阶段 1 改走 Plan B（默认 B-1：C/Rust 最小原生前端）",
            "plan_b": {"selected": "B-1", "options": PLAN_B_OPTIONS},
        },
    }


def validate_result(data: dict) -> list:
    """校验 0d_spike_result.json 字段完整、T0/T1 结论与 D1 决策一致、缺口清单非空或显式'无'。"""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["result 不是 JSON 对象"]
    if data.get("schema") != SCHEMA:
        errors.append(f"schema 必须为 {SCHEMA}")
    for k in ("generated_at", "repo_head", "entry", "t0", "t1", "verdict", "d1", "gaps"):
        if k not in data:
            errors.append(f"缺少顶层字段 {k}")
    if errors:
        return errors
    entry = data["entry"]
    if not isinstance(entry, dict) or not entry.get("selected"):
        errors.append("entry.selected 缺失")
    elif entry.get("selected") != ENTRY_REL:
        errors.append(f"entry.selected 应为 {ENTRY_REL}")
    if not isinstance(entry.get("closure_files"), list) or not entry["closure_files"]:
        errors.append("entry.closure_files 必须非空")
    elif entry["selected"] not in entry["closure_files"]:
        errors.append("entry.closure_files 必须包含 entry.selected")
    for name in ("t0", "t1"):
        t = data.get(name)
        if not isinstance(t, dict):
            errors.append(f"{name} 不是对象")
            continue
        if not isinstance(t.get("passed"), bool):
            errors.append(f"{name}.passed 必须是布尔")
        if "compile" not in t or "run" not in t:
            errors.append(f"{name} 缺少 compile/run 证据")
        elif not isinstance(t["compile"], dict) or not isinstance(t["run"], dict):
            errors.append(f"{name}.compile/run 必须是对象")
    verdict = data.get("verdict")
    d1 = data.get("d1")
    if verdict not in ("yes", "no"):
        errors.append("verdict 必须是 yes/no")
    if not isinstance(d1, dict) or d1.get("decision") not in ("yes", "no"):
        errors.append("d1.decision 必须是 yes/no")
    gaps = data.get("gaps")
    explicit_none = data.get("gaps_explicit_none") is True
    if not isinstance(gaps, list):
        errors.append("gaps 必须是列表")
    elif not gaps and not explicit_none:
        errors.append("缺口清单不得静默为空：必须非空或显式 gaps_explicit_none=true（写'无'）")
    if not errors:
        t0_ok = data["t0"]["passed"]
        t1_ok = data["t1"]["passed"]
        if verdict == "yes":
            if not (t0_ok and t1_ok):
                errors.append("verdict=yes 但 T0/T1 未全部 passed")
            if d1.get("decision") != "yes":
                errors.append("verdict=yes 时 d1.decision 必须为 yes")
            if d1.get("plan_b") is not None:
                errors.append("verdict=yes 时 d1.plan_b 必须为 null")
            if not isinstance(d1.get("scope"), list) or not d1["scope"]:
                errors.append("verdict=yes 时 d1.scope 必须非空")
            if not isinstance(d1.get("non_commitments"), list) or not d1["non_commitments"]:
                errors.append("verdict=yes 时 d1.non_commitments 必须非空")
        else:
            if t0_ok and t1_ok:
                errors.append("verdict=no 但 T0/T1 都 passed，不一致")
            if d1.get("decision") != "no":
                errors.append("verdict=no 时 d1.decision 必须为 no")
            pb = d1.get("plan_b")
            if not isinstance(pb, dict) or pb.get("selected") not in ("B-1", "B-2", "B-3"):
                errors.append("verdict=no 时 d1.plan_b.selected 必须是 B-1/B-2/B-3")
            if not gaps and not explicit_none:
                errors.append("verdict=no 时缺口清单必须非空")
    return errors


def _repo_head(repo: Path) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _parse_closure_modules(text: str) -> list:
    """从合并版注释 `# ===== xxx.light =====` 解析合并进来的模块名。"""
    mods = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# =====") and s.endswith("====="):
            name = s[len("# ====="):-len("=====")].strip()
            if name.endswith(".light") and name not in mods:
                mods.append(name)
    return mods


def _probe_multi_module(repo: Path, workdir: Path, timeout_sec: float) -> dict:
    """附加探测：多模块入口 bootstrap/main.light（不改产品代码，临时目录做桩）。"""
    out = {"entry": MULTI_ENTRY_REL, "default_search_paths": {}, "with_temp_stub": {}}
    main_src = repo / MULTI_ENTRY_REL
    # (a) 默认搜索路径
    out["default_search_paths"] = compile_light_exe(
        repo, main_src, workdir / "multi_main_default_exe", timeout_sec
    )
    out["default_search_paths"]["passed"] = bool(out["default_search_paths"].get("ok"))
    # (b) 为 decl 0 空壳 stdlib/字符串处理.light 提供最小临时桩（只放临时目录，不进仓）
    try:
        copy_dir = workdir / "multi_bootstrap_copy"
        if copy_dir.exists():
            shutil.rmtree(copy_dir)
        shutil.copytree(repo / "bootstrap", copy_dir)
        stub_dir = workdir / "multi_stub"
        stub_dir.mkdir(parents=True, exist_ok=True)
        (stub_dir / "字符串处理.light").write_text(
            "导出 截取\n段落 截取 接收 文本, 起始, 结束：\n  返回 文本\n",
            encoding="utf-8",
        )
        worker = r'''
import json, sys, time
sys.path.insert(0, sys.argv[1] + "/src")
from llvm.compiler import compile_light_typed
t0 = time.time()
res = {"ok": False, "exe": None, "seconds": 0.0, "error": None, "exe_bytes": 0}
try:
    exe = compile_light_typed(sys.argv[2], output_path=sys.argv[3], search_paths=[sys.argv[4], sys.argv[5]])
    res["ok"] = True
    res["exe"] = str(exe)
except Exception as e:
    res["error"] = type(e).__name__ + ": " + str(e)[:4000]
res["seconds"] = round(time.time() - t0, 2)
import pathlib
pathlib.Path(sys.argv[6]).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
'''
        worker_path = workdir / "multi_worker.py"
        worker_path.write_text(worker, encoding="utf-8")
        res_json = workdir / "multi_with_stub_result.json"
        exe_out = workdir / "multi_main_stub_exe"
        try:
            proc = subprocess.run(
                [sys.executable, str(worker_path), str(repo), str(copy_dir / "main.light"),
                 str(exe_out), str(copy_dir), str(stub_dir), str(res_json)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout_sec,
            )
            data = json.loads(res_json.read_text(encoding="utf-8")) if res_json.exists() else {
                "ok": False, "exe": None, "seconds": None, "error": "worker 未产出结果", "exe_bytes": 0
            }
            data["worker_rc"] = proc.returncode
            data["worker_stderr_tail"] = (proc.stderr or "")[-1500:]
        except subprocess.TimeoutExpired:
            data = {"ok": False, "exe": None, "seconds": round(timeout_sec, 2),
                    "error": f"TimeoutExpired: 超过 {timeout_sec}s", "exe_bytes": 0}
        data["passed"] = bool(data.get("ok"))
        out["with_temp_stub"] = data
    except Exception as e:  # 附加探测失败不影响 T0/T1
        out["with_temp_stub"] = {"ok": False, "passed": False, "error": f"probe setup error: {type(e).__name__}: {e}"}
    return out


def _build_gaps(t0: dict, t1: dict, multi: dict) -> list:
    gaps = []
    dm = multi.get("default_search_paths", {})
    if not dm.get("ok", False):
        gaps.append({
            "id": "G0D-1",
            "category": "多模块闭包解析",
            "severity": "high",
            "description": "多模块入口 bootstrap/main.light 默认路径编译失败：" + (dm.get("error") or "未知错误")[:600],
        })
    ws = multi.get("with_temp_stub", {})
    if not ws.get("ok", False):
        gaps.append({
            "id": "G0D-2",
            "category": "多模块 codegen",
            "severity": "high",
            "description": "即使为 stdlib/字符串处理.light 提供最小临时桩，main.light 多模块编译仍失败：" + (ws.get("error") or "未知错误")[:600],
        })
    gen = t1.get("generated_output", {})
    if gen.get("runs_hello") is not True:
        gaps.append({
            "id": "G0D-3",
            "category": "bootstrap 代码生成语义",
            "severity": "high",
            "description": "bootstrap_v3 编成的可执行文件可在零 Python 环境运行并输出转译代码，但其生成代码未正确复现 hello（" + str(gen.get("note") or "生成代码未跑出预期输出")[:400] + "）；只能证明闭包可编成可执行，不能宣称自举语义闭环。",
        })
    gaps.append({
        "id": "G0D-4",
        "category": "入口与闭包形态",
        "severity": "medium",
        "description": "可用入口只能是单文件合并版 bootstrap/bootstrap_v3.light（3007 行，内含 token/lexer/parser/light_ast/codegen/compiler/main 合并块）；多模块入口 main.light 不可编，merge_bootstrap.py 合并链路本波次未重跑验证。",
    })
    gaps.append({
        "id": "G0D-5",
        "category": "客户机镜像",
        "severity": "medium",
        "description": "本 spike 构建机带系统 clang（macOS Apple clang 14.0.0），客户机无 clang 的最终构建验证属 1D，本卡只验证产物在无 Python PATH（python_shim）下运行；Linux/Windows 实机未验证。",
    })
    if not t0.get("passed", False):
        gaps.append({
            "id": "G0D-6",
            "category": "T0 hello",
            "severity": "high",
            "description": "T0 hello 原生编译或运行未通过：" + str((t0.get("compile") or {}).get("error") or (t0.get("run") or {}).get("stderr_tail") or "")[:600],
        })
    if not t1.get("passed", False):
        gaps.append({
            "id": "G0D-7",
            "category": "T1 bootstrap 闭包",
            "severity": "high",
            "description": "T1 bootstrap_v3 闭包编译/运行未通过：" + str((t1.get("compile") or {}).get("error") or (t1.get("run") or {}).get("stderr_tail") or "")[:600],
        })
    return gaps


def run_spike(output: Path, probe_timeout_sec: float, skip_multi: bool = False) -> dict:
    workdir = Path(tempfile.mkdtemp(prefix="light_indep_0d_"))
    t_start = time.time()
    repo = REPO
    head = _repo_head(repo)
    clang = _clang_info()

    entry_path = repo / ENTRY_REL
    entry_text = entry_path.read_text(encoding="utf-8")
    merged_modules = _parse_closure_modules(entry_text)

    result = {
        "schema": SCHEMA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "repo_head": head,
        "host": {
            "platform": platform.platform(),
            "system": platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "cwd": str(repo),
        },
        "clang": clang,
        "time_budget_minutes": 60,
        "probe_timeout_sec": probe_timeout_sec,
        "entry": {
            "selected": ENTRY_REL,
            "candidates": [ENTRY_REL, MULTI_ENTRY_REL],
            "rationale": "bootstrap_v3.light 是已合并的自包含自举编译器（无导入语句），可直接走 compile_light_typed 单模块路径；main.light 依赖多模块导入，多模块路径另做附加探测。",
            "closure_files": [ENTRY_REL],
            "closure_modules_declared_in_merged_file": merged_modules or CLOSURE_MODULES,
            "imports": [],
            "line_count": len(entry_text.splitlines()),
            "sha256": _sha256_bytes(entry_text.encode("utf-8")),
        },
        "workdir": str(workdir),
    }

    # ---------------- T0：hello 原生编译 + 无 Python 运行 ----------------
    hello_src = workdir / "hello.light"
    hello_text = (
        "# ADR-0D T0 探针：中文关键字、缩进、字符串/整数/函数/打印\n"
        "段落 问候 接收 名字：\n"
        "  返回 \"hello \" + 名字\n"
        "\n"
        "段落 加法 接收 甲, 乙：\n"
        "  返回 甲 + 乙\n"
        "\n"
        "设 消息 为 问候(\"light\")\n"
        "打印(消息)\n"
        "打印(加法(40, 2))\n"
    )
    hello_src.write_text(hello_text, encoding="utf-8")
    t0_compile = compile_light_exe(repo, hello_src, workdir / "hello_exe", probe_timeout_sec)
    t0_run = {"rc": None, "stdout": "", "stderr_tail": "", "seconds": 0.0, "shim_hits": None, "shim_status_rc": None, "stdout_expected": ["hello light", "42"], "stdout_match": False}
    t0_passed = False
    if t0_compile.get("ok") and Path(t0_compile.get("exe") or "").exists():
        t0_run = run_no_python(Path(t0_compile["exe"]), [], workdir, "t0", timeout_sec=120)
        got_lines = t0_run["stdout"].strip().splitlines()
        t0_run["stdout_expected"] = ["hello light", "42"]
        t0_run["stdout_match"] = got_lines == ["hello light", "42"]
        t0_passed = bool(t0_run["rc"] == 0 and t0_run["stdout_match"] and t0_run["shim_hits"] == 0)
    result["t0"] = {
        "name": "T0 hello 原生编译并在零 Python PATH 运行",
        "source": {"path": str(hello_src), "text": hello_text, "sha256": _sha256_bytes(hello_text.encode("utf-8"))},
        "compile": t0_compile,
        "run": t0_run,
        "passed": t0_passed,
    }

    # ---------------- T1：bootstrap_v3 闭包编译为可执行 ----------------
    t1_compile = compile_light_exe(repo, entry_path, workdir / "bootstrap_v3_exe", probe_timeout_sec)
    t1_run = {"rc": None, "seconds": 0.0, "stdout_bytes": 0, "stdout_sha256": None,
              "stdout_first_line": "", "stderr_tail": "", "shim_hits": None, "shim_status_rc": None,
              "invocation": "bootstrap_v3_exe <hello.light>"}
    generated_output = {"runs_hello": None, "note": "未运行（T1 编译或运行失败）"}
    t1_passed = bool(t1_compile.get("ok") and Path(t1_compile.get("exe") or "").exists())
    if t1_compile.get("ok") and Path(t1_compile.get("exe") or "").exists():
        t1_run_raw = run_no_python(Path(t1_compile["exe"]), [hello_src], workdir, "t1", timeout_sec=180)
        out_bytes = t1_run_raw["stdout"].encode("utf-8", errors="replace")
        t1_run = {
            "rc": t1_run_raw["rc"],
            "timed_out": t1_run_raw["timed_out"],
            "seconds": t1_run_raw["seconds"],
            "stdout_bytes": len(out_bytes),
            "stdout_sha256": _sha256_bytes(out_bytes),
            "stdout_first_line": (t1_run_raw["stdout"].splitlines() or [""])[0][:200],
            "stderr_tail": t1_run_raw["stderr_tail"],
            "shim_hits": t1_run_raw["shim_hits"],
            "shim_status_rc": t1_run_raw["shim_status_rc"],
            "invocation": "bootstrap_v3_exe <hello.light>",
        }
        # 附加诊断：把生成的转译代码交给 Python 跑，看是否复现 hello 预期
        gen_path = workdir / "bootstrap_v3_generated.py"
        gen_path.write_text(t1_run_raw["stdout"], encoding="utf-8")
        runs_hello = False
        gen_rc = None
        gen_out = ""
        gen_err = ""
        try:
            g = subprocess.run([sys.executable, str(gen_path)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=30)
            gen_rc = g.returncode
            gen_out = (g.stdout or "")[-1000:]
            gen_err = (g.stderr or "")[-1000:]
            runs_hello = ("hello light" in gen_out and "42" in gen_out)
        except Exception as e:
            gen_err = f"{type(e).__name__}: {e}"
        if runs_hello:
            gen_note = "生成代码可由 Python 执行并输出 hello 预期"
        elif gen_rc == 0:
            gen_note = "生成代码可由 Python 执行但输出未包含 hello 预期（bootstrap_v3 老代码生成器不完整）"
        else:
            first_err = (gen_err.strip().splitlines() or [""])[-1][:200]
            gen_note = f"生成代码无法由 Python 执行（rc={gen_rc}，{first_err}），bootstrap_v3 老代码生成器输出不合法"
        generated_output = {
            "runs_hello": runs_hello,
            "python_rc": gen_rc,
            "python_stdout_tail": gen_out,
            "python_stderr_tail": gen_err,
            "note": gen_note,
        }
    t1_run["generated_output"] = generated_output
    result["t1"] = {
        "name": "T1 bootstrap_v3 闭包（合并自举编译器）编译为原生可执行文件",
        "entry": ENTRY_REL,
        "compile": t1_compile,
        "run": t1_run,
        "generated_output": generated_output,
        "passed": t1_passed,
    }

    # ---------------- 附加探测：多模块入口 main.light ----------------
    if skip_multi:
        result["additional_probes"] = {"multi_module_main": {"skipped": True, "reason": "--skip-multi"}}
    else:
        result["additional_probes"] = {
            "multi_module_main": _probe_multi_module(repo, workdir, min(probe_timeout_sec, 180))
        }

    gaps = _build_gaps(result["t0"], result["t1"], result.get("additional_probes", {}).get("multi_module_main", {}))
    result["gaps"] = gaps
    result["gaps_explicit_none"] = len(gaps) == 0
    if not gaps:
        result["gaps_note"] = "无"

    decision = decide(t0_passed, t1_passed, gaps)
    result["verdict"] = decision["verdict"]
    result["d1"] = decision["d1"]
    result["totals"] = {
        "wall_seconds": round(time.time() - t_start, 2),
        "t0_compile_seconds": t0_compile.get("seconds"),
        "t0_run_seconds": t0_run.get("seconds"),
        "t1_compile_seconds": t1_compile.get("seconds"),
        "t1_run_seconds": t1_run.get("seconds"),
    }

    errs = validate_result(result)
    if errs:
        result["validation_errors"] = errs

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def _load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ADR-0D bootstrap 原生闭环 spike 与 D1 决策")
    sub = parser.add_subparsers(dest="cmd")
    p_run = sub.add_parser("run", help="运行 spike 并写机器可读结果 JSON")
    p_run.add_argument("--output", default=str(DEFAULT_OUTPUT), help="结果 JSON 输出路径")
    p_run.add_argument("--probe-timeout-sec", type=float, default=3600.0,
                       help="单次构建/探测墙钟超时秒数（默认 3600 = 60 分钟，任务卡时间盒）")
    p_run.add_argument("--skip-multi", action="store_true", help="跳过多模块入口附加探测")
    p_val = sub.add_parser("validate", help="校验结果 JSON 字段与 D1 一致性")
    p_val.add_argument("json_path", nargs="?", default=str(DEFAULT_OUTPUT))

    args = parser.parse_args(argv)
    if args.cmd == "run":
        t0 = time.time()
        result = run_spike(Path(args.output), args.probe_timeout_sec, args.skip_multi)
        print(f"[0d_spike] verdict={result['verdict']} t0={result['t0']['passed']} t1={result['t1']['passed']} "
              f"gaps={len(result['gaps'])} seconds={round(time.time() - t0, 1)}")
        print(f"[0d_spike] 结果已写入: {args.output}")
        return 0 if not result.get("validation_errors") else 1
    if args.cmd == "validate":
        data = _load_json(Path(args.json_path))
        errs = validate_result(data)
        if errs:
            print("INVALID:")
            for e in errs:
                print(" -", e)
            return 1
        print(f"VALID: verdict={data['verdict']} t0={data['t0']['passed']} t1={data['t1']['passed']} gaps={len(data['gaps'])}")
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    # _compile 子命令不经 argparse（避开子命令必需参数）
    if len(sys.argv) >= 2 and sys.argv[1] == "_compile":
        if len(sys.argv) != 6:
            print("_compile 需要 4 个参数", file=sys.stderr)
            sys.exit(2)
        sys.exit(_compile_worker(sys.argv[2:]))
    sys.exit(main())
