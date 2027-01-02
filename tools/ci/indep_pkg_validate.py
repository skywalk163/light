#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-4A（T-1874）：duanpub 包格式与 registry schema 校验器。

仅使用 Python 标准库（不做 pip/PyPI 安装），职责：
  1. 校验 registry/duanpub.schema.json 结构（manifest/registry_index 定义与版本）；
  2. 校验 registry/registry.json（schema_version=2）的 15 个现有包是否可按
     duanpub/1 兼容适配（缺失字段给出明确补齐规则，不静默改 15 包内容）；
  3. 核对各包 source/source_sha256 与实际源码文件（漂移项明确列入
     source_hash_drift；默认作为兼容清单输出，--strict-hashes 时失败）；
  4. 输出机器可读 JSON 报告，供测试/CI/4C 复用。

命名边界：duanpub = 纯光明包清单/协议（stdlib/duanpub.light、stdlib/包索引.light）；
          lightpkg.py = 旧 Python 兼容 CLI（保留兼容开关，由 4C 接入）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

FORMAT_VERSION = "duanpub/1"
REGISTRY_FORMAT_VERSION = "duanpub-registry/2"
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

MANIFEST_REQUIRED = [
    "format", "name", "version", "description", "author", "category",
    "entry", "source", "source_sha256", "sha256", "min_light_version",
    "status", "dependencies", "files",
]
LEGACY_FIELDS = [
    "name", "version", "description", "author", "category", "keywords",
    "min_light_version", "status", "source", "source_sha256", "sha256",
    "path", "example", "mirrors", "dependencies",
]


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_schema(schema: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(schema, dict):
        return {"ok": False, "errors": ["schema 顶层不是对象"]}
    if schema.get("format_version") != FORMAT_VERSION:
        errors.append(f"format_version 期望 {FORMAT_VERSION}")
    if schema.get("registry_format_version") != REGISTRY_FORMAT_VERSION:
        errors.append(f"registry_format_version 期望 {REGISTRY_FORMAT_VERSION}")
    defs = schema.get("definitions")
    if not isinstance(defs, dict):
        errors.append("缺少 definitions")
        defs = {}
    manifest = defs.get("manifest", {})
    if not isinstance(manifest, dict):
        errors.append("缺少 definitions.manifest")
        manifest = {}
    props = manifest.get("properties", {}) if isinstance(manifest, dict) else {}
    for field in MANIFEST_REQUIRED:
        if field not in manifest.get("required", []):
            errors.append(f"manifest.required 缺少 {field}")
        if field not in props:
            errors.append(f"manifest.properties 缺少 {field}")
    if props.get("format", {}).get("const") != FORMAT_VERSION:
        errors.append("manifest.format.const 不是 duanpub/1")
    idx = defs.get("registry_index", {})
    if not isinstance(idx, dict) or "packages" not in idx.get("properties", {}):
        errors.append("缺少 definitions.registry_index.properties.packages")
    if "legacy_schema2_compat" not in schema:
        errors.append("缺少 legacy_schema2_compat 段")
    remote = schema.get("remote_registry", {})
    # 远端 registry 必须明确标记未验证，禁止写成可用
    if remote.get("status") not in ("未验证", "unverified", "pending"):
        errors.append("remote_registry.status 必须为未验证")
    if "naming_boundary" not in schema:
        errors.append("缺少 naming_boundary 命名边界说明")
    return {"ok": not errors, "errors": errors}


def normalize_legacy(name: str, item: dict[str, Any]) -> dict[str, Any]:
    """把 schema 2 包项适配为 duanpub/1 清单（不修改原文件/原包内容）。"""
    manifest: dict[str, Any] = {
        "format": FORMAT_VERSION,
        "name": item.get("name"),
        "version": item.get("version"),
        "description": item.get("description"),
        "author": item.get("author"),
        "category": item.get("category"),
        "entry": item.get("entry", "main.light"),
        "source": item.get("source"),
        "source_sha256": item.get("source_sha256"),
        "sha256": item.get("sha256"),
        "min_light_version": item.get("min_light_version"),
        "status": item.get("status"),
        "dependencies": item.get("dependencies", []),
        "files": item.get("files", [item.get("source")]),
        "mirrors": item.get("mirrors", []),
    }
    if not isinstance(item.get("files"), list):
        manifest["files"] = [item.get("source")]
    return manifest


def validate_manifest(manifest: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["清单不是对象"]
    for field in MANIFEST_REQUIRED:
        if field not in manifest:
            errors.append(f"缺少字段:{field}")
    if errors:
        return errors
    if manifest.get("format") != FORMAT_VERSION:
        errors.append(f"format 必须为 {FORMAT_VERSION}")
    if not isinstance(manifest.get("name"), str) or not manifest["name"]:
        errors.append("name 为空")
    if not isinstance(manifest.get("version"), str) or not SEMVER_RE.match(manifest["version"]):
        errors.append(f"version 不是 semver: {manifest.get('version')!r}")
    if not isinstance(manifest.get("min_light_version"), str) or not SEMVER_RE.match(manifest["min_light_version"]):
        errors.append(f"min_light_version 不是 semver: {manifest.get('min_light_version')!r}")
    source = manifest.get("source")
    if not isinstance(source, str) or not source.endswith(".light"):
        errors.append("source 必须是 .light 源文件")
    for key in ("source_sha256", "sha256"):
        val = manifest.get(key)
        if not isinstance(val, str) or not SHA256_RE.match(val):
            errors.append(f"{key} 不是 64 位十六进制 SHA-256")
    if not isinstance(manifest.get("dependencies"), list):
        errors.append("dependencies 必须是列表")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        errors.append("files 必须是非空列表")
    if manifest.get("status") not in ("available", "experimental", "deprecated"):
        errors.append(f"status 非法: {manifest.get('status')!r}")
    return errors


def validate_registry(root: Path, registry: Any) -> dict[str, Any]:
    errors: list[str] = []
    incompatible: list[dict[str, Any]] = []
    drift: list[dict[str, Any]] = []
    packages: dict[str, Any] = {}
    checked: list[dict[str, Any]] = []
    if not isinstance(registry, dict):
        return {"ok": False, "errors": ["registry 顶层不是对象"],
                "incompatible_items": [], "source_hash_drift": [],
                "package_count": 0, "compatible_count": 0,
                "hash_verified_count": 0, "packages": []}
    if registry.get("schema_version") != 2:
        errors.append(f"schema_version 必须为 2，实为 {registry.get('schema_version')!r}")
    if not isinstance(registry.get("packages"), dict):
        errors.append("缺少 packages 字典")
    else:
        packages = registry["packages"]
    compatible = 0
    hash_ok = 0
    for name, raw in packages.items():
        item = raw if isinstance(raw, dict) else {}
        item_errors: list[str] = []
        for field in LEGACY_FIELDS:
            if field not in item:
                item_errors.append(f"schema2 缺少字段:{field}")
        manifest = normalize_legacy(name, item)
        item_errors.extend(validate_manifest(manifest))
        if item.get("name") != name:
            item_errors.append("包项 name 与键不一致")
        if item.get("status") != "available":
            item_errors.append(f"status 非 available: {item.get('status')!r}")
        if not isinstance(item.get("dependencies"), list) or item.get("dependencies"):
            item_errors.append("现有 15 包依赖应为空列表")
        source = item.get("source")
        source_path = (root / source) if isinstance(source, str) else None
        source_exists = bool(source_path and source_path.is_file())
        if not source_exists:
            item_errors.append(f"source 文件不存在: {source!r}")
        actual_hash = None
        if source_exists and source_path is not None:
            actual_hash = sha256_file(source_path)
            if actual_hash == item.get("source_sha256"):
                hash_ok += 1
            else:
                drift.append({
                    "name": name,
                    "source": source,
                    "registry_source_sha256": item.get("source_sha256"),
                    "actual_source_sha256": actual_hash,
                    "resolution": "不静默改 15 包内容/registry；列为兼容清单漂移项，待维护者确认是否刷新 registry 哈希",
                })
        if item_errors:
            incompatible.append({"name": name, "errors": item_errors})
        else:
            compatible += 1
        checked.append({
            "name": name,
            "ok": not item_errors,
            "version": item.get("version"),
            "source": source,
            "source_exists": source_exists,
            "source_hash_matches": actual_hash == item.get("source_sha256"),
            "manifest_format": manifest["format"],
            "entry_defaulted": "entry" not in item,
        })
    if len(packages) != 15:
        errors.append(f"现有 registry 应有 15 个包，实为 {len(packages)}")
    return {
        "ok": not errors and not incompatible,
        "errors": errors,
        "package_count": len(packages),
        "compatible_count": compatible,
        "incompatible_items": incompatible,
        "source_hash_drift": drift,
        "hash_verified_count": hash_ok,
        "packages": checked,
    }


def run_validation(root: Path, registry_path: Path, schema_path: Path) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema": "light.indep.pkg_validate/v1",
        "format_version": FORMAT_VERSION,
        "registry_format_version": REGISTRY_FORMAT_VERSION,
        "root": str(root),
        "schema_path": str(schema_path),
        "registry_path": str(registry_path),
        "remote_registry_status": "unverified",
        "remote_registry_note": "远端 HTTPS registry 依赖 ADR-3C2a/T-1867 生产 TLS 接线，本卡仅验证本地/离线 registry。",
        "std_python_only": True,
    }
    if not schema_path.is_file():
        report.update({"ok": False, "schema_ok": False, "registry_ok": False,
                       "fatal": [f"schema 不存在: {schema_path}"]})
        return report
    if not registry_path.is_file():
        report.update({"ok": False, "schema_ok": False, "registry_ok": False,
                       "fatal": [f"registry 不存在: {registry_path}"]})
        return report
    try:
        schema = load_json(schema_path)
        registry = load_json(registry_path)
    except Exception as exc:  # noqa: BLE001
        report.update({"ok": False, "schema_ok": False, "registry_ok": False,
                       "fatal": [f"JSON 解析失败: {exc}"]})
        return report
    schema_res = validate_schema(schema)
    reg_res = validate_registry(root, registry)
    report.update({
        "schema_ok": schema_res["ok"],
        "schema_errors": schema_res["errors"],
        "registry_ok": reg_res["ok"],
        **reg_res,
        "ok": schema_res["ok"] and reg_res["ok"],
    })
    # 兼容清单：包含结构不兼容 + 源码哈希漂移（明确列出，不静默处理）
    report["compat_notes"] = {
        "normalization": {
            "format": FORMAT_VERSION,
            "entry": "旧 schema 2 无 entry 字段，适配时缺省 main.light",
            "files": "旧 schema 2 只登记单源文件，适配时缺省 [source]",
        },
        "hash_drift_names": [d["name"] for d in reg_res["source_hash_drift"]],
        "packages_modified": False,
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 duanpub schema 与现有 registry（ADR-4A/T-1874）")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--registry", default=None)
    parser.add_argument("--schema", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--strict-hashes", action="store_true",
                        help="源码哈希漂移时返回非零（默认仅列为明确兼容清单）")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    registry_path = Path(args.registry).resolve() if args.registry else root / "registry" / "registry.json"
    schema_path = Path(args.schema).resolve() if args.schema else root / "registry" / "duanpub.schema.json"
    report = run_validation(root, registry_path, schema_path)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(("通过" if report.get("ok") else "失败") + f": schema={report.get('schema_ok')} registry={report.get('registry_ok')}")
        print(f"包数量: {report.get('package_count', 0)}，格式兼容: {report.get('compatible_count', 0)}，源码哈希一致: {report.get('hash_verified_count', 0)}")
        for err in report.get("schema_errors", []) + report.get("errors", []):
            print(f"  错误: {err}")
        for item in report.get("incompatible_items", []):
            print(f"  不兼容: {item['name']}: {'; '.join(item['errors'])}")
        for drift in report.get("source_hash_drift", []):
            print(f"  哈希漂移(明确清单): {drift['name']}: registry={drift['registry_source_sha256'][:12]} actual={drift['actual_source_sha256'][:12]}")
        if report.get("remote_registry_status"):
            print(f"远端 registry: {report['remote_registry_status']}（{report.get('remote_registry_note', '')}）")
    ok = report.get("ok", False)
    if args.strict_hashes and report.get("source_hash_drift"):
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
