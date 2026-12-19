# -*- coding: utf-8 -*-
"""T-1113 门禁：原生内建 `是负零(值)`（IEEE 754 -0.0 判定）。

## 语义源
lightharness/light `stdlib/内置核心判型.light:116-121`：
仅「浮点 且 ==0.0 且 文本以 '-' 开头」为真；+0.0、整数 0、非零、非浮点（含字符串
"-0.00"）一律假，且不抛错。转译腿内联 lambda 用 `copysign(1.0, v) < 0.0`。

## 实现
- `codegen_typed.py` 新增 `是负零 / is_negative_zero` 分派 → runtime
  `dv_is_negative_zero`（type==2 && f64==0.0 && signbit）；
- 顺手修一元负号：浮点操作数改走 `fneg`（原 `0 - 0.0` 在 IEEE 下仍是 +0.0，
  `-0.0` 字面量会丢符号位，是负零 恒假）。

## 覆盖
- 结构门禁：分派/声明/runtime 函数/LF；
- 原生真编译真跑 vs 源码腿逐行对拍：`-0.0` 字面量 / `0.0 乘以 -1.0` 两种构造 → 真；
  +0.0、整数 0、-0、非零、字符串、空 → 假；且 `-0.0` 与 `+0.0` 判定必须不同；
- 浮点一元负号回归（`-1.5` 仍为 -1.5）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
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
        lc = os.environ.get("LIGHT_CLANG", "")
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
    return [ln.rstrip("\r") for ln in raw.decode("utf-8", "replace").strip().split("\n")]


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _native_run(src: Path, exe: Path, timeout=300):
    proc = subprocess.run(
        [sys.executable, _HELPER, str(src), str(exe)],
        capture_output=True, timeout=timeout + 60, env=_env(), cwd=_ROOT,
    )
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    return _lines(proc.stdout)


def _src_run(src: Path, timeout=180):
    proc = subprocess.run(
        [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
    )
    assert proc.returncode == 0, (
        "源码腿运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:2500])
    )
    return _lines(proc.stdout)


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1113_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 结构门禁
def test_structure_codegen_runtime_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    assert "if name in ('是负零', 'is_negative_zero'):" in cg
    i = cg.find("if name in ('是负零', 'is_negative_zero'):")
    body = cg[i:i + 700]
    assert "call i32 @dv_is_negative_zero" in body
    assert "declare i32 @dv_is_negative_zero(ptr)" in cg
    assert "int dv_is_negative_zero(LightValue* v)" in rt
    assert "signbit" in rt
    # 一元负号：浮点走 fneg（保留 -0.0 符号位）
    assert "fneg double" in cg
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


# ---------------------------------------------------------------- 双轨对拍
_PROBE = '''段落 主:
  设 负一 为 -0.0
  设 负二 为 0.0 乘以 -1.0
  设 正零 为 0.0
  打印("N1=" + 转字符串(是负零(负一)))
  打印("N2=" + 转字符串(是负零(负二)))
  打印("N3=" + 转字符串(是负零(-0.0)))
  打印("Z1=" + 转字符串(是负零(正零)))
  打印("Z2=" + 转字符串(是负零(0)))
  打印("Z3=" + 转字符串(是负零(-0)))
  打印("Z4=" + 转字符串(是负零(-1.0)))
  打印("Z5=" + 转字符串(是负零(1.0)))
  打印("Z6=" + 转字符串(是负零("-0.00")))
  打印("Z7=" + 转字符串(是负零(空)))
  打印("D=" + 转字符串(是负零(负一) != 是负零(正零)))
  打印("F=" + 转字符串(-1.5))
'''

_EXPECTED = [
    "N1=真", "N2=真", "N3=真",
    "Z1=假", "Z2=假", "Z3=假", "Z4=假", "Z5=假", "Z6=假", "Z7=假",
    "D=真", "F=-1.5",
]


def test_is_negative_zero_native_matches_source(ascii_tmp):
    src = _write_probe(ascii_tmp, "negzero.light", _PROBE)
    native = _native_run(src, ascii_tmp / "negzero.exe")
    assert native == _EXPECTED, "原生腿:\n%s" % "\n".join(native)
    source = _src_run(src)
    assert source == _EXPECTED, "源码腿:\n%s" % "\n".join(source)
    assert native == source
