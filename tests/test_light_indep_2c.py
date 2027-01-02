#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2C（T-1856）测试：最小可用集（文件 IO、字符串、基础数学、JSON）双后端对拍与依赖守卫。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

# 每库 3-5 个代表性 sampling 用例：{p} 替换为临时文件路径；negative_tail 用于非法输入负例
# （程序在正例输出后触发出错，要求双后端均非 0 退出且此前 stdout 一致）。
JSON_PRETTY_EXPECTED = (
    '{\n'
    '  "名字": "世界",\n'
    '  "数": 42,\n'
    '  "列": [\n'
    '    1,\n'
    '    2\n'
    '  ]\n'
    '}\n'
)

LIBRARIES = {
    "文件系统": {
        "classification": "门面",
        "imports": "从 文件系统 导入 写入文件, 读取文件, 追加文件, 文件存在",
        "cases": [
            {
                "id": "write_read_unicode",
                "source": '写入文件(p, "你好\\n世界")\n打印(读取文件(p))',
                "expected": "你好\n世界\n",
            },
            {
                "id": "exists_true_false",
                "source": '打印(文件存在(p))\n打印(文件存在(p + ".不存在"))',
                "expected": "真\n假\n",
            },
            {
                "id": "append_unicode",
                "source": '追加文件(p, "！")\n打印(读取文件(p))',
                "expected": "你好\n世界！\n",
            },
            {
                "id": "overwrite",
                "source": '写入文件(p, "覆盖")\n打印(读取文件(p))',
                "expected": "覆盖\n",
            },
        ],
        "negative_tail": '打印("前")\n读取文件(p + ".不存在")',
        "negative_stdout": "前\n",
    },
    "文件流": {
        "classification": "纯光明",
        "imports": "从 文件流 导入 写文本, 追加文本, 行列表",
        "cases": [
            {
                "id": "write_append_lines",
                "source": '写文本(p, "第一行\\n你好\\n")\n追加文本(p, "最后\\n")\n设 行 为 行列表(p)',
                "expected": "",
            },
            {
                "id": "count_lines",
                "source": "打印(长度(行))",
                "expected": "3\n",
            },
            {
                "id": "unicode_line_compare",
                "source": '打印(行[1] == "你好\\n")',
                "expected": "真\n",
            },
            {
                "id": "trailing_line",
                "source": '打印(行[2] == "最后\\n")',
                "expected": "真\n",
            },
        ],
        "negative_tail": '打印("前")\n设 缺 为 行列表(p + ".不存在")\n打印(缺)',
        "negative_stdout": "前\n",
    },
    "字符串处理": {
        "classification": "纯光明",
        "imports": (
            "从 字符串处理 导入 长度, 大写, 小写, 去除空格, 截取, 替换, 分割, 反转, "
            "计数, 是否数字, 是否字母, 是否空白, 字符转ASCII, ASCII转字符"
        ),
        "cases": [
            {
                "id": "unicode_case_length",
                "source": (
                    '打印(长度("你好abc"))\n'
                    '打印(大写("Hello 你好"))\n'
                    '打印(小写("Hello 你好"))'
                ),
                "expected": "5\nHELLO 你好\nhello 你好\n",
            },
            {
                "id": "trim_and_slice",
                "source": (
                    '打印(去除空格("  你好 世界  "))\n'
                    '打印(截取("你好，世界", 2, 5))'
                ),
                "expected": "你好 世界\n，世界\n",
            },
            {
                "id": "split_replace",
                "source": (
                    '打印(替换("你好 世界 你好", "你好", "光明"))\n'
                    '打印(分割("甲,乙,丙", ","))\n'
                    '打印(反转("你好ab"))\n'
                    '打印(计数("你好 世界 你好", "你好"))'
                ),
                "expected": "光明 世界 光明\n['甲', '乙', '丙']\nba好你\n2\n",
            },
            {
                "id": "invalid_digit_and_ascii",
                "source": (
                    '打印(是否数字("12a"))\n'
                    '打印(是否字母("abc"))\n'
                    '打印(是否空白(" \\t"))\n'
                    '打印(字符转ASCII("A"))\n'
                    '打印(ASCII转字符(20320))'
                ),
                "expected": "假\n真\n真\n65\n你\n",
            },
        ],
        "negative_tail": None,
    },
    "字符串工具": {
        "classification": "纯光明",
        "imports": "从 字符串工具 导入 转大写, 反转字符串, 包含子串, 去除首尾空白, 验证数字",
        "cases": [
            {
                "id": "upper_unicode",
                "source": '打印(转大写("Hello 你好"))',
                "expected": "HELLO 你好\n",
            },
            {
                "id": "reverse_unicode",
                "source": '打印(反转字符串("你好ab"))',
                "expected": "ba好你\n",
            },
            {
                "id": "contains_unicode",
                "source": '打印(包含子串("你好世界", "世界"))',
                "expected": "真\n",
            },
            {
                "id": "trim_and_invalid_digit",
                "source": '打印(去除首尾空白("  你好  "))\n打印(验证数字("abc"))',
                "expected": "你好\n假\n",
            },
        ],
        "negative_tail": None,
    },
    "数学": {
        "classification": "门面",
        "imports": "从 数学 导入 四舍五入, 平方根, 绝对值, 幂, 最大值, 向下取整, 是素数",
        "cases": [
            {
                "id": "round_float",
                "source": "打印(四舍五入(3.14159, 2))\n打印(四舍五入(3.6))",
                "expected": "3.14\n4\n",
            },
            {
                "id": "sqrt_predicates",
                "source": "打印(平方根(16) == 4)\n打印(平方根(2) > 1.4)",
                "expected": "真\n真\n",
            },
            {
                "id": "integer_ops",
                "source": (
                    "打印(绝对值(-5))\n"
                    "打印(幂(2, 10))\n"
                    "打印(最大值(3, 9))\n"
                    "打印(向下取整(3.9))"
                ),
                "expected": "5\n1024\n9\n3\n",
            },
            {
                "id": "prime_invalid_domain",
                "source": "打印(是素数(17))\n打印(是素数(18))",
                "expected": "真\n假\n",
            },
        ],
        "negative_tail": None,
    },
    "JSON": {
        "classification": "门面",
        "imports": "从 JSON 导入 解析JSON, 序列化JSON",
        "cases": [
            {
                "id": "parse_unicode_fields",
                "source": (
                    '设 v 为 解析JSON("{\\"名字\\": \\"世界\\", \\"数\\": 42, \\"列\\": [1, 2]}")\n'
                    '打印(v["名字"])\n'
                    '打印(v["数"])'
                ),
                "expected": "世界\n42\n",
            },
            {
                "id": "serialize_compact",
                "source": "打印(序列化JSON(v))",
                "expected": '{"名字": "世界", "数": 42, "列": [1, 2]}\n',
            },
            {
                "id": "serialize_pretty_indent",
                "source": "打印(序列化JSON(v, 2))",
                "expected": JSON_PRETTY_EXPECTED,
            },
            {
                "id": "unicode_escape_parse",
                "source": '打印(解析JSON("\\"\\\\u4f60\\\\u597d\\""))',
                "expected": "你好\n",
            },
        ],
        "negative_tail": '打印("前")\n设 坏 为 解析JSON("{坏")\n打印(坏)',
        "negative_stdout": "前\n",
    },
    "JSON核心": {
        "classification": "纯光明",
        "imports": "从 JSON核心 导入 解析, 序列化, 序列化缩进",
        "cases": [
            {
                "id": "parse_unicode_fields",
                "source": (
                    '设 v 为 解析("{\\"名字\\": \\"世界\\", \\"数\\": 42, \\"列\\": [1, 2]}")\n'
                    '打印(v["名字"])'
                ),
                "expected": "世界\n",
            },
            {
                "id": "serialize_compact",
                "source": "打印(序列化(v))",
                "expected": '{"名字": "世界", "数": 42, "列": [1, 2]}\n',
            },
            {
                "id": "serialize_indent",
                "source": "打印(序列化缩进(v, 2))",
                "expected": JSON_PRETTY_EXPECTED,
            },
            {
                "id": "unicode_escape_parse",
                "source": '打印(解析("\\"\\\\u4f60\\\\u597d\\""))',
                "expected": "你好\n",
            },
        ],
        "negative_tail": '打印("前")\n设 坏 为 解析("[1,]")\n打印(坏)',
        "negative_stdout": "前\n",
    },
    "JSON编解码": {
        "classification": "门面",
        "imports": "从 JSON编解码 导入 编码, 解码",
        "cases": [
            {
                "id": "decode_unicode_fields",
                "source": (
                    '设 v 为 解码("{\\"名字\\": \\"世界\\", \\"数\\": 42, \\"列\\": [1, 2]}")\n'
                    '打印(v["名字"])'
                ),
                "expected": "世界\n",
            },
            {
                "id": "encode_object_unicode",
                "source": "打印(编码(v))",
                "expected": '{"名字": "世界", "数": 42, "列": [1, 2]}\n',
            },
            {
                "id": "roundtrip_unicode_string",
                "source": '设 s 为 解码("\\"你好\\"")\n打印(编码(s))',
                "expected": '"你好"\n',
            },
            {
                "id": "numbers_bool_null",
                "source": '设 数 为 解码("[1, 2.5, true, null]")\n打印(编码(数))',
                "expected": "[1, 2.5, true, null]\n",
            },
        ],
        "negative_tail": '打印("前")\n设 坏 为 解码("{坏")\n打印(坏)',
        "negative_stdout": "前\n",
    },
}


