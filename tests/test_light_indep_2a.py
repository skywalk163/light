#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2A（T-1854）测试：LRN1 原生执行信封编解码、版本兼容诊断、共用法对拍样本。"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import conformance_cases as cc  # noqa: E402
from src.indep import exec_format as ef  # noqa: E402


def _sample_source(tmp_path: Path) -> Path:
    p = tmp_path / "演示.light"
    p.write_text(
        '从 JSON 导入 解析JSON, 序列化JSON\n'
        '设 文本 为 "{\\"名字\\": \\"世界\\"}"\n'
        '设 值 为 解析JSON(文本)\n'
        '打印(值["名字"])\n'
        '打印("你好，" + "世界")\n',
        encoding="utf-8", newline="\n",
    )
    return p


def test_lrn1_header_magic_version_and_roundtrip(tmp_path):
    src = _sample_source(tmp_path)
    desc = ef.build_manifest_from_source(
        src, target_triple="x86_64-apple-macosx", stdlib_dir="stdlib")
    assert desc["schema"] == "light.indep.native_exec_descriptor/v1"
    assert desc["format_version"] == "1.0"
    assert desc["kind"] == "native-executable"
    assert desc["entry_symbol"] == "_light_main"
    assert desc["semantics"]["execution_kind"].startswith("native-compile-execute")
    assert desc["semantics"]["string_encoding"] == "utf-8"
    for t in ("空", "布尔", "整数", "浮点", "字符串", "列表", "字典", "函数"):
        assert t in desc["semantics"]["value_types"]
    assert desc["native_contract"]["no_implicit_python"] is True
    assert desc["native_contract"]["compile_entry"] == "src.llvm.compiler.compile_light_typed"

    # 模块/导入/内建/常量池/调试行号
    imports = desc["module"]["imports"]
    assert imports and imports[0]["module"] == "JSON"
    assert imports[0]["symbols"] == ["解析JSON", "序列化JSON"]
    assert "打印" in desc["builtins"]
    strings = [c["value"] for c in desc["constants"]["strings"]]
    assert "世界" in strings and "你好，" in strings
    assert any(c["value"] == "世界" and c["utf8_bytes"] == 6
               for c in desc["constants"]["strings"])
    dbg = desc["debug_lines"]
    assert [d["line"] for d in dbg] == list(range(1, len(src.read_text(encoding="utf-8").splitlines()) + 1))
    assert dbg[0]["start_byte"] == 0 and dbg[-1]["end_byte"] == len(src.read_bytes())

    blob = ef.encode_descriptor(desc)
    assert len(blob) > ef.HEADER_SIZE
    magic, major, minor, flags, payload_len, digest = struct.unpack_from("<4sHHII32s", blob, 0)
    assert magic == b"LRN1"
    assert (major, minor) == (1, 0)
    assert flags & ef.FLAG_HAS_NATIVE_PAYLOAD
    assert flags & ef.FLAG_HAS_DEBUG_LINES
    assert payload_len == len(blob) - ef.HEADER_SIZE

    decoded = ef.decode_descriptor(blob)
    env = decoded.pop("_envelope")
    assert env["magic"] == "LRN1"
    assert env["payload_sha256"] == digest.hex()
    assert decoded == desc  # 确定性编码，往返无损

    p = ef.write_descriptor(tmp_path / "demo.lrn", desc)
    assert ef.read_descriptor(p)["module"]["name"] == "演示"
    rep = ef.audit_descriptor(decoded)
    assert rep.ok is True
    assert rep.format_version == "1.0"


def test_incompatible_version_diagnostics(tmp_path):
    src = _sample_source(tmp_path)
    desc = ef.build_manifest_from_source(src, target_triple="x86_64-apple-macosx")
    blob = bytearray(ef.encode_descriptor(desc))

    # 未来主版本 2.0：显式版本诊断
    bad_major = bytearray(blob)
    struct.pack_into("<H", bad_major, 4, 2)
    with pytest.raises(ef.IncompatibleFormatVersion) as ei:
        ef.decode_descriptor(bytes(bad_major))
    msg = str(ei.value)
    assert "不兼容" in msg and "2.0" in msg and "1.x" in msg

    # 未来次版本 1.1：拒绝并提示升级
    bad_minor = bytearray(blob)
    struct.pack_into("<H", bad_minor, 6, 1)
    with pytest.raises(ef.IncompatibleFormatVersion) as ei2:
        ef.decode_descriptor(bytes(bad_minor))
    assert "1.1" in str(ei2.value) and "升级" in str(ei2.value)
    pol = ef.version_policy()
    assert pol["supported_range"] == "1.0..1.0"
    assert any("次版本" in r for r in pol["rules"])

    # 非法版本字符串
    with pytest.raises(ef.FormatError):
        ef.parse_version("v1.0")
    with pytest.raises(ef.FormatError):
        ef.parse_version("1")


