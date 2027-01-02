#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2B（T-1855）：X = 原生 runner/编译执行核心入口。

依据 ADR-0E（D3）：X = 原生 runner/编译执行（等价 `--backend llvm-typed`），
不是轻量 VM 字节码。本模块提供 `light run` 默认路径可直接调用的 X 核心入口：

  * compile_native：编译 `.light` → 平台原生可执行（复用阶段 1 的
    `src.llvm.compiler.compile_light_typed` / codegen_typed / runtime_typed.c /
    mbedTLS 静态库或平台 Schannel；不重写编译器/运行时）；
  * run_native_file：编译到临时目录 → 执行原生产物 → 透传退出码/argv；
  * run_native_cli：独立 X 入口（`python -m src.indep.native_runner run hello.light`），
    供 2D 默认切换调用与无 Python 子进程验收；
  * BUILTIN_DISPATCH / CORE_FEATURES：内建分派与核心语言子集到 runtime 符号的
    显式表，供测试/审计确认复用边界（运行时内实际分派由 codegen_typed/runtime 完成）；
  * 可选接入 ADR-2A LRN1 描述符（若 `src.indep.exec_format` 已合入，编译时在同目录
    写 `.lrn` sidecar 并在结果中返回其摘要；未合入时跳过，不阻塞 2B 独立验证）。

硬口径：
  1. `run` 产物只写系统临时目录，不写源码树；
  2. 退出码原样透传；
  3. 运行期不启动任何 Python 子进程（编译期仅调用 clang/链接器与原生运行时）。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCHEMA = "light.indep.native_runner/v1"
X_BACKEND = "llvm-typed"
X_BACKEND_ALIASES = ("llvm-typed", "native")
DEFAULT_OPT_LEVEL = 2

# 内建分派表：内建名 -> runtime 符号类别。实际 codegen 在 src/llvm/codegen_typed.py
# 发射这些 runtime 调用；本表用于 2B 复用边界与回归审计（每个符号都存在于 runtime_typed.c）。
BUILTIN_DISPATCH: dict[str, dict[str, Any]] = {
    "打印": {"category": "io", "runtime_symbols": ["dv_println", "dv_print"],
             "semantics": "多参以空格分隔、末尾换行；返回空"},
    "输出": {"category": "io", "runtime_symbols": ["dv_println", "dv_print"],
             "semantics": "打印别名"},
    "印": {"category": "io", "runtime_symbols": ["dv_println"],
           "semantics": "打印兼容别名（native 入口安装 印→打印）"},
    "读取文件": {"category": "file_io", "runtime_symbols": ["dv_read_file"],
                 "semantics": "UTF-8 读取整个文件返回字符串；缺失文件运行时报错"},
    "写入文件": {"category": "file_io", "runtime_symbols": ["dv_write_file"],
                 "semantics": "UTF-8 覆盖写入文件；返回 0"},
    "追加文件": {"category": "file_io", "runtime_symbols": ["dv_append_file"],
                 "semantics": "UTF-8 追加写入文件"},
    "长度": {"category": "collection_string", "runtime_symbols": ["dv_len"],
             "semantics": "列表元素数/字典键数/字符串字符数"},
    "长": {"category": "collection_string", "runtime_symbols": ["dv_len"],
           "semantics": "长度别名"},
    "取类型": {"category": "type", "runtime_symbols": ["dv_get_type_name"],
               "semantics": "返回类型名字符串（int/float/str/list/dict/bool/null…）"},
    "类型": {"category": "type", "runtime_symbols": ["dv_get_type_name"],
             "semantics": "取类型别名"},
    "转整数": {"category": "convert", "runtime_symbols": ["dv_to_int"],
               "semantics": "数值/字符串转整数"},
    "码位": {"category": "string", "runtime_symbols": ["dv_ord"],
             "semantics": "取字符串首字符码点"},
    "字符自码位": {"category": "string", "runtime_symbols": ["dv_chr"],
                   "semantics": "码点转 UTF-8 字符串"},
    "TLS后端": {"category": "runtime_abi", "runtime_symbols": ["dv_tls_backend"],
                "semantics": "mbedTLS（POSIX）/ Schannel（Windows）后端名"},
    "ABI标签": {"category": "runtime_abi", "runtime_symbols": ["dv_runtime_abi_tag"],
                "semantics": "runtime ABI 标签 light-runtime-typed-abi-v1"},
}

