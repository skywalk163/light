#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-3E3（T-1866）测试：哈希/Base64/Base16/Base32/UUID 原生可用路径 + 标准向量 + 负例与边界。"""

from __future__ import annotations

import hashlib
import base64
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import native_runner as nr  # noqa: E402

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

POSITIVE = '''从 哈希 导入 MD5 SHA1 SHA256 SHA512 Base64编码 Base64解码 Base64URL编码 Base64URL解码
从 Base64 导入 Base16编码 Base16解码 Base32编码 Base32解码 Base64验证
从 uuid工具 导入 生成UUID4 验证UUID 解析UUID
从 加密 导入 MD5 SHA256 哈希
打印(MD5("abc"))
打印(SHA1("abc"))
打印(SHA256("abc"))
打印(SHA512("abc"))
打印(Base64编码("hello 世界"))
打印(Base64解码("aGVsbG8g5LiW55WM"))
打印(Base64URL编码("a?b>c"))
打印(Base64URL解码("YT9iPmM"))
打印(Base16编码("abc"))
打印(Base16解码("616263"))
打印(Base32编码("abc"))
打印(Base32解码("MFRGG==="))
打印(Base64验证("YWJj"))
打印(Base64验证("!!!="))
打印(验证UUID("550e8400-e29b-41d4-a716-446655440000"))
打印(验证UUID("not-a-uuid"))
设 解 为 解析UUID("550e8400-e29b-41d4-a716-446655440000")
打印(字典获取(解, "版本", -1))
打印(生成UUID4())
'''

NEGATIVE = '''从 Base64 导入 Base64解码 Base16解码 Base32解码
尝试:
  打印(Base64解码("!!!="))
捕获 异常 e:
  打印("base64:", e)
尝试:
  打印(Base64解码("abc"))
捕获 异常 e:
  打印("base64_len:", e)
尝试:
  打印(Base16解码("0G"))
捕获 异常 e:
  打印("base16:", e)
尝试:
  打印(Base32解码("!!!!"))
捕获 异常 e:
  打印("base32:", e)
'''


def _run_src(source: str, tmp_path: Path) -> subprocess.CompletedProcess:
    p = tmp_path / "case.light"
    p.write_text(source, encoding="utf-8", newline="\n")
    return subprocess.run(
        [sys.executable, str(REPO / "cli" / "light.py"), "run", "--backend", "src", str(p)],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180)


def _run_native(source: str, tmp_path: Path) -> dict:
    p = tmp_path / "case.light"
    p.write_text(source, encoding="utf-8", newline="\n")
    res = nr.run_native_file(p, stdlib_dir=str(REPO / "stdlib"), timeout=180)
    return res


def test_positive_vectors_native_match_src_and_stdlib(tmp_path):
    r_src = _run_src(POSITIVE, tmp_path)
    assert r_src.returncode == 0, r_src.stderr
    r_nat = _run_native(POSITIVE, tmp_path)
    assert r_nat["rc"] == 0, r_nat["stderr"]
    out_src = r_src.stdout.replace("\r\n", "\n")
    out_nat = r_nat["stdout"]
    lines_src = out_src.splitlines()
    lines_nat = out_nat.splitlines()
    assert len(lines_src) == 18 and len(lines_nat) == 18
    # UUID4 每次随机：格式一致（v4 变体）但不要求逐字符相等
    assert UUID_RE.match(lines_src[-1]), lines_src[-1]
    assert UUID_RE.match(lines_nat[-1]), lines_nat[-1]
    assert lines_src[:-1] == lines_nat[:-1], (lines_src[:-1], lines_nat[:-1])
    expected = [
        hashlib.md5(b"abc").hexdigest(),
        hashlib.sha1(b"abc").hexdigest(),
        hashlib.sha256(b"abc").hexdigest(),
        hashlib.sha512(b"abc").hexdigest(),
        base64.b64encode("hello 世界".encode("utf-8")).decode(),
        "hello 世界",
        "YT9iPmM",  # 哈希.Base64URL 编码去尾填充（与 哈希.light 既有语义一致）
        "a?b>c",
        "616263",
        "abc",
        "MFRGG===",
        "abc",
        "真",
        "假",
        "真",
        "假",
        "4",
        None,
    ]
    for i, exp in enumerate(expected[:-1]):
        assert lines_nat[i] == exp, (i, lines_nat[i], exp)


