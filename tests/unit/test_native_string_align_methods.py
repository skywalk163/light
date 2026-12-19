# -*- coding: utf-8 -*-
"""T-1118：原生编译器字符串对齐方法分派（rjust/ljust/center）。

背景：lightharness `stdlib/内置核心字符串.light` 的 字符串对齐右/左/居中 分别返回
`文本.rjust(...)` / `文本.ljust(...)` / `文本.center(...)`。runtime_typed.c 已有
dv_str_rjust / dv_str_ljust / dv_str_center，codegen 也已有 declare，但
`_gen_typed_builtin` 缺少对应方法分派，`.rjust(...)` 落到 dv_call_method 静默返回空。

本卡补齐三个 builtin 分支（含中文别名），让 2 参默认空格 / 3 参自定义填充、
宽度不大于文本长度等语义与 Python 腿一致。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        lc = env.get("LIGHT_CLANG", "")
        root = None
        if lc:
            p = Path(lc)
            if p.name.lower() in ("clang.exe", "clang", "clang++.exe", "clang++"):
                root = p.parent.parent
        if root is not None and (root / "include").is_dir():
            env.setdefault("LIGHT_CLANG", str(root / "bin" / "clang.exe"))
            env["INCLUDE"] = str(root / "include")
    return env


def _lines(raw: bytes):
    return [ln.rstrip("\r") for ln in raw.decode("utf-8", "replace").strip("\n").split("\n")
            if ln.strip()]


_PROBE = '''段落 对齐右(文本, 宽度, 填充符):
  返回 文本.rjust(宽度, 填充符)
段落 对齐左(文本, 宽度, 填充符):
  返回 文本.ljust(宽度, 填充符)
段落 对齐中(文本, 宽度, 填充符):
  返回 文本.center(宽度, 填充符)
段落 主:
  打印("R1=" + "7".rjust(3, "0"))
  打印("R2=" + 对齐右("x", 4, "-"))
  打印("R3=" + "ab".rjust(5))
  打印("R4=" + "abcdef".rjust(3, "."))
  打印("L1=" + "ab".ljust(5, "."))
  打印("L2=" + 对齐左("x", 4, "-"))
  打印("L3=" + "ab".ljust(5))
  打印("L4=" + "abcdef".ljust(3, "."))
  打印("C1=" + "ab".center(6, "-"))
  打印("C2=" + "7".center(3, "0"))
  打印("C3=" + 对齐中("ab", 4))
  打印("C4=" + "abcdef".center(3, "."))
'''

_EXPECTED = [
    "R1=007", "R2=---x", "R3=   ab", "R4=abcdef",
    "L1=ab...", "L2=x---", "L3=ab   ", "L4=abcdef",
    "C1=--ab--", "C2=070", "C3= ab ", "C4=abcdef",
]


def _assert_lf(path):
    raw = Path(path).read_bytes()
    if b"\r\n" in raw:
        # Windows autocrlf 检出可能带 CRLF；仓库 blob 必须保持 LF
        rel = Path(path).resolve().relative_to(Path(_ROOT).resolve()).as_posix()
        blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                              capture_output=True).stdout
        assert blob and b"\r\n" not in blob, "仓库 blob 应保持 LF: " + rel
        return
    assert b"\r\n" not in raw, "文件应保持 LF: " + str(path)


def test_structure_codegen_runtime_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    assert "'rjust', '右对齐', 'str_rjust'" in cg
    assert "'ljust', '左对齐', 'str_ljust'" in cg
    assert "'center', '居中', 'str_center'" in cg
    assert "dv_str_rjust" in cg and "dv_str_ljust" in cg and "dv_str_center" in cg
    assert "call void @dv_str_rjust" not in cg or "dv_str_rjust" in cg
    assert "void dv_str_rjust" in rt and "void dv_str_ljust" in rt and "void dv_str_center" in rt
    assert "declare void @dv_str_rjust(ptr, ptr, ptr, ptr)" in cg
    for p in (_CODEGEN, _RUNTIME, __file__):
        _assert_lf(p)


def test_native_align_methods_true_compile_and_run(tmp_path):
    src = tmp_path / "probe_align_methods.light"
    src.write_text(_PROBE, encoding="utf-8", newline="\n")
    exe = tmp_path / "probe_align_methods.exe"
    proc = subprocess.run(
        [sys.executable, _HELPER, str(src), str(exe)],
        capture_output=True, timeout=360, env=_env(), cwd=_ROOT,
    )
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    got = _lines(proc.stdout)
    assert got == _EXPECTED, "native=%r expected=%r" % (got, _EXPECTED)


def test_python_leg_parity():
    # 逐条与 Python 内建语义对拍（保证探针期望不是手工拍脑袋）
    cases = [
        ("7".rjust(3, "0"), "007"),
        ("x".rjust(4, "-"), "---x"),
        ("ab".rjust(5), "   ab"),
        ("abcdef".rjust(3, "."), "abcdef"),
        ("ab".ljust(5, "."), "ab..."),
        ("x".ljust(4, "-"), "x---"),
        ("ab".ljust(5), "ab   "),
        ("abcdef".ljust(3, "."), "abcdef"),
        ("ab".center(6, "-"), "--ab--"),
        ("7".center(3, "0"), "070"),
        ("ab".center(4), " ab "),
        ("abcdef".center(3, "."), "abcdef"),
    ]
    values = [k for k, _ in cases]
    expected = [v for _, v in cases]
    assert values == [e.split("=", 1)[1] for e in _EXPECTED]
    assert expected == [e.split("=", 1)[1] for e in _EXPECTED]