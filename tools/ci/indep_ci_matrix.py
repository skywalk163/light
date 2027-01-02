#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-3G3（T-1872）：无 Python CI 矩阵脚本（开发/CI 镜像 → 客户干净镜像验收）。

本脚本定义两类镜像并严格区分，不允许用开发/CI 镜像冒充客户镜像：

  * ``dev_ci``（开发/CI 镜像）：允许 Python（只做构建与静态检查）、clang、
    mbedTLS 开发包；负责编译纯光明探针、运行 ``native_dep_guard`` 与基线过期检查。
  * ``client_clean``（客户干净镜像）：运行期无 ``python`` / ``python3`` / ``py``、
    无系统 ``clang`` / ``clang++``、无可导入 PyPI 包；只运行已编译原生产物。
    本机用 sanitized PATH + 记录型 Python shim 模拟（与 ADR-0A/1D 同口径），
    不把宿主开发 PATH 当作客户镜像；真实干净容器/实机在 CI 与各平台构建机复跑。

矩阵项（每平台）：
  1. 纯光明 IO / JSON / HTTP / TLS 探针：在 dev_ci 编译为原生可执行文件，在
     client_clean 下运行并校验标记；
  2. ``native_dep_guard``：在 dev_ci 扫描探针闭包，要求 0 Python 依赖、0 unresolved；
  3. 基线过期检查：调用 ``tools/ci/indep_baseline_compare.py check``；
  4. shim 0 命中：客户镜像运行阶段 Python shim 日志必须为空；
  5. 反跑门禁：客户镜像下任何调用 ``python`` 或 ``clang`` 的步骤都必须失败
     （Python 命中 shim 退出码 97 且记账；clang 不可解析/非 0）。

缺平台/环境一律标 ``untested``/``unverified``，绝不写 ``passed``。

用法::

    python3 tools/ci/indep_ci_matrix.py run \
        --root . --report reports/light_indep/3g3_matrix.json
    python3 tools/ci/indep_ci_matrix.py run --work-dir build/light_indep/3g3
    python3 tools/ci/indep_ci_matrix.py anti-run --json
    python3 tools/ci/indep_ci_matrix.py check-report \
        --root . --report reports/light_indep/3g3_matrix.json

退出码：0 绿 / 1 红（已执行检查失败或报告校验失败）/ 2 参数或环境错误。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import http.server
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SCHEMA = "light.indep.ci_matrix/v1"
TASK = "T-1872"
ADR = "ADR-3G3"
REPORT_REL = Path("reports/light_indep/3g3_matrix.json")
SCRIPT_REL = Path("tools/ci/indep_ci_matrix.py")
SHIM_HIT_EXIT_CODE = 97

# 平台矩阵：所有平台都必须出现在报告里；非当前宿主只能标 untested/未验证。
PLATFORMS = {
    "macos-x86_64": {
        "os": "macos",
        "arch": "x86_64",
        "target_triple": "x86_64-apple-macosx",
        "ci_runner": "macos-13（由平台构建机复跑；本 workflow 未启用 macOS runner）",
    },
    "macos-arm64": {
        "os": "macos",
        "arch": "arm64",
        "target_triple": "arm64-apple-macosx",
        "ci_runner": "macos-14（未在本地实测）",
    },
    "linux-x86_64": {
        "os": "linux",
        "arch": "x86_64",
        "target_triple": "x86_64-unknown-linux-gnu",
        "ci_runner": "ubuntu-24.04（indep-matrix.yml 对应 runner）",
    },
    "linux-aarch64": {
        "os": "linux",
        "arch": "aarch64",
        "target_triple": "aarch64-unknown-linux-gnu",
        "ci_runner": "未启用 arm64 runner（未验证）",
    },
    "windows-x86_64": {
        "os": "windows",
        "arch": "x86_64",
        "target_triple": "x86_64-pc-windows-msvc",
        "ci_runner": "windows-2022（未启用；Windows 未验证）",
    },
}

IMAGE_DEFINITIONS = {
    "dev_ci": {
        "role": "build_and_static_checks",
        "description": "开发/CI 镜像：允许 Python（仅构建与静态门禁）、clang/mbedTLS 开发包；不用于客户运行期。",
        "allowed": ["python", "python3", "clang", "clang++", "mbedtls-dev", "pytest"],
        "forbidden_for_customer_runtime": [],
        "used_for": ["compile_probes", "native_dep_guard", "baseline_stale_check"],
    },
    "client_clean": {
        "role": "customer_runtime_only",
        "description": "客户干净镜像：PATH 无 python/python3/py，无系统 clang/clang++，无可导入 PyPI 包；只运行已编译原生产物。",
        "allowed": [
            "sh", "env", "cat", "printf", "echo", "ls", "pwd", "mkdir", "rm",
            "cp", "mv", "true", "false", "uname", "date", "dirname", "basename",
        ],
        "forbidden": [
            "python", "python3", "py", "python.exe", "python3.exe", "py.exe",
            "clang", "clang++", "clang.exe", "clang++.exe", "pip", "pip3",
        ],
        "runtime_python": False,
        "runtime_clang": False,
        "shim_names": ["python", "python3", "py"],
        "shim_hit_exit_code": SHIM_HIT_EXIT_CODE,
        "used_for": ["run_compiled_probes", "shim_zero_hits", "anti_run"],
    },
}

FORBIDDEN_CLEAN_BINARIES = (
    "python", "python3", "py", "python.exe", "python3.exe", "py.exe",
    "clang", "clang++", "clang.exe", "clang++.exe", "pip", "pip3",
)
CLEAN_POSIX_TOOLS = (
    "sh", "env", "cat", "printf", "echo", "ls", "pwd", "mkdir", "rm",
    "cp", "mv", "true", "false", "uname", "date", "dirname", "basename",
)
SYSTEM_PATH_DIRS = {"/bin", "/usr/bin", "/usr/local/bin", "/sbin", "/usr/sbin"}

REQUIRED_CHECKS = (
    "io", "json", "http", "tls",
    "native_dep_guard", "baseline_stale_check",
    "shim_zero_hits", "anti_run_python", "anti_run_clang",
)
CHECK_IMAGE_KIND = {
    "io": "client_clean",
    "json": "client_clean",
    "http": "client_clean",
    "tls": "client_clean",
    "native_dep_guard": "dev_ci",
    "baseline_stale_check": "dev_ci",
    "shim_zero_hits": "client_clean",
    "anti_run_python": "client_clean",
    "anti_run_clang": "client_clean",
}
CHECK_STATUSES = ("passed", "failed", "unverified", "untested")
PLATFORM_STATUSES = ("passed", "failed", "partial", "untested")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _now_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _truncate(text: str | None, limit: int = 800) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n")
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[截断，共 {len(text)} 字符]"


def _arch_key(machine: str) -> str:
    m = (machine or "").lower()
    if m in ("arm64", "aarch64"):
        return "arm64" if sys.platform == "darwin" else "aarch64"
    return "x86_64"


