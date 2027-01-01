#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""客户机镜像「Python 命中即失败」PATH 前置 shim（ADR-0A / T-1843）。

客户机镜像定义：PATH 中没有 `python` / `python3` / `py`，没有系统 clang，
没有可导入的 PyPI 包；运行期不依赖 Python。

本工具用于在开发/CI 机器上**模拟**客户机镜像的 PATH：把一个目录（shim 目录）
放到 PATH 最前，里面放同名 `python` / `python3` / `py` 可执行垫片；任何命令一旦
调用 Python 解释器，垫片会：
  1) 把时间、被调命令、参数追加到日志（默认 <shimdir>/shim_hits.log，
     可用环境变量 LIGHT_SHIM_LOG 覆盖）；
  2) 向 stderr 打印阻断说明；
  3) 以 97 退出（命中即失败）。

支持 POSIX（sh 脚本）与 Windows（.cmd 批处理）。

用法：
    python tools/ci/python_shim.py install --dir /tmp/shims --log /tmp/shim_hits.log
    python tools/ci/python_shim.py status --log /tmp/shim_hits.log   # 有命中 rc=1，无命中 rc=0

（install 只写 --dir 目录内的垫片文件，不改系统 PATH；由调用方自行 `PATH=<dir>:$PATH` 使用。）
"""
from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

SHIM_NAMES = ("python", "python3", "py")
HIT_EXIT_CODE = 97
SCHEMA = "light.python_shim/v1"

_SH_POSIX = """#!/bin/sh
# light-python-shim v1（客户机镜像模拟）：命中即记账并失败，退出码 {rc}
log="${{LIGHT_SHIM_LOG:-{default_log}}}"
printf '%s\\t%s\\t%s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo unknown)" "$0" "$*" >> "$log" 2>/dev/null || true
printf 'light-python-shim: 检测到对 Python 的调用: %s %s（客户机镜像不允许运行期 Python，命中即失败）\\n' "$0" "$*" >&2
exit {rc}
"""

_CMD_WIN = """@echo off
rem light-python-shim v1（客户机镜像模拟）：命中即记账并失败，退出码 {rc}
setlocal
set "LOG=%LIGHT_SHIM_LOG%"
if "%LOG%"=="" set "LOG={default_log}"
echo %DATE% %TIME%	%~f0	%*>>"%LOG%"
echo light-python-shim: 检测到对 Python 的调用: %~f0 %*（客户机镜像不允许运行期 Python） 1>&2
exit /b {rc}
"""


def install(shim_dir: Path, log_path: Path | None = None) -> dict:
    shim_dir = Path(shim_dir).resolve()
    shim_dir.mkdir(parents=True, exist_ok=True)
    log_path = Path(log_path).resolve() if log_path else (shim_dir / "shim_hits.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists():
        log_path.write_text("", encoding="utf-8")
    created = []
    for name in SHIM_NAMES:
        posix_path = shim_dir / name
        posix_path.write_text(_SH_POSIX.format(default_log=str(log_path), rc=HIT_EXIT_CODE),
                              encoding="utf-8", newline="\n")
        try:
            mode = posix_path.stat().st_mode
            posix_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass
        created.append(str(posix_path))
        win_path = shim_dir / f"{name}.cmd"
        win_path.write_text(_CMD_WIN.format(default_log=str(log_path), rc=HIT_EXIT_CODE),
                            encoding="utf-8", newline="\r\n")
        created.append(str(win_path))
    return {
        "schema": SCHEMA,
        "shim_dir": str(shim_dir),
        "log_path": str(log_path),
        "names": list(SHIM_NAMES),
        "hit_exit_code": HIT_EXIT_CODE,
        "files": created,
        "usage": f"PATH={shim_dir}:$PATH LIGHT_SHIM_LOG={log_path} <command>",
    }


def read_hits(log_path: Path) -> list[str]:
    p = Path(log_path)
    if not p.is_file():
        return []
    return [line for line in p.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]


def status(log_path: Path) -> int:
    hits = read_hits(log_path)
    if hits:
        print(f"[python_shim] HIT {len(hits)} 次（命中即失败）：")
        for h in hits[:20]:
            print("  " + h)
        return 1
    print("[python_shim] CLEAN：0 次 Python 命中")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="客户机镜像 Python 命中即失败 PATH shim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_install = sub.add_parser("install", help="生成 shim 到指定目录")
    p_install.add_argument("--dir", required=True, help="shim 目录")
    p_install.add_argument("--log", default=None, help="命中日志路径（默认 <dir>/shim_hits.log）")
    p_status = sub.add_parser("status", help="检查命中日志（有命中 rc=1）")
    p_status.add_argument("--log", required=True, help="命中日志路径")
    args = ap.parse_args(argv)

    if args.cmd == "install":
        import json
        info = install(Path(args.dir), Path(args.log) if args.log else None)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    return status(Path(args.log))


if __name__ == "__main__":
    sys.exit(main())
