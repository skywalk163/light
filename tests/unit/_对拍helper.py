#!/usr/bin/env python3
"""两腿对拍公共 helper（T-0791）。

背景：过去每个 `test_原生腿_*` 都自带一份 `_解析输出()`，把原生腿的
`真/假/空` 归一成 `True/False/None`，再和转译腿比。口径散落各处，写漏一处
就假红/假绿。T-0791 把两腿 stdout 统一成光明字面后，归一化只在**读旧期望**
时还需要，统一收口到这里。

对外：
- ``解析输出(out)``   按行解析并归一（真/假/空 -> True/False/None，数值转 int/float，空行保留 ""）
- ``解析浮点(out)``   按行转 float（原 test_codegen_float_slot_O0 口径）
- ``编译运行原生(code)`` 原生腿编译 + 运行，返回 (rc, out, err)
- ``跑转译腿(code)``  转译腿编译 + 执行，返回 stdout 原文
- ``原始输出(out)``   只做 CRLF 归一和首尾去空白，用于「逐字节一致」门禁
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (_ROOT, os.path.join(_ROOT, 'src'), os.path.join(_ROOT, 'stdlib')):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def 原始输出(out: str) -> str:
    """CRLF -> LF，去掉首尾空白；用于两腿逐字节比对（不做任何字面归一）。"""
    return out.replace('\r\n', '\n').replace('\r', '\n').strip()


def 解析输出(out: str) -> list:
    """按行拆分并归一类型：真/假/空 -> True/False/None，数字 -> int/float。

    空行保留为 ""（对应 `输出("")`）；解析不了的保留原字符串。
    """
    行 = out.replace('\r', '').split('\n')
    结果 = []
    for h in 行:
        h = h.strip()
        if h == "":
            结果.append("")
            continue
        if h == "真":
            结果.append(True)
            continue
        if h == "假":
            结果.append(False)
            continue
        if h == "空":
            结果.append(None)
            continue
        try:
            结果.append(int(h))
        except ValueError:
            try:
                结果.append(float(h))
            except ValueError:
                结果.append(h)
    return 结果


def 解析浮点(out: str) -> list:
    """按行转 float（跳过纯空行），沿用 test_codegen_float_slot_O0 的口径。"""
    return [float(l) for l in out.replace('\r', '').split('\n') if l.strip()]


def 解析浮点或文本(out: str) -> list:
    """按行转 float，转不了保留原字符串（跳过纯空行），沿用 test_T5a 的口径。"""
    结果 = []
    for h in out.replace('\r', '').split('\n'):
        h = h.strip()
        if not h:
            continue
        try:
            结果.append(float(h))
        except ValueError:
            结果.append(h)
    return 结果


def 编译运行原生(code: str, optimize_level: int = 0, cwd: str = None,
                 timeout: int = 120) -> tuple:
    """原生腿：compile_light_typed 编译并运行，返回 (rc, stdout, stderr)。"""
    from llvm.compiler import compile_light_typed

    with tempfile.TemporaryDirectory(prefix='_duipai_') as d:
        src = os.path.join(d, '主.light')
        with open(src, 'w', encoding='utf-8', newline='\n') as f:
            f.write(code)
        exe = compile_light_typed(src, os.path.join(d, '产物'),
                                  optimize_level=optimize_level)
        r = subprocess.run([exe], capture_output=True, timeout=timeout,
                           cwd=cwd or d)
        out = r.stdout.decode('utf-8', errors='replace')
        err = r.stderr.decode('utf-8', errors='replace')
        return r.returncode, out, err


def 跑转译腿(code: str) -> str:
    """转译腿：legacy 后端编译并执行，返回 stdout 原文（不做归一）。"""
    from light_parser_v3 import LightParser
    from code_generator import PythonCodeGenerator

    module = LightParser().parse(code)
    py = PythonCodeGenerator(stdlib_dir=os.path.join(_ROOT, 'stdlib')).generate(
        module, is_main=True)
    buf = io.StringIO()
    g = {'__name__': '__main__', '__file__': os.path.join(_HERE, '双跑.light')}
    with contextlib.redirect_stdout(buf):
        exec(compile(py, '<duipai>', 'exec'), g, g)
    return buf.getvalue()


def 两腿原始输出(code: str) -> tuple:
    """返回 (转译腿 stdout, 原生腿 stdout)，都只做 CRLF 归一。"""
    转译 = 原始输出(跑转译腿(code))
    rc, 原生, err = 编译运行原生(code)
    assert rc == 0, f'原生腿退出码 {rc}\nstderr={err[-500:]}'
    return 转译, 原始输出(原生)
