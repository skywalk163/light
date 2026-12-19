# -*- coding: utf-8 -*-
"""T-1108 门禁：原生 codegen 三处收口（批 A 下一层首错）。

## 缺口 A：捕获块里的 `跳过。`（循环外）缺终止指令
- 根因：`LLVMCodeGen._ends_with_terminator` 无条件把 `跳过/跳出` 当块终止，而
  `_gen_continue/_gen_break` 只在循环 label 栈非空时发射跳转；循环外 `跳过`
  （转译腿等价 pass，见 code_generator.py:2194-2203）既不发射跳转又被判为已终止
  ⇒ 调用方不补 br ⇒ LLVM「基本块缺少终止指令」。
- 修法：`TypedLLVMCodeGen` 覆盖 `_ends_with_terminator`，仅当处于循环内
  （`_loop_break_labels/_loop_continue_labels` 非空）才算终止。

## 缺口 B：类方法内无 `己.` 前缀调用同类兄弟段落
- 转译腿口径（code_generator.py:4639-4641）：类方法体内裸名调用命中本类方法名时
  发射 `self.<名>(...)`；原生腿此前只认 `己.名`，裸名落到「未定义的段落」。
- 修法：`_gen_typed_function_call` 在内建之后、报错之前补同类方法自调用分派。

## 缺口 C：缺原生内建 `路径存在`
- 转译腿 `stdlib/builtins.py:174` = `os.path.exists`；原生复用 `dv_file_exists`
  （`access(path, F_OK)`，文件/目录/有效符号链接为真，断链为假）。

## 覆盖
- 缺口 A：捕获块「只有 跳过。/空/ 跳过+后续语句」三形态真编译真跑；循环内捕获块
  的 跳过 仍 continue（回归）。
- 缺口 B：裸名兄弟调用（带参/返回值）、`己.` 前缀、类方法内嵌套 if/loop 调用，
  原生真跑与转译腿逐行一致。
- 缺口 C：`路径存在` 文件/目录/不存在/断链（POSIX）与 `os.path.exists` 对拍；
  `文件存在`/`目录存在` 回归。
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
    with tempfile.TemporaryDirectory(prefix="_t1108_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 结构门禁
def test_structure_codegen_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    # 缺口 A：typed 生成器覆盖终止判定，且以循环 label 栈为条件
    assert "def _ends_with_terminator(self, stmts):" in cg
    i = cg.find("def _ends_with_terminator(self, stmts):")
    body = cg[i:i + 1200]
    assert "self._loop_break_labels" in body and "self._loop_continue_labels" in body
    assert "super()._ends_with_terminator(stmts)" in body
    # 缺口 B：类方法裸名兄弟调用分派（在内建之后、报错之前）
    assert "_class_defines_method(self._current_class, func_name)" in cg
    assert "_gen_self_method_call(func_name, args, arg_asts)" in cg
    j = cg.find("_class_defines_method(self._current_class, func_name)")
    k = cg.find("self._reject_unknown_call(func_name, expr)", j)
    assert k > j, "类方法裸名分派必须位于 _reject_unknown_call 之前"
    # 缺口 C：路径存在 分派 + 复用 dv_file_exists（access(F_OK) = os.path.exists）
    assert "if name in ('路径存在', 'os_path_exists'):" in cg
    m = cg.find("if name in ('路径存在', 'os_path_exists'):")
    assert "call i32 @dv_file_exists" in cg[m:m + 900]
    assert "declare i32 @dv_file_exists(ptr)" in cg
    assert "int dv_file_exists(const char* path)" in rt
    assert "return access(path, F_OK) == 0;" in rt
    # 既有 文件存在/目录存在 分派不被破坏
    assert "if name in ('文件存在', 'file_exists', 'path_exists'):" in cg
    assert "if name in ('目录存在', 'dir_exists', 'is_dir'):" in cg
    # LF 行尾（工作区若 CRLF 检出，以 HEAD blob 为准）
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


# ---------------------------------------------------------------- 缺口 A：捕获块 跳过
_PROBE_CONTINUE = '''段落 主:
  设 计 为 0
  尝试:
    抛出 错误("x")
  捕获 错误:
    跳过。
  结束。
  尝试:
    抛出 错误("y")
  捕获 错误:
  结束。
  设 循环计 为 0
  设 表 为 [1, 2, 3]
  遍历 项 之 表:
    尝试:
      如果 项 == 2:
        抛出 错误("skip")
      循环计 = 循环计 + 10
    捕获 错误:
      跳过。
    结束。
  尝试:
    抛出 错误("z")
  捕获 错误:
    跳过。
  结束。
  设 后续 为 41
  打印("计=" + 转字符串(计))
  打印("循环计=" + 转字符串(循环计))
  打印("后续=" + 转字符串(后续 + 1))
'''

_EXPECTED_CONTINUE = ["计=0", "循环计=20", "后续=42"]


def test_continue_in_catch_outside_loop_native(ascii_tmp):
    src = _write_probe(ascii_tmp, "continue_catch.light", _PROBE_CONTINUE)
    native = _native_run(src, ascii_tmp / "continue_catch.exe")
    assert native == _EXPECTED_CONTINUE, "原生腿:\n%s" % "\n".join(native)
    source = _src_run(src)
    assert source == _EXPECTED_CONTINUE, "源码腿:\n%s" % "\n".join(source)
    assert native == source


# ---------------------------------------------------------------- 缺口 B：类方法裸名兄弟调用
_PROBE_CLASS = '''类 甲:
  段落 乙(x):
    返回 x + 1
  段落 丙(x):
    返回 乙(x)
  段落 丁(x):
    返回 己.乙(x)
  段落 戊(x, 次):
    设 和 为 0
    设 i 为 0
    当 i < 次:
      如果 i % 2 == 0:
        和 = 和 + 乙(i)
      否则:
        和 = 和 + 己.乙(i)
      i = i + 1
    返回 和

设 a 为 新建 甲()
打印("B=" + 转字符串(a.丙(1)))
打印("C=" + 转字符串(a.丁(2)))
打印("D=" + 转字符串(a.戊(0, 4)))
'''

_EXPECTED_CLASS = ["B=2", "C=3", "D=10"]


def test_class_bare_sibling_method_call_native(ascii_tmp):
    src = _write_probe(ascii_tmp, "class_sibling.light", _PROBE_CLASS)
    native = _native_run(src, ascii_tmp / "class_sibling.exe")
    assert native == _EXPECTED_CLASS, "原生腿:\n%s" % "\n".join(native)
    source = _src_run(src)
    assert source == _EXPECTED_CLASS, "源码腿:\n%s" % "\n".join(source)
    assert native == source


# ---------------------------------------------------------------- 缺口 C：路径存在
def _probe_path_exists(d: Path, broken: str) -> str:
    return '''段落 主:
  打印("F=" + 转字符串(路径存在("%s")))
  打印("D=" + 转字符串(路径存在("%s")))
  打印("M=" + 转字符串(路径存在("%s")))
  打印("B=" + 转字符串(路径存在("%s")))
  打印("FX=" + 转字符串(文件存在("%s")))
  打印("DX=" + 转字符串(目录存在("%s")))
  打印("MX=" + 转字符串(文件存在("%s")))
''' % ((d / "文件 一.txt").as_posix(), (d / "目录 一").as_posix(),
       (d / "不存在").as_posix(), broken,
       (d / "文件 一.txt").as_posix(), (d / "目录 一").as_posix(),
       (d / "不存在").as_posix())


def test_path_exists_native_matches_os_path_exists(ascii_tmp):
    d = ascii_tmp
    (d / "目录 一").mkdir()
    (d / "文件 一.txt").write_text("x", encoding="utf-8", newline="\n")
    broken = ""
    if os.name != "nt":
        broken = (d / "断链").as_posix()
        os.symlink((d / "并不存在").as_posix(), broken)
    src = _write_probe(ascii_tmp, "path_exists.light", _probe_path_exists(d, broken))
    native = _native_run(src, ascii_tmp / "path_exists.exe")
    assert native[:3] == ["F=真", "D=真", "M=假"], native
    if broken:
        assert native[3] == "B=假", native
    assert native[-3:] == ["FX=真", "DX=真", "MX=假"], native
    # 与 Python os.path.exists 逐条对拍（含断链）
    assert os.path.exists(str(d / "文件 一.txt")) is True
    assert os.path.exists(str(d / "目录 一")) is True
    assert os.path.exists(str(d / "不存在")) is False
    if broken:
        assert os.path.exists(broken) is False
    source = _src_run(src)
    assert native == source, "原生腿与源码腿 路径存在 结果应一致"
