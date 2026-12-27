# -*- coding: utf-8 -*-
"""T-1242 门禁：原生编译入口闭包内建与可调用形参遮蔽。

覆盖：
1. `文本(x)` 作为 `str` 内建别名（对齐转译腿 code_generator '文本': 'str'）。
2. 形参/局部变量名为 `文本` 时**遮蔽**同名内建，按可调用值调用
   （lightharness `src/系统提示.light` 的 `解析节文本(文本, 组装上下文)`）。
3. `读取行()` / `读取N字节(n)` / `写入输出(文本)` 原生内建真编译、真跑、与源码腿对拍。
4. 结构门禁：codegen/runtime 具备上述分派；IR 临时值从 %0 连续编号，
   并声明 @llvm.stacksave/@llvm.stackrestore（LLVM 14 文本 IR 校验要求）。
"""
from __future__ import annotations

import os
import platform
import re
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

_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _make_clang_override(tmp: Path):
    """Apple clang 14（LLVM 14）需要 -mllvm -opaque-pointers 才能解析 `ptr` IR；
    T-1243 之前测试自行包一层 wrapper：仅对 .ll / -x ir 调用加该参数，
    runtime.c 编译路径不传（LLVM14 在 C 前端传该参数会崩）。"""
    env = dict(os.environ)
    if platform.system() != "Darwin":
        return env
    clang = env.get("LIGHT_CLANG") or shutil.which("clang") or "/usr/bin/clang"
    try:
        ver = subprocess.run([clang, "--version"], capture_output=True, timeout=20).stdout.decode("utf-8", "replace")
    except Exception:
        return env
    m = re.search(r"Apple clang version (\d+)", ver)
    if not m or int(m.group(1)) >= 15:
        return env
    wrapper = tmp / "clang_wrapper.sh"
    wrapper.write_text(
        "#!/bin/sh\n"
        "for a in \"$@\"; do\n"
        "  case \"$a\" in\n"
        "    *.ll|ir|-xir) exec \"%s\" -mllvm -opaque-pointers \"$@\" ;;\n"
        "  esac\n"
        "done\n"
        "exec \"%s\" \"$@\"\n" % (clang, clang),
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    env["LIGHT_CLANG"] = str(wrapper)
    return env


def _env(tmp: Path):
    env = _make_clang_override(tmp)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("LIGHT_MERGE", _ROOT)
    return env


_COMPILE = (
    "import os, sys\n"
    "ROOT, SRC, EXE = sys.argv[1], sys.argv[2], sys.argv[3]\n"
    "for p in (ROOT, os.path.join(ROOT, 'src')):\n"
    "    if p not in sys.path:\n"
    "        sys.path.insert(0, p)\n"
    "from llvm.compiler import compile_light_typed\n"
    "out = compile_light_typed(SRC, EXE, optimize_level=0)\n"
    "assert out and os.path.isfile(out), out\n"
    "print('COMPILE_OK', os.path.getsize(out))\n"
)


def _compile(src: Path, exe: Path, tmp: Path, timeout=300):
    # T-1331：编译器在 Windows 会给输出路径补 `.exe`（src/llvm/compiler.py 的平台后缀），
    # 调用方传的是无后缀基名 → 断言前先按平台补全，否则 Windows 上永远 is_file()==False。
    if os.name == "nt" and exe.suffix.lower() != ".exe":
        exe = exe.with_name(exe.name + ".exe")
    proc = subprocess.run(
        [sys.executable, "-c", _COMPILE, _ROOT, str(src), str(exe)],
        capture_output=True, timeout=timeout, env=_env(tmp), cwd=_ROOT,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0 and "COMPILE_OK" in out, (
        "原生编译失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.returncode, out[-1500:], err[-3000:])
    )
    assert exe.is_file() and exe.stat().st_size > 0
    return exe


def _run_native(exe: Path, stdin_bytes: bytes, tmp: Path):
    proc = subprocess.run([str(exe)], input=stdin_bytes, capture_output=True,
                          timeout=60, env=_env(tmp), cwd=_ROOT)
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, "原生运行失败 rc=%d\nOUT:\n%s\nERR:\n%s" % (proc.returncode, out[:800], err[:800])
    return out


def _run_source(src: Path, stdin_bytes: bytes, tmp: Path):
    proc = subprocess.run(
        [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
        input=stdin_bytes, capture_output=True, timeout=120, env=_env(tmp), cwd=_ROOT,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, "源码腿失败 rc=%d\nOUT:\n%s\nERR:\n%s" % (proc.returncode, out[-800:], err[-1500:])
    return out


def _write(d: Path, name: str, text: str) -> Path:
    p = d / name
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


@pytest.fixture
def ascii_tmp():
    d = tempfile.mkdtemp(prefix="_t1242_")
    try:
        yield Path(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 结构门禁
def test_structure_builtins_and_ir_numbering():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    # 文本 alias 已在 str 家族分支
    assert "if name in ('转文本', 'to_string', '转字符串', '转串', 'str', '文本'):" in cg
    # 局部/形参遮蔽内建
    assert "_is_var_callee" in cg and "builtin = None if _is_var_callee" in cg
    # 三个内建分派与 runtime
    assert "if name in ('写入输出', 'write_output'):" in cg
    assert "if name in ('读取N字节', '读取n字节', 'read_n_bytes'):" in cg
    assert "declare void @dv_read_n_bytes(ptr, i64)" in cg
    assert "void dv_read_n_bytes(LightValue* result, int64_t n)" in rt
    # IR：临时值 %0 起编号；stack intrinsic 有声明
    assert "def new_register(self):" in cg and "reg = f'%{self._reg_counter}'" in cg
    assert "declare ptr @llvm.stacksave()" in cg
    assert "declare void @llvm.stackrestore(ptr)" in cg


# ---------------------------------------------------------------- 文本 alias
def test_text_alias_native(ascii_tmp):
    src = _write(ascii_tmp, "text_alias.light", '''段落 主:
  打印(文本(123))
  打印(文本("甲乙"))
  打印(转字符串(456))
''')
    exe = _compile(src, ascii_tmp / "text_alias", ascii_tmp)
    native = _run_native(exe, b"", ascii_tmp)
    source = _run_source(src, b"", ascii_tmp)
    assert native == source
    assert native.strip().splitlines() == ["123", "甲乙", "456"]


# ---------------------------------------------------------------- 可调用形参遮蔽内建
def test_callable_param_shadows_text_builtin(ascii_tmp):
    src = _write(ascii_tmp, "callable_shadow.light", '''段落 取节(文本, 上下文):
  返回 文本(上下文)

段落 生成节(上下文):
  返回 "节:" 加上 转字符串(上下文)

段落 主:
  打印(取节(生成节, 42))
  打印(文本(7))
''')
    exe = _compile(src, ascii_tmp / "callable_shadow", ascii_tmp)
    native = _run_native(exe, b"", ascii_tmp)
    source = _run_source(src, b"", ascii_tmp)
    assert native == source, "原生腿=%r 源码腿=%r" % (native, source)
    assert native.strip().splitlines() == ["节:42", "7"], "形参 文本 被内建 str 劫持?" + native


# ---------------------------------------------------------------- 读取行 / 读取N字节 / 写入输出
def test_stdin_and_write_output_native(ascii_tmp):
    src = _write(ascii_tmp, "io_builtins.light", '''段落 主:
  写入输出("甲")
  写入输出("乙")
  打印("")
  设 行 为 读取行()
  打印("行=[" 加上 行 加上 "]")
  设 块 为 读取N字节(4)
  打印("块=[" 加上 块 加上 "]")
  设 余 为 读取N字节(100)
  打印("余=[" 加上 余 加上 "]")
''')
    exe = _compile(src, ascii_tmp / "io_builtins", ascii_tmp)
    stdin_bytes = "第一行\nabcdef".encode("utf-8")
    native = _run_native(exe, stdin_bytes, ascii_tmp)
    source = _run_source(src, stdin_bytes, ascii_tmp)
    assert native == source, "原生腿=%r 源码腿=%r" % (native, source)
    lines = native.splitlines()
    assert lines[0] == "甲乙", lines
    assert lines[1] == "行=[第一行]", lines
    assert lines[2] == "块=[abcd]", lines
    assert lines[3] == "余=[ef]", lines


def test_read_n_bytes_eof_shorter(ascii_tmp):
    src = _write(ascii_tmp, "read_eof.light", '''段落 主:
  设 甲 为 读取N字节(8)
  打印("A=" 加上 甲)
  设 乙 为 读取N字节(8)
  打印("B=[" 加上 乙 加上 "]")
''')
    exe = _compile(src, ascii_tmp / "read_eof", ascii_tmp)
    native = _run_native(exe, b"xyz", ascii_tmp)
    source = _run_source(src, b"xyz", ascii_tmp)
    assert native == source
    assert native.splitlines() == ["A=xyz", "B=[]"]