def test_corrupt_truncated_and_magic_errors(tmp_path):
    src = _sample_source(tmp_path)
    desc = ef.build_manifest_from_source(src, target_triple="x86_64-apple-macosx")
    blob = bytearray(ef.encode_descriptor(desc))

    with pytest.raises(ef.FormatError) as e_trunc:
        ef.decode_descriptor(bytes(blob[:10]))
    assert "截断" in str(e_trunc.value)

    bad_magic = bytearray(blob)
    bad_magic[0:4] = b"XXXX"
    with pytest.raises(ef.FormatError) as e_magic:
        ef.decode_descriptor(bytes(bad_magic))
    assert "魔数" in str(e_magic.value)

    corrupt = bytearray(blob)
    corrupt[-1] ^= 0xFF
    with pytest.raises(ef.FormatError) as e_crc:
        ef.decode_descriptor(bytes(corrupt))
    assert "SHA-256" in str(e_crc.value)

    bad_len = bytearray(blob) + b"extra"
    with pytest.raises(ef.FormatError) as e_len:
        ef.decode_descriptor(bytes(bad_len))
    assert "长度不匹配" in str(e_len.value)

    # 头部版本与 payload format_version 不一致
    inconsistent = bytearray(blob)
    struct.pack_into("<H", inconsistent, 4, 1)
    struct.pack_into("<H", inconsistent, 6, 0)
    # 重算 payload 但把 format_version 改成 1.1 且 header 1.0
    d2 = dict(desc)
    d2["format_version"] = "1.1"
    payload = ef.canonical_json_bytes(d2)
    import hashlib
    hdr = ef._HEADER.pack(b"LRN1", 1, 0, 0, len(payload), hashlib.sha256(payload).digest())
    with pytest.raises(ef.FormatError) as e_ver:
        ef.decode_descriptor(hdr + payload)
    assert "不一致" in str(e_ver.value)


def test_compatibility_checks_target_and_abi(tmp_path):
    src = _sample_source(tmp_path)
    desc = ef.build_manifest_from_source(src, target_triple="x86_64-apple-macosx")
    ok = ef.check_compatibility(desc, "x86_64-apple-macosx", ef.VALUE_SEMANTICS["abi"])
    assert ok["compatible"] is True
    with pytest.raises(ef.IncompatibleTargetError) as e1:
        ef.check_compatibility(desc, "x86_64-unknown-linux-gnu")
    assert "目标平台" in str(e1.value)
    with pytest.raises(ef.IncompatibleTargetError) as e2:
        ef.check_compatibility(desc, "x86_64-apple-macosx", "other-abi")
    assert "runtime ABI" in str(e2.value)

    desc2 = dict(desc, runtime_abi_tag="other-abi")
    with pytest.raises(ef.IncompatibleTargetError):
        ef.check_compatibility(desc2, "x86_64-apple-macosx")


def test_shared_conformance_cases_registry():
    ids = [c["id"] for c in cc.CASES]
    assert ids == ["hello", "strings_unicode", "math_numeric", "json_roundtrip"]
    assert "json_invalid" in [c["id"] for c in cc.NEGATIVE_CASES]
    for c in cc.CASES:
        assert c["expected_rc"] == 0 and isinstance(c["expected_stdout"], str)
        assert c["source"].endswith("\n")
    assert cc.case_by_id("hello")["expected_stdout"] == "你好，世界\n"
    # 用例集为 2B/2C/2F 共用：至少覆盖 hello/字符串/数学/JSON
    assert {c["lib"] for c in cc.CASES} >= {"core", "字符串", "数学", "JSON"}


@pytest.mark.parametrize("case_id", ["hello", "strings_unicode", "math_numeric"])
def test_x_native_matches_src_for_core_samples(case_id, tmp_path):
    case = cc.case_by_id(case_id)
    res = cc.assert_case_matches_src(REPO, "llvm-typed", case, tmp_path,
                                     timeout=300)
    assert res["x"]["stdout"] == case["expected_stdout"]


def test_x_native_matches_src_for_json_sample(tmp_path):
    case = cc.case_by_id("json_roundtrip")
    res = cc.assert_case_matches_src(REPO, "llvm-typed", case, tmp_path,
                                     timeout=300)
    assert res["x"]["stdout"] == case["expected_stdout"]
