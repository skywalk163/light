#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2A/2B/2C/2F 共用的小样本对拍用例与执行辅助。

语义基线统一为现行 `src` 转译后端；X 原生路径为 `--backend llvm-typed`（等价
`native`，见 ADR-0E D7）。任何 X 与 src 输出/退出码分叉都视为红。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CASES: list[dict] = [
    {
        "id": "hello",
        "title": "hello 最小闭环",
        "lib": "core",
        "source": '印("你好，世界")\n',
        "expected_rc": 0,
        "expected_stdout": "你好，世界\n",
    },
    {
        "id": "strings_unicode",
        "title": "字符串 UTF-8 拼接与比较",
        "lib": "字符串",
        "source": (
            '打印("你好，" + "世界")\n'
            '打印("abc" + "def")\n'
            '打印("你好" == "你好")\n'
        ),
        "expected_rc": 0,
        "expected_stdout": "你好，世界\nabcdef\n真\n",
    },
    {
        "id": "math_numeric",
        "title": "整数/浮点基础数学",
        "lib": "数学",
        "source": (
            "打印(1 + 2 * 3)\n"
            "打印(7 % 4)\n"
            "打印(7 / 2)\n"
            "打印((1 + 2) * 3 - 4)\n"
        ),
        "expected_rc": 0,
        "expected_stdout": "7\n3\n3.5\n5\n",
    },
    {
        "id": "json_roundtrip",
        "title": "JSON 解析与序列化（Unicode 保留）",
        "lib": "JSON",
        "source": (
            "从 JSON 导入 解析JSON, 序列化JSON\n"
            '设 文本 为 "{\\"名字\\": \\"世界\\", \\"数\\": 42, \\"列\\": [1, 2]}"\n'
            "设 值 为 解析JSON(文本)\n"
            '打印(值["名字"])\n'
            '打印(值["数"])\n'
            "打印(序列化JSON(值))\n"
        ),
        "expected_rc": 0,
        "expected_stdout": '世界\n42\n{"名字": "世界", "数": 42, "列": [1, 2]}\n',
    },
]

NEGATIVE_CASES: list[dict] = [
    {
        "id": "json_invalid",
        "title": "JSON 非法输入负例",
        "lib": "JSON",
        "source": (
            "从 JSON 导入 解析JSON\n"
            '打印(解析JSON("{非法"))\n'
        ),
        "expected_nonzero": True,
        "error_marker": "JSON 解析失败",
    },
]


def case_by_id(case_id: str) -> dict:
    for c in CASES + NEGATIVE_CASES:
        if c["id"] == case_id:
            return c
    raise KeyError(f"未找到对拍用例: {case_id}")


def materialize_cases(workdir: str | Path, cases: list[dict] | None = None) -> dict[str, Path]:
    d = Path(workdir)
    d.mkdir(parents=True, exist_ok=True)
    paths = {}
    for c in cases if cases is not None else CASES + NEGATIVE_CASES:
        p = d / f"{c['id']}.light"
        p.write_text(c["source"], encoding="utf-8", newline="\n")
        paths[c["id"]] = p
    return paths


def run_case(repo: str | Path, backend: str, case: dict, workdir: str | Path,
             timeout: int = 300) -> dict:
    """用指定后端执行用例；返回 rc/stdout/stderr（stdout 规范化为 LF）。"""
    repo = Path(repo).resolve()
    paths = materialize_cases(workdir, [case])
    src_path = paths[case["id"]]
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    cmd = [sys.executable, str(repo / "cli" / "light.py"), "run",
           "--backend", backend, str(src_path)]
    r = subprocess.run(cmd, cwd=str(repo), env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return {
        "case": case["id"],
        "backend": backend,
        "cmd": cmd,
        "rc": r.returncode,
        "stdout": (r.stdout or "").replace("\r\n", "\n"),
        "stderr": (r.stderr or "").replace("\r\n", "\n"),
    }


def assert_case_matches_src(repo: str | Path, backend: str, case: dict,
                            workdir: str | Path, timeout: int = 300) -> dict:
    """执行 X 路径并与 src 基线逐字段对拍；分叉抛 AssertionError。"""
    src = run_case(repo, "src", case, workdir, timeout=timeout)
    x = run_case(repo, backend, case, workdir, timeout=timeout)
    if "expected_nonzero" in case and case["expected_nonzero"]:
        marker = case.get("error_marker", "")
        assert src["rc"] != 0, f"src 用例 {case['id']} 应非 0 退出: {src}"
        assert x["rc"] != 0, f"{backend} 用例 {case['id']} 应非 0 退出: {x}"
        if marker:
            assert marker in src["stderr"] or marker in src["stdout"]
            assert marker in x["stderr"] or marker in x["stdout"]
        return {"src": src, "x": x}
    assert src["rc"] == case["expected_rc"], f"src rc 不符: {src}"
    assert x["rc"] == case["expected_rc"], f"{backend} rc 不符: {x}"
    assert src["stdout"] == case["expected_stdout"], f"src stdout 不符: {src}"
    assert x["stdout"] == src["stdout"], (
        f"X({backend}) 与 src 分叉: case={case['id']} src={src['stdout']!r} "
        f"x={x['stdout']!r}")
    return {"src": src, "x": x}
