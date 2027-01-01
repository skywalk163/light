# -*- coding: utf-8 -*-
"""T-1813：UTF8增量解码器 双后端对拍 + codecs 依赖收尾断言。

覆盖：
- src 后端（映射到 codecs.getincrementaldecoder("utf-8")("replace")）语义；
- native 后端（runtime_typed.c + codegen_typed.py，用 dv UTF-8 内核实现有状态解码）；
- ASCII / 中文（3 字节）/ emoji（4 字节）任意切分点、跨 chunk 拼回、非法序列 → U+FFFD、
  最终刷新清空、后续块重新累积；双后端输出逐行一致且等于 Python codecs 参考输出；
- 源码断言：SSE.light 不再含 codecs；进程树 codecs 仅保留非 UTF-8 分支并引用登记文档；
- native_dep_guard：SSE 无 Python 生态依赖；进程树 codecs 仍登记（仅非 UTF-8 分支）。
"""
from __future__ import annotations

import codecs
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SSE = REPO / "stdlib" / "SSE.light"
PROC_TREE = REPO / "stdlib" / "进程树.light"
GUARD = REPO / "tools" / "ci" / "native_dep_guard.py"
NATIVE_HELPER = Path(__file__).resolve().parent / "_t6b_native_helper.py"

# (标签, [(hex块, 是否最终), ...])
SCENARIOS = [
    ("ascii", [("616263", False), ("", True)]),
    ("zh_1_2", [("e4", False), ("b8ad", False), ("", True)]),
    ("zh_2_1", [("e4b8", False), ("ad", False), ("", True)]),
    ("zh_1_1_1", [("e4", False), ("b8", False), ("ad", False), ("", True)]),
    ("emoji_1_3", [("f0", False), ("9f9880", False), ("", True)]),
    ("emoji_2_2", [("f09f", False), ("9880", False), ("", True)]),
    ("emoji_3_1", [("f09f98", False), ("80", False), ("", True)]),
    ("emoji_1_1_1_1", [("f0", False), ("9f", False), ("98", False), ("80", False), ("", True)]),
    ("mixed_chunks", [("61e4", False), ("b8", False), ("adf09f", False), ("9880", False), ("62", False), ("", True)]),
    ("invalid_ff", [("ff", False), ("", True)]),
    ("invalid_overlong", [("c0af", False), ("", True)]),
    ("invalid_surrogate", [("eda080", False), ("", True)]),
    ("invalid_z_19e0", [("e09f80", False), ("", True)]),
    ("invalid_gt10ffff", [("f4908080", False), ("", True)]),
    ("invalid_then_ascii", [("e4b8", False), ("61", False), ("", True)]),
    ("final_truncated", [("e4b8", False), ("", True)]),
    ("flush_then_reuse", [("e4b8", False), ("", True), ("e4b8ad", False), ("", True)]),
    ("tail_len_probe", [("e4", False), ("", False), ("b8", False), ("ad", False), ("", True)]),
]


def _truth(v: bool) -> str:
    return "真" if v else "假"


def build_program() -> str:
    lines = ["段落 主:"]
    for idx, (label, steps) in enumerate(SCENARIOS):
        var = f"d{idx}"
        lines.append(f"  设 {var} 为 UTF8增量解码器()")
        for si, (hx, final) in enumerate(steps):
            fin = "真" if final else "假"
            lines.append(
                f'  输出("{label}.{si}=[" + {var}.增量解码(bytes.fromhex("{hx}"), {fin}) + '
                f'"]|t=" + 转字符串({var}.取残尾长度()) + "|r=" + 转字符串({var}.有替换()))'
            )
    lines.append("导出 主。")
    return "\n".join(lines) + "\n"


def expected_lines() -> list[str]:
    out = []
    for label, steps in SCENARIOS:
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        replaced = False
        for si, (hx, final) in enumerate(steps):
            text = dec.decode(bytes.fromhex(hx), final)
            if "\ufffd" in text:
                replaced = True
            st = dec.getstate()
            pend = st[0] if st else b""
            tail = len(pend) if isinstance(pend, (bytes, bytearray)) else len(pend.encode("utf-8"))
            out.append(f"{label}.{si}=[{text}]|t={tail}|r={_truth(replaced)}")
    return out


def _run_src(program_text: str, tmpdir: Path) -> list[str]:
    src = tmpdir / "decoder_probe.light"
    src.write_text(program_text, encoding="utf-8", newline="\n")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, str(REPO / "cli" / "light.py"), "run", str(src)],
        cwd=str(REPO), env=env, capture_output=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")
    return proc.stdout.decode("utf-8").splitlines()


def _run_native(program_text: str, tmpdir: Path) -> list[str]:
    src = tmpdir / "decoder_probe.light"
    src.write_text(program_text, encoding="utf-8", newline="\n")
    exe = tmpdir / "decoder_probe"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, str(NATIVE_HELPER), str(src), str(exe)],
        cwd=str(REPO), env=env, capture_output=True, timeout=300,
    )
    assert proc.returncode == 0, (
        "native compile/run failed rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace"),
           proc.stderr.decode("utf-8", "replace")[-3000:])
    )
    return proc.stdout.decode("utf-8", "replace").splitlines()


