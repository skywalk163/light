# -*- coding: utf-8 -*-
"""T-1815 进程树平台依赖边界单测。

- 已替换依赖：signal / tempfile / locale 不再导入，行为用例通过（临时目录、平台编码、POSIX 杀树）。
- 保留依赖：ctypes（永久边界）与 codecs（仅非 UTF-8 分支）在 docs/原生腿能力边界.md §29
  逐条登记（模块 / 行号 / 用途），源文件仍保留对应导入；夹具删掉文档一条须判红。
- native_dep_guard 剩余清单与文档一致（仅 codecs+ctypes）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
STDLIB = REPO / "stdlib"
TREE_SRC = STDLIB / "进程树.light"
DOC = REPO / "docs" / "原生腿能力边界.md"
GUARD = REPO / "tools" / "ci" / "native_dep_guard.py"

if str(STDLIB) not in sys.path:
    sys.path.insert(0, str(STDLIB))
import _light_import_hook  # noqa: E402
_light_import_hook.install([str(STDLIB)])
from 进程树 import 进程树  # noqa: E402

BOUNDARY_MODULES = ("ctypes", "codecs")
SECTION_TITLE = "原生化 Python 依赖边界（2027-01 复核）"


def _import_line(source: str, module: str):
    pat = re.compile(rf"^\s*导入\s+{re.escape(module)}\s*[。.]?\s*$")
    for i, line in enumerate(source.splitlines(), 1):
        if pat.match(line):
            return i
    return None


def _boundary_section(doc_text: str) -> str:
    start = doc_text.find(SECTION_TITLE)
    if start < 0:
        return ""
    rest = doc_text[start:]
    nxt = rest.find("\n## ", 10)
    return rest if nxt < 0 else rest[:nxt]


def validate_boundary_doc(doc_text: str, source_text: str, modules=BOUNDARY_MODULES) -> list[str]:
    """校验边界小节逐条点名模块 + 实际导入行号/用途，并与源码现状一致。"""
    errors: list[str] = []
    section = _boundary_section(doc_text)
    if not section:
        return ["缺少边界小节标题：" + SECTION_TITLE]
    for mod in modules:
        line = _import_line(source_text, mod)
        if line is None:
            errors.append(f"源码已无 `导入 {mod}`，但文档仍登记为保留边界（不一致）")
            continue
        if f"`{mod}`" not in section and mod not in section:
            errors.append(f"边界小节缺少模块条目: {mod}")
        anchor = f"stdlib/进程树.light:{line}"
        if anchor not in section:
            errors.append(f"边界小节缺少 {mod} 的当前导入行号定位: {anchor}")
        if mod == "ctypes" and "Job Object" not in section:
            errors.append("ctypes 条目缺少用途说明（Job Object）")
        if mod == "codecs" and "非 UTF-8" not in section:
            errors.append("codecs 条目缺少非 UTF-8 分支用途说明")
    return errors


def test_replaced_dependencies_not_imported():
    source = TREE_SRC.read_text(encoding="utf-8")
    for mod in ("signal", "tempfile", "locale"):
        assert _import_line(source, mod) is None, f"stdlib/进程树.light 仍导入 {mod}"
    # 已替换用法不得残留在可执行代码中（注释里的历史说明不计）
    code_only = "\n".join(ln.split("#", 1)[0] for ln in source.splitlines())
    for token in ("signal.SIGTERM", "signal.SIGKILL", "tempfile.gettempdir", "locale.getpreferredencoding"):
        assert token not in code_only, f"仍残留旧依赖调用: {token}"


def test_tempdir_helper_and_override(monkeypatch, tmp_path):
    # 环境变量优先（TMPDIR）
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.delenv("TEMP", raising=False)
    monkeypatch.delenv("TMP", raising=False)
    tree = 进程树(["echo", "hi"], {})
    assert tree.目录 == str(tmp_path)

    # 无环境变量时回退到平台默认且为非空存在的目录
    for k in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.delenv(k, raising=False)
    tree2 = 进程树(["echo", "hi"], {})
    assert isinstance(tree2.目录, str) and len(tree2.目录) > 0
    assert os.path.isdir(tree2.目录)

    # 显式 溢出目录 仍最高优先
    explicit = str(tmp_path / "explicit")
    tree3 = 进程树(["echo", "hi"], {"溢出目录": explicit})
    assert tree3.目录 == explicit


def test_platform_encoding_nonempty_and_override():
    tree = 进程树(["echo", "hi"], {})
    enc = tree.平台编码()
    assert isinstance(enc, str) and len(enc) > 0
    if sys.platform != "win32":
        assert enc.lower() == "utf-8"
    else:
        assert enc.lower() == "utf-8" or enc.lower().startswith("cp")
    assert 进程树(["echo", "hi"], {"编码": "gbk"}).平台编码() == "gbk"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 信号杀树路径仅 POSIX 实测")
def test_posix_kill_tree_numeric_signal_works():
    t0 = time.time()
    tree = 进程树([sys.executable, "-c", "import time; time.sleep(30)"], {"宽限期毫秒": 100})
    assert tree.启动() is True
    res = tree.等待(500)
    assert getattr(res, "是否超时", False) is True
    assert time.time() - t0 < 10
    source = TREE_SRC.read_text(encoding="utf-8")
    assert "os.killpg(pid, 15)" in source and "os.killpg(pid, 9)" in source


def test_boundary_doc_matches_source_for_kept_dependencies():
    doc = DOC.read_text(encoding="utf-8")
    source = TREE_SRC.read_text(encoding="utf-8")
    assert validate_boundary_doc(doc, source) == []


def test_boundary_doc_validator_counterproof():
    doc = DOC.read_text(encoding="utf-8")
    source = TREE_SRC.read_text(encoding="utf-8")
    assert validate_boundary_doc(doc, source) == []
    # 反证：夹具删掉文档里一条（ctypes 行）→ 校验函数必须判红
    lines = _boundary_section(doc).splitlines()
    broken_lines = [ln for ln in lines if "`ctypes`" not in ln and "stdlib/进程树.light:7" not in ln]
    broken = doc.replace(_boundary_section(doc), "\n".join(broken_lines))
    errs = validate_boundary_doc(broken, source)
    assert errs and any("ctypes" in e for e in errs), errs
    # 再反证：删掉 codecs 条目 → 同样判红
    lines2 = _boundary_section(doc).splitlines()
    broken_lines2 = [ln for ln in lines2 if "`codecs`" not in ln and "stdlib/进程树.light:6" not in ln]
    broken2 = doc.replace(_boundary_section(doc), "\n".join(broken_lines2))
    errs2 = validate_boundary_doc(broken2, source)
    assert errs2 and any("codecs" in e for e in errs2), errs2


def test_guard_remaining_list_matches_boundary_doc():
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--entry", str(TREE_SRC), "--root", str(REPO), "--json"],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    data = json.loads(proc.stdout)
    deps = {d["module"]: d for d in data["python_dependencies"]}
    assert set(deps) == {"codecs", "ctypes"}, deps
    source = TREE_SRC.read_text(encoding="utf-8")
    for mod in ("codecs", "ctypes"):
        assert deps[mod]["points"] == 1
        assert deps[mod]["references"][0]["line"] == _import_line(source, mod)
    doc = DOC.read_text(encoding="utf-8")
    assert validate_boundary_doc(doc, source) == []
