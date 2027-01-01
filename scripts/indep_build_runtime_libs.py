#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-1B（T-1851）：`src/llvm/runtime_typed.c` 预编译库构建脚本。

产出（默认 POSIX）：
  - `runtime_typed.o`：`-O2 -fPIC -DLIGHT_TLS_MBEDTLS` 预编译目标文件；
  - `liblight_runtime_typed.a`：静态库（随包，无 Python 依赖）；
  - `liblight_runtime_typed.dylib` / `.so`：动态库（随包）；
  - `runtime_build.json`：产物哈希、编译/链接参数、TLS 后端冒烟、ABI 标签。

Windows 分支：编译 `runtime_typed.c` 走 Schannel，链接参数固定
`-lws2_32 -lsecur32 -lcrypt32 -lshell32`；本脚本在 Windows 构建机实机执行，
非 Windows 构建机上拒绝伪造 Windows 产物（如实标未验证）。

缺 mbedTLS 静态库/头文件时以非 0 退出并打印安装步骤（不 skip 当通过）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from indep_build_tls_static import (
    INSTALL_HINT,
    EnvironmentMissing,
    sanitize_ar,
    target_triple as _tls_target_triple,
)

SCHEMA = "light.indep_runtime_libs/v1"
WINDOWS_SCHANNEL_LIBS = ["-lws2_32", "-lsecur32", "-lcrypt32", "-lshell32"]
POSIX_TLS_LINK_ARGS = ["-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm", "-pthread"]
REQUIRED_TLS_LIBS = ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def target_info(platform_name: str | None = None, arch: str | None = None) -> dict:
    plat = sys.platform if not platform_name or platform_name == "host" else platform_name
    if plat.startswith("linux"):
        plat = "linux"
    elif plat.startswith("win"):
        plat = "win32"
    elif plat.startswith("darwin"):
        plat = "darwin"
    mach = (arch or platform.machine()).lower()
    if mach in ("amd64",):
        mach = "x86_64"
    if mach in ("arm64", "aarch64"):
        mach = "arm64" if plat == "darwin" else "aarch64"
    return {
        "platform": plat,
        "arch": mach,
        "target_triple": _tls_target_triple(plat, mach),
    }


def _run(cmd: list[str], env: dict | None = None, cwd: Path | None = None,
         timeout: int = 600) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(
            f"命令失败（rc={r.returncode}）：{' '.join(cmd)}\n"
            f"stdout:\n{(r.stdout or '')[-1500:]}\nstderr:\n{(r.stderr or '')[-2500:]}"
        )
    return r


