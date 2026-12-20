# -*- coding: utf-8 -*-
"""T-1105：原生内建补齐 `原子替换(源, 目标)`（os.replace 语义）。

## 背景
lightharness 的 `stdlib/路径护栏.light` / `stdlib/代理工具集.light` 在原生腿
首错为 `NotImplementedError 未定义的段落：原子替换`。Python 腿实现见
`stdlib/builtins.py:原子替换`（直接 `os.replace(源, 目标)`）。

## 实现
`src/llvm/codegen_typed.py` 新增 `原子替换` / `atomic_replace` 分派，底层复用
`runtime_typed.c:dv_replace_file`（Windows `MoveFileExA(..., MOVEFILE_REPLACE_EXISTING)`、
POSIX `rename`），失败抛 `IOException`（可被 `尝试/捕获` 接住），不做
「先删目标再改名」的非原子两段式。

## 测试覆盖
- 结构门禁：分派/声明/runtime 函数在位，既有 `替换文件` 分派未被破坏，两文件 LF；
- 原生真编译 + 真跑：目标不存在、目标已存在（原子覆盖）、源不存在抛错、
  目标父目录不存在抛错、目录源抛错、中文/空格路径，与源码腿（Python 腿）
  逐行对拍，并在进程外核对文件系统终态（Windows 需 MSVC/SDK 头，缺工具链
  时仅跳过原生真跑；结构门禁与源码腿对拍仍全量执行）；
- Python 腿基线：`stdlib/builtins.py:原子替换` 与 `os.replace` 行为矩阵对拍。
"""
from __future__ import annotations

