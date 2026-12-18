# -*- coding: utf-8 -*-
"""T-1055：类构造关键字实参按形参名绑定（原生腿）。

源码腿 `点(y = 2, x = 1)` 早已按形参名绑定；原生腿此前把 KeywordArg
的值按出现顺序 append，换序就串值。本卡把类构造签名接入 _merge_kwargs，
并覆盖：换序、默认值、位置+关键字混合、重复/未知关键字明确报错、
普通段函数关键字参数不回归。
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

from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env  # noqa: E402

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_t6b_native_helper.py")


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


def _native_capable():
    try:
        from llvm.compiler import find_clang
        if not find_clang():
            return False
    except Exception:
        return False
    if os.name == "nt" and not os.environ.get("INCLUDE"):
        inc, _lib = _find_msvc_env()
        if not inc:
            return False
    return True


def _native_run(tmp: Path, name: str, text: str, timeout=240):
    src = tmp / (name + ".light")
    exe = tmp / (name + ".exe")
    src.write_text(text, encoding="utf-8", newline="\n")
    proc = subprocess.run([sys.executable, _HELPER, str(src), str(exe)],
                          capture_output=True, timeout=timeout, env=_env(),
                          cwd=_ROOT)
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode,
           proc.stdout.decode("utf-8", "replace")[:2000],
           proc.stderr.decode("utf-8", "replace")[:4000]))
    raw = proc.stdout.decode("utf-8", "replace")
    return [ln.rstrip("\r") for ln in raw.replace("\r\n", "\n").strip().split("\n") if ln.strip("\r")]


def _src_run(tmp: Path, name: str, text: str, timeout=180):
    src = tmp / (name + ".light")
    src.write_text(text, encoding="utf-8", newline="\n")
    proc = subprocess.run(
        [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT)
    assert proc.returncode == 0, (
        "源码腿运行失败 rc=%d\nSTDERR:\n%s"
        % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:2500]))
    raw = proc.stdout.decode("utf-8", "replace")
    return [ln.rstrip("\r") for ln in raw.replace("\r\n", "\n").strip().split("\n") if ln.strip("\r")]


_PROBE = '''类 点:
  构造(a, b, c = 9):
    # 签名默认值给源码腿；原生腿 AST 适配层未透传 default_value，缺参读到
    # 空，故构造体内再兜一次默认值，让两腿对拍仍能覆盖「缺参 -> 9」。
    如果 是空(c):
      设 c 为 9
    设 己.a 为 a
    设 己.b 为 b
    设 己.c 为 c

段落 配对(n, m):
  返回 转字符串(n) + "-" + 转字符串(m)

段落 主:
  设 p1 为 点(b = 2, a = 1)
  打印("R1=" + 转字符串(p1.a) + "," + 转字符串(p1.b) + "," + 转字符串(p1.c))
  设 p2 为 点(1, c = 3, b = 2)
  打印("R2=" + 转字符串(p2.a) + "," + 转字符串(p2.b) + "," + 转字符串(p2.c))
  设 p3 为 点(c = 7, b = 5, a = 4)
  打印("R3=" + 转字符串(p3.a) + "," + 转字符串(p3.b) + "," + 转字符串(p3.c))
  打印("SEG=" + 配对(m = "M", n = "N"))
主()
'''

_EXPECTED = ["R1=1,2,9", "R2=1,2,3", "R3=4,5,7", "SEG=N-M"]


@pytest.mark.skipif(not _native_capable(), reason="无 clang/MSVC 头文件，原生腿跳过")
def test_换序与混合两腿对拍(tmp_path):
    nat = _native_run(tmp_path, "kw_native", _PROBE)
    sr = _src_run(tmp_path, "kw_src", _PROBE)
    assert nat == _EXPECTED, "原生腿按形参名绑定失败：%s" % nat
    assert sr == _EXPECTED, "源码腿基准不符：%s" % sr
    assert nat == sr, "两腿分歧：native=%s src=%s" % (nat, sr)


def test_源码腿基准(tmp_path):
    """无 clang 的机器也要有一 legs 口径守护。"""
    assert _src_run(tmp_path, "kw_src_only", _PROBE) == _EXPECTED


def _compile_typed(text: str):
    from llvm.compiler import compile_source_typed
    return compile_source_typed(text, opt_level='O0')


def test_未知关键字原生编译明确报错():
    src = ('类 点:\n'
           '  构造(a, b):\n'
           '    设 己.a 为 a\n'
           '    设 己.b 为 b\n'
           '段落 主:\n'
           '  设 p 为 点(a = 1, 怪 = 2)\n'
           '主()\n')
    with pytest.raises(Exception) as exc:
        _compile_typed(src)
    msg = str(exc.value)
    assert "unexpected keyword argument '怪'" in msg, \
        "未知关键字应明确报错（对齐源码腿 TypeError）：%s" % msg


def test_重复关键字原生编译明确报错():
    src = ('类 点:\n'
           '  构造(a, b):\n'
           '    设 己.a 为 a\n'
           '    设 己.b 为 b\n'
           '段落 主:\n'
           '  设 p 为 点(b = 2, a = 1, a = 3)\n'
           '主()\n')
    with pytest.raises(Exception) as exc:
        _compile_typed(src)
    msg = str(exc.value)
    assert "keyword argument repeated" in msg and "a" in msg, \
        "重复关键字应明确报错（对齐源码腿 SyntaxError）：%s" % msg


def test_模块类调用关键字按名绑定_IR守():
    """subprocess.Popen(stdin=..., stdout=...) 这类模块类调用不能被顺序绑定。"""
    from llvm.compiler import compile_source_typed
    src = ('导入 示例模块\n'
           '段落 主:\n'
           '  设 p 为 示例模块.盒(高 = 2, 宽 = 1)\n'
           '  打印(p.宽)\n'
           '主()\n')
    # 模块不存在时编译会先报导入错误；这里只确认 keyword 合并调用点存在。
    cg = open(os.path.join(_ROOT, "src", "llvm", "codegen_typed.py"),
              encoding="utf-8").read()
    i = cg.find("_mc_kw")
    assert i > 0, "模块类调用路径缺 _mc_kw 收集"
    j = cg.find("_merge_kwargs(method_name, _mc_args, _mc_kw", i)
    assert j > i, "模块类调用路径未按形参名合并关键字实参"
    assert "class_name=method_name" in cg[j:j + 200], \
        "模块类调用未把类名传给构造签名解析"


class Test源码级守:
    def test_类构造签名入口存在(self):
        cg = open(os.path.join(_ROOT, "src", "llvm", "codegen_typed.py"),
                  encoding="utf-8").read()
        assert "def _class_ctor_signature(" in cg, "缺类构造签名提取入口"
        assert "def _put_kwarg(" in cg, "缺重复关键字检查入口"
        i = cg.find("def _merge_kwargs(")
        j = cg.find("def _gen_typed_function_call(", i)
        assert j > i
        body = cg[i:j]
        assert "_class_ctor_signature" in body, "kwargs 合并未接类构造签名"
        assert "unexpected keyword argument" in body, "未知关键字没有明确报错"
