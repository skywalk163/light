# -*- coding: utf-8 -*-
"""T-1057：原生内建补齐 `截取到末尾`（解 T-1037 `包清单.light` 阻塞）。

## 根因

`lightharness/src/包清单.light:95/99` 不显式导入 `内置核心字符串`，直接调用内置名
`截取到末尾(路径, 偏移)`；源码腿由 `stdlib/builtins.py:740` 映射到
`内置核心字符串.截取到末尾`（`文本[起始:]`），原生 codegen 的
`_gen_typed_builtin` 缺少该名字分支，编译期报
`NotImplementedError: 未定义的段落：截取到末尾`。

## 修复

`src/llvm/codegen_typed.py` 的 `_gen_typed_builtin` 新增 `截取到末尾` 分支：
取第 2 实参的 i64 字段作为起始偏移，调用既有 `dv_substr(str, start, -1)`；
`dv_substr` 在 `len < 0` 时即截到末尾，负起始按 Python 切片 `n + start` 归一并
clamp 到 0，超长返回空串，无需改动 `runtime_typed.c`。与 3 参 `截取` 分支分开，
避免误吃额外实参。

## 测试覆盖

- 无显式导入的最小原生探针：ASCII / 中文、偏移 0/中段/末尾/越界/负数、空串；
- 原生腿与源码腿（`cli/light.py run`）逐行输出一致，并与 Python 切片期望一致；
- 与既有 `截取`（3 参）、`最后索引` 内建同探针回归，确认不冲突；
- 源码级守卫：codegen 含 `截取到末尾` 分支、runtime `dv_substr` 保留 `len < 0`
  取到末尾语义。
"""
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

from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env  # noqa: E402

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        inc, lib = _find_msvc_env()
        if inc:
            env["INCLUDE"] = inc
        if lib:
            env["LIB"] = lib
    return env


def _lines(raw: bytes):
    return raw.decode("utf-8", "replace").replace("\r", "").strip().split("\n")


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _src_run(src: Path, timeout=180):
    proc = subprocess.run(
        [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
    )
    assert proc.returncode == 0, (
        "src 腿运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:2500])
    )
    return _lines(proc.stdout)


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


@pytest.fixture
def ascii_tmp():
    """全 ASCII 临时目录（原生 runtime fopen 走 ACP，Windows 中文路径会打不开）。"""
    with tempfile.TemporaryDirectory(prefix="_t1057_slice_") as d:
        yield Path(d)


# 不显式导入任何模块，直接调用内置名 截取到末尾 / 截取 / 最后索引
_探针 = '''段落 主:
  输出("S01=" 加上 截取到末尾("abcdef", 0))
  输出("S02=" 加上 截取到末尾("abcdef", 2))
  输出("S03=" 加上 截取到末尾("abcdef", 6))
  输出("S04=" 加上 截取到末尾("abcdef", 7))
  输出("S05=" 加上 截取到末尾("abcdef", 100))
  输出("S06=" 加上 截取到末尾("abcdef", -1))
  输出("S07=" 加上 截取到末尾("abcdef", -3))
  输出("S08=" 加上 截取到末尾("abcdef", -6))
  输出("S09=" 加上 截取到末尾("abcdef", -100))
  输出("S10=" 加上 截取到末尾("中文abc", 0))
  输出("S11=" 加上 截取到末尾("中文abc", 1))
  输出("S12=" 加上 截取到末尾("中文abc", 2))
  输出("S13=" 加上 截取到末尾("中文abc", 5))
  输出("S14=" 加上 截取到末尾("中文abc", 6))
  输出("S15=" 加上 截取到末尾("中文abc", -3))
  输出("S16=" 加上 截取到末尾("中文abc", -10))
  输出("S17=" 加上 截取到末尾("", 0))
  输出("S18=" 加上 截取到末尾("", 1))
  输出("S19=" 加上 截取到末尾("", -1))
  输出("S20=" 加上 截取("abcdef", 1, 4))
  输出("S21=" 加上 转字符串(最后索引("abcabc", "c")))
  设 s 为 最后索引("中文/路径.tar.gz", "/")
  输出("S22=" 加上 截取到末尾("中文/路径.tar.gz", s + 1))
  返回 0
'''

_期望 = [
    "S01=abcdef",
    "S02=cdef",
    "S03=",
    "S04=",
    "S05=",
    "S06=f",
    "S07=def",
    "S08=abcdef",
    "S09=abcdef",
    "S10=中文abc",
    "S11=文abc",
    "S12=abc",
    "S13=",
    "S14=",
    "S15=abc",
    "S16=中文abc",
    "S17=",
    "S18=",
    "S19=",
    "S20=bcd",
    "S21=5",
    "S22=路径.tar.gz",
]


def test_截取到末尾_无显式导入_原生与源码腿逐行一致(ascii_tmp):
    src = _write_probe(ascii_tmp, "slice_to_end.light", _探针)
    src_out = _src_run(src)
    native_out = _native_run(src, ascii_tmp / "slice_to_end.exe")
    assert src_out == _期望, "源码腿输出不符：%r" % (src_out,)
    assert native_out == src_out, "原生腿与源码腿不一致：%r vs %r" % (native_out, src_out)
    assert native_out == _期望, "原生腿输出不符：%r" % (native_out,)


def test_截取到末尾_源码守卫():
    with open(_CODEGEN, "r", encoding="utf-8") as f:
        codegen = f.read()
    assert "if name == '截取到末尾':" in codegen
    seg = codegen[codegen.index("if name == '截取到末尾':"):]
    seg = seg[:seg.index("if name in ('截取'")]
    assert "dv_substr" in seg and "f'i64 -1'" in seg
    with open(_RUNTIME, "r", encoding="utf-8") as f:
        runtime = f.read()
    fn = runtime[runtime.index("void dv_substr("):]
    fn = fn[:fn.index("int64_t dv_str_find(")]
    assert "if (len < 0) en = n;" in fn
    assert "if (st < 0) st = n + st;" in fn