import importlib.util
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
        lc = env.get("LIGHT_CLANG", "")
        root = None
        if lc:
            p = Path(lc)
            if p.name.lower() in ("clang.exe", "clang", "clang++.exe", "clang++"):
                root = p.parent.parent
        if root is not None and (root / "include").is_dir():
            env.setdefault("LIGHT_CLANG", str(root / "bin" / "clang.exe"))
            env["INCLUDE"] = str(root / "include")
    if os.name == "nt" and not env.get("INCLUDE"):
        # 与 test_T6B / test_R131 同口径：CI 未注入 INCLUDE 时自动定位 MSVC+SDK
        inc, lib = _find_msvc_env()
        if inc:
            env["INCLUDE"] = inc
        if lib:
            env["LIB"] = lib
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
    with tempfile.TemporaryDirectory(prefix="_t1105_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 结构门禁
def test_structure_codegen_runtime_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    # 新分派：中文名 + 英文别名，走 dv_replace_file 且失败抛 IOException
    branch = "if name in ('原子替换', 'atomic_replace'):"
    assert branch in cg, branch
    i = cg.find(branch)
    j = cg.find("if name in ('进程号', 'getpid', 'get_pid'):", i)
    assert j > i, "找不到 原子替换 分支的结束边界"
    body = cg[i:j]
    assert "call i32 @dv_replace_file" in body, "原子替换 未复用 dv_replace_file"
    assert "dv_create_exception_with_cause" in body and "dv_throw_exception" in body, \
        "原子替换 失败必须抛异常，不得静默返回"
    assert "IOException" in body, "原子替换 失败异常类型应为 IOException"
    assert "dv_delete_file" not in body, "原子替换 不得退化成「先删目标再改名」"
    # 既有 替换文件 分派保持不变（避免回归 os.replace 门面）
    assert "if name in ('替换文件', 'replace_file', 'os_replace'):" in cg
    assert "declare i32 @dv_replace_file(ptr, ptr)" in cg
    # runtime 原语：跨平台覆盖语义
    assert "int dv_replace_file(const char* src, const char* dst)" in rt
    assert "MoveFileExW(wsrc, wdst, MOVEFILE_REPLACE_EXISTING)" in rt, \
        "Windows 必须用 UTF-16 宽字符路径（MoveFileExW），否则中文路径按 ANSI 代码页失败"
    assert "return rename(src, dst);" in rt
    # LF 行尾（工作区若被 CRLF 检出，以 git HEAD blob 为准）
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


# ---------------------------------------------------------------- 探针与用例布局
def _prepare(d: Path):
    """按用例造目录与文件；返回探针里要用的绝对 posix 路径。"""
    d.mkdir(parents=True, exist_ok=True)
    cn = d / "中文 目录"
    cn.mkdir()
    (d / "源一.txt").write_text("新内容-甲", encoding="utf-8", newline="\n")
    (d / "源二.txt").write_text("新内容-乙\n", encoding="utf-8", newline="\n")
    (d / "目标二.txt").write_text("旧内容-应被原子覆盖", encoding="utf-8", newline="\n")
    (cn / "源 三.txt").write_text("新内容-丙", encoding="utf-8", newline="\n")
    (cn / "目标 三.txt").write_text("旧的丙", encoding="utf-8", newline="\n")
    (d / "源四.txt").write_text("不该被移动", encoding="utf-8", newline="\n")
    (d / "源目录").mkdir()
    (d / "目标文件.txt").write_text("被目录源指向的目标", encoding="utf-8", newline="\n")
    (d / "被目录覆盖.txt").write_text("占位", encoding="utf-8", newline="\n")
    return {
        "src1": (d / "源一.txt").as_posix(),
        "dst1": (d / "目标一 新.txt").as_posix(),
        "src2": (d / "源二.txt").as_posix(),
        "dst2": (d / "目标二.txt").as_posix(),
        "src3": (cn / "源 三.txt").as_posix(),
        "dst3": (cn / "目标 三.txt").as_posix(),
        "missing_src": (d / "缺源.txt").as_posix(),
        "dst_x": (d / "缺源目标.txt").as_posix(),
        "src4": (d / "源四.txt").as_posix(),
        "bad_parent": (d / "缺父目录").as_posix() + "/目标.txt",
        "srcdir": (d / "源目录").as_posix(),
        "dstdir": (d / "被目录覆盖.txt").as_posix(),
    }


def _probe(p: dict) -> str:
    return '''段落 主:
  原子替换("%(src1)s", "%(dst1)s")
  输出("ABSENT_OK")
  原子替换("%(src2)s", "%(dst2)s")
  输出("OVERWRITE_OK")
  原子替换("%(src3)s", "%(dst3)s")
  输出("CNSPACE_OK")
  设 缺源 为 0
  尝试:
    原子替换("%(missing_src)s", "%(dst_x)s")
  捕获 错误:
    缺源 = 缺源 + 1
  输出("MISSSRC=" 加上 转字符串(缺源))
  设 缺父 为 0
  尝试:
    原子替换("%(src4)s", "%(bad_parent)s")
  捕获 错误:
    缺父 = 缺父 + 1
  输出("MISSPARENT=" 加上 转字符串(缺父))
  设 目录源 为 0
  尝试:
    原子替换("%(srcdir)s", "%(dstdir)s")
  捕获 错误:
    目录源 = 目录源 + 1
  输出("DIRSRC=" 加上 转字符串(目录源))
''' % p


_EXPECTED = [
    "ABSENT_OK",
    "OVERWRITE_OK",
    "CNSPACE_OK",
    "MISSSRC=1",
    "MISSPARENT=1",
    "DIRSRC=1",
]


def _check_fs(p: dict):
    """进程外核对文件系统终态：移动成功/原子覆盖/失败不动源。"""
    assert not os.path.exists(p["src1"]), "目标不存在：源应消失"
    with open(p["dst1"], encoding="utf-8") as f:
        assert f.read() == "新内容-甲", "目标不存在：目标内容应与源一致"
    assert not os.path.exists(p["src2"]), "目标已存在：源应消失"
    with open(p["dst2"], encoding="utf-8") as f:
        assert f.read() == "新内容-乙\n", "目标已存在：应被原子覆盖为源内容"
    assert not os.path.exists(p["src3"]), "中文/空格路径：源应消失"
    with open(p["dst3"], encoding="utf-8") as f:
        assert f.read() == "新内容-丙", "中文/空格路径：目标内容应与源一致"
    assert not os.path.exists(p["dst_x"]), "源不存在：不得凭空造出目标"
    assert os.path.exists(p["src4"]), "父目录不存在失败后，源必须原样保留"
    assert not os.path.isdir(os.path.dirname(p["bad_parent"])), "失败不得自动建父目录"
    assert os.path.isdir(p["srcdir"]), "目录源失败后必须原样保留"
    with open(p["dstdir"], encoding="utf-8") as f:
        assert f.read() == "占位", "目录源失败不得破坏既有目标文件"


# ---------------------------------------------------------------- 原生真跑 vs 源码腿
@pytest.mark.skipif(
    os.name == "nt" and not _find_msvc_env()[0],
    reason="本机未安装 MSVC/Windows SDK 头，无法编译原生运行时（非功能跳过；"
           "结构门禁与源码腿对拍照常执行，CI 有 SDK 时本例真跑）",
)
def test_atomic_replace_native_matches_source_leg(ascii_tmp):
    native_dir = ascii_tmp / "native"
    src_dir = ascii_tmp / "source"
    p_native = _prepare(native_dir)
    p_source = _prepare(src_dir)

    src_native = _write_probe(ascii_tmp, "atomic_native.light", _probe(p_native))
    native = _native_run(src_native, ascii_tmp / "atomic_native.exe")
    assert native == _EXPECTED, "原生腿 原子替换:\n%s" % "\n".join(native)
    _check_fs(p_native)

    src_source = _write_probe(ascii_tmp, "atomic_source.light", _probe(p_source))
    source = _src_run(src_source)
    assert source == _EXPECTED, "源码腿 原子替换:\n%s" % "\n".join(source)
    _check_fs(p_source)

    assert native == source, "原生腿与源码腿 原子替换 结果应逐行一致"


# ---------------------------------------------------------------- Python 腿基线（os.replace）
def test_python_leg_atomic_replace_matches_os_replace(ascii_tmp):
    spec = importlib.util.spec_from_file_location(
        "_light_builtins_t1105", os.path.join(_ROOT, "stdlib", "builtins.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(getattr(mod, "原子替换", None)), "stdlib/builtins.py 缺少 原子替换"

    d = ascii_tmp / "py"
    d.mkdir()
    src1 = d / "源一.txt"
    dst1 = d / "目标一.txt"
    src1.write_text("新内容-甲", encoding="utf-8", newline="\n")
    mod.原子替换(str(src1), str(dst1))
    assert not src1.exists() and dst1.read_text(encoding="utf-8") == "新内容-甲"

    src2 = d / "源二.txt"
    dst2 = d / "目标二.txt"
    src2.write_text("新内容-乙", encoding="utf-8", newline="\n")
    dst2.write_text("旧内容", encoding="utf-8", newline="\n")
    mod.原子替换(str(src2), str(dst2))
    assert not src2.exists() and dst2.read_text(encoding="utf-8") == "新内容-乙"

    with pytest.raises(OSError):
        mod.原子替换(str(d / "缺源.txt"), str(d / "x.txt"))
    with pytest.raises(OSError):
        mod.原子替换(str(d / "缺源.txt"), str(d / "缺父目录" / "x.txt"))
