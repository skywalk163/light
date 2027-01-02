#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-3E2（T-1865）测试：纯光明正则引擎实际 pattern 集合/回溯预算/非法与未支持语法/与 src 对拍。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import native_runner as nr  # noqa: E402

PROGRAM = r'''从 re 导入 re_匹配 re_搜索 re_替换 re_编译 re_对象分组 re_忽略大小写 re_多行 re_点号全行 re_花括号 re_完全匹配 re_查找所有 re_分割 re_转义 re_包含
从 正则表达式 导入 验证邮箱 验证数字 验证密码强度
设 合法线名模式 为 "^[A-Za-z0-9_]" 加上 re_花括号(1, 64) 加上 "$"
打印(re_匹配(合法线名模式, "abc_1") != 空)
打印(re_匹配(合法线名模式, "bad-name") != 空)
打印(re_搜索("\\.(?:tgz|tar\\.gz)(?:#.*)?$", "pkg.tar.gz#x", re_忽略大小写()) != 空)
打印(re_搜索("\\.(?:tgz|tar\\.gz)(?:#.*)?$", "pkg.zip", re_忽略大小写()) == 空)
设 组 为 re_对象分组(re_编译("^([a-z]+):", re_忽略大小写()), "HTTPS:rest")
打印(组[0])
打印(re_替换("^git\\+", "git+https://x", "", 1, re_忽略大小写()))
打印(re_替换("^((?:git\\+)?https?://)[^/]*@", "https://user@host/x", "\\1", 0, re_忽略大小写()))
打印(re_搜索("^git(?:\\+[a-z]+)?://|^git@[^:]+:", "git+ssh://a") != 空)
打印(re_搜索("^git(?:\\+[a-z]+)?://|^git@[^:]+:", "git@github.com:org/r.git") != 空)
打印(re_搜索("^git(?:\\+[a-z]+)?://|^git@[^:]+:", "https://example.com") == 空)
打印(re_替换("\\s+", "a  b c", " "))
打印(连接字符串(re_分割(",", "a,b,c"), "|"))
打印(re_转义("a.b*c"))
打印(re_完全匹配("^-?\\d+\\.\\d+$", "-3.14"))
打印(连接字符串(re_查找所有("[0-9]+", "a12b345"), ","))
打印(re_包含("[a-z]", "123abc"))
打印(re_搜索("^b$", "a\nb\nc", re_多行()) != 空)
打印(re_搜索("a.b", "a\nb", re_点号全行()) != 空)
打印(re_搜索("(ab)\\1", "abab") != 空)
打印(re_搜索("(ab)\\1", "abac") == 空)
打印(re_搜索("(a+)+$", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab") == 空)
打印(re_搜索("a+b$", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab") != 空)
打印(验证邮箱("a.b@example.com"))
打印(验证邮箱("bad@"))
打印(验证数字("-123"))
打印(验证密码强度("Abc123!@"))
尝试:
  设 x 为 re_编译("(")
  打印("bad-compiled")
捕获 异常 e:
  打印("bad-caught")
尝试:
  设 y 为 re_编译("[")
  打印("class-compiled")
捕获 异常 e:
  打印("class-caught")
尝试:
  设 z 为 re_编译("*")
  打印("quant-compiled")
捕获 异常 e:
  打印("quant-caught")
尝试:
  设 l 为 re_编译("(?=a)")
  打印("lookahead-compiled")
捕获 异常 e:
  打印("lookahead-caught")
尝试:
  设 b 为 re_编译("\\bword")
  打印("boundary-compiled")
捕获 异常 e:
  打印("boundary-caught")
'''

EXPECTED = [
    "真", "假", "真", "真", "HTTPS", "https://x", "https://host/x",
    "真", "真", "真", "a b c", "a|b|c", r"a\.b\*c", "真", "12,345", "真",
    "真", "真", "真", "真", "真", "真",
    "真", "假", "真", "非常强",
    "bad-caught", "class-caught", "quant-caught", "lookahead-caught", "boundary-caught",
]


def _run_src(tmp_path: Path) -> subprocess.CompletedProcess:
    p = tmp_path / "re_case.light"
    p.write_text(PROGRAM, encoding="utf-8", newline="\n")
    return subprocess.run(
        [sys.executable, str(REPO / "cli" / "light.py"), "run", "--backend", "src", str(p)],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180)


def _run_native(tmp_path: Path) -> dict:
    p = tmp_path / "re_case.light"
    p.write_text(PROGRAM, encoding="utf-8", newline="\n")
    return nr.run_native_file(p, stdlib_dir=str(REPO / "stdlib"), timeout=180)


def test_regex_patterns_native_match_src_and_expected(tmp_path):
    r_src = _run_src(tmp_path)
    assert r_src.returncode == 0, r_src.stderr
    r_nat = _run_native(tmp_path)
    assert r_nat["rc"] == 0, r_nat["stderr"]
    out_src = r_src.stdout.replace("\r\n", "\n").splitlines()
    out_nat = r_nat["stdout"].splitlines()
    assert out_src == EXPECTED, (out_src, EXPECTED)
    assert out_nat == EXPECTED, (out_nat, EXPECTED)
    assert out_src == out_nat


def test_re_source_has_shared_budget_guard_and_no_python_fallback():
    src = (REPO / "stdlib" / "re.light").read_text(encoding="utf-8")
    rmod = (REPO / "stdlib" / "正则表达式.light").read_text(encoding="utf-8")
    assert "预算盒" in src and "20000" in src
    # 不使用 Python re 内建回退
    assert "引 Python" not in src and "引 Python" not in rmod
    assert "import re" not in src and "re.compile" not in src
    assert "能力边界" in src
