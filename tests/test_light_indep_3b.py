#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-3B（T-1861）测试：JSON/JSON核心/JSON编解码/JSONL 原生腿完整语义与 src 全量对拍。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import native_runner as nr  # noqa: E402

PROGRAM_TEMPLATE = r'''
从 JSON 导入 解析JSON 序列化JSON 美化JSON 读取JSON文件 写入JSON文件 验证JSON JSON转字典 JSON转列表 JSON合并 JSON设置值 JSON查找
从 JSON核心 导入 解析 序列化 序列化缩进 扁平化
从 JSON编解码 导入 编码 解码 JSON解码器
从 JSONL 导入 读JSONL文件 逐行读JSONL 写JSONL文件 解析JSONL 序列化JSONL

# --- 基础解析/嵌套/Unicode/转义 ---
设 文本 为 "{\"名\":\"世界\",\"emoji\":\"\\ud83d\\ude00\",\"esc\":\"a\\\"b\\\\c\\n\\t\",\"num\":1234567890123,\"float\":0.1,\"neg\":-2.5e-3,\"arr\":[1,true,false,null,{\"嵌套\":[1,2,3]}]}"
设 值 为 解析(文本)
打印(值["名"])
打印(值["emoji"])
打印(值["esc"])
打印(值["num"])
打印(值["float"])
打印(值["neg"])
打印(长度(值["arr"]))
打印(值["arr"][3] == 空)
打印(值["arr"][4]["嵌套"][2])

# --- 序列化/数字精度/缩进 ---
打印(序列化(值, 0))
打印(序列化缩进(值, 2))
打印(序列化(解析("[1,2,3]"), 0))
打印(解析("[true,false,null]"))
打印(验证JSON("{\"a\":1}"))
打印(验证JSON("{\"a\":}"))
打印(序列化(解析("0.123456789012345"), 0))
打印(序列化(解析("123456789012345.0"), 0))
打印(序列化(解析("1e-7"), 0))
打印(序列化(解析("1.2345678901234567e2"), 0))
打印(序列化(解析("9007199254740993"), 0))
打印(序列化(解析("[1.0, 2.40, -0.0, 1e20]"), 0))
打印(解析JSON("[1, 2.5, \"中文\", true, false, null]"))
打印(序列化JSON({"k": 100.0}))
打印(美化JSON({"a": [1, 2]}))
打印(解析("\"\\u4e16\\u754c\""))
打印(解析("\"\\ud83d\\ude00\""))

# --- JSON门面工具 ---
打印(JSON转字典("{\"a\":1}")["a"])
打印(JSON转列表("[1,2]")[1])
设 合 为 JSON合并({"a":1,"b":2},{"b":3,"c":4})
打印(合["a"])
打印(合["b"])
打印(合["c"])
设 设后 为 JSON设置值({"a":{"b":1}},"a.b",9)
打印(设后["a"]["b"])
打印(JSON查找({"a":{"b":2}},"a.b"))
打印(扁平化({"a":{"b":1},"c":2}))

# --- JSON编解码 ---
打印(编码({"a": [1, "中文", 空]}))
设 解 为 解码("{\"x\":[1,2]}")
打印(解["x"][0])
设 解码器 为 新建 JSON解码器("[true, null]")
打印(解码器.解析())

# --- JSON 文件读写 ---
写入JSON文件("__FILE1__", {"名": "中文", "数": 1.5, "数组": [1, 2]})
设 读回 为 读取JSON文件("__FILE1__")
打印(读回["名"])
打印(读回["数"])
打印(读回["数组"][1])
写入JSON文件("__FILE2__", {"a": 1}, 真)
打印(读取JSON文件("__FILE2__")["a"])

# --- JSONL ---
设 行 为 解析JSONL("{\"a\":1}\n\nbad line\n{\"b\":\"中文\"}\n")
打印(长度(行))
打印(行[0]["a"])
打印(行[1]["坏"])
打印(行[2]["b"])
打印(序列化JSONL([{"a":1},{"b":"中文"}]))
写JSONL文件("__FILE3__", [{"a":1},{"b":"中文"},[1,2]])
设 读 为 读JSONL文件("__FILE3__")
打印(长度(读))
打印(读[1]["b"])
打印(读[2][1])
设 逐 为 逐行读JSONL("__FILE3__")
打印(长度(逐))
打印(逐[1]["b"])

# --- 非法输入必须响亮报错，不得静默接受 ---
尝试:
  打印(解析("{\"a\":}"))
  打印("bad-json-accepted")
捕获 异常 e:
  打印("bad-json-caught")
尝试:
  打印(解析("01"))
  打印("leading-zero-accepted")
捕获 异常 e:
  打印("leading-zero-caught")
尝试:
  打印(解析("{\"a\":1} extra"))
  打印("trailing-accepted")
捕获 异常 e:
  打印("trailing-caught")
尝试:
  打印(解析("\"bad\\xescape\""))
  打印("escape-accepted")
捕获 异常 e:
  打印("escape-caught")
尝试:
  打印(解析("\"unterminated"))
  打印("unterminated-accepted")
捕获 异常 e:
  打印("unterminated-caught")
尝试:
  打印(解析("\"line\nbreak\""))
  打印("control-accepted")
捕获 异常 e:
  打印("control-caught")
尝试:
  打印(解析("\"\\ud83d\""))
  打印("lone-surrogate-accepted")
捕获 异常 e:
  打印("lone-surrogate-caught")
尝试:
  打印(解析("\"\\u12g4\""))
  打印("bad-hex-accepted")
捕获 异常 e:
  打印("bad-hex-caught")
尝试:
  打印(解析("1e"))
  打印("bad-exp-accepted")
捕获 异常 e:
  打印("bad-exp-caught")
尝试:
  打印(解析("-"))
  打印("lone-minus-accepted")
捕获 异常 e:
  打印("lone-minus-caught")
尝试:
  打印(解析("1.2.3"))
  打印("double-dot-accepted")
捕获 异常 e:
  打印("double-dot-caught")
尝试:
  打印(解析("[1,]"))
  打印("trailing-comma-accepted")
捕获 异常 e:
  打印("trailing-comma-caught")
'''

