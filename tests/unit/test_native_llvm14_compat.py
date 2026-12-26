# -*- coding: utf-8 -*-
"""T-1243 门禁：LLVM 14 / Apple clang 14 下原生 IR 编译链可用。

背景（2026-12-23 macOS x64 / Apple clang 14.0.0 实测）：
- 原生 codegen 发 `ptr`（opaque pointer）类型；LLVM 15+ 默认开启，clang 14 必须加
  `-mllvm -opaque-pointers`，否则报 `ptr type is only supported in -opaque-pointers mode`。
- 该参数只能加在 `-x ir` / `.ll` 编译调用上；Apple clang 14 的 C 前端
  （runtime_typed.c）收到该参数会段错误（实测）。

覆盖：
1. 结构门禁：compiler.py 有 `clang_ir_compat_flags` 且用于 IR 校验与两处 .ll→.o 编译，
   runtime C 编译与链接命令不加该参数。
2. 版本探测：假 clang 打印 Apple clang 14 → 返回 `['-mllvm','-opaque-pointers']`；
   打印 clang 18 → 返回 []。
3. 默认真实 clang（不设 LIGHT_CLANG）真编译 + 真跑最小程序（打印正确）。
4. 有 lightharness 兄弟仓时用默认 clang 编译 `stdlib/选择器.light` 与 `src/客户端.light`
   （需要 opaque ptr 的典型模块）通过。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_COMPILER = os.path.join(_ROOT, "src", "llvm", "compiler.py")


def _env_without_override():
    env = dict(os.environ)
    for k in ("LIGHT_CLANG", "CLANG", "CC"):
        env.pop(k, None)
    env["LIGHT_MERGE"] = _ROOT
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _find_lightharness():
    cands = []
    if os.environ.get("LIGHTHARNESS"):
        cands.append(Path(os.environ["LIGHTHARNESS"]))
    p = Path(_ROOT).resolve()
    for _ in range(8):
        cands.append(p / "lightharness")
        cands.append(p.parent / "lightharness")
        if p.parent == p:
            break
        p = p.parent
    cands += [Path("/Users/skywalk/dswork/lightharness"), Path("/opt/lightharness")]
    for c in cands:
        if (c / "src").is_dir() and (c / "stdlib").is_dir():
            return c
    return None


def test_structure_compat_flag_usage():
    src = Path(_COMPILER).read_text(encoding="utf-8")
    assert "def clang_ir_compat_flags(" in src
    assert "if m and int(m.group(1)) < 15:" in src
    assert "flags = ['-mllvm', '-opaque-pointers']" in src
    # IR 校验
    assert "'-x', 'ir', *clang_ir_compat_flags(clang_path)" in src
    # 两处 .ll → .o（compile_light_typed / compile_light_project）
    assert src.count("[clang, '-c', *clang_ir_compat_flags(clang), *opt_flags") == 2
    # runtime C 编译命令不得带 compat flag（LLVM14 C 前端会崩）
    rt_calls = [m.start() for m in __import__("re").finditer(r"runtime_c, '-o', runtime_o", src)]
    assert len(rt_calls) == 2
    for pos in rt_calls:
        cmd = src[max(0, pos - 260):pos]
        assert "clang_ir_compat_flags" not in cmd, "runtime C 编译不得加 opaque-pointer 参数"


@pytest.mark.skipif(os.name != "posix", reason="假 clang shell 脚本仅在 POSIX 测试")
def test_version_probe_flags():
    from llvm import compiler
    d = Path(tempfile.mkdtemp(prefix="_t1243_"))
    try:
        fake14 = d / "clang14"
        fake14.write_text("#!/bin/sh\necho 'Apple clang version 14.0.0 (clang-1400.0.29.202)'\n", encoding="utf-8")
        fake14.chmod(0o755)
        fake18 = d / "clang18"
        fake18.write_text("#!/bin/sh\necho 'Ubuntu clang version 18.1.0'\n", encoding="utf-8")
        fake18.chmod(0o755)
        compiler._CLANG_IR_COMPAT_CACHE.pop(str(fake14), None)
        compiler._CLANG_IR_COMPAT_CACHE.pop(str(fake18), None)
        assert compiler.clang_ir_compat_flags(str(fake14)) == ["-mllvm", "-opaque-pointers"]
        assert compiler.clang_ir_compat_flags(str(fake18)) == []
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_default_clang_native_probe(tmp_path):
    src = tmp_path / "probe1243.light"
    src.write_text('''段落 取节(文本, 上下文):
  返回 文本(上下文)

段落 生成节(上下文):
  返回 "节:" 加上 转字符串(上下文)

段落 主:
  打印(取节(生成节, 42))
  打印(文本(123))
''', encoding="utf-8", newline="\n")
    exe = tmp_path / "probe1243"
    code = (
        "import os, sys\n"
        "ROOT, SRC, EXE = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "for p in (ROOT, os.path.join(ROOT, 'src')):\n"
        "    if p not in sys.path: sys.path.insert(0, p)\n"
        "from llvm.compiler import compile_light_typed\n"
        "out = compile_light_typed(SRC, EXE, optimize_level=0)\n"
        "assert out and os.path.isfile(out), out\n"
        "print('COMPILE_OK', os.path.getsize(out))\n"
    )
    cp = subprocess.run([sys.executable, "-c", code, _ROOT, str(src), str(exe)],
                        capture_output=True, timeout=300, env=_env_without_override(), cwd=_ROOT)
    out = cp.stdout.decode("utf-8", "replace"); err = cp.stderr.decode("utf-8", "replace")
    assert cp.returncode == 0 and "COMPILE_OK" in out, (out[-800:], err[-2500:])
    rp = subprocess.run([str(exe)], capture_output=True, timeout=60, env=_env_without_override())
    assert rp.returncode == 0, rp.stderr.decode("utf-8", "replace")[-800:]
    lines = rp.stdout.decode("utf-8", "replace").strip().splitlines()
    assert lines == ["节:42", "123"], lines


def test_lightharness_selector_and_client_compile_default_clang(tmp_path):
    lh = _find_lightharness()
    if lh is None:
        pytest.skip("缺少 lightharness 兄弟仓（设置 LIGHTHARNESS）")
    code = (
        "import os, sys\n"
        "LH, ROOT, OUT = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "os.environ['LIGHT_MERGE'] = ROOT\n"
        "sys.path.insert(0, os.path.join(LH, 'native_stubs'))\n"
        "import dual_track as dt\n"
        "sp = dt.native_leg_paths(include_gate0=False) + [os.path.join(LH, 'src'), os.path.join(LH, 'stdlib')]\n"
        "for rel in ('stdlib/选择器.light', 'src/客户端.light'):\n"
        "    out = dt.compile_native_light(os.path.join(LH, rel), os.path.join(OUT, os.path.basename(rel)), search_paths=sp, optimize_level=0)\n"
        "    assert out and os.path.isfile(out) and os.path.getsize(out) > 0, (rel, out)\n"
        "    print('OK', rel, os.path.getsize(out))\n"
    )
    cp = subprocess.run([sys.executable, "-c", code, str(lh), _ROOT, str(tmp_path)],
                        capture_output=True, timeout=600, env=_env_without_override(), cwd=str(lh))
    out = cp.stdout.decode("utf-8", "replace"); err = cp.stderr.decode("utf-8", "replace")
    assert cp.returncode == 0, "默认 clang 编译失败:\n" + out[-800:] + "\n" + err[-3000:]
    assert "OK stdlib/选择器.light" in out and "OK src/客户端.light" in out, out
