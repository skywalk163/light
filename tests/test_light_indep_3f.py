# -*- coding: utf-8 -*-
"""T-1869（3F）：L4 外语嵌入块显式开关测试。

覆盖：
- 默认关闭：`引 Python:/Py/C/Go/MoonBit:` 在 run/compile 编译期失败，错误含
  语言名、文件:行号、开启方式；
- 显式开启（--enable-l4 全局/子命令、LIGHT_ENABLE_L4=1、Python API）后 src 腿
  行为与阶段 0 基线一致（含 compile 产物可运行）；
- 原生腿：默认统一报错；显式开启后给明确“不支持”诊断，不静默回退 Python；
- L3（SQL/模式/公式）不受开关影响；无 L4 普通源码默认不受影响；
- examples 22 文件 / 24 处 L4 块全部标注为需开关扩展示例；
- 帮助文案含 --enable-l4。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "cli" / "light.py"
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _clean_env(**extra):
    env = dict(os.environ)
    env.pop("LIGHT_ENABLE_L4", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra)
    return env


def _run_cli(*args, env=None, cwd=ROOT, timeout=120):
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, args)],
        cwd=str(cwd),
        env=env if env is not None else _clean_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _write(p: Path, text: str) -> Path:
    p.write_text(text, encoding="utf-8")
    return p


L4_LANGS = [
    ("Python", "Python", "l4_x = 1"),
    ("Py", "Python", "l4_y = 2"),
    ("C", "C", "int l4_z = 3;"),
    ("Go", "Go", "package main"),
    ("MoonBit", "MoonBit", "fn l4_w() -> Int { 1 }"),
]


@pytest.mark.parametrize("lang,canon,code", L4_LANGS)
def test_default_closed_run_reports_language_file_line_switch(tmp_path, lang, canon, code):
    p = _write(
        tmp_path / f"l4_{lang}.light",
        f"设 甲 为 1\n引 {lang}:\n    {code}\n结束引\n打印(1)\n",
    )
    r = _run_cli("run", "--backend", "src", p)
    assert r.returncode != 0, r.stdout + r.stderr
    out = r.stdout + r.stderr
    assert "L4" in out
    assert "默认关闭" in out
    assert f"「{lang}（{canon}）」" in out if lang.lower() != canon.lower() else f"「{lang}」" in out
    assert f"{p}:2" in out  # 语言名 + 文件:行号
    assert "--enable-l4" in out and "LIGHT_ENABLE_L4" in out  # 开启方式
    assert r.stdout.strip() == ""


def test_default_closed_compile_and_nested_block(tmp_path):
    p = _write(
        tmp_path / "nested.light",
        "段落 测试 接收 x:\n    引 Python:\n        y = x + 1\n    结束引\n    打印(x)\n",
    )
    r_run = _run_cli("run", "--backend", "src", p)
    assert r_run.returncode != 0
    out = r_run.stdout + r_run.stderr
    assert "L4" in out and "Python" in out and f"{p}:2" in out
    assert "--enable-l4" in out

    out_py = tmp_path / "nested.py"
    r_comp = _run_cli("compile", "--backend", "src", p, "-o", out_py)
    assert r_comp.returncode != 0
    comp_out = r_comp.stdout + r_comp.stderr
    assert "L4" in comp_out and "Python" in comp_out and f"{p}:2" in comp_out
    assert "--enable-l4" in comp_out
    assert not out_py.exists()


def test_enabled_src_matches_stage0_baseline(tmp_path):
    p = _write(
        tmp_path / "enabled.light",
        "引 Python:\ndef l4_double(x):\n    return x * 2\n结束引\n打印(l4_double(21))\n",
    )
    # 默认关闭
    r0 = _run_cli("run", "--backend", "src", p)
    assert r0.returncode != 0 and "L4" in (r0.stdout + r0.stderr)

    # 子命令后 --enable-l4
    r1 = _run_cli("run", "--backend", "src", "--enable-l4", p)
    assert r1.returncode == 0, r1.stdout + r1.stderr
    assert r1.stdout == "42\n"

    # 子命令前 --enable-l4（全局位置）
    r2 = _run_cli("--enable-l4", "run", "--backend", "src", p)
    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert r2.stdout == r1.stdout == "42\n"

    # 环境变量等价开启
    r3 = _run_cli("run", "--backend", "src", p, env=_clean_env(LIGHT_ENABLE_L4="1"))
    assert r3.returncode == 0, r3.stdout + r3.stderr
    assert r3.stdout == r1.stdout

    # compile --enable-l4 产物可运行，与基线输出一致
    out_py = tmp_path / "enabled_out.py"
    rc = _run_cli("compile", "--backend", "src", "--enable-l4", p, "-o", out_py)
    assert rc.returncode == 0, rc.stdout + rc.stderr
    assert out_py.exists()
    rr = subprocess.run(
        [sys.executable, str(out_py)],
        cwd=str(ROOT),
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert rr.returncode == 0, rr.stdout + rr.stderr
    assert rr.stdout == "42\n"


def test_plain_program_without_l4_unaffected(tmp_path):
    p = _write(tmp_path / "plain.light", "打印(1 + 1)\n")
    r = _run_cli("run", "--backend", "src", p)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout == "2\n"
    out_py = tmp_path / "plain.py"
    rc = _run_cli("compile", "--backend", "src", p, "-o", out_py)
    assert rc.returncode == 0, rc.stdout + rc.stderr


@pytest.mark.parametrize("lang,canon,code", L4_LANGS)
def test_native_default_closed_and_enabled_diagnostic(tmp_path, lang, canon, code):
    p = _write(
        tmp_path / f"native_{lang}.light",
        f"引 {lang}:\n    {code}\n结束引\n打印(1)\n",
    )
    # 默认关闭：统一 L4 门禁（不进入 clang）
    r0 = _run_cli("run", "--backend", "native", p)
    assert r0.returncode != 0
    o0 = r0.stdout + r0.stderr
    assert "L4" in o0 and "默认关闭" in o0 and f"{p}:1" in o0
    assert "--enable-l4" in o0 and "LIGHT_ENABLE_L4" in o0

    # 显式开启：原生腿明确诊断不支持，不静默回退到 Python
    r1 = _run_cli("run", "--backend", "native", "--enable-l4", p)
    assert r1.returncode != 0
    o1 = r1.stdout + r1.stderr
    assert "原生腿不支持" in o1 and "L4" in o1
    assert canon in o1 and f"{p}:1" in o1
    assert "不会静默回退到 Python" in o1
    assert "--backend src --enable-l4" in o1
    if lang == "Py":
        assert "Py（Python）" in o1

    # compile 原生分支同样明确诊断
    rc = _run_cli("compile", "--backend", "native", "--enable-l4", p, "-o", tmp_path / "nope")
    assert rc.returncode != 0
    oc = rc.stdout + rc.stderr
    assert "原生腿不支持" in oc and canon in oc and f"{p}:1" in oc


def test_native_codegen_reject_unknown_embed_block_is_explicit():
    """直接调用原生 codegen 路径：<unknown:EmbedBlock> 不得落成泛化未知语句。"""
    from llvm.codegen_typed import TypedLLVMCodeGen

    cg = object.__new__(TypedLLVMCodeGen)

    class _Stmt:
        lineno = 7

    with pytest.raises(NotImplementedError) as ei:
        TypedLLVMCodeGen._reject_unsupported_stmt(cg, "EmbedBlock", _Stmt())
    msg = str(ei.value)
    assert "原生腿不支持" in msg and "EmbedBlock" in msg
    assert "不会静默回退到 Python" in msg and "--backend src --enable-l4" in msg


def test_l3_domains_not_blocked(tmp_path):
    """SQL/模式/公式 是 L3，不属于 L4 开关拦截面。"""
    from ai_pyisms import scan_l4_source

    for src in [
        "引 SQL 成绩:\nCREATE TABLE t(x INT);\n结束引\n",
        "引 模式 日期:\n(?P<y>\\d{4})-(?P<m>\\d{2})\n结束引\n",
        "引 公式 例1:\nx**2 + 1\n结束引\n",
        "引 SQL 成绩:\nSELECT '引 Python:' AS s;\n结束引\n",
    ]:
        assert scan_l4_source(src) == []

    # 实际跑既有 L3 SQL 示例（默认无开关）不应被 L4 门禁拦截
    e1 = ROOT / "examples" / "E阶段_L3L4原生语法" / "E1_L3_SQL原生.light"
    assert e1.exists()
    r = _run_cli("run", "--backend", "src", e1)
    assert r.returncode == 0, r.stdout + r.stderr


def test_python_generator_api_gate(monkeypatch):
    from ai_pyisms import L4DisabledError
    from code_generator import PythonCodeGenerator
    from light_parser_v3 import LightParser

    monkeypatch.delenv("LIGHT_ENABLE_L4", raising=False)
    module = LightParser().parse("引 Python:\nx = 1\n结束引\n打印(x)\n")
    with pytest.raises(L4DisabledError) as ei:
        PythonCodeGenerator().generate(module)
    msg = str(ei.value)
    assert "Python" in msg and "<source>:1" in msg and "--enable-l4" in msg

    code = PythonCodeGenerator(enable_l4=True).generate(module)
    assert "L4: 引 Python" in code
    assert "x = 1" in code

    monkeypatch.setenv("LIGHT_ENABLE_L4", "1")
    assert "x = 1" in PythonCodeGenerator().generate(module)
    monkeypatch.setenv("LIGHT_ENABLE_L4", "0")
    with pytest.raises(L4DisabledError):
        PythonCodeGenerator().generate(module)


def test_examples_l4_blocks_annotated_as_switch_examples():
    header = re.compile(r"^[ \t]*(?:引|嵌入)[ \t]+(Python|Py|C|Go|MoonBit)(?=[ \t:：])")
    counts = {"Python": 0, "C": 0, "Go": 0, "MoonBit": 0}
    files = set()
    marker_total = 0
    for p in sorted((ROOT / "examples").rglob("*.light")):
        text = p.read_text(encoding="utf-8")
        lines = text.splitlines()
        for i, line in enumerate(lines, 1):
            if line.lstrip().startswith("#"):
                continue
            m = header.match(line)
            if not m:
                continue
            lang = m.group(1)
            counts["Python" if lang == "Py" else lang] += 1
            files.add(p)
            # 标注在文件尾注释中（不移动既有源码行号，兼容 0C 清单行号核对）
            expected = f"# [L4 扩展示例] 第 {i} 行 引 {lang}："
            assert expected in text, f"{p}:{i} 缺少 L4 扩展示例标注"
            marker = next(l for l in lines if l.startswith(expected))
            assert "--enable-l4" in marker and "LIGHT_ENABLE_L4" in marker
        marker_total += sum(1 for l in lines if l.startswith("# [L4 扩展示例] 第 "))
    assert counts == {"Python": 21, "C": 1, "Go": 1, "MoonBit": 1}
    assert marker_total == 24
    assert len(files) == 22

    # 代表示例默认被拦（含真实文件路径 + 行号 + 开启方式）
    sample = ROOT / "examples" / "L4_python" / "demo1_numpy_mean.light"
    r = _run_cli("run", "--backend", "src", sample)
    assert r.returncode != 0
    out = r.stdout + r.stderr
    assert "L4" in out and "Python" in out and "--enable-l4" in out
    assert str(sample) in out


def test_help_mentions_enable_l4():
    for sub in ("run", "compile"):
        r = _run_cli(sub, "--help")
        assert r.returncode == 0
        assert "--enable-l4" in r.stdout
        assert "LIGHT_ENABLE_L4" in r.stdout