CORE_FEATURES: dict[str, dict[str, Any]] = {
    "hello": {"test_case": "hello", "entry": "main 顶层语句 + 打印/印",
              "runtime_symbols": ["dv_str", "dv_println", "dv_print"]},
    "function_call": {"test_case": "functions_loops",
                      "entry": "段落 名 接收 参数：返回 expr；调用生成 native 函数并传参",
                      "runtime_symbols": []},
    "loops": {"test_case": "functions_loops",
              "entry": "当 条件： / 遍历 列表 为 项：；条件与循环由 LLVM 分支实现",
              "runtime_symbols": ["dv_cmp", "dv_lt", "dv_add"]},
    "strings": {"test_case": "strings_unicode",
                "entry": "UTF-8 字符串字面量/拼接/比较/长度",
                "runtime_symbols": ["dv_str", "dv_concat", "dv_add", "dv_len"]},
    "lists": {"test_case": "lists_dicts",
              "entry": "列表字面量/下标/追加/长度",
              "runtime_symbols": ["dv_list_new", "dv_list_append", "dv_list_get",
                                  "dv_len", "dv_index_set"]},
    "dicts": {"test_case": "lists_dicts",
              "entry": "字典字面量/键访问/设置",
              "runtime_symbols": ["dv_dict_new", "dv_dict_get", "dv_dict_set",
                                  "dv_dict_has"]},
}