def _compiler_version(cc: str) -> str:
    try:
        r = subprocess.run([cc, "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
        return (r.stdout or r.stderr).splitlines()[0].strip()
    except Exception:
        return "unknown"


def parse_abi_tag(runtime_c: Path) -> str:
    text = runtime_c.read_text(encoding="utf-8", errors="replace")
    m = re.search(r'#define\s+LIGHT_RUNTIME_ABI_TAG\s+"([^"]+)"', text)
    return m.group(1) if m else "unknown"


def _detect_python_symbols(paths: list[Path]) -> tuple[list[str], int]:
    """扫描静态库/动态库的未定义/导出符号，确认不含 Python 符号。"""
    hits: list[str] = []
    symbol_count = 0

    def _has_python_symbol(line: str) -> bool:
        if re.search(
            r"(?<![A-Za-z0-9_])(_?Py[A-Z][A-Za-z0-9_]*|PyObject|Py_[A-Za-z0-9_]+)(?![A-Za-z0-9_])",
            line,
        ):
            return True
        return bool(re.search(r"\bpython[0-9.]*\b", line, re.I))

    for p in paths:
        if not p.is_file():
            continue
        if p.suffix in (".a", ".o"):
            cmd = ["nm", "-u", str(p)]
        elif sys.platform == "darwin":
            cmd = ["nm", "-gU", str(p)]
        else:
            cmd = ["nm", "-D", "--defined-only", str(p)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
        except Exception:
            continue
        for line in (r.stdout or "").splitlines():
            if not line.strip() or line.endswith(":"):
                continue
            symbol_count += 1
            if _has_python_symbol(line):
                hits.append(f"{p.name}: {line.strip()}")
    return hits, symbol_count


def _smoke_test(runtime_lib: Path, tls_dir: Path | None, plat: str,
                expected_backend: str, expected_abi: str,
                clang: str) -> dict:
    """编译并运行最小 C 冒烟：调用 dv_tls_backend()/dv_runtime_abi_tag()。"""
    work = Path(tempfile.mkdtemp(prefix="light_rt_smoke_"))
    try:
        src = work / "tls_smoke.c"
        src.write_text(
            "#include <stdio.h>\n"
            "const char* dv_tls_backend(void);\n"
            "const char* dv_runtime_abi_tag(void);\n"
            "int main(void) {\n"
            "    printf(\"backend=%s\\n\", dv_tls_backend());\n"
            "    printf(\"abi=%s\\n\", dv_runtime_abi_tag());\n"
            "    return 0;\n"
            "}\n",
            encoding="utf-8", newline="\n",
        )
        exe = work / ("tls_smoke.exe" if plat == "win32" else "tls_smoke")
        link_cmd = [clang, str(src), str(runtime_lib)]
        if plat == "win32":
            link_cmd.extend(WINDOWS_SCHANNEL_LIBS)
        else:
            if tls_dir is None:
                raise EnvironmentMissing(INSTALL_HINT.strip())
            for name in REQUIRED_TLS_LIBS:
                link_cmd.append(str(tls_dir / name))
            link_cmd.extend(["-lm", "-pthread"])
        link_cmd.extend(["-o", str(exe)])
        _run(link_cmd)

        env = dict(os.environ)
        # 冒烟可执行不应依赖 Python：清掉 PYTHON*，保留最小 PATH
        for k in list(env):
            if k.startswith("PYTHON"):
                env.pop(k, None)
        r = subprocess.run([str(exe)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=30)
        out = (r.stdout or "").strip()
        parsed: dict[str, str] = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                parsed[k.strip()] = v.strip()
        ok = (
            r.returncode == 0
            and parsed.get("backend") == expected_backend
            and parsed.get("abi") == expected_abi
        )
        return {
            "ok": ok,
            "returncode": r.returncode,
            "stdout": out,
            "backend": parsed.get("backend", ""),
            "abi_tag": parsed.get("abi", ""),
            "expected_backend": expected_backend,
            "expected_abi_tag": expected_abi,
            "link_args": (
                WINDOWS_SCHANNEL_LIBS if plat == "win32" else POSIX_TLS_LINK_ARGS
            ),
            "stderr": (r.stderr or "")[-500:],
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def build_runtime_libs(repo: Path, out_dir: Path, tls_dir: Path | None = None,
                       tls_meta: dict | None = None, platform_name: str = "host",
                       arch: str | None = None, clang_path: str | None = None,
                       force: bool = False, verbose: bool = False) -> dict:
    repo = Path(repo).resolve()
    out_dir = Path(out_dir).resolve()
    runtime_c = repo / "src" / "llvm" / "runtime_typed.c"
    if not runtime_c.is_file():
        raise RuntimeError(f"找不到运行时源文件：{runtime_c}")
    info = target_info(platform_name, arch)
    plat = info["platform"]
    triple = info["target_triple"]
    abi_tag = parse_abi_tag(runtime_c)
    source_sha = sha256_file(runtime_c)

    if plat == "win32" and sys.platform != "win32":
        raise RuntimeError(
            "当前构建机不是 Windows，无法实机编译 Windows 运行时库 / 验证 Schannel 后端。"
            "请在 Windows 构建机执行本脚本；Windows 动态/静态库与 Schannel 冒烟在 "
            "manifest.platforms.win32 中如实标为未验证，仅静态确认链接参数。"
        )

    clang = clang_path or os.environ.get("LIGHT_CLANG") or shutil.which("clang")
    if not clang:
        raise RuntimeError("找不到 clang；构建机请安装 LLVM/clang（或传 --clang / LIGHT_CLANG）。")

    expected_backend = "Schannel" if plat == "win32" else "mbedTLS"
    tls_libs_info: list[dict] = []
    if plat != "win32":
        tls_dir = Path(tls_dir).resolve() if tls_dir else (
            repo / "build" / "light_indep" / "tls" / triple
        )
        if tls_dir is None or not tls_dir.is_dir():
            raise EnvironmentMissing(
                f"找不到 mbedTLS 静态库目录：{tls_dir}\n"
                "请先运行 `python3 scripts/indep_build_tls_static.py build --out-dir <dir>`，"
                "或使用 `python3 scripts/indep_pack_stdlib.py build` 统筹。\n" + INSTALL_HINT
            )
        missing = [n for n in REQUIRED_TLS_LIBS if not (tls_dir / n).is_file()]
        if missing or not (tls_dir / "include" / "mbedtls").is_dir():
            raise EnvironmentMissing(
                f"mbedTLS 静态库/头文件缺失（{', '.join(missing) or 'include/mbedtls'}）：{tls_dir}\n"
                + INSTALL_HINT
            )
        for n in REQUIRED_TLS_LIBS:
            tls_libs_info.append({"name": n, "sha256": sha256_file(tls_dir / n)})
        if tls_meta is None and (tls_dir / "tls_build.json").is_file():
            try:
                tls_meta = json.loads((tls_dir / "tls_build.json").read_text(encoding="utf-8"))
            except Exception:
                tls_meta = None
    else:
        tls_dir = None

    # 缓存键：runtime 源码 + 平台 + TLS 库哈希 + clang 版本
    cc_version = _compiler_version(clang)
    meta_path = out_dir / "runtime_build.json"
    tls_key = tls_libs_info if plat != "win32" else []
    if not force and meta_path.is_file():
        try:
            old = json.loads(meta_path.read_text(encoding="utf-8"))
            if (old.get("source_sha256") == source_sha
                    and old.get("target_triple") == triple
                    and old.get("compile", {}).get("compiler_version") == cc_version
                    and old.get("tls_libs", []) == tls_key
                    and old.get("tls_smoke", {}).get("ok") is True
                    and all((out_dir / f["path"]).is_file() for f in old.get("files", []))):
                return old
        except Exception:
            pass

    if out_dir.exists():
        for child in out_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)

    obj_name = "runtime_typed.obj" if plat == "win32" else "runtime_typed.o"
    obj_path = out_dir / obj_name
    compile_flags: list[str] = ["-c", "-O2"]
    defines: list[str] = []
    includes: list[str] = []
    if plat == "win32":
        compile_flags.append("-fPIC")  # 对 clang-cl/llvm 目标无副作用；保留统一
        link_args = list(WINDOWS_SCHANNEL_LIBS)
    else:
        compile_flags.extend(["-fPIC", "-DLIGHT_TLS_MBEDTLS"])
        defines.append("LIGHT_TLS_MBEDTLS")
        includes.append("mbedtls/include")
        compile_flags.extend(["-I", str(tls_dir / "include")])
        link_args = list(POSIX_TLS_LINK_ARGS)

    _run([clang, *compile_flags, str(runtime_c), "-o", str(obj_path)])

    # 静态库
    static_path = out_dir / ("light_runtime_typed.lib" if plat == "win32"
                             else "liblight_runtime_typed.a")
    ar_tool = shutil.which("llvm-ar") or shutil.which("ar")
    if not ar_tool:
        raise RuntimeError("找不到 ar/llvm-ar，无法创建运行时静态库")
    env = dict(os.environ)
    env["ZERO_AR_DATE"] = "1"  # 尽量去掉归档时间戳，保证可复现哈希
    _run([ar_tool, "rcs", str(static_path), str(obj_path)], env=env)
    sanitize_ar(static_path)

    # 动态库
    shared_path: Path | None = None
    if plat == "darwin":
        shared_path = out_dir / "liblight_runtime_typed.dylib"
        _run([clang, "-dynamiclib", "-install_name",
              "@rpath/liblight_runtime_typed.dylib", "-o", str(shared_path),
              str(obj_path), *[str(tls_dir / n) for n in REQUIRED_TLS_LIBS],
              "-lm", "-pthread"])
    elif plat == "linux":
        shared_path = out_dir / "liblight_runtime_typed.so"
        _run([clang, "-shared", "-fPIC", "-o", str(shared_path),
              str(obj_path), *[str(tls_dir / n) for n in REQUIRED_TLS_LIBS],
              "-lm", "-pthread"])
    elif plat == "win32":
        shared_path = out_dir / "light_runtime_typed.dll"
        _run([clang, "-shared", "-o", str(shared_path), str(obj_path),
              *WINDOWS_SCHANNEL_LIBS])

    smoke = _smoke_test(static_path, tls_dir, plat, expected_backend, abi_tag, clang)
    if not smoke["ok"]:
        raise RuntimeError(
            f"TLS 后端冒烟失败：期望 backend={expected_backend} abi={abi_tag}，"
            f"实际 stdout={smoke['stdout']!r} rc={smoke['returncode']} stderr={smoke['stderr']}"
        )

    check_paths = [static_path] + ([shared_path] if shared_path else [])
    hits, sym_count = _detect_python_symbols(check_paths)
    no_python = {
        "ok": not hits,
        "method": "nm 扫描运行时静态库/动态库符号（未定义 + 导出/动态符号），检查 Py_/PyObject/python 模式",
        "symbols_scanned": sym_count,
        "hits": hits,
    }

    files: list[dict] = []
    for p in sorted(out_dir.iterdir()):
        if p.is_file() and p.name != "runtime_build.json":
            files.append({"path": p.name, "sha256": sha256_file(p), "size": p.stat().st_size})

    metadata = {
        "schema": SCHEMA,
        "source": "src/llvm/runtime_typed.c",
        "source_sha256": source_sha,
        "platform": plat,
        "target_triple": triple,
        "abi_tag": abi_tag,
        "tls_backend_expected": expected_backend,
        "compile": {
            "compiler": Path(clang).name,
            "compiler_version": cc_version,
            "flags": compile_flags,
            "defines": defines,
            "includes": includes,
        },
        "link_args": link_args,
        "tls_libs": tls_libs_info,
        "tls_version": (tls_meta or {}).get("version", "") if plat != "win32" else "",
        "files": files,
        "tls_smoke": smoke,
        "no_python_dependency": no_python,
        "unverified": (
            ["非 Windows 构建机无法实机验证 Schannel；Windows 分支需在 Windows 构建机复跑"]
            if plat != "win32" else
            ["公网 TLS 握手不在本卡范围（只做 dv_tls_backend() 冒烟）"]
        ),
    }
    meta_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return metadata


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ADR-1B 运行时预编译库构建")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build")
    b.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    b.add_argument("--out-dir", default=None)
    b.add_argument("--tls-dir", default=None)
    b.add_argument("--platform", default="host")
    b.add_argument("--arch", default=None)
    b.add_argument("--clang", default=None)
    b.add_argument("--json-out", default=None)
    b.add_argument("--force", action="store_true")
    b.add_argument("--verbose", action="store_true")
    sub.add_parser("info")
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve() if hasattr(args, "repo") else Path(__file__).resolve().parents[1]
    if args.cmd == "info":
        info = target_info()
        info["abi_tag"] = parse_abi_tag(repo / "src" / "llvm" / "runtime_typed.c")
        info["posix_tls_link_args"] = POSIX_TLS_LINK_ARGS
        info["windows_schannel_link_args"] = WINDOWS_SCHANNEL_LIBS
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    if args.cmd in (None, "build"):
        info = target_info(getattr(args, "platform", "host"), getattr(args, "arch", None))
        out_dir = Path(args.out_dir).resolve() if getattr(args, "out_dir", None) else (
            repo / "build" / "light_indep" / "runtime" / info["target_triple"]
        )
        try:
            meta = build_runtime_libs(
                repo, out_dir,
                tls_dir=getattr(args, "tls_dir", None),
                platform_name=getattr(args, "platform", "host"),
                arch=getattr(args, "arch", None),
                clang_path=getattr(args, "clang", None),
                force=getattr(args, "force", False),
                verbose=getattr(args, "verbose", False),
            )
        except EnvironmentMissing as e:
            if getattr(args, "json_out", None):
                Path(args.json_out).write_text(
                    json.dumps({"status": "environment_missing", "error": str(e)},
                               ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            print(f"[runtime] 环境缺失：\n{e}", file=sys.stderr)
            return 3
        except RuntimeError as e:
            if getattr(args, "json_out", None):
                Path(args.json_out).write_text(
                    json.dumps({"status": "error", "error": str(e)},
                               ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            print(f"[runtime] 失败：{e}", file=sys.stderr)
            return 4
        if getattr(args, "json_out", None):
            Path(args.json_out).write_text(
                json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        print(json.dumps({
            "status": "ok",
            "out_dir": str(out_dir),
            "target_triple": meta["target_triple"],
            "abi_tag": meta["abi_tag"],
            "tls_backend": meta["tls_smoke"]["backend"],
            "smoke_ok": meta["tls_smoke"]["ok"],
            "no_python_dependency": meta["no_python_dependency"]["ok"],
            "files": [f["path"] for f in meta["files"]],
        }, ensure_ascii=False))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