def test_negative_and_unsupported_errors_are_loud_on_both_backends(tmp_path):
    r_src = _run_src(NEGATIVE, tmp_path)
    r_nat = _run_native(NEGATIVE, tmp_path)
    out_src = r_src.stdout.replace("\r\n", "\n")
    out_nat = r_nat["stdout"]
    # 两条腿都应正常跑完并逐项捕获到异常（抛出即响亮失败，不静默返回错误值）；
    # 注：原生 runtime 当前捕获到的异常对象打印为「异常 对象」且不携带 message，
    # 属 runtime 既有边界（见 ADR-3E3 未验证/边界节）；src 腿打印完整中文消息。
    assert r_src.returncode == 0 and r_nat["rc"] == 0, (r_src.stderr, r_nat["stderr"])
    lines_src = out_src.splitlines()
    lines_nat = out_nat.splitlines()
    assert len(lines_src) == 4 and len(lines_nat) == 4
    for prefix, keyword in (
        ("base64:", "Base64解码失败"),
        ("base64_len:", "Base64解码失败"),
        ("base16:", "Base16解码失败"),
        ("base32:", "Base32解码失败"),
    ):
        row = next(x for x in lines_src if x.startswith(prefix))
        assert keyword in row, row
        row_n = next(x for x in lines_nat if x.startswith(prefix))
        assert "异常" in row_n, row_n
    b64 = (REPO / "stdlib" / "Base64.light").read_text(encoding="utf-8")
    enc = (REPO / "stdlib" / "加密.light").read_text(encoding="utf-8")
    for kw in ("Base64解码失败", "Base16解码失败", "Base32解码失败"):
        assert kw in b64
    assert "_未支持(" in enc and "AES" in enc
    # 未捕获时原生腿 exit != 0（真正中断执行）
    p = tmp_path / "uncaught.light"
    p.write_text('从 Base64 导入 Base64解码\n打印(Base64解码("!!!="))\n',
                 encoding="utf-8", newline="\n")
    r_un = nr.run_native_file(p, stdlib_dir=str(REPO / "stdlib"), timeout=180)
    assert r_un["rc"] != 0
    assert "未捕获的异常" in r_un["stderr"]


def test_encrypt_module_no_longer_decl0_shell_and_exports_work(tmp_path):
    src = '''从 加密 导入 MD5 SHA256 哈希 计算文件哈希
打印(MD5("hello"))
打印(SHA256("hello"))
打印(哈希("hello", "md5"))
打印(哈希("hello", "sha256"))
'''
    p = tmp_path / "enc.light"
    p.write_text(src, encoding="utf-8", newline="\n")
    r_nat = nr.run_native_file(p, stdlib_dir=str(REPO / "stdlib"), timeout=180)
    assert r_nat["rc"] == 0, r_nat["stderr"]
    assert r_nat["stdout"].splitlines() == [
        hashlib.md5(b"hello").hexdigest(),
        hashlib.sha256(b"hello").hexdigest(),
        hashlib.md5(b"hello").hexdigest(),
        hashlib.sha256(b"hello").hexdigest(),
    ]
    # 文件哈希 + 标准向量
    f = tmp_path / "向量.txt"
    f.write_text("abc", encoding="utf-8", newline="\n")
    src2 = f'从 加密 导入 计算文件哈希\n打印(计算文件哈希("{f}", "sha256"))\n'
    p2 = tmp_path / "enc_file.light"
    p2.write_text(src2, encoding="utf-8", newline="\n")
    r2 = nr.run_native_file(p2, stdlib_dir=str(REPO / "stdlib"), timeout=180)
    assert r2["rc"] == 0, r2["stderr"]
    assert r2["stdout"].strip() == hashlib.sha256(b"abc").hexdigest()

    # 模块源文件不再是 decl 0 空壳
    text = (REPO / "stdlib" / "加密.light").read_text(encoding="utf-8")
    assert "段落 MD5" not in text or "从 哈希 导入 MD5" in text
    assert "段落 哈希(" in text and "未支持" in text


def test_encrypt_unsupported_algorithms_fail_loudly_on_native(tmp_path):
    src = '''从 加密 导入 哈希 AES
尝试:
  打印(哈希("x", "sha224"))
捕获 异常 e:
  打印("algo:", e)
尝试:
  打印(AES())
捕获 异常 e:
  打印("aes:", e)
'''
    p = tmp_path / "enc_un.light"
    p.write_text(src, encoding="utf-8", newline="\n")
    r = nr.run_native_file(p, stdlib_dir=str(REPO / "stdlib"), timeout=180)
    assert r["rc"] == 0, r["stderr"]
    lines = r["stdout"].splitlines()
    assert len(lines) == 2 and all("异常" in x for x in lines), lines
    # 未捕获的边界错误会让原生进程非 0 退出（不静默成功）
    p2 = tmp_path / "enc_un2.light"
    p2.write_text('从 加密 导入 AES\n打印(AES())\n', encoding="utf-8", newline="\n")
    r2 = nr.run_native_file(p2, stdlib_dir=str(REPO / "stdlib"), timeout=180)
    assert r2["rc"] != 0
    assert "未捕获的异常" in r2["stderr"]
