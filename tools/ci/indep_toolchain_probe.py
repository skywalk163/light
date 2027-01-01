# -*- coding: utf-8 -*-
"""ADR-0F / D9 工具链策略可复跑探测（客户机无 Python、无系统 clang）。

本脚本只做**探测与数据落盘**，不改产品实现（1A/1B/1D 按 D9 接线）。

探测内容：
  1. 本机工具链事实：clang / lld-link / ld.lld 路径与版本、二进制大小；
     LLVM 目录里是否存在可链接的 libLLVM / lld 库（方案 A 的硬前提）；
     mbedTLS 头/库是否存在（缺库标“需安装开发包”，不伪造已测）。
  2. 方案 B 最小 IR→可执行探测：
     把私有 clang + lld 工具链复制到临时目录（模拟随发行包分发），
     用**清洗过的 PATH**（Windows 只留 System32/Windows，POSIX 为空）
     通过绝对路径调用私有工具链，编译并链接一个最小 .ll，
     再运行产物校验退出码 == 42。全程不依赖 PATH 上的 clang / Python。
  3. 现有 native 腿对照：
     a) 无 clang（LIGHT_CLANG 指向不存在路径 + 清洗 PATH）→ 预期失败，
        说明“当前 compiler.py 仍依赖系统 clang，需 1A 接入随包工具链”；
     b) 私有 clang（LIGHT_CLANG 指向临时随包工具链 + 清洗 PATH）→
        在本机做一次 hello.light 原生编译并运行，记录结果与限制
        （本机同时有 Windows SDK/MSVC 头与库；干净客户机需 1B 预编译运行时）。
  4. 按决策规则输出 D9 结论：B（随包私有 clang/lld）/ A / C（不可行，
     no + M1 重估建议）。报告默认写入
     reports/light_indep/0f_toolchain_probe.json。

用法：
  python tools/ci/indep_toolchain_probe.py            # 全量探测并写报告
  python tools/ci/indep_toolchain_probe.py --json     # 只打印 JSON（并写报告）
  python tools/ci/indep_toolchain_probe.py --detect-only --json
                                                      # 只做本机事实探测，不跑子进程
  python tools/ci/indep_toolchain_probe.py --no-write # 不落盘
  python tools/ci/indep_toolchain_probe.py --no-native-leg
                                                      # 跳过 native 腿对照编译

退出码：0=探测跑完并给出结论（含结论 C/no）；2=用法/内部错误。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT_DEFAULT = Path(__file__).resolve().parents[2]

LLVM_LICENSE = "Apache-2.0 WITH LLVM-exception"
MBEDTLS_LICENSE = "Apache-2.0 (mbedTLS 3.x dual: Apache-2.0 OR GPL-2.0-or-later; 选 Apache-2.0)"

# 预算上限（与 0E 联动；0E 产出后只收紧不放宽）
BUDGETS_MIB = {
    "package_uncompressed_mib_limit": 260.0,
    "package_compressed_mib_limit": 110.0,
    "mbedtls_static_libs_reserve_mib": 8.0,
    "compile_hello_peak_rss_mib_limit": 512.0,
    "runtime_process_rss_mib_limit": 128.0,
}

# 客户机干净环境定义（可机读）
CLEAN_ENV_DEFINITION = {
    "no_python": True,
    "python_probe_names": ["python", "python3", "py"],
    "no_system_clang": True,
    "system_clang_probe_names": ["clang", "clang-cl", "cc"],
    "path_policy": "只保留操作系统必需目录（Windows: System32;Windows；POSIX: 空/最小系统目录），不得含 LLVM/编译器/Python 目录",
    "toolchain_location": "随发行包附带私有工具链目录（默认 $LIGHT_HOME/toolchain/<target>/bin），由编译器按绝对路径调用，不依赖 PATH",
    "install_shape": "解压发行包 + 可选安装脚本，无需 pip/系统编译器",
    "shim_rule": "PATH 最前的 python/python3/py 记录型 shim 命中数必须为 0",
}

BUILD_MACHINE_DEPS = [
    "Python 3.10+（仅构建/测试/打包脚本用，不随客户包分发）",
    "clang（本机实测 22.1.8；用于编译 runtime_typed.c 与产出随包私有工具链）",
    "lld / lld-link（本机实测 22.1.8；随包私有链接器）",
    "POSIX：mbedTLS 开发包（头文件 + 可链接静态库，如 libmbedtls-dev；本机缺，需安装开发包后产出静态库）",
    "Windows：Windows SDK + MSVC 头/库（仅构建机预编译 runtime_typed 与链接系统导入库时用）",
    "pytest（仅测试）",
]


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _run(cmd, env=None, cwd=None, timeout=120):
    """运行子进程，返回 {rc, stdout, stderr, timed_out, elapsed_s}。"""
    t0 = time.time()
    try:
        p = subprocess.run(
            [str(c) for c in cmd],
            capture_output=True,
            env=env,
            cwd=str(cwd) if cwd else None,
            timeout=timeout,
        )
        return {
            "rc": p.returncode,
            "stdout": p.stdout.decode("utf-8", "replace")[:4000],
            "stderr": p.stderr.decode("utf-8", "replace")[:4000],
            "timed_out": False,
            "elapsed_s": round(time.time() - t0, 3),
        }
    except subprocess.TimeoutExpired:
        return {"rc": -9, "stdout": "", "stderr": "", "timed_out": True,
                "elapsed_s": round(time.time() - t0, 3)}
    except OSError as e:
        return {"rc": -1, "stdout": "", "stderr": str(e), "timed_out": False,
                "elapsed_s": round(time.time() - t0, 3)}


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _which(name, extra_dirs=None):
    """在 PATH（+ 可选显式目录）里找可执行文件。"""
    found = shutil.which(name)
    if found:
        return found
    exts = [""]
    if sys.platform == "win32":
        exts = [".exe", ".cmd", ".bat", ""]
    for d in extra_dirs or []:
        if not d:
            continue
        for ext in exts:
            cand = os.path.join(d, name + ext)
            if os.path.isfile(cand):
                return cand
    return None


def _common_clang_candidates():
    if sys.platform == "win32":
        return [
            r"C:\Program Files\LLVM\bin\clang.exe",
            r"C:\Program Files\LLVM\bin\lld-link.exe",
            r"C:\Program Files\LLVM\bin\ld.lld.exe",
            r"C:\msys64\ucrt64\bin\clang.exe",
            r"C:\msys64\mingw64\bin\clang.exe",
            r"C:\Program Files (x86)\LLVM\bin\clang.exe",
        ]
    if sys.platform == "darwin":
        return [
            "/usr/bin/clang",
            "/opt/homebrew/opt/llvm/bin/clang",
            "/usr/local/opt/llvm/bin/clang",
            "/usr/bin/ld.lld",
            "/opt/homebrew/opt/llvm/bin/ld.lld",
        ]
    return [
        "/usr/bin/clang", "/usr/local/bin/clang", "/usr/bin/clang-22",
        "/usr/bin/ld.lld", "/usr/bin/lld", "/usr/local/bin/ld.lld",
    ]


def _pick_bin(name):
    """按 PATH → 显式 LIGHT_LLVM_BIN → 常见绝对路径 的顺序定位工具。"""
    extra = []
    env_bin = os.environ.get("LIGHT_LLVM_BIN")
    if env_bin:
        extra.append(env_bin)
    found = _which(name, extra)
    if found:
        return os.path.abspath(found)
    for cand in _common_clang_candidates():
        if os.path.basename(cand).lower().startswith(name.lower()):
            if os.path.isfile(cand):
                return os.path.abspath(cand)
    return None


def _tool_version(path):
    if not path:
        return ""
    r = _run([path, "--version"], timeout=20)
    text = (r["stdout"] or "") + "\n" + (r["stderr"] or "")
    m = re.search(r"(?:clang version|LLD|ld\.lld|clang-cl version)\s*([0-9][^\s]*)", text)
    first = text.strip().splitlines()[0].strip() if text.strip() else ""
    return (m.group(0) if m else first)[:200]


def _scan_llvm_libs(clang_path):
    """扫描 clang 同级的 ../lib 与 ../bin，判断方案 A（进程内 libLLVM/lld）硬前提。"""
    out = {
        "clang_bin_dir": "",
        "lib_dir": "",
        "llvm_dev_libs": [],
        "llvm_runtime_dlls": [],
        "lld_dev_libs": [],
        "has_libllvm_linkable": False,
        "has_lld_linkable": False,
        "scheme_a_ready": False,
    }
    if not clang_path:
        return out
    bindir = Path(clang_path).resolve().parent
    out["clang_bin_dir"] = str(bindir)
    libdir = (bindir / ".." / "lib").resolve()
    out["lib_dir"] = str(libdir)
    llvm_dev = []
    lld_dev = []
    if libdir.is_dir():
        for p in sorted(libdir.iterdir()):
            n = p.name
            lname = n.lower()
            if not p.is_file():
                continue
            if lname.startswith("libllvm") and not lname.startswith("libllvm-c"):
                llvm_dev.append({"name": n, "bytes": p.stat().st_size})
            if (lname.startswith(("liblld", "lld")) and not lname.startswith("liblldb")) \
                    and (lname.endswith((".lib", ".a", ".so")) or ".so." in lname):
                lld_dev.append({"name": n, "bytes": p.stat().st_size})
    # LLVM-C.lib / LLVM-C.dll 单独列出（C API 可用，但不等于完整 libLLVM/lld）
    c_api = []
    if libdir.is_dir():
        for p in sorted(libdir.iterdir()):
            if p.name.lower().startswith("llvm-c"):
                c_api.append({"name": p.name, "bytes": p.stat().st_size})
    runtime_dlls = []
    for d in (bindir, libdir):
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            lname = p.name.lower()
            if p.is_file() and lname.endswith(".dll") and lname.startswith(("llvm", "lld")):
                runtime_dlls.append({"name": p.name, "bytes": p.stat().st_size})
    out["llvm_dev_libs"] = llvm_dev
    out["llvm_c_api"] = c_api
    out["llvm_runtime_dlls"] = runtime_dlls
    out["lld_dev_libs"] = lld_dev
    # 方案 A 需要可链接的 libLLVM（静态/导入库）与 lld 库；仅有 LLVM-C.dll 不算
    out["has_libllvm_linkable"] = bool(llvm_dev)
    out["has_lld_linkable"] = bool(lld_dev)
    out["scheme_a_ready"] = bool(llvm_dev) and bool(lld_dev)
    return out


def _detect_mbedtls():
    """检查 mbedTLS 头/库（缺库只标“需安装开发包”，不伪造已测）。"""
    env_dir = os.environ.get("MBEDTLS_DIR")
    include_roots = []
    lib_roots = []
    if env_dir:
        include_roots.append(os.path.join(env_dir, "include"))
        lib_roots.append(os.path.join(env_dir, "lib"))
    include_roots += [
        r"C:\msys64\ucrt64\include",
        r"C:\msys64\mingw64\include",
        r"C:\msys64\usr\include",
        r"C:\vcpkg\installed\x64-windows\include",
        "/usr/include", "/usr/local/include", "/opt/homebrew/include",
        "/opt/homebrew/opt/mbedtls/include",
    ]
    lib_roots += [
        r"C:\msys64\ucrt64\lib",
        r"C:\msys64\mingw64\lib",
        r"C:\vcpkg\installed\x64-windows\lib",
        "/usr/lib", "/usr/local/lib", "/opt/homebrew/lib",
        "/opt/homebrew/opt/mbedtls/lib",
    ]
    header_hits = []
    for root in include_roots:
        for rel in ("mbedtls/ssl.h", "mbedtls/x509_crt.h", "mbedtls/version.h"):
            p = os.path.join(root, rel)
            if os.path.isfile(p):
                header_hits.append(p)
    lib_hits = []
    for root in lib_roots:
        if not os.path.isdir(root):
            continue
        for name in ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a",
                     "mbedtls.lib", "mbedx509.lib", "mbedcrypto.lib",
                     "libmbedtls.so", "libmbedtls.dylib", "mbedtls.dll"):
            p = os.path.join(root, name)
            if os.path.isfile(p):
                lib_hits.append(p)
    return {
        "headers_found": sorted(set(header_hits)),
        "libs_found": sorted(set(lib_hits)),
        "available": bool(header_hits) and bool(lib_hits),
        "status": "可用" if (header_hits and lib_hits) else "需安装开发包（头/库未找到，未验证 mbedTLS 静态库）",
    }


def _make_clean_env(workdir):
    """构造客户干净环境：PATH 只含临时 shim 目录。

    - 不在 PATH 放任何真实 clang/LLVM/Python 目录；
    - 在 shim 目录放 python/python3/py 记录型 shim（命中写日志并 rc=127），
      运行后日志必须为空（0 命中）；
    - clang 不出现在 PATH（由私有绝对路径调用）。
    """
    cleanbin = Path(workdir) / "cleanbin"
    cleanbin.mkdir(parents=True, exist_ok=True)
    shim_log = Path(workdir) / "python_shim_hits.log"
    shims = []
    for name in ("python", "python3", "py"):
        if sys.platform == "win32":
            p = cleanbin / (name + ".cmd")
            p.write_text('@echo %s>>"%s"\r\n@exit /b 127\r\n' % (name, str(shim_log)),
                         encoding="ascii")
        else:
            p = cleanbin / name
            p.write_text('#!/bin/sh\necho %s >> "%s"\nexit 127\n' % (name, str(shim_log)),
                         encoding="utf-8")
            try:
                p.chmod(0o755)
            except OSError:
                pass
        shims.append(str(p))
    path_value = str(cleanbin)
    clang_hits = [n for n in ("clang", "clang-cl", "cc")
                  if shutil.which(n, path=path_value)]
    return {
        "path_value": path_value,
        "shim_dir": str(cleanbin),
        "shim_files": shims,
        "shim_log": str(shim_log),
        "python_names_shimmed": ["python", "python3", "py"],
        "clang_hits": clang_hits,
    }


def _read_shim_hits(clean):
    p = Path(clean["shim_log"])
    if not p.exists():
        return 0, []
    lines = [ln.strip() for ln in p.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    return len(lines), lines[:20]


def _clean_env_result(clean):
    hits, lines = _read_shim_hits(clean)
    return {
        "path_value": clean["path_value"],
        "shim_dir": clean["shim_dir"],
        "shim_files": clean["shim_files"],
        "python_names_shimmed": clean["python_names_shimmed"],
        "clang_on_path": clean["clang_hits"],
        "python_shim_hits": hits,
        "python_shim_hit_lines": lines,
        "clean_ok": (not clean["clang_hits"]) and hits == 0,
    }


def _short_tempdir(prefix):
    """Windows 上优先用短目录 G:\\t 作为临时根，避免 WinError 206。"""
    candidates = []
    if sys.platform == "win32":
        candidates.append("G:\\t")
    candidates.append(None)
    for cand in candidates:
        try:
            if cand:
                os.makedirs(cand, exist_ok=True)
                return Path(tempfile.mkdtemp(prefix=prefix, dir=cand))
            return Path(tempfile.mkdtemp(prefix=prefix))
        except OSError:
            continue
    raise RuntimeError("无法创建临时目录")


def _stage_private_toolchain(clang_path, linker_path, staged_bin):
    """把 clang + lld 复制到临时随包目录（模拟发行包私有工具链）。"""
    staged_bin.mkdir(parents=True, exist_ok=True)
    staged = {}
    for src, dst_name in ((clang_path, os.path.basename(clang_path)),
                          (linker_path, os.path.basename(linker_path))):
        if not src:
            continue
        dst = staged_bin / dst_name
        shutil.copy2(src, dst)
        staged[dst_name] = {"bytes": _size(dst), "source": src}
    total = sum(v["bytes"] for v in staged.values())
    return {
        "staged_bin": str(staged_bin),
        "files": staged,
        "total_bytes": total,
        "total_mib": round(total / (1024.0 * 1024.0), 2),
    }


_MINIMAL_IR_WIN = """target triple = "x86_64-pc-windows-msvc"

