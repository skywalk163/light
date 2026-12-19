# -*- coding: utf-8 -*-
"""遗留收口：原生腿补 `在/不在/包含` 成员判断、`repr`、`字符串截取` 别名。

## 缺口来源（2026-12-19 批 A 下一层首错）
- `in`：lightharness `stdlib/代理工具集.light` 的 `如果 小写名 在 单段特例`；
  原生 `_gen_typed_binary_op` 只映射算术/比较/逻辑/位运算，`in` 落到链尾
  「原生后端暂不支持二元运算符」。
- `repr`：`stdlib/代理运行时.light` 的 `repr(副作用)`；转译腿直接发 CPython 内建
  repr，原生无映射 → 「未定义的段落：repr」。
- `字符串截取`：`src/遥测.light` / `src/重复提醒.light` 的裸名调用；转译腿
  builtin_map 映射到 `_light_builtin.截取`，原生只有 `截取/substr/substring`。

## 实现
- `in` / `not in` / `@@contains@@`（`包含`）→ `dv_list_contains(container, item)`
  多态成员判断（list 元素 / dict 键 / str 子串）；`包含` 按转译腿口径交换操作数。
- `repr` → 新增 runtime `dv_repr`（Python repr：字符串带引号与转义、None、
  True/False、list/dict 递归、bytes 复用 dv_bytes_repr）。
- `字符串截取` 补进 `截取` 分支（end 语义 / 2 参取到末尾）。

## 覆盖
- 原生真编译真跑 vs 源码腿逐行对拍：list/dict/str 的 在/不在/包含；repr 的
  str/int/float/bool/None/list/dict；3 参 字符串截取；
- 2 参 `字符串截取`（原生腿取到末尾）与 `截取` 回归。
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
    with tempfile.TemporaryDirectory(prefix="_lh_leftover_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 结构门禁
def test_structure_codegen_runtime_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    branch = "if op in ('in', 'not in', '@@contains@@'):"
    assert branch in cg
    i = cg.find(branch)
    body = cg[i:i + 1200]
    assert "call i64 @dv_list_contains" in body
    assert "icmp eq i64" in body and "icmp ne i64" in body
    assert "if name in ('repr', '转表示'):" in cg
    assert "declare void @dv_repr(ptr, ptr)" in cg
    assert "if name in ('截取', '字符串截取', 'substr', 'substring'):" in cg
    assert "void dv_repr(LightValue* result, LightValue* v)" in rt
    assert "static char* dv_repr_quoted(const char* s)" in rt
    assert "static char* dv_repr_depth(LightValue* v, int depth)" in rt
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


# ---------------------------------------------------------------- 在 / 不在 / 包含
_PROBE_IN = '''段落 主:
  设 表 为 [1, 2, 3]
  设 字典 为 {"a": 1}
  设 串 为 "abc中文"
  打印("L1=" + 转字符串(2 在 表))
  打印("L2=" + 转字符串(9 在 表))
  打印("L3=" + 转字符串(9 不在 表))
  打印("L4=" + 转字符串("a" 在 字典))
  打印("L5=" + 转字符串("z" 在 字典))
  打印("L6=" + 转字符串("中" 在 串))
  打印("L7=" + 转字符串("无" 不在 串))
  打印("L8=" + 转字符串(表 包含 2))
  打印("L9=" + 转字符串(字典 包含 "a"))
  打印("LA=" + 转字符串(串 包含 "bc中"))
'''

_EXPECTED_IN = [
    "L1=真", "L2=假", "L3=真", "L4=真", "L5=假", "L6=真", "L7=真",
    "L8=真", "L9=真", "LA=真",
]


def test_membership_operators_native_matches_source(ascii_tmp):
    src = _write_probe(ascii_tmp, "membership.light", _PROBE_IN)
    native = _native_run(src, ascii_tmp / "membership.exe")
    assert native == _EXPECTED_IN, "原生腿:\n%s" % "\n".join(native)
    source = _src_run(src)
    assert source == _EXPECTED_IN, "源码腿:\n%s" % "\n".join(source)
    assert native == source


# ---------------------------------------------------------------- repr
_PROBE_REPR = '''段落 主:
  打印("R1=" + repr("a'b"))
  打印("R2=" + repr("普通"))
  打印("R3=" + repr(42))
  打印("R4=" + repr(1.5))
  打印("R5=" + repr(1.0))
  打印("R6=" + repr(真) + "|" + repr(假) + "|" + repr(空))
  打印("R7=" + repr([1, "x"]))
  打印("R8=" + repr({"k": "v"}))
  打印("R9=" + repr("换\\n行"))
'''

_EXPECTED_REPR = [
    'R1="a\'b"',
    "R2='普通'",
    "R3=42",
    "R4=1.5",
    "R5=1.0",
    "R6=True|False|None",
    "R7=[1, 'x']",
    "R8={'k': 'v'}",
    "R9='换\\n行'",
]


def test_repr_native_matches_source(ascii_tmp):
    src = _write_probe(ascii_tmp, "repr_probe.light", _PROBE_REPR)
    native = _native_run(src, ascii_tmp / "repr_probe.exe")
    assert native == _EXPECTED_REPR, "原生腿:\n%s" % "\n".join(native)
    source = _src_run(src)
    assert source == _EXPECTED_REPR, "源码腿:\n%s" % "\n".join(source)
    assert native == source


# ---------------------------------------------------------------- 字符串截取
_PROBE_SUBSTR = '''段落 主:
  打印("S1=" + 字符串截取("abcdef", 1, 4))
  打印("S2=" + 字符串截取("中文测试", 1, 3))
  打印("S3=" + 截取("abcdef", 0, 2))
  打印("S4=" + 字符串截取("abcdef", 2))
  打印("S5=" + 字符串截取("abcdef", 4, 2))
'''

_EXPECTED_SUBSTR = ["S1=bcd", "S2=文测", "S3=ab", "S4=cdef", "S5="]


def test_string_slice_alias_native(ascii_tmp):
    src = _write_probe(ascii_tmp, "substr_probe.light", _PROBE_SUBSTR)
    native = _native_run(src, ascii_tmp / "substr_probe.exe")
    assert native == _EXPECTED_SUBSTR, "原生腿:\n%s" % "\n".join(native)
    # 源码腿：2 参 字符串截取 在转译腿无默认值（_light_builtin.截取 要 3 参），
    # 只对前三条与 3 参语义对拍。
    src3 = _write_probe(ascii_tmp, "substr3.light", '''段落 主:
  打印("S1=" + 字符串截取("abcdef", 1, 4))
  打印("S2=" + 字符串截取("中文测试", 1, 3))
  打印("S3=" + 截取("abcdef", 0, 2))
  打印("S5=" + 字符串截取("abcdef", 4, 2))
''')
    source = _src_run(src3)
    assert source == ["S1=bcd", "S2=文测", "S3=ab", "S5="], "源码腿:\n%s" % "\n".join(source)
