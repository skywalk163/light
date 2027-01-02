#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-1D（T-1853）报告结构、证据字段、判定纯函数与脚本 CLI 测试。

注意：pytest 不重建独立包（避免在干净 worktree/verify 中超时或依赖 T-1850 未合入文件），
只校验已提交的 `reports/light_indep/1d_m1_report.json`、`scripts/indep_verify_m1.py`
纯函数/CLI 与 ADR 文档；真实全流程由 `python3 scripts/indep_verify_m1.py verify` 生成。
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "indep_verify_m1.py"
REPORT_PATH = REPO / "reports" / "light_indep" / "1d_m1_report.json"
ADR_PATH = REPO / "docs" / "独立化" / "ADR-1D-独立包与M1验收.md"


def _load_module():
    spec = importlib.util.spec_from_file_location("indep_verify_m1", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def m1mod():
    return _load_module()


@pytest.fixture(scope="module")
def report():
    assert REPORT_PATH.is_file(), f"缺少报告 {REPORT_PATH}"
    return json.loads(REPORT_PATH.read_text(encoding="utf-8"))


def _synthetic_platform(key: str, *, flow=True, compile_ok=True, clean_clang=True,
                        no_real_python=True, shim_hits=0, no_python_dep=True,
                        tls_correct=True):
    expected = {"windows": "Schannel", "linux": "mbedTLS", "macos": "mbedTLS"}[key]
    return {
        "platform": key,
        "status": "verified",
        "full_flow_passed": flow,
        "shim_hits": shim_hits,
        "compile_without_system_clang": compile_ok,
        "clean_machine_no_system_clang": clean_clang,
        "clean_machine_no_real_python": no_real_python,
        "no_python_dynamic_dependency": no_python_dep,
        "tls_backend_expected": expected,
        "tls_backend_observed": expected if tls_correct else "OpenSSL",
        "tls_backend_correct": tls_correct,
        "checks": {},
        "commands": [],
        "evidence": {},
        "unverified": [],
        "package": {},
        "m1a": {},
        "m1b": {},
    }


# ============================== 报告结构 ============================== #

def test_report_schema_and_required_top_level_fields(report):
    assert report["schema"] == "light.indep_m1_report/v1"
    assert report["package_version"].startswith("0.4.6")
    assert report["fresh_rebuild"] is True
    assert report["rebuild_policy"]["rebuilt_with_new_independent_compiler"] is True
    assert report["rebuild_policy"]["reused_old_lightharness_2026_12_24_built_hash"] is False
    assert report["host"]["platform"] == "macos"
    assert report["host"]["target_triple"] == "x86_64-apple-macosx"
    for key in ("generated_at", "artifacts", "platforms", "m1a", "m1b", "unverified"):
        assert key in report
    assert isinstance(report["unverified"], list) and report["unverified"]
    assert report["validation"]["ok"] is True


def test_report_has_three_platform_entries_with_required_fields(report):
    platforms = report["platforms"]
    assert set(platforms) == {"windows", "linux", "macos"}
    for key in ("windows", "linux", "macos"):
        p = platforms[key]
        for field in ("platform", "target_triple", "host_is_platform", "status",
                      "full_flow_passed", "commands", "evidence", "checks",
                      "m1a", "m1b", "unverified", "package"):
            assert field in p, f"{key} 缺少字段 {field}"
        assert p["platform"] == key
        assert p["tls_backend_expected"] == ("Schannel" if key == "windows" else "mbedTLS")
        assert p["unverified"], f"{key} 必须列出未验证项/限制"


def test_missing_platforms_are_strictly_marked_unverified(report):
    p = report["platforms"]
    for key in ("windows", "linux"):
        assert p[key]["status"] == "未验证"
        assert p[key]["host_is_platform"] is False
        assert p[key]["full_flow_passed"] is None
        assert p[key]["m1a"]["status"] == "未验证"
        assert p[key]["m1b"]["status"] == "未验证"
        # 不得伪造非本机平台的实机命令、包体或哈希
        assert p[key]["commands"] == []
        assert p[key]["package"]["archive_sha256"] is None
        assert p[key]["package"]["archive_path"] is None
        assert p[key]["package"]["status"] == "未验证"
        assert "未验证" in p[key]["evidence"]["reason"]
    # 跨平台整体判定不得宣称通过
    assert report["m1a"]["status"] == "未验证"
    assert report["m1a"]["passed"] is False
    assert report["m1a"]["stage2_development_release_allowed"] is False
    assert set(report["m1a"]["missing_platforms"]) == {"windows", "linux"}
    assert report["m1b"]["all_platforms_status"] == "未验证"
    assert report["m1b"]["all_platforms_passed"] is False
    assert report["m1b"]["platforms"]["windows"]["status"] == "未验证"
    assert report["m1b"]["platforms"]["linux"]["status"] == "未验证"
    rel = report["m1b"]["release_policy"]
    assert rel["per_platform_release_allowed"]["windows"] is False
    assert rel["per_platform_default_switch_allowed"]["windows"] is False
    assert rel["per_platform_release_allowed"]["linux"] is False
    assert rel["per_platform_default_switch_allowed"]["linux"] is False
    assert rel["complete_cross_platform_claim_allowed"] is False


def test_macos_m1b_evidence_and_caveats(report):
    mac = report["platforms"]["macos"]
    assert mac["host_is_platform"] is True
    assert mac["status"] == "verified"
    assert mac["full_flow_passed"] is True
    assert mac["m1b"]["status"] == "passed"
    assert report["m1b"]["platforms"]["macos"]["status"] == "passed"
    assert report["m1b"]["release_policy"]["per_platform_release_allowed"]["macos"] is True
    checks = mac["checks"]
    for key in ("extract_ok", "clean_tools_sanitized", "clean_machine_no_system_clang",
                "clean_machine_no_real_python", "install_ok", "version_ok",
                "compile_hello_ok", "compile_used_private_clang",
                "compile_without_system_clang", "run_hello_ok", "tls_smoke_ok",
                "tls_backend_correct", "tls_abi_correct",
                "no_python_dynamic_dependency", "artifact_dynamic_dep_ok",
                "uninstall_ok", "shim_zero_hits", "clean_machine_no_system_clang_final"):
        assert checks[key] is True, f"macOS check {key} 应为 True"
    assert mac["shim_hits"] == 0
    assert mac["evidence"]["shim_hits_count"] == 0
    # macOS SDK 未随包的限制必须明确披露
    text = "\n".join(report["unverified"]) + "\n" + "\n".join(mac["unverified"])
    assert "SDK" in text and "未验证" in text
    assert "Windows" in text and "Linux" in text


def test_host_commands_and_evidence_fields(report):
    mac = report["platforms"]["macos"]
    cmds = mac["commands"]
    names = [c["name"] for c in cmds]
    for required in ("install", "version", "compile_hello", "run_hello",
                     "compile_tls_smoke", "run_tls_smoke", "uninstall"):
        assert required in names, f"缺少命令步骤 {required}"
    assert all(c["ok"] is True and c["rc"] == 0 for c in cmds)
    for c in cmds:
        assert isinstance(c["cmd"], list) and c["cmd"]
        assert "stdout" in c and "stderr" in c

    by_name = {c["name"]: c for c in cmds}
    assert by_name["install"]["cmd"][1].endswith("indep_install.sh")
    assert "--package-dir" in by_name["install"]["cmd"]
    assert "--no-path" in by_name["install"]["cmd"]
    assert by_name["version"]["cmd"] == ["light", "--version"]
    compile_cmd = by_name["compile_hello"]["cmd"]
    assert compile_cmd[:4] == ["light", "compile", "--backend", "llvm-typed"]
    assert "hello.light" in compile_cmd
    assert "-o" in compile_cmd
    assert by_name["uninstall"]["cmd"][1].endswith("indep_uninstall.sh")

    ev = mac["evidence"]
    assert ev["version"]["stdout"] == (
        "光明编译器 v0.4.6 (独立原生驱动 light，target x86_64-apple-macosx)")
    assert ev["compile"]["private_clang_in_log"] is True
    assert ev["compile"]["system_clang_in_log"] is False
    assert str(REPO / "x") not in ev["compile"]["private_clang_expected"]
    assert "toolchain/x86_64-apple-macosx/bin/clang" in ev["compile"]["private_clang_expected"]
    assert ev["run_hello"]["stdout"] == "你好，世界！\n42\n"
    assert ev["run_hello"]["expected"] == "你好，世界！\n42\n"
    assert ev["tls_smoke"]["observed_backend"] == "mbedTLS"
    assert ev["tls_smoke"]["expected_backend"] == "mbedTLS"
    assert ev["tls_smoke"]["observed_abi"] == "light-runtime-typed-abi-v1"
    assert ev["install"]["installed_bin_exists"] is True
    assert ev["install"]["install_manifest_exists"] is True
    assert ev["install"]["install_manifest_schema_line"] == "schema=light.indep_install_manifest/v1"
    assert ev["uninstall"]["installed_bin_removed"] is True
    assert ev["uninstall"]["install_manifest_removed"] is True
    assert ev["uninstall"]["user_project_preserved"] is True


def test_clean_machine_evidence_audits(report):
    ev = report["platforms"]["macos"]["evidence"]["clean_machine"]
    assert ev["python_shim_hits"] == []
    assert ev["shim"]["hit_exit_code"] == 97
    assert set(ev["shim"]["names"]) == {"python", "python3", "py"}
    tools = ev["clean_tools"]["tools"]
    assert "sh" in tools and "sha256sum" in tools and "openssl" in tools
    forbidden = [t for t in tools if "python" in t.lower() or "clang" in t.lower()]
    assert forbidden == []
    assert ev["clean_tools"]["forbidden_present"] == []
    for audit_key in ("audit_pre_install", "audit_post_install"):
        audit = ev[audit_key]
        assert audit["no_system_clang"] is True
        assert audit["clang_resolved"] is None
        assert audit["clangxx_resolved"] is None
        assert audit["no_real_python"] is True
        assert audit["real_python_found"] == []
        assert audit["python_names_outside_shim"] == []
        assert audit["python_shim_resolved"] is True
        assert audit["system_dirs_in_path"] == []
        # python/python3/py 必须解析到记录型 shim 目录
        for name in ("python", "python3", "py"):
            assert audit["python_resolved"][name] is not None
            assert "/shims/" in audit["python_resolved"][name].replace("\\", "/")
    assert "shims" in ev["audit_pre_install"]["path"]
    assert "/usr/bin" not in ev["audit_pre_install"]["path_dirs"]
    assert "/bin" not in ev["audit_pre_install"]["path_dirs"]


def test_no_python_dynamic_library_dependencies(report):
    deps = report["platforms"]["macos"]["evidence"]["dynamic_dependencies"]
    for key in ("product_hello", "product_tls", "compiler_light"):
        d = deps[key]
        assert d["ok"] is True
        assert d["python_dependency_found"] is False
        assert d["method"] == "otool -L"
        assert d["dependencies"], f"{key} 缺少依赖列表"
        for dep in d["dependencies"]:
            assert "python" not in dep.lower()
        assert "libSystem" in " ".join(d["dependencies"])


def test_package_artifact_hash_sizes_and_limits(report):
    mac = report["platforms"]["macos"]
    pkg = mac["package"]
    assert pkg["archive_name"] == "light_indep_x86_64-apple-macosx.tar.gz"
    assert pkg["platform"] == "macos"
    assert re.fullmatch(r"[0-9a-f]{64}", pkg["archive_sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", pkg["compiler_sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", pkg["toolchain_sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", pkg["runtime_typed_sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", pkg["stdlib_snapshot_sha256"])
    assert pkg["llvm_version"] and "clang" in pkg["llvm_version"].lower()
    assert 0 < pkg["archive_size_bytes"] <= 110 * 1024 * 1024
    assert 0 < pkg["uncompressed_size_bytes"] <= 260 * 1024 * 1024
    assert pkg["within_d9_archive_limit"] is True
    assert pkg["within_d9_uncompressed_limit"] is True
    assert pkg["file_count"] > 100
    assert pkg["checksum_content"].split()[0] == pkg["archive_sha256"]
    assert pkg["checksum_content"].split()[-1] == pkg["archive_name"]
    assert pkg["fresh_rebuild"] is True
    assert pkg["package_version"] == report["package_version"]
    # 报告 artifacts 与平台 package 记录一致
    built = report["artifacts"]["built"]
    assert len(built) == 1
    assert built[0]["archive_name"] == pkg["archive_name"]
    assert built[0]["archive_sha256"] == pkg["archive_sha256"]
    assert built[0]["archive_size_bytes"] == pkg["archive_size_bytes"]
    assert report["artifacts"]["checksum_files"][0]["content"] == pkg["checksum_content"]
    planned = report["artifacts"]["planned_platforms"]
    assert planned["windows"]["status"] == "未验证"
    assert planned["linux"]["status"] == "未验证"


def test_validate_report_accepts_report_and_rejects_tampering(m1mod, report):
    assert m1mod.validate_report(report) == []
    bad = copy.deepcopy(report)
    bad["platforms"]["macos"]["shim_hits"] = 1
    errs = m1mod.validate_report(bad)
    assert any("shim_hits" in e for e in errs)

    bad = copy.deepcopy(report)
    bad["m1a"]["status"] = "passed"
    errs = m1mod.validate_report(bad)
    assert errs

    bad = copy.deepcopy(report)
    bad["m1b"]["release_policy"]["per_platform_release_allowed"]["windows"] = True
    errs = m1mod.validate_report(bad)
    assert any("windows" in e and "M1b" in e for e in errs)

    bad = copy.deepcopy(report)
    bad["fresh_rebuild"] = False
    errs = m1mod.validate_report(bad)
    assert any("fresh_rebuild" in e for e in errs)

    bad = copy.deepcopy(report)
    bad["platforms"]["windows"]["package"]["archive_sha256"] = "a" * 64
    errs = m1mod.validate_report(bad)
    assert any("windows" in e and "伪造" in e for e in errs)


# ============================== M1 判定纯函数 ============================== #

def test_judge_m1_all_three_pass(m1mod):
    platforms = {k: _synthetic_platform(k) for k in ("windows", "linux", "macos")}
    m1a, m1b = m1mod.judge_m1(platforms)
    assert m1a["status"] == "passed"
    assert m1a["passed"] is True
    assert m1a["stage2_development_release_allowed"] is True
    assert m1b["all_platforms_status"] == "passed"
    assert m1b["all_platforms_passed"] is True
    for k in ("windows", "linux", "macos"):
        assert m1b["platforms"][k]["status"] == "passed"
        assert m1b["release_policy"]["per_platform_release_allowed"][k] is True
        assert m1b["release_policy"]["per_platform_default_switch_allowed"][k] is True


def test_judge_m1_missing_windows_linux_is_unverified(m1mod):
    mac = _synthetic_platform("macos")
    platforms = {
        "windows": {"status": "未验证", "platform": "windows"},
        "linux": {"status": "未验证", "platform": "linux"},
        "macos": mac,
    }
    m1a, m1b = m1mod.judge_m1(platforms)
    assert m1a["status"] == "未验证"
    assert m1a["passed"] is False
    assert m1a["stage2_development_release_allowed"] is False
    assert set(m1a["missing_platforms"]) == {"windows", "linux"}
    assert m1b["all_platforms_status"] == "未验证"
    assert m1b["platforms"]["macos"]["status"] == "passed"
    assert m1b["release_policy"]["per_platform_release_allowed"]["windows"] is False
    assert m1b["release_policy"]["per_platform_release_allowed"]["linux"] is False
    assert m1b["release_policy"]["per_platform_release_allowed"]["macos"] is True


def test_judge_m1_failed_platform_and_tls_backend(m1mod):
    mac = _synthetic_platform("macos")
    # Linux TLS 后端名不符：整机 flow 仍 true，但 M1b-linux 必须 failed 且禁止发布
    linux_bad_tls = _synthetic_platform("linux", tls_correct=False)
    platforms = {"windows": _synthetic_platform("windows"),
                 "linux": linux_bad_tls, "macos": mac}
    m1a, m1b = m1mod.judge_m1(platforms)
    assert m1a["status"] == "passed"
    assert m1b["platforms"]["linux"]["status"] == "failed"
    assert m1b["all_platforms_status"] == "failed"
    assert m1b["release_policy"]["per_platform_release_allowed"]["linux"] is False
    assert m1b["release_policy"]["per_platform_release_allowed"]["windows"] is True

    # 流程失败 -> M1a failed，缺一不可
    platforms2 = {"windows": _synthetic_platform("windows", flow=False),
                  "linux": _synthetic_platform("linux"),
                  "macos": mac}
    m1a2, m1b2 = m1mod.judge_m1(platforms2)
    assert m1a2["status"] == "failed"
    assert m1b2["platforms"]["windows"]["status"] == "failed"
    assert m1b2["release_policy"]["per_platform_release_allowed"]["windows"] is False

    # shim 命中或 Python 动态库依赖都使 M1a/M1b 失败
    platforms3 = {"windows": _synthetic_platform("windows", shim_hits=1),
                  "linux": _synthetic_platform("linux"),
                  "macos": mac}
    m1a3, _ = m1mod.judge_m1(platforms3)
    assert m1a3["status"] == "failed"

    platforms4 = {"windows": _synthetic_platform("windows"),
                  "linux": _synthetic_platform("linux", no_python_dep=False),
                  "macos": mac}
    m1a4, m1b4 = m1mod.judge_m1(platforms4)
    assert m1a4["status"] == "passed"  # M1a 只要求全流程+shim0+无clang
    assert m1b4["platforms"]["linux"]["status"] == "failed"  # M1b 额外要求无 Python 动态依赖


# ============================== PE 解析纯函数 ============================== #

def _make_minimal_pe32(dll_name: str) -> bytes:
    data = bytearray(0x1200)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x40)
    # PE signature + COFF header (20 bytes)
    pe = 0x40
    data[pe:pe + 4] = b"PE\0\0"
    coff = pe + 4
    struct.pack_into("<H", data, coff + 0, 0x014C)   # Machine i386
    struct.pack_into("<H", data, coff + 2, 1)        # NumberOfSections
    struct.pack_into("<H", data, coff + 16, 0xE0)    # SizeOfOptionalHeader (PE32)
    opt = coff + 20
    struct.pack_into("<H", data, opt, 0x10B)         # PE32 magic
    dd_off = opt + 96
    struct.pack_into("<I", data, dd_off + 8, 0x2000)    # Import Directory RVA
    struct.pack_into("<I", data, dd_off + 12, 40)       # Import Directory Size
    sec = opt + 0xE0
    struct.pack_into("<I", data, sec + 8, 0x1000)    # VirtualSize
    struct.pack_into("<I", data, sec + 12, 0x2000)   # VirtualAddress
    struct.pack_into("<I", data, sec + 16, 0x1000)   # SizeOfRawData
    struct.pack_into("<I", data, sec + 20, 0x200)    # PointerToRawData
    # import descriptor at file offset 0x200 (RVA 0x2000)
    struct.pack_into("<IIIII", data, 0x200, 0, 0, 0, 0x2060, 0x2080)
    # terminator already zero at 0x214..0x228
    name = dll_name.encode("ascii") + b"\0"
    data[0x260:0x260 + len(name)] = name
    return bytes(data)


def test_parse_pe_imports_detects_python_dll(m1mod, tmp_path):
    pe = tmp_path / "dummy.exe"
    pe.write_bytes(_make_minimal_pe32("python311.dll"))
    assert m1mod.parse_pe_imports(pe) == ["python311.dll"]
    dep = m1mod.check_no_python_dynamic_deps(pe, "windows")
    assert dep["method"].startswith("PE import table")
    assert dep["dependencies"] == ["python311.dll"]
    assert dep["python_dependency_found"] is True
    assert dep["ok"] is False

    pe2 = tmp_path / "clean.exe"
    pe2.write_bytes(_make_minimal_pe32("KERNEL32.dll"))
    dep2 = m1mod.check_no_python_dynamic_deps(pe2, "windows")
    assert dep2["dependencies"] == ["KERNEL32.dll"]
    assert dep2["python_dependency_found"] is False
    assert dep2["ok"] is True

    bad = tmp_path / "not_pe.bin"
    bad.write_bytes(b"not a pe file")
    with pytest.raises(ValueError):
        m1mod.parse_pe_imports(bad)
    dep_bad = m1mod.check_no_python_dynamic_deps(bad, "windows")
    assert dep_bad["ok"] is False and dep_bad["error"]


# ============================== 脚本 CLI 与文档 ============================== #

def test_script_help_and_check_report_cli():
    r = subprocess.run([sys.executable, str(SCRIPT), "--help"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0
    assert "verify" in r.stdout and "package" in r.stdout and "check-report" in r.stdout
    r2 = subprocess.run([sys.executable, str(SCRIPT), "check-report",
                         "--report", str(REPORT_PATH)],
                        capture_output=True, text=True, timeout=60)
    assert r2.returncode == 0
    data = json.loads(r2.stdout)
    assert data["ok"] is True and data["errors"] == []


def test_script_source_implements_required_acceptance_mechanisms():
    src = SCRIPT.read_text(encoding="utf-8")
    for token in (
        "light.indep_m1_report/v1", "light.indep_package_manifest/v1",
        "otool -L", "ldd", "parse_pe_imports", "python", "clang",
        "LIGHT_SHIM_LOG", "exit 97", "indep_install.sh", "indep_install.ps1",
        "indep_uninstall.sh", "indep_uninstall.ps1",
        "--backend", "llvm-typed", "TLS", "TLS后端", "Schannel", "mbedTLS",
        "light-runtime-typed-abi-v1", "SHA256SUMS", "archive_sha256",
        "uncompressed_size_bytes", "--version", "fresh_rebuild",
        "reused_old_lightharness_2026_12_24_built_hash",
        "未验证", "package_manifest.json",
    ):
        assert token in src, f"脚本缺少关键实现标记: {token}"
    # 不允许脚本在验收流程里直接调用 python 执行客户命令或调用系统 clang 编译 hello
    assert "verify_current_platform" in src and "judge_m1" in src and "validate_report" in src


def test_adr_1d_document_covers_decisions_and_unverified():
    text = ADR_PATH.read_text(encoding="utf-8")
    for token in ("ADR-1D", "T-1853", "M1a", "M1b", "未验证", "迁移", "发布",
                  "安装", "卸载", "回滚", "Schannel", "mbedTLS", "Windows",
                  "Linux", "macOS", "SDK", "SHA256", "压缩包", "package_manifest",
                  "light.indep_m1_report/v1", "fresh_rebuild", "--force-1b",
                  "lightharness", "shim", "clean_bin"):
        assert token in text, f"ADR-1D 缺少内容: {token}"
    # 文档中的实测哈希必须与报告归档哈希一致
    report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    assert report["platforms"]["macos"]["package"]["archive_sha256"] in text
    assert report["package_version"] in text