@pytest.fixture(scope="module")
def program_and_expected():
    return build_program(), expected_lines()


@pytest.fixture(scope="module")
def src_output(program_and_expected):
    program_text, _ = program_and_expected
    with tempfile.TemporaryDirectory(prefix="_utf8_dec_src_") as d:
        return _run_src(program_text, Path(d))


def test_src_decoder_semantics(program_and_expected, src_output):
    program_text, expected = program_and_expected
    assert "UTF8增量解码器" in program_text
    assert src_output == expected


def test_native_decoder_matches_src(program_and_expected, src_output):
    try:
        sys.path.insert(0, str(REPO / "src"))
        from llvm.compiler import find_clang  # type: ignore[import]
        clang = find_clang()
    except Exception:
        clang = None
    if not clang:
        pytest.skip("环境无 clang：原生腿 UTF8增量解码器双后端对拍跳过（src 后端已由 test_src_decoder_semantics 覆盖）")
    program_text, expected = program_and_expected
    with tempfile.TemporaryDirectory(prefix="_utf8_dec_native_") as d:
        native_out = _run_native(program_text, Path(d))
    assert native_out == expected
    assert native_out == src_output


def test_sse_light_no_codecs_and_uses_decoder():
    text = SSE.read_text(encoding="utf-8")
    assert "codecs" not in text, "stdlib/SSE.light 仍残留 codecs"
    assert "导入 codecs" not in text
    assert "UTF8增量解码器" in text
    assert ".增量解码(" in text


def test_proc_tree_codecs_only_non_utf8_branch_and_registered():
    text = PROC_TREE.read_text(encoding="utf-8")
    assert "UTF8增量解码器" in text
    # UTF-8 路径已切换到新解码器
    assert "己.自同步编码(己.编码)" in text
    # 非 UTF-8 分支保留 codecs 并引用登记文档
    assert "非 UTF-8" in text and "导入 codecs" in text
    assert "docs/原生化依赖清零报告.md" in text
    code_lines = [
        (i, ln) for i, ln in enumerate(text.splitlines(), 1)
        if "codecs" in ln and not ln.lstrip().startswith("#")
    ]
    # 只有顶部导入 + 非 UTF-8 分支里两处 getincrementaldecoder
    assert len(code_lines) == 3, code_lines
    assert all(("导入 codecs" in ln) or ("codecs.getincrementaldecoder" in ln) for _, ln in code_lines)
    # UnicodeDecodeError 等 Python 生态依赖不应新增；codecs 行都出现在非 UTF-8 注释之后
    non_utf8_idx = next(i for i, ln in enumerate(text.splitlines(), 1) if "非 UTF-8 编码（GBK" in ln)
    usage_lines = [i for i, ln in code_lines if "getincrementaldecoder" in ln]
    assert all(i > non_utf8_idx for i in usage_lines), (non_utf8_idx, usage_lines)
    report = (REPO / "docs" / "原生化依赖清零报告.md").read_text(encoding="utf-8")
    assert "非 UTF-8" in report and "codecs" in report


def _guard(entry: Path) -> dict:
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--entry", str(entry), "--root", str(REPO), "--json"],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return json.loads(proc.stdout)


def test_native_dep_guard_codecs_status():
    sse = _guard(SSE)
    assert sse["ok"] is True
    assert "codecs" not in {d["module"] for d in sse["python_dependencies"]}

    tree = _guard(PROC_TREE)
    dep_map = {d["module"]: d for d in tree["python_dependencies"]}
    assert "codecs" in dep_map, "进程树非 UTF-8 分支的 codecs 应如实登记"
    assert dep_map["codecs"]["points"] == 1
    # 导入行号随文件演进可能平移：以源码当前 `导入 codecs` 行号为准
    import_line = next(
        (i for i, ln in enumerate(PROC_TREE.read_text(encoding="utf-8").splitlines(), 1)
         if ln.strip() == "导入 codecs。"),
        None,
    )
    assert import_line is not None
    assert dep_map["codecs"]["references"][0]["line"] == import_line

    # 真实 lightharness 入口若存在则一并断言 codecs 仅剩进程树登记分支；不存在则如实跳过
    candidates = [
        REPO.parent / "lightharness" / "src" / "总入口.light",
        REPO / "lightharness" / "src" / "总入口.light",
    ]
    entry = next((p for p in candidates if p.is_file()), None)
    if entry is None:
        # lightharness 入口不在当前沙箱；SSE/进程树单项 guard 断言已在上方完成，不伪造全入口结果。
        return
    data = _guard(entry)
    codecs_deps = [d for d in data["python_dependencies"] if d["module"] == "codecs"]
    if codecs_deps:
        refs = codecs_deps[0]["references"]
        assert all("进程树.light" in r["file"] for r in refs), refs
