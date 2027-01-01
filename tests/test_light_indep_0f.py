# -*- coding: utf-8 -*-
"""T-1848 / ADR-0F / D9 工具链策略与无 clang 探测回归。

只校验本卡产出（文档 / 探测脚本 / 报告 JSON）与决策口径：
  - 文档与报告存在且落盘许可证、包体/内存预算、TLS 参数、ABI 校验、未验证项；
  - 报告里的探测结论与 D9 决策规则一致（本机实测 decision=B）；
  - 探测脚本可导入、纯函数决策规则正确、`--detect-only --json` 可复跑；
  - 新增/修改文件保持 LF 行尾（禁止 CRLF）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "独立化" / "ADR-0F-工具链策略D9.md"
PROBE = ROOT / "tools" / "ci" / "indep_toolchain_probe.py"
REPORT = ROOT / "reports" / "light_indep" / "0f_toolchain_probe.json"


def _load_probe():
    spec = importlib.util.spec_from_file_location("indep_toolchain_probe_0f", PROBE)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _load_report():
    return json.loads(REPORT.read_text(encoding="utf-8"))


def test_artifacts_exist():
    assert DOC.is_file() and DOC.stat().st_size > 1000
    assert PROBE.is_file() and PROBE.stat().st_size > 1000
    assert REPORT.is_file() and REPORT.stat().st_size > 1000


def test_report_schema_and_d9_fields():
    rep = _load_report()
    for key in ("adr", "decision_id", "decision", "selected_scheme", "schemes",
                "probes", "tls", "runtime_abi", "budgets", "clean_env_definition",
                "build_machine_deps", "licenses", "unverified", "host", "toolchain"):
        assert key in rep, f"缺少报告字段 {key}"
    assert rep["adr"] == "ADR-0F"
    assert rep["decision_id"] == "D9"
    assert rep["decision"] in ("A", "B", "C")
    assert rep["selected_scheme"] == rep["decision"]

    # 三种方案对比必须齐全（名称/包体影响/许可证/平台覆盖/实现成本）
    for sid in ("A", "B", "C"):
        s = rep["schemes"][sid]
        for field in ("name", "package_impact", "license", "platform_coverage",
                      "implementation_cost", "verdict"):
            assert s.get(field), f"方案 {sid} 缺少 {field}"

    # 许可证清单必须落盘：LLVM 例外条款、mbedTLS、Schannel 系统库、MIT
    lic_text = json.dumps(rep["licenses"], ensure_ascii=False)
    assert "Apache-2.0 WITH LLVM-exception" in lic_text
    assert "mbedTLS" in lic_text
    assert "Schannel" in lic_text

    # 包体/内存预算必须有数字（与 0E 联动，只收紧不放宽）
    b = rep["budgets"]
    for k in ("package_uncompressed_mib_limit", "package_compressed_mib_limit",
              "compile_hello_peak_rss_mib_limit", "runtime_process_rss_mib_limit"):
        assert isinstance(b.get(k), (int, float)) and b[k] > 0
    assert b["package_uncompressed_mib_limit"] < 400

    # TLS 宏/链接参数
    tls = rep["tls"]
    assert "LIGHT_TLS_MBEDTLS" in tls["posix"]["macro"]
    assert "-lmbedtls" in tls["posix"]["link_libs"]
    assert "-lmbedx509" in tls["posix"]["link_libs"]
    assert "-lmbedcrypto" in tls["posix"]["link_libs"]
    assert "-lm" in tls["posix"]["link_libs"] and "-pthread" in tls["posix"]["link_libs"]
    assert tls["windows"]["backend"] == "Schannel"
    assert tls["windows"]["link_libs"] == [
        "-lws2_32", "-lsecur32", "-lcrypt32", "-lshell32"]

    # ABI 校验字段
    abi = rep["runtime_abi"]
    for f in ("package_version", "target_triple", "runtime_abi_tag", "llvm_version",
              "runtime_typed_sha256", "toolchain_sha256", "stdlib_snapshot_sha256"):
        assert f in abi["manifest_fields"]

    # 未验证项不得写成通过
    unv = "\n".join(rep["unverified"])
    assert "未验证" in unv
    assert "mbedTLS" in unv


def test_decision_b_and_probe_evidence():
    rep = _load_report()
    assert rep["decision"] == "B"
    assert rep["customer_no_python_no_clang_ok"] is True

    # 方案 A 本机缺可链接开发库，不得写已就绪
    assert rep["llvm_libs"]["scheme_a_ready"] is False
    assert rep["llvm_libs"]["has_libllvm_linkable"] is False
    assert rep["llvm_libs"]["has_lld_linkable"] is False
    assert rep["schemes"]["A"]["feasible_on_host"] is False

    # mbedTLS 缺库只能标需安装开发包，不能伪造已测
    assert rep["mbedtls"]["available"] is False
    assert "需安装开发包" in rep["mbedtls"]["status"]

    # 方案 B 核心探测：清洗 PATH 下私有 clang/lld 完成最小 IR→可执行→运行(42)
    minimal = rep["probes"]["minimal_ir_to_exe"]
    assert minimal["ok"] is True
    assert minimal["exe_rc"] == 42
    clean = minimal["clean_path_check"]
    assert clean["clean_ok"] is True
    assert clean["clang_on_path"] == []
    assert clean["python_shim_hits"] == 0
    staged = minimal["staged_toolchain"]
    assert staged["total_bytes"] >= 100 * 1024 * 1024  # 实测 176,202,240 字节
    assert len(staged["files"]) >= 2

    # 现有 native 腿无 clang 对照必须失败（说明需 1A 接入，不能写已完成）
    nocl = rep["probes"]["native_leg_no_clang"]
    assert nocl["ok"] is False
    assert nocl["clean_path_check"]["clean_ok"] is True
    assert "clang" in nocl["error"].lower()

    # 清洗 PATH + 随包私有 clang：现有 native 腿本机实测输出 hello-0f
    bundled = rep["probes"]["native_leg_bundled_toolchain"]
    assert bundled["ok"] is True
    assert bundled["run_rc"] == 0
    assert "hello-0f" in bundled["run_stdout"]
    assert bundled["clean_path_check"]["clean_ok"] is True

    # 干净环境定义/构建机依赖清单落盘
    cdef = rep["clean_env_definition"]
    assert cdef["no_python"] is True and cdef["no_system_clang"] is True
    assert any("mbedTLS" in d for d in rep["build_machine_deps"])
    assert any("Python" in d for d in rep["build_machine_deps"])


def test_probe_decision_rule_pure_function():
    mod = _load_probe()
    assert mod.decide_scheme({}, True, False)[0] == "B"
    assert mod.decide_scheme({}, False, True)[0] == "A"
    assert mod.decide_scheme({}, False, False)[0] == "C"
    advice = "\n".join(mod.M1_RESCOPE_ADVICE)
    assert "不得静默改为要求客户安装 clang" in advice
    assert "M1" in advice
    # 预算与客户干净环境口径也是可机读常量
    assert mod.BUDGETS_MIB["package_uncompressed_mib_limit"] == 260.0
    assert mod.CLEAN_ENV_DEFINITION["no_python"] is True


def test_probe_detect_only_rerunnable():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.path.isdir("G:\\t"):
        env["TMP"] = "G:\\t"
        env["TEMP"] = "G:\\t"
    r = subprocess.run(
        [sys.executable, str(PROBE), "--root", str(ROOT), "--detect-only",
         "--json", "--no-write"],
        capture_output=True, env=env, timeout=90,
    )
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[:500]
    data = json.loads(r.stdout.decode("utf-8"))
    assert data["adr"] == "ADR-0F"
    assert data["decision_id"] == "D9"
    assert data["decision"] in ("pending", "C")
    assert "host" in data and "toolchain" in data
    assert "clean_env_definition" in data
    assert "tls" in data and "runtime_abi" in data


def test_doc_covers_d9_acceptance_terms():
    text = DOC.read_text(encoding="utf-8")
    required = [
        "ADR-0F", "D9", "方案 A", "方案 B", "方案 C",
        "无 Python", "无 clang", "PATH 上的 clang/Python",
        "Apache-2.0 WITH LLVM-exception", "mbedTLS", "LIGHT_TLS_MBEDTLS",
        "-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm", "-pthread",
        "Schannel", "-lws2_32", "-lsecur32", "-lcrypt32", "-lshell32",
        "干净环境", "构建机依赖", "预编译", "ABI", "manifest",
        "包体", "内存", "未验证", "需安装开发包",
        "M1", "重估", "不得静默改为要求客户安装 clang", "补丁建议",
        "176,202,240", "168.04", "22.1.8",
    ]
    missing = [w for w in required if w not in text]
    assert not missing, f"ADR 缺少关键口径: {missing}"


def test_report_and_doc_alignment():
    rep = _load_report()
    doc = DOC.read_text(encoding="utf-8")
    assert rep["decision"] == "B" and "decision=B" in doc
    assert str(int(rep["budgets"]["package_uncompressed_mib_limit"])) in doc
    assert rep["schemes"]["B"]["package_impact"] in doc or "168.04" in doc
    for field in rep["runtime_abi"]["manifest_fields"]:
        assert field in doc, f"文档缺少 ABI 字段 {field}"


def test_lf_line_endings():
    for p in (DOC, PROBE, REPORT, Path(__file__).resolve()):
        raw = p.read_bytes()
        assert b"\r\n" not in raw, f"{p.name} 含 CRLF 行尾"
        assert raw.endswith(b"\n"), f"{p.name} 末尾缺 LF"