class NativeRunError(RuntimeError):
    """X 编译/运行入口错误。"""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _ensure_repo_on_path() -> None:
    root = str(_repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    scripts = str(_repo_root() / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)


def _exe_ext() -> str:
    return ".exe" if sys.platform == "win32" else ""


def _host_triple() -> str:
    m = (platform.machine() or "x86_64").lower()
    if sys.platform == "darwin":
        return "arm64-apple-macosx" if m in ("arm64", "aarch64") else "x86_64-apple-macosx"
    if sys.platform == "win32":
        return "aarch64-pc-windows-msvc" if m in ("arm64", "aarch64") else "x86_64-pc-windows-msvc"
    return "aarch64-unknown-linux-gnu" if m in ("arm64", "aarch64") else "x86_64-unknown-linux-gnu"


def _ensure_builtin_aliases() -> None:
    try:
        from src.c_backend import install_native_builtin_aliases
    except Exception:  # noqa: BLE001
        try:
            from c_backend import install_native_builtin_aliases
        except Exception:  # noqa: BLE001
            return
    try:
        install_native_builtin_aliases()
    except Exception:  # noqa: BLE001
        pass


def _compile_light_typed(*args, **kwargs):
    _ensure_repo_on_path()
    try:
        from src.llvm.compiler import compile_light_typed
    except Exception:  # noqa: BLE001
        from llvm.compiler import compile_light_typed  # type: ignore
    return compile_light_typed(*args, **kwargs)


def _maybe_write_lrn_sidecar(source_path: Path, exe_path: Path,
                             stdlib_dir: str | None) -> dict | None:
    """若 ADR-2A 的 LRN1 模块已合入，写 sidecar 描述符并返回摘要；否则返回 None。"""
    try:
        _ensure_repo_on_path()
        from src.indep import exec_format as ef
    except Exception:  # noqa: BLE001
        return None
    try:
        desc = ef.build_manifest_from_source(
            source_path, target_triple=_host_triple(),
            compiler_version="0.4.6", stdlib_dir=stdlib_dir,
        )
        sidecar = exe_path.with_name(exe_path.name + ".lrn")
        blob = ef.encode_descriptor(desc)
        sidecar.write_bytes(blob)
        return {
            "path": str(sidecar),
            "sha256": hashlib.sha256(blob).hexdigest(),
            "format_version": desc["format_version"],
            "payload_bytes": len(blob) - ef.HEADER_SIZE,
        }
    except Exception:  # noqa: BLE001
        return None


def compile_native(source_path: str | Path, output_path: str | Path | None = None,
                   *, verbose: bool = False, optimize_level: int = DEFAULT_OPT_LEVEL,
                   optimize_size: bool = False, debug: bool = False,
                   search_paths: list[str] | None = None,
                   write_descriptor: bool = True) -> dict:
    """X 编译入口：把 `.light` 源码编为平台原生可执行文件（复用阶段 1 编译器栈）。"""
    src = Path(source_path)
    if not src.is_file():
        raise NativeRunError(f"源文件不存在: {src}")
    _ensure_builtin_aliases()
    out = Path(output_path) if output_path else src.with_suffix(_exe_ext() or ".out")
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    try:
        exe = _compile_light_typed(
            str(src), str(out), verbose=verbose,
            optimize_level=optimize_level, optimize_size=optimize_size,
            debug=debug, search_paths=search_paths,
        )
    except Exception as e:  # noqa: BLE001
        raise NativeRunError(f"原生编译失败（backend={X_BACKEND}）: {type(e).__name__}: {e}") from e
    exe_path = Path(exe) if exe else out
    if not exe_path.is_file():
        raise NativeRunError(f"原生编译未产出可执行文件: {exe_path}")
    compile_seconds = time.perf_counter() - t0
    descriptor = None
    if write_descriptor:
        descriptor = _maybe_write_lrn_sidecar(src, exe_path,
                                              search_paths[0] if search_paths else None)
    return {
        "exe_path": str(exe_path),
        "compile_seconds": compile_seconds,
        "exe_bytes": exe_path.stat().st_size,
        "descriptor": descriptor,
        "backend": X_BACKEND,
        "target_triple": _host_triple(),
    }


def run_native_file(source_path: str | Path, argv: list[str] | None = None,
                    *, capture: bool = True, timeout: float | None = None,
                    verbose: bool = False, optimize_level: int = DEFAULT_OPT_LEVEL,
                    optimize_size: bool = False, debug: bool = False,
                    stdlib_dir: str | None = None, preserve_temp: bool = False,
                    env: dict | None = None) -> dict:
    """X 核心运行入口：临时目录编译 → 执行原生产物 → 透传退出码。

    `stdlib_dir` 遵循 ADR-0G：仅当为有效目录时作为 imports 搜索第一优先级；
    无效/缺省时回退默认解析链（不报错、不改变退出码）。
    """
    src = Path(source_path).resolve()
    if not src.is_file():
        raise NativeRunError(f"文件不存在: {src}")
    search_paths = None
    effective_stdlib = None
    if stdlib_dir:
        sd = Path(stdlib_dir)
        if sd.is_dir():
            effective_stdlib = str(sd.resolve())
            search_paths = [effective_stdlib]
    argv = list(argv or [])
    tmp = Path(tempfile.mkdtemp(prefix="light_x_native_"))
    total0 = time.perf_counter()
    try:
        out = tmp / (src.stem + _exe_ext())
        build = compile_native(src, out, verbose=verbose,
                               optimize_level=optimize_level,
                               optimize_size=optimize_size, debug=debug,
                               search_paths=search_paths)
        exe = Path(build["exe_path"])
        run_env = dict(os.environ if env is None else env)
        # 运行原生产物时不改 PATH/PYTHONPATH 以外的隐式注入；仅保证子进程能找系统动态库
        t0 = time.perf_counter()
        if capture:
            r = subprocess.run([str(exe)] + argv, env=run_env, timeout=timeout,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace")
            rc = r.returncode
            stdout = (r.stdout or "").replace("\r\n", "\n")
            stderr = (r.stderr or "").replace("\r\n", "\n")
        else:
            r = subprocess.run([str(exe)] + argv, env=run_env, timeout=timeout)
            rc = r.returncode
            stdout = ""
            stderr = ""
        run_seconds = time.perf_counter() - t0
        total_seconds = time.perf_counter() - total0
        return {
            "schema": SCHEMA,
            "backend": X_BACKEND,
            "rc": rc,
            "stdout": stdout,
            "stderr": stderr,
            "argv": argv,
            "stdlib_dir": effective_stdlib,
            "compile_seconds": build["compile_seconds"],
            "run_seconds": run_seconds,
            "total_seconds": total_seconds,
            "exe_bytes": build["exe_bytes"],
            "descriptor": build["descriptor"],
            "temp_dir": str(tmp) if preserve_temp else None,
        }
    finally:
        if not preserve_temp:
            shutil.rmtree(tmp, ignore_errors=True)


def run_native_args(args: argparse.Namespace, *, capture: bool = False) -> int:
    """供 CLI（2D 默认切换）调用的适配入口：args 至少含 file/backend/verbose/用户实参。"""
    if getattr(args, "watch", False):
        print("错误: --watch 不支持原生后端（native/llvm-typed）", file=sys.stderr)
        return 1
    opt_level = DEFAULT_OPT_LEVEL
    optimize_size = False
    opt = getattr(args, "optimize", None)
    if opt in ("Os", "Oz"):
        optimize_size = True
    elif opt and str(opt).startswith("O"):
        try:
            opt_level = int(str(opt)[1:])
        except ValueError:
            opt_level = DEFAULT_OPT_LEVEL
    user_argv = list(getattr(args, "用户实参", None) or [])
    try:
        res = run_native_file(
            args.file, argv=user_argv, capture=capture,
            verbose=bool(getattr(args, "verbose", False)),
            optimize_level=opt_level, optimize_size=optimize_size,
            debug=bool(getattr(args, "debug", False)),
            stdlib_dir=getattr(args, "stdlib_dir", None),
        )
    except NativeRunError as e:
        print(str(e), file=sys.stderr)
        return 1
    if capture:
        if res["stdout"]:
            sys.stdout.write(res["stdout"])
            sys.stdout.flush()
        if res["stderr"]:
            sys.stderr.write(res["stderr"])
            sys.stderr.flush()
    return int(res["rc"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="light-native-runner",
        description="ADR-2B X 入口：原生编译执行（编译到临时目录并运行产物）")
    ap.add_argument("--version", action="store_true", help="打印版本与目标三元组")
    sub = ap.add_subparsers(dest="cmd")
    p_run = sub.add_parser("run", help="编译并运行 .light 文件（X 入口）")
    p_run.add_argument("file")
    p_run.add_argument("--backend", choices=list(X_BACKEND_ALIASES), default=X_BACKEND)
    p_run.add_argument("--stdlib-dir", default=None)
    p_run.add_argument("--verbose", "-v", action="store_true")
    p_run.add_argument("--optimize", default=None)
    p_run.add_argument("--debug", action="store_true")
    p_run.add_argument("用户实参", nargs=argparse.REMAINDER)
    p_comp = sub.add_parser("compile", help="编译为原生产物（X/Y）")
    p_comp.add_argument("file")
    p_comp.add_argument("-o", "--output", default=None)
    p_comp.add_argument("--backend", choices=list(X_BACKEND_ALIASES), default=X_BACKEND)
    p_comp.add_argument("--verbose", "-v", action="store_true")
    p_comp.add_argument("--optimize", default=None)
    p_comp.add_argument("--debug", action="store_true")

    args = ap.parse_args(argv)
    if args.version:
        print(f"light-native-runner 0.4.6 (ADR-2B X={X_BACKEND}, "
              f"target {_host_triple()}, schema {SCHEMA})")
        return 0
    if args.cmd == "compile":
        opt_level = DEFAULT_OPT_LEVEL
        optimize_size = False
        if args.optimize in ("Os", "Oz"):
            optimize_size = True
        elif args.optimize and str(args.optimize).startswith("O"):
            try:
                opt_level = int(str(args.optimize)[1:])
            except ValueError:
                pass
        try:
            build = compile_native(args.file, args.output, verbose=args.verbose,
                                   optimize_level=opt_level,
                                   optimize_size=optimize_size, debug=args.debug)
        except NativeRunError as e:
            print(str(e), file=sys.stderr)
            return 1
        print(build["exe_path"])
        return 0
    if args.cmd == "run":
        real = args.用户实参
        if real and real[0] == "--":
            real = real[1:]
        ns = argparse.Namespace(file=args.file, backend=args.backend,
                                stdlib_dir=args.stdlib_dir, verbose=args.verbose,
                                optimize=args.optimize, debug=args.debug,
                                用户实参=real, watch=False)
        return run_native_args(ns, capture=False)
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
