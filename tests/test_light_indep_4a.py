#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-4A（T-1874）测试：duanpub 包格式/schema/registry 15 包兼容与纯光明离线读取。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _load_validator():
    path = REPO / "tools" / "ci" / "indep_pkg_validate.py"
    spec = importlib.util.spec_from_file_location("indep_pkg_validate", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_schema_and_registry_validate_report():
    p = subprocess.run(
        [sys.executable, "tools/ci/indep_pkg_validate.py", "--json"],
        cwd=str(REPO), capture_output=True, text=True, timeout=60,
    )
    assert p.returncode == 0, p.stderr
    report = json.loads(p.stdout)
    assert report["schema_ok"] is True
    assert report["registry_ok"] is True
    assert report["package_count"] == 15
    assert report["compatible_count"] == 15
    assert report["incompatible_items"] == []
    assert report["remote_registry_status"] == "unverified"
    assert report["compat_notes"]["packages_modified"] is False
    assert report["std_python_only"] is True
    # 哈希漂移必须由实际源码独立复算得出，且明确列出，不得静默
    registry = json.loads((REPO / "registry" / "registry.json").read_text(encoding="utf-8"))
    expected_drift = []
    for name, item in registry["packages"].items():
        actual = hashlib.sha256((REPO / item["source"]).read_bytes()).hexdigest()
        if actual != item["source_sha256"]:
            expected_drift.append(name)
    got_drift = sorted(d["name"] for d in report["source_hash_drift"])
    assert got_drift == sorted(expected_drift)
    assert report["hash_verified_count"] + len(expected_drift) == 15
    # 严格哈希开关：若存在漂移则非零，并在 compat_notes 中已列明
    strict = subprocess.run(
        [sys.executable, "tools/ci/indep_pkg_validate.py", "--json", "--strict-hashes"],
        cwd=str(REPO), capture_output=True, text=True, timeout=60,
    )
    if expected_drift:
        assert strict.returncode != 0
    else:
        assert strict.returncode == 0


def test_schema_contract_and_naming_boundary():
    schema = json.loads((REPO / "registry" / "duanpub.schema.json").read_text(encoding="utf-8"))
    assert schema["format_version"] == "duanpub/1"
    assert schema["registry_format_version"] == "duanpub-registry/2"
    assert schema["legacy_schema2_compat"]["package_count"] == 15
    assert schema["legacy_schema2_compat"]["all_status_available"] is True
    assert schema["legacy_schema2_compat"]["all_dependencies_empty"] is True
    assert schema["remote_registry"]["status"] == "未验证"
    assert "duanpub" in schema["naming_boundary"] and "lightpkg" in schema["naming_boundary"]
    manifest_required = schema["definitions"]["manifest"]["required"]
    for key in ("name", "version", "dependencies", "entry", "source", "source_sha256",
                "sha256", "min_light_version"):
        assert key in manifest_required, key
    # schema 与注册表 15 包均未被本卡静默改写（registry.json 保持 schema_version=2 / 15 项）
    registry = json.loads((REPO / "registry" / "registry.json").read_text(encoding="utf-8"))
    assert registry["schema_version"] == 2
    assert len(registry["packages"]) == 15
    assert all(v["dependencies"] == [] for v in registry["packages"].values())


def test_validator_rejects_mutated_schema_and_registry():
    v = _load_validator()
    schema = json.loads((REPO / "registry" / "duanpub.schema.json").read_text(encoding="utf-8"))
    bad = json.loads(json.dumps(schema))
    bad["remote_registry"]["status"] = "available"
    res = v.validate_schema(bad)
    assert res["ok"] is False
    assert any("未验证" in e for e in res["errors"])
    bad2 = json.loads(json.dumps(schema))
    del bad2["definitions"]["manifest"]
    assert v.validate_schema(bad2)["ok"] is False

    registry = json.loads((REPO / "registry" / "registry.json").read_text(encoding="utf-8"))
    mutated = json.loads(json.dumps(registry))
    mutated["schema_version"] = 1
    first = next(iter(mutated["packages"]))
    mutated["packages"][first]["dependencies"] = ["x"]
    mutated["packages"][first]["source"] = "stdlib/not-exist.light"
    report = v.validate_registry(REPO, mutated)
    assert report["ok"] is False
    assert any(i["name"] == first for i in report["incompatible_items"])
    assert any("schema_version" in e for e in report["errors"])


def test_pure_light_offline_registry_probe(tmp_path):
    registry_path = str(REPO / "registry" / "registry.json")
    code = f'''从 包索引 导入 读取并校验索引 包数量 包列表 列出可用包 查找包 索引摘要 校验索引
从 duanpub 导入 注册表项转清单 校验清单 清单摘要 必填字段列表 检查SHA256格式 检查版本号格式 以子串结尾
从 JSON 导入 序列化JSON

段落 主:
  设 结果 为 读取并校验索引("{registry_path}")
  设 项 为 查找包(结果["index"], "网络请求")
  设 清单 为 注册表项转清单("网络请求", 项)
  设 坏索引 为 校验索引({{"schema_version": 1, "packages": {{"a": {{"name": "a"}}}}}})
  设 坏清单 为 校验清单({{"format": "duanpub/1"}})
  设 输出 为 {{
    "ok": 结果["ok"],
    "error_count": 长(结果["errors"]),
    "package_count": 包数量(结果["index"]),
    "package_list_count": 长(包列表(结果["index"])),
    "available_count": 长(列出可用包(结果["index"])),
    "summary_count": 结果["summary"]["package_count"],
    "summary_available": 结果["summary"]["available_count"],
    "summary_dependencies": 结果["summary"]["total_dependencies"],
    "all_sources_light": 结果["summary"]["all_sources_light"],
    "network_version": 项["version"],
    "manifest_errors": 长(校验清单(清单)),
    "manifest_format": 清单["format"],
    "manifest_file_count": 清单摘要(清单)["file_count"],
    "sha_format_ok": 检查SHA256格式(清单["sha256"]),
    "semver_ok": 检查版本号格式(清单["version"]),
    "suffix_ok": 以子串结尾(清单["source"], ".light"),
    "required_count": 长(必填字段列表()),
    "bad_index_errors": 长(坏索引),
    "bad_manifest_errors": 长(坏清单)
  }}
  打印(序列化JSON(输出))
'''
    prog = tmp_path / "probe_4a.light"
    prog.write_text(code, encoding="utf-8", newline="\n")
    p = subprocess.run(
        [sys.executable, "cli/light.py", "run", "--backend", "src", str(prog)],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )
    assert p.returncode == 0, p.stderr
    lines = [ln for ln in p.stdout.splitlines() if ln.strip()]
    assert lines, p.stdout
    data = json.loads(lines[-1])
    assert data["ok"] is True
    assert data["error_count"] == 0
    assert data["package_count"] == 15
    assert data["package_list_count"] == 15
    assert data["available_count"] == 15
    assert data["summary_count"] == 15
    assert data["summary_available"] == 15
    assert data["summary_dependencies"] == 0
    assert data["all_sources_light"] is True
    assert data["network_version"] == "0.1.0"
    assert data["manifest_errors"] == 0
    assert data["manifest_format"] == "duanpub/1"
    assert data["manifest_file_count"] == 1
    assert data["sha_format_ok"] is True
    assert data["semver_ok"] is True
    assert data["suffix_ok"] is True
    assert data["required_count"] >= 13
    assert data["bad_index_errors"] >= 1
    assert data["bad_manifest_errors"] >= 1


def test_pure_light_modules_have_no_python_dependencies():
    for name in ("duanpub.light", "包索引.light"):
        text = (REPO / "stdlib" / name).read_text(encoding="utf-8")
        assert text.splitlines()[0].startswith("# 纯光明实现"), name
        code = "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
        for bad in ("import json", "import sys", "import os", "open(", "pip ", "pypi",
                    "导入 json", "导入 sys", "subprocess"):
            assert bad not in code, f"{name}: {bad}"
    # 远端未验证口径不得写成可用
    adr = (REPO / "docs/独立化/ADR-4A-纯光明包格式与索引.md").read_text(encoding="utf-8")
    assert "未验证" in adr
    assert "3C2a" in adr and "远端" in adr