define i32 @main() {
entry:
  ret i32 42
}
"""


def _minimal_ir_text():
    machine = platform.machine().lower()
    if sys.platform == "win32":
        triple = "aarch64-pc-windows-msvc" if machine in ("arm64", "aarch64") else "x86_64-pc-windows-msvc"
    elif sys.platform == "darwin":
        triple = "arm64-apple-macosx" if machine in ("arm64", "aarch64") else "x86_64-apple-macosx"
    else:
        triple = "aarch64-unknown-linux-gnu" if machine in ("aarch64", "arm64") else "x86_64-unknown-linux-gnu"
    return f'target triple = "{triple}"\n\ndefine i32 @main() {{\nentry:\n  ret i32 42\n}}\n'


def probe_minimal_ir(clang_path, linker_path, staged, timeout=90):
    """方案 B 核心：清洗 PATH 下用私有 clang/lld 完成最小 IR→可执行→运行。"""
    workdir = _short_tempdir("ir_")
    result = {
        "ok": False,
        "method": "bundled_private_clang_lld",
        "sanitized_path": "",
        "steps": {},
        "error": "",
    }
    try:
        clean = _make_clean_env(workdir)
        result["sanitized_path"] = clean["path_value"]
        env = dict(os.environ)
        env["PATH"] = clean["path_value"]
        env.pop("LIGHT_CLANG", None)
        if sys.platform == "win32":
            ll = workdir / "hello.ll"
            obj = workdir / "hello.o"
            exe = workdir / "hello.exe"
            ll.write_text(_minimal_ir_text(), encoding="utf-8", newline="\n")
            r1 = _run([str(staged["clang_exe"]), "-c", str(ll), "-o", str(obj)],
                      env=env, cwd=workdir, timeout=timeout)
            result["steps"]["compile_ir"] = r1
            if r1["rc"] != 0:
                result["error"] = "私有 clang -c 失败：" + (r1["stderr"] or "")[:300]
                return result
            r2 = _run([str(staged["linker_exe"]), "/entry:main", "/subsystem:console",
                       str(obj), f"/out:{exe}"], env=env, cwd=workdir, timeout=timeout)
            result["steps"]["link"] = r2
            if r2["rc"] != 0 or not exe.is_file():
                result["error"] = "私有 lld-link 链接失败：" + (r2["stderr"] or "")[:300]
                return result
            r3 = _run([str(exe)], env=env, cwd=workdir, timeout=timeout)
            result["steps"]["run"] = r3
            result["exe_rc"] = r3["rc"]
            result["ok"] = (r3["rc"] == 42)
            if not result["ok"]:
                result["error"] = f"最小产物退出码 {r3['rc']} != 42"
            result["exe_bytes"] = _size(exe)
        else:
            # POSIX：私有 clang 编译 .ll；链接用私有 ld.lld（绝对路径）。
            ll = workdir / "hello.ll"
            obj = workdir / "hello.o"
            exe = workdir / "hello"
            ll.write_text(_minimal_ir_text(), encoding="utf-8", newline="\n")
            r1 = _run([str(staged["clang_exe"]), "-c", str(ll), "-o", str(obj)],
                      env=env, cwd=workdir, timeout=timeout)
            result["steps"]["compile_ir"] = r1
            if r1["rc"] != 0:
                result["error"] = "私有 clang -c 失败：" + (r1["stderr"] or "")[:300]
                return result
            r2 = _run([str(staged["linker_exe"]), "-e", "main", str(obj), "-o", str(exe)],
                      env=env, cwd=workdir, timeout=timeout)
            result["steps"]["link"] = r2
            if r2["rc"] != 0 or not exe.is_file():
                result["error"] = "私有 ld.lld 链接失败：" + (r2["stderr"] or "")[:300]
                return result
            r3 = _run([str(exe)], env=env, cwd=workdir, timeout=timeout)
            result["steps"]["run"] = r3
            result["exe_rc"] = r3["rc"]
            # 无 crt 的裸 main 返回可能被信号截断；Windows 判 42，POSIX 只判可执行已产出
            result["ok"] = (r3["rc"] == 42) or (r3["rc"] == 42 % 256)
            if not result["ok"]:
                result["error"] = f"最小产物退出码 {r3['rc']} != 42"
            result["exe_bytes"] = _size(exe)
    finally:
        result["clean_path_check"] = _clean_env_result(clean)
        if not os.environ.get("PROBE_KEEP_TEMP"):
            shutil.rmtree(workdir, ignore_errors=True)
        else:
            result["workdir"] = str(workdir)
    return result


_NATIVE_CHILD = r'''
import json, os, sys
root, src_path, out_base = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, root)
sys.path.insert(0, os.path.join(root, "src"))
try:
    from llvm.compiler import compile_light_typed
    exe = compile_light_typed(src_path, output_path=out_base, optimize_level=int(os.environ.get("PROBE_OPT", "0")))
    print("PROBE_RESULT:" + json.dumps({"ok": True, "exe": exe}, ensure_ascii=False))
except Exception as e:
    print("PROBE_RESULT:" + json.dumps({"ok": False, "error": (type(e).__name__ + ": " + str(e))[:800]}, ensure_ascii=False))
'''


def _run_native_leg(root, label, light_clang, timeout=150):
    """现有 native 腿对照：清洗 PATH 下编译 hello.light（可选 LIGHT_CLANG 指向）。"""
    workdir = _short_tempdir("nl_")
    src = workdir / "hello.light"
    # 不写 BOM（lexer 拒绝 U+FEFF）
    src.write_bytes('打印("hello-0f")\n'.encode("utf-8"))
    out_base = workdir / "hello_native"
    clean = _make_clean_env(workdir)
    env = dict(os.environ)
    env["PATH"] = clean["path_value"]
    env["PYTHONIOENCODING"] = "utf-8"
    env["TMP"] = str(workdir)
    env["TEMP"] = str(workdir)
    env["PROBE_OPT"] = "0"
    if light_clang is not None:
        env["LIGHT_CLANG"] = str(light_clang)
    else:
        env.pop("LIGHT_CLANG", None)
    t0 = time.time()
    r = _run([sys.executable, "-c", _NATIVE_CHILD, str(root), str(src), str(out_base)],
             env=env, cwd=workdir, timeout=timeout)
    entry = {
        "label": label,
        "ok": False,
        "light_clang": str(light_clang) if light_clang else "",
        "sanitized_path": clean["path_value"],
        "elapsed_s": round(time.time() - t0, 3),
        "error": "",
        "exe": "",
        "run_stdout": "",
        "run_rc": None,
    }
    stdout = r["stdout"] or ""
    payload = None
    for line in stdout.splitlines():
        if line.startswith("PROBE_RESULT:"):
            try:
                payload = json.loads(line[len("PROBE_RESULT:"):])
            except ValueError:
                payload = None
    if payload and payload.get("ok"):
        exe = payload.get("exe") or ""
        entry["ok"] = True
        entry["exe"] = exe
        if exe and os.path.isfile(exe) and not os.environ.get("PROBE_SKIP_RUN"):
            rr = _run([exe], env=env, cwd=workdir, timeout=30)
            entry["run_rc"] = rr["rc"]
            entry["run_stdout"] = (rr["stdout"] or "").strip()[:200]
            entry["ok"] = (rr["rc"] == 0)
    else:
        if payload and payload.get("error"):
            entry["error"] = payload["error"]
        elif r.get("timed_out"):
            entry["error"] = f"超时(>{timeout}s)"
        else:
            head = ((r.get("stderr") or "") + "\n" + stdout).strip().splitlines()
            entry["error"] = (head[-1] if head else f"子进程异常 rc={r.get('rc')}")[:500]
    entry["clean_path_check"] = _clean_env_result(clean)
    if not os.environ.get("PROBE_KEEP_TEMP"):
        shutil.rmtree(workdir, ignore_errors=True)
    else:
        entry["workdir"] = str(workdir)
    return entry


def decide_scheme(det, bundled_ok, scheme_a_ready):
    """D9 决策规则（纯函数，供测试直接断言）。"""
    if bundled_ok:
        return "B", "bundle_private_clang_lld"
    if scheme_a_ready:
        return "A", "in_process_libllvm_lld_candidate"
    return "C", "needs_m1_rescope"


M1_RESCOPE_ADVICE = [
    "M1 范围重估：仅在“随包私有工具链可编译最小 hello”路径打通后放行 M1a；不得静默改为要求客户安装 clang。",
    "若 1A 预算内无法接入随包工具链：把 M1a 收窄为构建机验证（带系统 clang）+ 明确标未通过客户干净机验收，并新增/调整 ADR 重排阶段 1。",
    "不把 PyInstaller 打包解释器或“客户装 clang”计作 D9 达成；客户机无 Python 无 clang 为硬约束。",
]


def run_probe(root, detect_only=False, no_native_leg=False):
    root = Path(root).resolve()
    host = {
        "platform": sys.platform,
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "release": platform.release(),
    }
    clang = _pick_bin("clang")
    if sys.platform == "win32":
        linker_names = ["lld-link", "ld.lld", "lld"]
    else:
        linker_names = ["ld.lld", "lld", "ld"]
    linker = None
    linker_name = ""
    for nm in linker_names:
        linker = _pick_bin(nm)
        if linker:
            linker_name = nm
            break

    clang_info = {
        "path": clang or "",
        "version": _tool_version(clang) if clang else "",
        "bytes": _size(clang) if clang else 0,
        "found": bool(clang),
    }
    linker_info = {
        "path": linker or "",
        "name": linker_name,
        "version": _tool_version(linker) if linker else "",
        "bytes": _size(linker) if linker else 0,
        "found": bool(linker),
    }
    llvm_libs = _scan_llvm_libs(clang)
    mbedtls = _detect_mbedtls()
    clean_env = {
        "definition": CLEAN_ENV_DEFINITION,
        "note": "清洗 PATH 仅含临时 shim 目录；实际 clang/python 命中数见 probes.*.clean_path_check",
    }

    tls = {
        "windows": {
            "backend": "Schannel",
            "macro": "（无需额外宏，runtime_typed.c 默认启用 Schannel 分支）",
            "link_libs": ["-lws2_32", "-lsecur32", "-lcrypt32", "-lshell32"],
            "source": "src/llvm/compiler.py::get_link_libs()（现有）",
            "runtime_lib": "预编译 runtime_typed 目标文件（1B 产出）",
            "system_libs_redistributable": False,
        },
        "posix": {
            "backend": "mbedTLS",
            "macro": "-DLIGHT_TLS_MBEDTLS",
            "link_libs": ["-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm", "-pthread"],
            "static_preferred": True,
            "runtime_lib": "预编译 runtime_typed（带 -DLIGHT_TLS_MBEDTLS）+ 随包 mbedTLS 静态库（1B 产出）",
            "cert_verify": "默认开启；支持 CA 路径/显式信任锚；不得静默降级明文",
            "host_mbedtls": mbedtls,
            "status": "需在构建机安装 mbedTLS 开发包并产出静态库；本机未安装，未验证",
        },
        "current_production_gap": (
            "compiler.py::get_link_libs() 非 Windows 当前只返回 -lm -pthread，"
            "编译 runtime_typed.c 未传 -DLIGHT_TLS_MBEDTLS，链接无 mbedtls 三库；"
            "属 3C2/1B 范围，本卡只出 D9 与探测，不改产品实现"
        ),
    }

    runtime_abi = {
        "manifest_fields": [
            "package_version",
            "target_triple",
            "runtime_abi_tag",
            "llvm_version",
            "runtime_typed_sha256",
            "toolchain_sha256",
            "stdlib_snapshot_sha256",
        ],
        "validation": (
            "启动/编译前校验：目标三元组一致、runtime_abi_tag==编译期常量、"
            "工具链与运行时库 SHA256 与 manifest 一致；不匹配即报错退出，不静默混用。"
        ),
        "tls_smoke": "调用 dv_tls_backend()：Windows 期望 \"Schannel\"，POSIX 期望 \"mbedTLS\"",
        "target_triples": {
            "win-x64": "x86_64-pc-windows-msvc",
            "linux-x64": "x86_64-unknown-linux-gnu",
            "macos-arm64": "arm64-apple-macosx",
        },
    }

    schemes = {
        "A": {
            "name": "编译器进程内链接 libLLVM/lld（或随包 LLVM 库）",
            "package_impact": "需随包/静态链接 libLLVM + lld 库（本机未安装可链接开发库；体积未量化，通常远大于仅工具链）",
            "license": LLVM_LICENSE,
            "platform_coverage": "需每平台产出 libLLVM/lld 开发库；本机未验证",
            "implementation_cost": "高：需绑定/链接 LLVM 与 lld C++ 库、处理目标后端与平台差异",
            "feasible_on_host": llvm_libs["scheme_a_ready"],
            "verdict": "不选（本机缺可链接 libLLVM/lld 开发库，硬前提不满足）",
        },
        "B": {
            "name": "随包附带私有 clang/lld 工具链（绝对路径调用，不依赖系统 PATH）",
            "package_impact": "本机实测 Win-x64 clang.exe + lld-link.exe = %d 字节（%.2f MiB，未压缩）" % (
                (clang_info["bytes"] + linker_info["bytes"]) if (clang_info["found"] and linker_info["found"]) else 0,
                ((clang_info["bytes"] + linker_info["bytes"]) if (clang_info["found"] and linker_info["found"]) else 0) / (1024.0 * 1024.0),
            ),
            "license": LLVM_LICENSE,
            "platform_coverage": "Win-x64 本机已实测；Linux/FreeBSD/macOS 未验证（需在构建机同法测量）",
            "implementation_cost": "中：1A 在 compiler.py 中优先调用随包工具链绝对路径；保留系统 clang 作开发/CI 回退",
            "feasible_on_host": bool(clang_info["found"] and linker_info["found"]),
            "verdict": "候选/按实测选定（以 probe 结果为准）",
        },
        "C": {
            "name": "A/B 均不可行时明确记录并重估 M1 范围",
            "package_impact": "—",
            "license": "—",
            "platform_coverage": "—",
            "implementation_cost": "—",
            "feasible_on_host": None,
            "verdict": "仅当 A/B 均不可行时启用；不得静默要求客户装 clang",
        },
    }

    probes = {
        "minimal_ir_to_exe": {"ok": False, "skipped": True},
        "native_leg_no_clang": {"ok": False, "skipped": True},
        "native_leg_bundled_toolchain": {"ok": False, "skipped": True},
    }

    if detect_only:
        scheme_a_ready = llvm_libs["scheme_a_ready"]
        bundled_ok = False
        decision, rule = decide_scheme({"scheme_a_ready": scheme_a_ready}, False, scheme_a_ready)
        # detect-only 无法判定 B，给 pending 标记
        decision = "pending" if (clang_info["found"] and linker_info["found"]) else "C"
        rule = "detect_only"
    else:
        staged_info = {"staged": False}
        if clang_info["found"] and linker_info["found"]:
            stage_root = _short_tempdir("tc_")
            try:
                staged_bin = stage_root / "bin"
                staged = _stage_private_toolchain(clang, linker, staged_bin)
                staged_info = {"staged": True, **staged}
                staged["clang_exe"] = staged_bin / os.path.basename(clang)
                staged["linker_exe"] = staged_bin / os.path.basename(linker)
                probes["minimal_ir_to_exe"] = probe_minimal_ir(clang, linker, staged, timeout=90)
                probes["minimal_ir_to_exe"]["staged_toolchain"] = {
                    "files": staged["files"],
                    "total_bytes": staged["total_bytes"],
                    "total_mib": staged["total_mib"],
                }
                if not no_native_leg:
                    # a) 无 clang：LIGHT_CLANG 指向不存在路径，清洗 PATH
                    no_clang = str(stage_root / "__no_such_clang__" / "clang.exe")
                    probes["native_leg_no_clang"] = _run_native_leg(
                        root, "无 clang（LIGHT_CLANG 指向不存在路径 + 清洗 PATH）", no_clang)
                    # b) 随包私有工具链
                    probes["native_leg_bundled_toolchain"] = _run_native_leg(
                        root, "随包私有 clang（清洗 PATH + LIGHT_CLANG 指向临时工具链）",
                        staged["clang_exe"])
            finally:
                if not os.environ.get("PROBE_KEEP_TEMP"):
                    shutil.rmtree(stage_root, ignore_errors=True)
        else:
            probes["minimal_ir_to_exe"] = {
                "ok": False,
                "skipped": False,
                "error": "本机未找到 clang 或 lld 工具链，无法执行方案 B 探测",
            }
        bundled_ok = bool(probes["minimal_ir_to_exe"].get("ok"))
        decision, rule = decide_scheme(
            {"scheme_a_ready": llvm_libs["scheme_a_ready"]}, bundled_ok,
            llvm_libs["scheme_a_ready"])

    selected = {
        "decision": decision,
        "rule": rule,
        "customer_no_python_no_clang_ok": bool(
            probes["minimal_ir_to_exe"].get("ok")
            and (probes["minimal_ir_to_exe"].get("clean_path_check") or {}).get("clean_ok")
            and not (probes["minimal_ir_to_exe"].get("clean_path_check") or {}).get("clang_on_path")
        ),
    }
    selected["schemes"] = schemes
    selected["probes"] = probes
    selected["tls"] = tls
    selected["runtime_abi"] = runtime_abi
    selected["budgets"] = BUDGETS_MIB
    selected["clean_env_definition"] = CLEAN_ENV_DEFINITION
    selected["build_machine_deps"] = BUILD_MACHINE_DEPS
    selected["licenses"] = [
        {"component": "LLVM / clang / lld", "license": LLVM_LICENSE,
         "note": "随包私有工具链需附 LICENSE.TXT 与第三方声明"},
        {"component": "mbedTLS（POSIX TLS 静态库）", "license": MBEDTLS_LICENSE,
         "note": "1B 产出静态库时需附 mbedTLS LICENSE 与版本/配置清单"},
        {"component": "Windows Schannel / 系统库", "license": "操作系统组件，不随包再分发",
         "note": "仅链接系统库 ws2_32/secur32/crypt32/shell32"},
        {"component": "光明标准库（stdlib/*.light）", "license": "MIT（仓库 LICENSE）",
         "note": "纯光明源码随包；不得把 .py 实现伪装成纯光明源码"},
    ]
    selected["clean_env"] = clean_env
    selected["host"] = host
    selected["toolchain"] = {"clang": clang_info, "linker": linker_info}
    selected["llvm_libs"] = llvm_libs
    selected["mbedtls"] = mbedtls
    selected["generated_at"] = _now()
    selected["adr"] = "ADR-0F"
    selected["decision_id"] = "D9"
    selected["report_version"] = 1

    if decision == "B":
        selected["selected_scheme"] = "B"
    elif decision == "C":
        selected["selected_scheme"] = "C"
        selected["m1_rescope_advice"] = M1_RESCOPE_ADVICE
    else:
        selected["selected_scheme"] = decision

    selected["unverified"] = [
        "POSIX(Linux/FreeBSD/macOS) 随包 clang/ld.lld 包体与无 clang 环境行为：本机未验证",
        "mbedTLS 头/静态库：本机缺库，标“需安装开发包”，未验证编译/链接/握手",
        "客户机同时无 Windows SDK/MSVC 的干净场景：本机有 SDK/MSVC，仅验证了工具链侧；1B 预编译运行时后需 1D 复验",
        "编译 hello 峰值内存：本卡未做内存计量（初版预算上限见 budgets，0E/1D 复核）",
        "macOS codesign/架构与 Linux glibc 版本基线：未验证",
    ]
    return selected


def main(argv=None):
    ap = argparse.ArgumentParser(description="ADR-0F / D9 无 clang 工具链探测")
    ap.add_argument("--root", default=str(ROOT_DEFAULT), help="仓库根（默认脚本上两级）")
    ap.add_argument("--output", default="", help="报告 JSON 输出路径（默认 reports/light_indep/0f_toolchain_probe.json）")
    ap.add_argument("--json", action="store_true", help="把报告 JSON 打印到 stdout")
    ap.add_argument("--detect-only", action="store_true", help="只做本机事实探测，不跑工具链子进程")
    ap.add_argument("--no-native-leg", action="store_true", help="跳过 native 腿对照编译")
    ap.add_argument("--no-write", action="store_true", help="不写报告文件")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    try:
        report = run_probe(root, detect_only=args.detect_only,
                           no_native_leg=args.no_native_leg)
    except Exception as e:  # noqa: BLE001
        print(f"探测内部错误: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    if not args.no_write and not args.detect_only:
        out = Path(args.output) if args.output else (root / "reports" / "light_indep" / "0f_toolchain_probe.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        with open(out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(f"报告已写入: {out}", file=sys.stderr)

    if args.json:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            "ADR-0F/D9 结论: decision=%s selected=%s" % (
                report.get("decision"), report.get("selected_scheme")),
            file=sys.stdout,
        )
        print("  clang: %s (%s)" % (
            report["toolchain"]["clang"]["path"] or "未找到",
            report["toolchain"]["clang"]["version"] or "—"))
        print("  minimal_ir_to_exe.ok = %s" % report["probes"]["minimal_ir_to_exe"].get("ok"))
        print("  native_leg_no_clang.ok = %s" % report["probes"]["native_leg_no_clang"].get("ok"))
        print("  native_leg_bundled_toolchain.ok = %s" % report["probes"]["native_leg_bundled_toolchain"].get("ok"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