EXPECTED = [
    "世界",
    "😀",
    'a"b\\c',
    "\t",
    "1234567890123",
    "0.1",
    "-0.0025",
    "5",
    "真",
    "3",
    '{"名": "世界", "emoji": "😀", "esc": "a\\"b\\\\c\\n\\t", "num": 1234567890123, "float": 0.1, "neg": -0.0025, "arr": [1, true, false, null, {"嵌套": [1, 2, 3]}]}',
    "{",
    '  "名": "世界",',
    '  "emoji": "😀",',
    '  "esc": "a\\"b\\\\c\\n\\t",',
    '  "num": 1234567890123,',
    '  "float": 0.1,',
    '  "neg": -0.0025,',
    '  "arr": [',
    "    1,",
    "    true,",
    "    false,",
    "    null,",
    "    {",
    '      "嵌套": [',
    "        1,",
    "        2,",
    "        3",
    "      ]",
    "    }",
    "  ]",
    "}",
    "[1, 2, 3]",
    "[true, false, 空]",
    "真",
    "假",
    "0.123456789012345",
    "123456789012345.0",
    "1e-07",
    "123.45678901234567",
    "9007199254740993",
    "[1.0, 2.4, -0.0, 1e+20]",
    "[1, 2.5, '中文', true, false, 空]",
    '{"k": 100.0}',
    "{",
    '  "a": [',
    "    1,",
    "    2",
    "  ]",
    "}",
    "世界",
    "😀",
    "1",
    "2",
    "1",
    "3",
    "4",
    "9",
    "[]",
    "{'a.b': 1, 'c': 2}",
    '{"a": [1, "中文", null]}',
    "1",
    "[true, 空]",
    "中文",
    "1.5",
    "2",
    "1",
    "3",
    "1",
    "真",
    "中文",
    '{"a": 1}',
    '{"b": "中文"}',
    "3",
    "中文",
    "2",
    "3",
    "中文",
    "bad-json-caught",
    "leading-zero-caught",
    "trailing-caught",
    "escape-caught",
    "unterminated-caught",
    "control-caught",
    "lone-surrogate-caught",
    "bad-hex-caught",
    "bad-exp-caught",
    "lone-minus-caught",
    "double-dot-caught",
    "trailing-comma-caught",
]


def _write_program(tmp_path: Path) -> Path:
    code = (PROGRAM_TEMPLATE
            .replace("__FILE1__", str(tmp_path / "a.json"))
            .replace("__FILE2__", str(tmp_path / "b.json"))
            .replace("__FILE3__", str(tmp_path / "c.jsonl")))
    p = tmp_path / "probe_json_all.light"
    p.write_text(code, encoding="utf-8", newline="\n")
    return p


def test_json_src_native_parity(tmp_path):
    prog = _write_program(tmp_path)
    r = nr.run_native_file(str(prog), stdlib_dir="stdlib", timeout=240)
    assert r["rc"] == 0, r.get("stderr", "")
    native_lines = r["stdout"].splitlines()
    p = subprocess.run(
        [sys.executable, "cli/light.py", "run", "--backend", "src", str(prog)],
        cwd=str(REPO), capture_output=True, text=True, timeout=180,
    )
    assert p.returncode == 0, p.stderr
    src_lines = p.stdout.splitlines()
    assert native_lines == src_lines, "原生与 src 输出不一致"
    assert src_lines == EXPECTED, "输出与预期不符"


def test_json_static_boundaries():
    for name in ("JSON.light", "JSON核心.light", "JSON编解码.light", "JSONL.light"):
        text = (REPO / "stdlib" / name).read_text(encoding="utf-8")
        head = "\n".join(text.splitlines()[:2])
        assert "纯光明实现" in head, name
        code = "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
        assert "import json" not in code and "import sys" not in code, name
        assert "open(" not in code, name
        assert "json.loads" not in code and "json.dumps" not in code, name
        assert "导入 json" not in code and "导入 sys" not in code, name
    core = (REPO / "stdlib" / "JSON核心.light").read_text(encoding="utf-8")
    assert "解析Unicode" in core and "解析十六进制四位" in core
    assert "规范化浮点" in core and "指数超出范围" in core
    assert "尾部多余内容" in core
    jl = (REPO / "stdlib" / "JSONL.light").read_text(encoding="utf-8")
    jl_code = "\n".join(ln.split("#", 1)[0] for ln in jl.splitlines())
    assert "读取文件" in jl_code and "写入文件" in jl_code
    assert all(not ln.strip().startswith("生成") for ln in jl_code.splitlines())
    assert "坏" in jl_code