def _norm(s: str) -> str:
    return s.replace("\r\n", "\n")


def _quote(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _run_file(source_file: Path, backend: str):
    return subprocess.run(
        [sys.executable, str(REPO / "cli" / "light.py"),
         "run", "--backend", backend, str(source_file)],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=600,
    )


def _build_program(library: str, tmp_path: Path, tag: str = "正例"):
    spec = LIBRARIES[library]
    p = (tmp_path / f"{tag}_{library}.txt").as_posix()
    parts = [spec["imports"], f'设 p 为 "{_quote(p)}"']
    expected = ""
    for case in spec["cases"]:
        parts.append(case["source"])
        expected += case["expected"]
    neg = spec.get("negative_tail")
    if neg:
        parts.append(neg)
    source = "\n".join(parts) + "\n"
    src_file = tmp_path / f"t2c_{library}.light"
    src_file.write_text(source, encoding="utf-8", newline="\n")
    return src_file, expected, neg is not None


@pytest.mark.parametrize("library", list(LIBRARIES.keys()))
def test_minimal_set_matches_src_on_x(library, tmp_path):
    src_file, expected_positive, has_negative = _build_program(library, tmp_path)
    spec = LIBRARIES[library]
    expected_stdout = expected_positive + (spec.get("negative_stdout") or "" if has_negative else "")
    r_src = _run_file(src_file, "src")
    r_x = _run_file(src_file, "llvm-typed")
    assert _norm(r_src.stdout) == expected_stdout, (
        f"{library} src stdout mismatch:\n{r_src.stdout}\nstderr:\n{r_src.stderr}")
    assert _norm(r_x.stdout) == _norm(r_src.stdout), (
        f"{library} X 与 src 输出不一致:\nX={r_x.stdout!r}\nsrc={r_src.stdout!r}\n"
        f"X stderr:\n{r_x.stderr}")
    if has_negative:
        assert r_src.returncode != 0, r_src.stderr
        assert r_x.returncode != 0, f"X 未对非法输入报错: {r_x.stdout}"
        assert _norm(r_x.stdout) == expected_stdout
        assert r_x.stderr.strip()
    else:
        assert r_src.returncode == 0, r_src.stderr
        assert r_x.returncode == 0, r_x.stderr


@pytest.mark.parametrize("library", list(LIBRARIES.keys()))
def test_native_dep_guard_zero_unregistered_python_deps(library, tmp_path):
    src_file, _, _ = _build_program(library, tmp_path, tag="guard")
    r = subprocess.run(
        [sys.executable, str(REPO / "tools" / "ci" / "native_dep_guard.py"),
         "--entry", str(src_file), "--root", str(REPO), "--json"],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, f"{library} guard rc={r.returncode}\n{r.stdout}\n{r.stderr}"
    data = json.loads(r.stdout)
    assert data["schema"] == "light.native_dep_guard/v1"
    assert data["ok"] is True
    assert data.get("unresolved") in ([], None)
    bad = [d for d in data.get("python_dependencies", []) if not d.get("allowed")]
    assert bad == [], f"{library} 存在未登记 Python 依赖: {bad}"
    assert data["closure_light_count"] >= 1


def test_classification_table_has_no_python_dependent_module():
    valid = {"纯光明", "门面", "依赖 Python"}
    for name, spec in LIBRARIES.items():
        assert spec["classification"] in valid
        assert spec["classification"] != "依赖 Python", f"{name} 最小集不得依赖 Python"
        assert 3 <= len(spec["cases"]) <= 5, f"{name} sampling 数量应为 3-5"
    # 文档与实现同步标注
    adr = (REPO / "docs" / "独立化" / "ADR-2C-最小可用集.md").read_text(encoding="utf-8")
    for name in LIBRARIES:
        assert name in adr, f"ADR-2C 缺少模块 {name} 的边界标注"


def test_string_processing_light_is_real_implementation_not_decl_shell():
    text = (REPO / "stdlib" / "字符串处理.light").read_text(encoding="utf-8")
    assert "段落 大写(" in text and "段落 长度(" in text and "段落 截取(" in text
    assert "导入 Python" not in text and "_light_builtin" not in text
    assert "导入 Python" not in text


def test_clean_machine_cross_library_minimal_example(tmp_path):
    p = (tmp_path / "最小示例_io.txt").as_posix()
    source = (
        "从 文件系统 导入 写入文件, 读取文件\n"
        "从 字符串处理 导入 大写, 长度\n"
        "从 数学 导入 四舍五入\n"
        "从 JSON 导入 解析JSON, 序列化JSON\n"
        f'设 p 为 "{_quote(p)}"\n'
        '写入文件(p, "你好")\n'
        "打印(读取文件(p))\n"
        '打印(大写("abc"))\n'
        '打印(长度("你好"))\n'
        "打印(四舍五入(3.14159, 2))\n"
        '设 v 为 解析JSON("{\\"名字\\": \\"世界\\"}")\n'
        "打印(序列化JSON(v))\n"
    )
    src_file = tmp_path / "t2c_cross_min.light"
    src_file.write_text(source, encoding="utf-8", newline="\n")
    expected = '你好\nABC\n2\n3.14\n{"名字": "世界"}\n'
    r_src = _run_file(src_file, "src")
    r_x = _run_file(src_file, "llvm-typed")
    assert r_src.returncode == 0, r_src.stderr
    assert r_x.returncode == 0, r_x.stderr
    assert _norm(r_src.stdout) == expected
    assert _norm(r_x.stdout) == expected
    # 同一示例闭包 0 未登记 Python 依赖
    g = subprocess.run(
        [sys.executable, str(REPO / "tools" / "ci" / "native_dep_guard.py"),
         "--entry", str(src_file), "--root", str(REPO), "--json"],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )
    assert g.returncode == 0, g.stdout + g.stderr
    data = json.loads(g.stdout)
    assert data["ok"] is True
    assert [d for d in data.get("python_dependencies", []) if not d.get("allowed")] == []