def host_platform_key() -> str:
    if sys.platform == "darwin":
        return f"macos-{_arch_key(platform.machine())}"
    if sys.platform == "win32":
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
        return f"windows-{arch}"
    return f"linux-{_arch_key(platform.machine())}"


def _run_cmd(cmd, env=None, cwd=None, timeout=180, truncate: bool = True) -> dict:
    t0 = time.time()
    try:
        r = subprocess.run(
            [str(x) for x in cmd], env=env,
            cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        return {
            "cmd": [str(x) for x in cmd],
            "rc": r.returncode,
            "ok": r.returncode == 0,
            "stdout": _truncate(r.stdout) if truncate else (r.stdout or ""),
            "stderr": _truncate(r.stderr) if truncate else (r.stderr or ""),
            "duration_s": round(time.time() - t0, 3),
        }
    except Exception as e:  # noqa: BLE001
        return {
            "cmd": [str(x) for x in cmd],
            "rc": None,
            "ok": False,
            "stdout": "",
            "stderr": _truncate(f"{type(e).__name__}: {e}"),
            "duration_s": round(time.time() - t0, 3),
        }


# ---------------------------------------------------------------------------
# 客户干净镜像：Python shim / sanitized PATH / 审计
# ---------------------------------------------------------------------------

def install_shims(shim_dir: Path, log_path: Path) -> dict:
    """安装记录型 python/python3/py shim（命中记日志并 exit 97）。"""
    shim_dir = Path(shim_dir).resolve()
    log_path = Path(log_path).resolve()
    shim_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists():
        log_path.write_text("", encoding="utf-8")
    posix_tpl = """#!/bin/sh
# light-python-shim (ADR-3G3 client_clean)：命中即记账并失败，退出码 {rc}
log="${{LIGHT_SHIM_LOG:-{default_log}}}"
printf '%s\\t%s\\t%s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo unknown)" "$0" "$*" >> "$log" 2>/dev/null || true
printf 'light-python-shim: 检测到对 Python 的调用: %s %s（客户干净镜像不允许运行期 Python，命中即失败）\\n' "$0" "$*" >&2
exit {rc}
"""
    cmd_tpl = (
        "@echo off\r\n"
        "rem light-python-shim (ADR-3G3 client_clean)\r\n"
        "setlocal\r\n"
        "set \"LOG=%LIGHT_SHIM_LOG%\"\r\n"
        "if \"%LOG%\"==\"\" set \"LOG={default_log}\"\r\n"
        "echo %DATE% %TIME%\t%~f0\t%*>>\"%LOG%\"\r\n"
        "echo light-python-shim: 检测到对 Python 的调用: %~f0 %* 1>&2\r\n"
        "exit /b {rc}\r\n"
    )
    files = []
    for name in ("python", "python3", "py"):
        p = shim_dir / name
        p.write_text(posix_tpl.format(default_log=str(log_path), rc=SHIM_HIT_EXIT_CODE),
                     encoding="utf-8", newline="\n")
        os.chmod(p, 0o755)
        files.append(str(p))
        w = shim_dir / f"{name}.cmd"
        w.write_text(cmd_tpl.format(default_log=str(log_path), rc=SHIM_HIT_EXIT_CODE),
                     encoding="utf-8", newline="\r\n")
        files.append(str(w))
    return {
        "shim_dir": str(shim_dir),
        "log_path": str(log_path),
        "names": ["python", "python3", "py"],
        "hit_exit_code": SHIM_HIT_EXIT_CODE,
        "files": files,
    }


def read_hits(log_path: Path) -> list[str]:
    p = Path(log_path)
    if not p.is_file():
        return []
    return [ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()]


def _is_shim_file(path: Path) -> bool:
    try:
        head = Path(path).read_text(encoding="utf-8", errors="replace")[:512]
    except Exception:  # noqa: BLE001
        return False
    return "light-python-shim" in head


def build_clean_bin(clean_bin: Path) -> dict:
    """构造只含白名单基础工具的 sanitized bin；绝不把系统 PATH 目录整体放入。"""
    clean_bin = Path(clean_bin).resolve()
    clean_bin.mkdir(parents=True, exist_ok=True)
    linked, skipped = [], []
    host_path = os.environ.get("PATH", "")
    if sys.platform == "win32":
        # Windows 实机未验证；只做静态准备（排除 python/clang/pip）。
        winroot = os.environ.get("SystemRoot", r"C:\Windows")
        sysdir = Path(winroot) / "System32"
        if sysdir.is_dir():
            for entry in sorted(os.listdir(sysdir)):
                low = entry.lower()
                if any(b in low for b in ("python", "clang", "pip", "py.")):
                    continue
                src = sysdir / entry
                if src.is_file():
                    try:
                        shutil.copy2(src, clean_bin / entry)
                        linked.append(entry)
                    except OSError:
                        pass
        return {"clean_bin": str(clean_bin), "tools": linked, "skipped": [],
                "host_path_used": False}
    for name in CLEAN_POSIX_TOOLS:
        if name in FORBIDDEN_CLEAN_BINARIES or "python" in name or "clang" in name:
            skipped.append(name)
            continue
        found = shutil.which(name, path=host_path)
        if not found:
            skipped.append(name)
            continue
        base = Path(found).name.lower()
        if any(b in base for b in ("python", "clang", "pip")):
            skipped.append(name)
            continue
        dst = clean_bin / name
        if dst.exists():
            linked.append(name)
            continue
        try:
            os.symlink(found, str(dst))
            linked.append(name)
        except OSError:
            try:
                shutil.copy2(found, dst)
                linked.append(name)
            except OSError:
                skipped.append(name)
    return {
        "clean_bin": str(clean_bin),
        "tools": sorted(linked),
        "skipped": skipped,
        "host_path_used": False,
    }


def audit_clean_path(clean_path: str, shim_dir: Path) -> dict:
    """审计客户干净 PATH：无系统 clang、无真实 Python；shim 目录可为记录型 shim。"""
    shim_dir = Path(shim_dir).resolve()
    path_dirs = [p for p in clean_path.split(os.pathsep) if p]
    violations: list[str] = []
    if not path_dirs:
        violations.append("clean PATH 为空")
    for raw in path_dirs:
        p = Path(raw)
        try:
            resolved = p.resolve()
        except Exception:  # noqa: BLE001
            resolved = p
        if str(resolved) in SYSTEM_PATH_DIRS:
            violations.append(f"clean PATH 不得包含系统目录: {raw}")
        if not resolved.is_dir():
            violations.append(f"clean PATH 目录不存在: {raw}")
            continue
        for name in FORBIDDEN_CLEAN_BINARIES:
            cand = resolved / name
            if not cand.exists():
                continue
            if resolved == shim_dir and name in ("python", "python3", "py") and _is_shim_file(cand):
                continue
            violations.append(f"客户干净 PATH 发现禁用可执行文件: {cand}")

    clang = shutil.which("clang", path=clean_path)
    clangxx = shutil.which("clang++", path=clean_path)
    if clang:
        violations.append(f"PATH 可解析 clang: {clang}")
    if clangxx:
        violations.append(f"PATH 可解析 clang++: {clangxx}")
    python_entries = {}
    for name in ("python", "python3", "py"):
        hit = shutil.which(name, path=clean_path)
        python_entries[name] = hit
        if hit:
            try:
                parent = Path(hit).resolve().parent
            except Exception:  # noqa: BLE001
                parent = Path(hit).parent
            if parent != shim_dir or not _is_shim_file(Path(hit)):
                violations.append(f"PATH 解析到真实 Python（非记录型 shim）: {hit}")
    return {
        "ok": not violations,
        "clean_path": clean_path,
        "shim_dir": str(shim_dir),
        "clang_resolved": clang,
        "clangxx_resolved": clangxx,
        "python_entries": python_entries,
        "system_dirs_in_path": [p for p in path_dirs
                                if str(Path(p).resolve()) in SYSTEM_PATH_DIRS],
        "violations": violations,
    }


def build_client_env(work: Path, shim_dir: Path, clean_bin: Path, shim_log: Path,
                     extra: dict | None = None) -> dict:
    """构造客户镜像子进程环境：PATH 只有 shim + 白名单基础工具。"""
    home = work / "client_home"
    tmp = work / "client_tmp"
    home.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    env = {
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "TEMP": str(tmp),
        "TMP": str(tmp),
        "PATH": os.pathsep.join([str(shim_dir), str(clean_bin)]),
        "LIGHT_SHIM_LOG": str(shim_log),
        "LC_ALL": "C",
        "LANG": "C",
        "PYTHONIOENCODING": "utf-8",
    }
    if sys.platform == "win32":
        for k in ("SystemRoot", "PATHEXT", "ComSpec"):
            if k in os.environ:
                env[k] = os.environ[k]
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


# ---------------------------------------------------------------------------
# 反跑门禁：客户镜像里调用 python / clang 必须失败
# ---------------------------------------------------------------------------

def evaluate_anti_run_step(dependency: str, rc, resolved, shim_hits: int = 0,
                           stderr: str = "") -> dict:
    """评估反跑步是否按预期失败；若依赖项反而成功，门禁状态必须为 failed。"""
    if dependency == "python":
        dependency_blocked = (
            rc == SHIM_HIT_EXIT_CODE
            and shim_hits >= 1
            and "light-python-shim" in (stderr or "")
        )
        expected = f"exit {SHIM_HIT_EXIT_CODE} + shim 记账 + light-python-shim 标记"
    elif dependency == "clang":
        dependency_blocked = (rc is not None and rc != 0 and not resolved)
        expected = "clang 不可解析且命令非 0 退出"
    else:
        raise ValueError(f"未知反跑依赖: {dependency}")
    return {
        "dependency": dependency,
        "expected": expected,
        "status": "passed" if dependency_blocked else "failed",
        "dependency_blocked": bool(dependency_blocked),
        "rc": rc,
        "resolved": resolved,
        "shim_hits": shim_hits,
        "stderr": _truncate(stderr, 300),
        "image_kind": "client_clean",
    }


def run_anti_run(root: Path) -> dict:
    """在独立临时客户镜像中运行 python/clang 依赖步骤，二者都必须失败。"""
    work = Path(tempfile.mkdtemp(prefix="light_indep_3g3_antirun_"))
    try:
        shim_dir = work / "shims"
        shim_log = work / "shim_hits.log"
        shim_info = install_shims(shim_dir, shim_log)
        clean_bin = work / "clean_bin"
        clean_tools = build_clean_bin(clean_bin)
        clean_path = os.pathsep.join([str(shim_dir), str(clean_bin)])
        audit = audit_clean_path(clean_path, shim_dir)
        env = build_client_env(work, shim_dir, clean_bin, shim_log)

        # Python 依赖步骤：直接调用 python3，命中 shim 应 exit 97 并记账。
        r_py = _run_cmd(["python3", "-c", "print('MUST_NOT_RUN_PYTHON')"],
                        env=env, cwd=work, timeout=30)
        py_hits = read_hits(shim_log)
        py_eval = evaluate_anti_run_step(
            "python", r_py["rc"], None, len(py_hits),
            r_py["stderr"],
        )
        py_eval.update({
            "step": "python3 -c print('MUST_NOT_RUN_PYTHON')",
            "stdout": r_py["stdout"],
            "shim_log_hits": py_hits[:5],
            "cmd": r_py["cmd"],
        })

        # clang 依赖步骤：通过 sh 调 clang，PATH 中应不可解析并以非 0 退出。
        resolved_clang = shutil.which("clang", path=clean_path)
        sh_bin = shutil.which("sh", path=clean_path)
        if sh_bin:
            r_cl = _run_cmd([sh_bin, "-c", "clang --version"],
                            env=env, cwd=work, timeout=30)
        else:
            r_cl = {"rc": 127, "stdout": "", "stderr": "sh 不在客户镜像中，无法执行 clang 步骤"}
        cl_eval = evaluate_anti_run_step("clang", r_cl["rc"], resolved_clang, 0, r_cl.get("stderr", ""))
        cl_eval.update({
            "step": "sh -c 'clang --version'",
            "stdout": r_cl.get("stdout", ""),
            "cmd": r_cl.get("cmd", []),
        })

        checks = {"anti_run_python": py_eval, "anti_run_clang": cl_eval}
        status = "passed" if all(x["status"] == "passed" for x in checks.values()) and audit["ok"] \
            and not read_hits(shim_log)[len(py_hits):] else "failed"
        return {
            "schema": "light.indep.ci_matrix.antirun/v1",
            "task": TASK,
            "generated_at": _now_iso(),
            "status": status,
            "root": str(root),
            "image_kind": "client_clean",
            "isolation": "sanitized_path_python_shim",
            "shim": shim_info,
            "clean_tools": clean_tools,
            "clean_path_audit": audit,
            "python": py_eval,
            "clang": cl_eval,
            "checks": checks,
            "note": "反跑是门禁自证：任何依赖客户 Python/clang 的步骤必须失败；若依赖成功则 status=failed。",
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# 探针源码（纯光明，无 L4 / 无隐式 Python）
# ---------------------------------------------------------------------------

PROBE_MARKERS = {
    "io": "G3_IO_OK",
    "json": "G3_JSON_OK",
    "http": "G3_HTTP_OK",
    "tls": "G3_TLS_OK",
}


def probe_sources(http_port: int = 8765, https_port: int = 8443) -> dict:
    return {
        "io": """\
导入 文件系统。
导入 临时文件。

设 目录 为 临时文件.创建临时目录()。
设 文件路径 为 文件系统.路径连接(目录, "g3_io.txt")。
文件系统.写入文件(文件路径, "g3-io-data\\n")。
设 文本 为 文件系统.读取文件(文件路径)。
设 字数 为 字符串长度(文本)。
文件系统.删除文件(文件路径)。
文件系统.删除目录(目录)。
如果 字数 < 5:
  打印("G3_IO_FAIL")
  退出程序(1)
打印("G3_IO_OK bytes=" + 转字符串(字数))
""",
        "json": """\
导入 JSON。

设 文本 为 "{\\"name\\":\\"light\\",\\"items\\":[1,2,3]}"
设 数据 为 JSON.解析JSON(文本)。
设 合计 为 0
遍历 数字 于 数据["items"]:
  合计 为 合计 + 数字
打印("G3_JSON_OK name=" + 数据["name"] + " sum=" + 转字符串(合计))
""",
        "http": f"""\
从 网络请求 导入 获取。
导入 JSON。

设 响应 为 获取("http://127.0.0.1:{http_port}/probe")。
设 文本 为 响应["内容"]。
设 数据 为 JSON.解析JSON(文本)。
打印("G3_HTTP_OK " + 转字符串(响应["状态码"]) + " " + 数据["name"])
""",
        "tls": f"""\
从 网络请求 导入 获取。
导入 JSON。

设 响应 为 获取("https://localhost:{https_port}/probe")。
设 文本 为 响应["内容"]。
设 数据 为 JSON.解析JSON(文本)。
打印("G3_TLS_OK " + 转字符串(响应["状态码"]) + " " + 数据["name"])
""",
    }


def tls_production_ready(root: Path) -> tuple[bool, str]:
    """检查当前基线是否已接入生产 TLS（ADR-3C2a / T-1867）。

    基线未合入 3C2a 时，POSIX `cli.light compile --backend native` 不链接 mbedTLS，
    纯光明 HTTPS 无法在原生腿编译；此时如实标 unverified 并写明阻塞依赖，不伪造通过。
    """
    compiler = root / "src" / "llvm" / "compiler.py"
    if not compiler.is_file():
        return False, "缺少 src/llvm/compiler.py"
    text = compiler.read_text(encoding="utf-8", errors="replace")
    if sys.platform == "win32":
        # Windows 继续走 Schannel 分支（本机未实机验证）。
        return "-lsecur32" in text, "Windows Schannel 生产链接分支（未实机验证）"
    has_mbed = "LIGHT_TLS_MBEDTLS" in text and "-lmbedtls" in text
    has_resolver = "resolve_posix_tls_assets" in text
    if has_mbed and has_resolver:
        return True, "POSIX mbedTLS 生产 TLS 接线已存在（ADR-3C2a）"
    return False, (
        "基线尚未合入 ADR-3C2a / T-1867 生产 TLS 接线："
        "src/llvm/compiler.py 无 LIGHT_TLS_MBEDTLS/mbedTLS 链接与资产解析；"
        "纯光明 HTTPS 探针在原生腿无法编译，按未验证登记"
    )


def _find_tls_assets(root: Path) -> dict:
    """为 T-1867 已接线环境定位 mbedTLS 静态库目录（若存在）。"""
    try:
        from scripts.indep_build_runtime_libs import target_triple  # type: ignore
        triple = target_triple()
    except Exception:  # noqa: BLE001
        triple = PLATFORMS.get(host_platform_key(), {}).get("target_triple", "")
    candidates = []
    if os.environ.get("LIGHT_TLS_STATIC_DIR"):
        candidates.append(Path(os.environ["LIGHT_TLS_STATIC_DIR"]))
    if triple:
        candidates.append(root / "build" / "light_indep" / "tls" / triple)
        candidates.append(root / "build" / "light_indep" / "tls")
    candidates.extend([
        root / "lib" / "tls",
        root.parent / "lib" / "tls",
    ])
    for cand in candidates:
        if all((cand / n).is_file() for n in ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a")):
            return {"dir": str(cand), "include": str(cand / "include") if (cand / "include").is_dir() else ""}
    return {}


# ---------------------------------------------------------------------------
# 静态检查（dev_ci 执行）
# ---------------------------------------------------------------------------

def run_native_dep_guard(root: Path, probe_paths: dict) -> dict:
    guard = root / "tools" / "ci" / "native_dep_guard.py"
    per_entry = {}
    all_ok = True
    deps_union = []
    unresolved_union = []
    for name, path in probe_paths.items():
        r = _run_cmd([sys.executable, str(guard), "--entry", str(path),
                      "--root", str(root), "--json"], cwd=root, timeout=120, truncate=False)
        data = None
        try:
            if r["stdout"].strip():
                data = json.loads(r["stdout"])
        except Exception:  # noqa: BLE001
            data = None
        ok = bool(r["rc"] == 0 and isinstance(data, dict) and data.get("ok"))
        if not ok:
            all_ok = False
        if isinstance(data, dict):
            for d in data.get("python_dependencies") or []:
                if d not in deps_union:
                    deps_union.append(d)
            for u in data.get("unresolved") or []:
                if u not in unresolved_union:
                    unresolved_union.append(u)
        per_entry[name] = {
            "entry": str(path),
            "rc": r["rc"],
            "ok": ok,
            "closure_light_count": data.get("closure_light_count") if isinstance(data, dict) else None,
            "python_dependencies": data.get("python_dependencies") if isinstance(data, dict) else None,
            "unresolved": data.get("unresolved") if isinstance(data, dict) else None,
            "stderr": r["stderr"][-300:] if not ok else "",
        }
    return {
        "status": "passed" if all_ok else "failed",
        "image_kind": "dev_ci",
        "tool": "tools/ci/native_dep_guard.py",
        "entries": per_entry,
        "python_dependencies": deps_union,
        "unresolved": unresolved_union,
        "ok": all_ok,
    }


def run_baseline_check(root: Path) -> dict:
    script = root / "tools" / "ci" / "indep_baseline_compare.py"
    r = _run_cmd([sys.executable, str(script), "check", "--root", str(root)],
                 cwd=root, timeout=180, truncate=False)
    data = None
    try:
        if r["stdout"].strip():
            data = json.loads(r["stdout"])
    except Exception:  # noqa: BLE001
        data = None
    ok = bool(r["rc"] == 0 and isinstance(data, dict) and data.get("ok"))
    checks = {}
    if isinstance(data, dict):
        for bid, ck in (data.get("baseline_checks") or {}).items():
            checks[bid] = {
                "ok": ck.get("ok"),
                "built_from_commit": ck.get("built_from_commit"),
                "commit_reachable": ck.get("commit_reachable"),
                "violations": ck.get("violations", []),
            }
    return {
        "status": "passed" if ok else "failed",
        "image_kind": "dev_ci",
        "tool": "tools/ci/indep_baseline_compare.py check",
        "rc": r["rc"],
        "ok": ok,
        "baselines": checks,
        "violations": data.get("violations") if isinstance(data, dict) else None,
        "stderr": r["stderr"][-400:] if not ok else "",
    }


# ---------------------------------------------------------------------------
# 探针构建与客户镜像运行
# ---------------------------------------------------------------------------

class _ProbeHandler(http.server.BaseHTTPRequestHandler):
    payload = {"name": "light-ci", "message": "ok", "items": [1, 2, 3]}

    def do_GET(self):  # noqa: N802
        body = json.dumps(self.payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # noqa: D401
        return


def _start_http_server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def _start_https_server(cert_path: Path, key_path: Path):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def _generate_self_signed_cert(work: Path) -> dict:
    cert = work / "g3_cert.pem"
    key = work / "g3_key.pem"
    r = _run_cmd([
        "openssl", "req", "-x509", "-newkey", "rsa:2048",
        "-keyout", str(key), "-out", str(cert), "-days", "1", "-nodes",
        "-subj", "/CN=localhost",
        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
    ], cwd=work, timeout=60)
    ok = r["rc"] == 0 and cert.is_file() and key.is_file()
    return {"ok": ok, "cert": str(cert), "key": str(key), "stderr": r["stderr"]}


def _dev_compile_env(root: Path, tls_assets: dict | None = None) -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if tls_assets and tls_assets.get("dir"):
        env.setdefault("LIGHT_TLS_STATIC_DIR", tls_assets["dir"])
    return env


def compile_probe(root: Path, name: str, src_path: Path, out_bin: Path,
                  tls_assets: dict | None = None) -> dict:
    cmd = [sys.executable, "-m", "cli.light", "compile", str(src_path),
           "--backend", "native", "-o", str(out_bin)]
    r = _run_cmd(cmd, env=_dev_compile_env(root, tls_assets), cwd=root, timeout=240)
    return {
        "cmd": r["cmd"],
        "rc": r["rc"],
        "ok": bool(r["rc"] == 0 and out_bin.is_file()),
        "stdout_tail": r["stdout"][-400:],
        "stderr_tail": r["stderr"][-800:],
        "duration_s": r["duration_s"],
        "binary": str(out_bin),
    }


def run_compiled_probe(name: str, binary: Path, env: dict, marker: str,
                       timeout: int = 60) -> dict:
    t0 = time.time()
    try:
        r = subprocess.run([str(binary)], env=env, cwd=str(binary.parent),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        out = r.stdout or ""
        err = r.stderr or ""
        return {
            "rc": r.returncode,
            "ok": bool(r.returncode == 0 and marker in out),
            "marker": marker,
            "marker_found": marker in out,
            "stdout_tail": _truncate(out, 500),
            "stderr_tail": _truncate(err, 500),
            "duration_s": round(time.time() - t0, 3),
        }
    except Exception as e:  # noqa: BLE001
        return {
            "rc": None,
            "ok": False,
            "marker": marker,
            "marker_found": False,
            "stdout_tail": "",
            "stderr_tail": f"{type(e).__name__}: {e}",
            "duration_s": round(time.time() - t0, 3),
        }


def _probe_check_record(image_kind: str, compile_result: dict | None,
                        run_result: dict | None, *, unverified_reason: str = "",
                        extra: dict | None = None) -> dict:
    rec = {
        "image_kind": image_kind,
        "marker": (run_result or {}).get("marker"),
    }
    if unverified_reason:
        rec.update({
            "status": "unverified",
            "reason": unverified_reason,
            "compile": compile_result,
            "run": run_result,
        })
        if extra:
            rec.update(extra)
        return rec
    if compile_result is None:
        rec.update({"status": "failed", "reason": "未执行编译"})
        return rec
    rec["compile_rc"] = compile_result.get("rc")
    rec["compile_ok"] = compile_result.get("ok")
    rec["compile_duration_s"] = compile_result.get("duration_s")
    rec["compile_stderr_tail"] = compile_result.get("stderr_tail", "")
    rec["run_rc"] = (run_result or {}).get("rc")
    rec["run_stdout_tail"] = (run_result or {}).get("stdout_tail", "")
    rec["run_stderr_tail"] = (run_result or {}).get("stderr_tail", "")
    rec["run_duration_s"] = (run_result or {}).get("duration_s")
    rec["marker_found"] = (run_result or {}).get("marker_found", False)
    ok = bool(compile_result.get("ok") and run_result and run_result.get("ok"))
    rec["status"] = "passed" if ok else "failed"
    if not ok:
        if not compile_result.get("ok"):
            rec["reason"] = "dev_ci 原生编译失败"
        else:
            rec["reason"] = "client_clean 运行失败或缺少探针标记"
    if extra:
        rec.update(extra)
    return rec


# ---------------------------------------------------------------------------
# 平台矩阵执行
# ---------------------------------------------------------------------------

def run_platform_matrix(root: Path, work: Path, *,
                        write_report: bool = True) -> dict:
    root = root.resolve()
    hpk = host_platform_key()
    if hpk not in PLATFORMS:
        raise RuntimeError(f"未知宿主平台: {hpk}")
    work.mkdir(parents=True, exist_ok=True)
    probes_dir = work / "probes"
    client_bin = work / "client-bin"
    clean_bin = work / "clean-bin"
    shim_dir = work / "shims"
    shim_log = work / "shim_hits.log"
    for d in (probes_dir, client_bin):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
    if clean_bin.exists():
        shutil.rmtree(clean_bin, ignore_errors=True)
    if shim_dir.exists():
        shutil.rmtree(shim_dir, ignore_errors=True)
    if shim_log.exists():
        shim_log.unlink()

    shim_info = install_shims(shim_dir, shim_log)
    clean_tools = build_clean_bin(clean_bin)
    clean_path = os.pathsep.join([str(shim_dir), str(clean_bin)])
    clean_audit = audit_clean_path(clean_path, shim_dir)
    clean_env = build_client_env(work, shim_dir, clean_bin, shim_log)

    tls_ready, tls_reason = tls_production_ready(root)
    tls_assets = _find_tls_assets(root) if tls_ready else {}

    # 先起本地回环 HTTP 服务让探针端口固定；TLS 服务仅在具备生产 TLS 时启动。
    http_srv, http_port = _start_http_server()
    https_srv = None
    https_port = 8443
    cert_info = {}
    try:
        if tls_ready:
            cert_info = _generate_self_signed_cert(work)
            if cert_info.get("ok"):
                https_srv, https_port = _start_https_server(
                    Path(cert_info["cert"]), Path(cert_info["key"]))
            else:
                tls_ready = False
                tls_reason = f"自签测试证书生成失败: {cert_info.get('stderr', '')}"

        sources = probe_sources(http_port, https_port)
        probe_paths = {}
        for name, source in sources.items():
            p = probes_dir / f"{name}_probe.light"
            p.write_text(source, encoding="utf-8", newline="\n")
            probe_paths[name] = p

        guard = run_native_dep_guard(root, probe_paths)
        baseline = run_baseline_check(root)

        checks: dict = {}
        log_summary: list[str] = []
        probes_meta = {}

        for name in ("io", "json", "http", "tls"):
            src = probe_paths[name]
            probes_meta[name] = {
                "path": f"probes/{src.name}",
                "marker": PROBE_MARKERS[name],
                "source_sha256": _sha256_text(sources[name]),
                "pure_light_no_l4": ("引 Python" not in sources[name]
                                     and "引 C" not in sources[name]),
            }
            if name == "tls" and not tls_ready:
                checks[name] = _probe_check_record(
                    "client_clean", None, None,
                    unverified_reason=tls_reason,
                    extra={"blocked_by": ["T-1867", "ADR-3C2a"]},
                )
                log_summary.append(f"tls: unverified（{tls_reason}）")
                continue

            out_bin = client_bin / f"g3_{name}"
            comp = compile_probe(root, name, src, out_bin, tls_assets)
            if not comp["ok"]:
                checks[name] = _probe_check_record("client_clean", comp, None)
                log_summary.append(
                    f"{name}: failed（编译失败 rc={comp['rc']}，stderr={comp['stderr_tail'][-160:]}）"
                )
                continue
            extra_env = {}
            if name == "tls" and cert_info.get("ok"):
                extra_env["SSL_CERT_FILE"] = cert_info["cert"]
            probe_env = dict(clean_env, **extra_env)
            run = run_compiled_probe(name, out_bin, probe_env, PROBE_MARKERS[name])
            extra = {}
            if name == "tls" and cert_info.get("ok"):
                extra["tls_cert_fixture"] = {
                    "cn": "localhost",
                    "san": ["DNS:localhost", "IP:127.0.0.1"],
                    "self_signed_for_test": True,
                }
                extra["tls_assets"] = tls_assets
            checks[name] = _probe_check_record(
                "client_clean", comp, run, extra=extra)
            log_summary.append(
                f"{name}: {checks[name]['status']}（compile_rc={comp['rc']}，"
                f"run_rc={checks[name].get('run_rc')}，标记={checks[name].get('marker_found')}）"
            )

        checks["native_dep_guard"] = guard
        checks["baseline_stale_check"] = baseline
        log_summary.append(
            f"native_dep_guard: {guard['status']}（entry={len(guard['entries'])}，"
            f"python_deps={len(guard['python_dependencies'])}，unresolved={len(guard['unresolved'])}）"
        )
        log_summary.append(
            f"baseline_stale_check: {baseline['status']}（rc={baseline['rc']}）"
        )

        # 反跑门禁使用独立临时客户镜像，不影响本轮 shim 0 命中证据。
        anti = run_anti_run(root)
        checks["anti_run_python"] = anti["python"]
        checks["anti_run_clang"] = anti["clang"]
        log_summary.append(
            f"anti_run_python: {checks['anti_run_python']['status']}（rc={checks['anti_run_python'].get('rc')}，"
            f"shim_hits={checks['anti_run_python'].get('shim_hits')}）"
        )
        log_summary.append(
            f"anti_run_clang: {checks['anti_run_clang']['status']}（rc={checks['anti_run_clang'].get('rc')}，"
            f"resolved={checks['anti_run_clang'].get('resolved')}）"
        )

        # 正常客户运行阶段结束后审计 shim 命中账本：必须 0 命中。
        hits = read_hits(shim_log)
        checks["shim_zero_hits"] = {
            "status": "passed" if len(hits) == 0 else "failed",
            "image_kind": "client_clean",
            "hits": len(hits),
            "hit_lines": hits[:5],
            "log_path_rel": "shim_hits.log",
            "reason": "" if not hits else "客户镜像运行期间出现 Python shim 命中",
        }
        log_summary.append(f"shim_zero_hits: {checks['shim_zero_hits']['status']}（hits={len(hits)}）")

        # 平台总状态：存在失败 → failed；全部通过 → passed；存在未验证/未测 → partial。
        statuses = [checks[k]["status"] for k in REQUIRED_CHECKS]
        if any(s == "failed" for s in statuses):
            platform_status = "failed"
        elif all(s == "passed" for s in statuses):
            platform_status = "passed"
        else:
            platform_status = "partial"

        platform_entry = {
            "status": platform_status,
            "platform": hpk,
            "target_triple": PLATFORMS[hpk]["target_triple"],
            "host": f"{platform.system()} {platform.release()} {platform.machine()}",
            "executed_at": _now_iso(),
            "image_kind": "client_clean",
            "isolation": "sanitized_path_python_shim",
            "isolation_note": (
                "本机客户镜像为 sanitized PATH + 记录型 Python shim 模拟（与 ADR-0A/1D 同口径），"
                "不把开发宿主 PATH 当客户镜像；真实干净容器/实机未在本机运行。"
            ),
            "dev_ci_build": {
                "python": sys.version.split()[0],
                "executable": sys.executable,
                "clang": shutil.which("clang") or "",
                "tls_production_ready": tls_ready,
                "tls_reason": tls_reason,
                "tls_assets": tls_assets,
            },
            "client_clean_audit": clean_audit,
            "clean_tools": clean_tools,
            "shim": shim_info,
            "checks": checks,
            "log_summary": log_summary,
            "log_tails": {
                "shim_zero_hits": hits[:5],
                "http_server": f"127.0.0.1:{http_port}",
                "tls_server": f"127.0.0.1:{https_port}" if tls_ready else "",
            },
        }
    finally:
        try:
            http_srv.shutdown()
            http_srv.server_close()
        except Exception:  # noqa: BLE001
            pass
        if https_srv is not None:
            try:
                https_srv.shutdown()
                https_srv.server_close()
            except Exception:  # noqa: BLE001
                pass

    # 其他平台一律如实标 untested，不伪造通过。
    platforms = {}
    for key, meta in PLATFORMS.items():
        if key == hpk:
            platforms[key] = platform_entry
        else:
            if meta["os"] == "linux" and key == "linux-x86_64":
                reason = (
                    "未在本机运行；由 .github/workflows/indep-matrix.yml 的 ubuntu-24.04 "
                    "runner 复跑并上传矩阵报告"
                )
            else:
                reason = f"本机无 {key} 实机/runner；未验证（{meta['ci_runner']}）"
            platforms[key] = {
                "status": "untested",
                "platform": key,
                "target_triple": meta["target_triple"],
                "image_kind": "client_clean",
                "reason": reason,
                "checks": {},
                "log_summary": [f"untested: {reason}"],
                "executed_at": None,
            }

    summary = summarize_platforms(platforms)
    report = {
        "schema": SCHEMA,
        "task": TASK,
        "adr": ADR,
        "generated_at": _now_iso(),
        "root": str(root),
        "image_definitions": IMAGE_DEFINITIONS,
        "probe_markers": PROBE_MARKERS,
        "probes": probes_meta,
        "host": {
            "platform_key": hpk,
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
            "isolated_client_mode": "sanitized_path_python_shim",
            "real_clean_container_or_os_verified": False,
        },
        "platforms": platforms,
        "summary": summary,
        "anti_run_gate": {
            "rule": "任何依赖客户 Python/clang 的步骤都必须失败；依赖成功即门禁红（status=failed）。",
            "checks": ["anti_run_python", "anti_run_clang"],
        },
        "rerun_commands": [
            "python3 tools/ci/indep_ci_matrix.py run --root . --report reports/light_indep/3g3_matrix.json",
            "python3 tools/ci/indep_ci_matrix.py anti-run --json",
            "python3 tools/ci/indep_ci_matrix.py check-report --root . --report reports/light_indep/3g3_matrix.json",
            "python3 -m pytest -q tests/test_light_indep_3g3.py",
        ],
        "untested_policy": "缺平台/环境/依赖一律标 untested 或 unverified；不得写成 passed。",
    }
    return report


def summarize_platforms(platforms: dict) -> dict:
    passed = sorted(k for k, v in platforms.items() if v.get("status") == "passed")
    failed = sorted(k for k, v in platforms.items() if v.get("status") == "failed")
    untested = sorted(k for k, v in platforms.items() if v.get("status") == "untested")
    partial = sorted(k for k, v in platforms.items() if v.get("status") == "partial")
    tested = sorted(k for k, v in platforms.items() if v.get("status") != "untested")
    if failed:
        overall = "failed"
    elif tested and not partial and not untested:
        overall = "passed"
    elif not tested:
        overall = "untested"
    elif passed and not partial and untested:
        overall = "partial"
    elif partial:
        overall = "partial"
    else:
        overall = "partial"
    unverified_checks = []
    for k, v in platforms.items():
        for cname, ck in (v.get("checks") or {}).items():
            if ck.get("status") == "unverified":
                unverified_checks.append(f"{k}:{cname}")
    return {
        "overall": overall,
        "tested_platforms": tested,
        "passed_platforms": passed,
        "partial_platforms": partial,
        "failed_platforms": failed,
        "untested_platforms": untested,
        "unverified_checks": sorted(unverified_checks),
    }


# ---------------------------------------------------------------------------
# 报告校验
# ---------------------------------------------------------------------------

def validate_report(report: dict, root: Path | None = None) -> list[str]:
    """校验矩阵报告结构、诚实标记、镜像区分与反跑门禁；返回错误列表（空=绿）。"""
    errors: list[str] = []
    if not isinstance(report, dict):
        return ["报告不是 JSON 对象"]
    if report.get("schema") != SCHEMA:
        errors.append(f"schema 应为 {SCHEMA}，实际 {report.get('schema')!r}")
    if report.get("task") != TASK:
        errors.append(f"task 应为 {TASK}，实际 {report.get('task')!r}")
    if report.get("adr") != ADR:
        errors.append(f"adr 应为 {ADR}，实际 {report.get('adr')!r}")

    images = report.get("image_definitions")
    if not isinstance(images, dict):
        errors.append("缺少 image_definitions")
    else:
        dev = images.get("dev_ci")
        cli = images.get("client_clean")
        if not isinstance(dev, dict) or not isinstance(cli, dict):
            errors.append("image_definitions 必须同时定义 dev_ci 与 client_clean")
        else:
            if "python" not in (dev.get("allowed") or []):
                errors.append("dev_ci 应明确允许 Python（仅构建/静态检查）")
            forbidden = set(cli.get("forbidden") or [])
            for name in ("python", "python3", "py", "clang", "clang++"):
                if name not in forbidden:
                    errors.append(f"client_clean.forbidden 缺少 {name}")
            if cli.get("runtime_python") is not False or cli.get("runtime_clang") is not False:
                errors.append("client_clean 必须声明 runtime_python=false, runtime_clang=false")

    platforms = report.get("platforms")
    if not isinstance(platforms, dict):
        errors.append("缺少 platforms")
        return errors
    missing = sorted(set(PLATFORMS) - set(platforms))
    if missing:
        errors.append(f"platforms 缺少平台登记: {missing}")
    extra = sorted(set(platforms) - set(PLATFORMS))
    if extra:
        errors.append(f"platforms 包含未定义平台: {extra}")

    for key, entry in platforms.items():
        status = entry.get("status")
        if status not in PLATFORM_STATUSES:
            errors.append(f"{key}: status 非法 {status!r}")
            continue
        if status == "untested":
            if not entry.get("reason"):
                errors.append(f"{key}: untested 平台必须写明 reason")
            if entry.get("checks"):
                errors.append(f"{key}: untested 平台不得携带通过/失败 checks")
            continue
        # 非 untested 平台必须包含齐全检查项与执行时间。
        if not entry.get("executed_at"):
            errors.append(f"{key}: 已执行平台缺少 executed_at")
        checks = entry.get("checks")
        if not isinstance(checks, dict):
            errors.append(f"{key}: 缺少 checks")
            continue
        missing_checks = [c for c in REQUIRED_CHECKS if c not in checks]
        if missing_checks:
            errors.append(f"{key}: checks 缺少 {missing_checks}")
            continue
        for cname, ck in checks.items():
            if not isinstance(ck, dict):
                errors.append(f"{key}.{cname}: check 不是对象")
                continue
            cst = ck.get("status")
            if cst not in CHECK_STATUSES:
                errors.append(f"{key}.{cname}: status 非法 {cst!r}")
                continue
            if cst == "untested":
                errors.append(f"{key}.{cname}: 已执行平台内检查不得标 untested（平台应整体未测）")
            expected_kind = CHECK_IMAGE_KIND.get(cname)
            if expected_kind and ck.get("image_kind") != expected_kind:
                errors.append(
                    f"{key}.{cname}: image_kind 应为 {expected_kind}，实际 {ck.get('image_kind')!r}"
                    "（不得用开发/CI 镜像冒充客户镜像）"
                )
            if cst == "passed":
                if cname in ("io", "json", "http", "tls"):
                    if ck.get("compile_rc") != 0:
                        errors.append(f"{key}.{cname}: passed 但 compile_rc != 0")
                    if ck.get("run_rc") != 0:
                        errors.append(f"{key}.{cname}: passed 但 run_rc != 0")
                    if ck.get("marker_found") is not True:
                        errors.append(f"{key}.{cname}: passed 但未找到探针标记")
                elif cname == "native_dep_guard":
                    if ck.get("ok") is not True:
                        errors.append(f"{key}.{cname}: passed 但 ok != true")
                    if ck.get("python_dependencies"):
                        errors.append(f"{key}.{cname}: passed 但仍有 python 依赖")
                    if ck.get("unresolved"):
                        errors.append(f"{key}.{cname}: passed 但仍有 unresolved")
                elif cname == "baseline_stale_check":
                    if ck.get("ok") is not True or ck.get("rc") != 0:
                        errors.append(f"{key}.{cname}: passed 但基线检查未通过")
                elif cname == "shim_zero_hits":
                    if ck.get("hits") != 0:
                        errors.append(f"{key}.{cname}: passed 但 hits != 0")
                elif cname == "anti_run_python":
                    if ck.get("rc") != SHIM_HIT_EXIT_CODE:
                        errors.append(f"{key}.{cname}: 反跑未按预期命中 shim（rc 应为 97）")
                    if not isinstance(ck.get("shim_hits"), int) or ck.get("shim_hits", 0) < 1:
                        errors.append(f"{key}.{cname}: 反跑未记录 shim 命中")
                elif cname == "anti_run_clang":
                    if ck.get("resolved"):
                        errors.append(f"{key}.{cname}: 客户镜像仍可解析 clang={ck.get('resolved')}")
                    if ck.get("rc") in (0, None):
                        errors.append(f"{key}.{cname}: clang 依赖步骤未失败（rc={ck.get('rc')!r}）")
            elif cst == "failed":
                errors.append(f"{key}.{cname}: 检查失败（见报告日志）")
            elif cst == "unverified":
                if not ck.get("reason"):
                    errors.append(f"{key}.{cname}: unverified 必须写明 reason")
        # 平台总状态与检查项一致。
        cstatuses = [checks[c].get("status") for c in REQUIRED_CHECKS if c in checks]
        if "failed" in cstatuses and status != "failed":
            errors.append(f"{key}: 存在 failed 检查但平台 status={status}")
        if status == "passed" and any(s != "passed" for s in cstatuses):
            errors.append(f"{key}: 平台标 passed 但有未通过/未验证检查: {cstatuses}")
        if status == "failed" and "failed" not in cstatuses:
            errors.append(f"{key}: 平台标 failed 但没有 failed 检查")
        if status == "partial" and "failed" in cstatuses:
            errors.append(f"{key}: 存在 failed 检查却只标 partial")

    # 汇总一致性。
    summary = report.get("summary")
    expected_summary = summarize_platforms(platforms)
    if not isinstance(summary, dict):
        errors.append("缺少 summary")
    else:
        for k in ("passed_platforms", "failed_platforms", "untested_platforms",
                  "partial_platforms", "tested_platforms", "unverified_checks"):
            if summary.get(k) != expected_summary.get(k):
                errors.append(f"summary.{k} 与 platforms 不一致: {summary.get(k)!r} != {expected_summary.get(k)!r}")
        if summary.get("overall") != expected_summary.get("overall"):
            errors.append(f"summary.overall 应为 {expected_summary.get('overall')}，实际 {summary.get('overall')!r}")
        if summary.get("failed_platforms"):
            errors.append(f"存在失败平台: {summary.get('failed_platforms')}")
    return errors


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _write_report(report: dict, report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = report_path.with_suffix(report_path.suffix + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8", newline="\n")
    tmp.replace(report_path)


def _load_report(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="ADR-3G3 无 Python CI 矩阵（开发/CI 镜像构建 + 客户干净镜像验证）")
    sub = ap.add_subparsers(dest="cmd")

    p_run = sub.add_parser("run", help="执行当前宿主平台矩阵并落盘报告")
    p_run.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    p_run.add_argument("--report", default=None,
                       help=f"报告路径（默认 <root>/{REPORT_REL.as_posix()}）")
    p_run.add_argument("--work-dir", default=None,
                       help="工作目录（默认临时目录；供 CI 上传产物/日志）")
    p_run.add_argument("--keep-work", action="store_true", help="保留临时工作目录")
    p_run.add_argument("--strict", action="store_true",
                       help="严格模式：存在 unverified/partial 也 exit 1")
    p_run.add_argument("--platform", default=None,
                       help="仅在当前宿主匹配时允许指定；不能冒充其他平台")
    p_run.add_argument("--json", action="store_true", help="打印完整报告 JSON")

    p_check = sub.add_parser("check-report", help="校验矩阵报告结构与诚实标记")
    p_check.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    p_check.add_argument("--report", default=None)
    p_check.add_argument("--json", action="store_true")

    p_anti = sub.add_parser("anti-run", help="反跑：客户镜像调用 python/clang 必须失败")
    p_anti.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    p_anti.add_argument("--json", action="store_true")
    p_anti.add_argument("--report", default=None, help="可选：把反跑结果写入独立 JSON")

    args = ap.parse_args(argv)
    if not args.cmd:
        args = ap.parse_args(["run"] + list(argv or []))

    root = Path(args.root).resolve()

    if args.cmd == "anti-run":
        res = run_anti_run(root)
        if args.report:
            _write_report(res, Path(args.report))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"[anti-run] status={res['status']}")
            for k in ("python", "clang"):
                c = res[k]
                print(f"  {k}: status={c['status']} rc={c.get('rc')} "
                      f"resolved={c.get('resolved')} shim_hits={c.get('shim_hits')}")
        return 0 if res["status"] == "passed" else 1

    if args.cmd == "check-report":
        report_path = Path(args.report) if args.report else (root / REPORT_REL)
        if not report_path.is_file():
            print(f"[check-report] 报告不存在: {report_path}", file=sys.stderr)
            return 2
        try:
            report = _load_report(report_path)
        except Exception as e:  # noqa: BLE001
            print(f"[check-report] 读取失败: {e}", file=sys.stderr)
            return 2
        errors = validate_report(report, root)
        out = {
            "ok": not errors,
            "report": str(report_path),
            "schema": report.get("schema"),
            "summary": report.get("summary"),
            "errors": errors,
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"[check-report] ok={out['ok']} summary={json.dumps(out['summary'], ensure_ascii=False)}")
            for err in errors:
                print("  ERROR: " + err)
        return 0 if not errors else 1

    # run
    hpk = host_platform_key()
    if args.platform and args.platform != hpk:
        print(
            f"[run] 拒绝冒充其他平台：--platform={args.platform!r}，当前宿主={hpk!r}；"
            "请到对应平台构建机/CI runner 执行。",
            file=sys.stderr,
        )
        return 2

    work = Path(args.work_dir).resolve() if args.work_dir else Path(
        tempfile.mkdtemp(prefix="light_indep_3g3_"))
    report_path = Path(args.report).resolve() if args.report else (root / REPORT_REL)
    try:
        report = run_platform_matrix(root, work)
    finally:
        if not args.work_dir and not args.keep_work:
            shutil.rmtree(work, ignore_errors=True)
    # 报告中的 probe 路径保持相对逻辑名，避免泄漏临时绝对路径
    _write_report(report, report_path)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"[matrix] report={report_path}")
        print(f"[matrix] summary={json.dumps(report['summary'], ensure_ascii=False)}")
        host_entry = report["platforms"].get(hpk, {})
        print(f"[matrix] host={hpk} status={host_entry.get('status')} "
              f"isolation={host_entry.get('isolation')}")
        for line in host_entry.get("log_summary", []):
            print("  - " + line)
    if report["summary"].get("failed_platforms"):
        return 1
    if args.strict and report["summary"].get("overall") != "passed":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
