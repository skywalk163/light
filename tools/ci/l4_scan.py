#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-0C（T-1845）L4 显式扩展引用扫描器。

扫描 `.light` 源码中的 L4 外语言引用块头：

    引 Python: / 引 Py: / 引 C: / 引 Go: / 引 MoonBit:
    也接受无空格变体 `引Python:`、多空格变体 `引   Python:`

规则（与 docs/独立化/ADR-0C-L4引用清单与迁移结论.md 一致）：
  * 只统计行首块头：正则 ``^\\s*引\\s*(Python|Py|C|Go|MoonBit)(?![A-Za-z0-9_])``；
  * 以 ``#`` 开头的整行注释不计（行内块本身不可能嵌注释）；
  * 只扫 `.light` 源码（`.py` 的 docstring / 测试字符串里出现「引 Python」不是 L4 块）；
  * `tests/` 一律不计入源码命中，仅作为「排除样本」记录原始提及次数；
  * 每个命中记录：文件、行号、所属模块（文件相对路径去后缀）、语言、行原文、
    同文件内块序号、分类（必需桥接 / 可选扩展）与分类证据。

扫描面（五面 + lightharness/stdlib 分列）：
    src/、stdlib/、examples/、lightharness/src/、lightharness/stdlib/、lightplugin/插件/

用法：
    python tools/ci/l4_scan.py --root . --json reports/light_indep/0c_l4_refs.json
    python tools/ci/l4_scan.py --root . --lightharness ../lightharness --lightplugin ../lightplugin

退出码：0 扫描完成（无论有没有命中）；2 参数/读取错误。
纯标准库实现，不修改任何产品代码/标准库源码。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

SCHEMA = "light.indep_l4_scan/v1"

HEAD_RE = re.compile(r"^\s*引\s*(Python|Py|C|Go|MoonBit)(?![A-Za-z0-9_])")
# 宽松「提及」正则：用于 tests 排除样本的透明度统计，不参与源码命中判定。
MENTION_RE = re.compile(r"引\s*(Python|Py|C|Go|MoonBit)")

# 相对 light 仓根扫描的源码面
LIGHT_SURFACES = (
    ("light_src", "src", "light", False),
    ("light_stdlib", "stdlib", "light", False),
    ("light_examples", "examples", "light", True),
)
# 兄弟仓扫描面：(id, 仓相对目录, 仓库参数名, 是否 examples 面)
SIBLING_SURFACES = (
    ("lightharness_src", "src", "lightharness"),
    ("lightharness_stdlib", "stdlib", "lightharness"),
    ("lightplugin_plugins", "插件", "lightplugin"),
)

# 迁移结论里的分类规则（与 ADR-0C 文档 §4 对应）：
#   * examples/packages/** 与 examples/real_project/** 是被应用代码直接依赖的
#     「必需桥接」（客户端 HTTP / SQLite 数据库两套实现）；
#   * 其余 examples/** 是语言/领域扩展示例，归「可选扩展」（阶段 3 可整体标为
#     扩展示例或走 --enable-l4）。
BRIDGE_PREFIXES = ("examples/packages/", "examples/real_project/")


def classify(surface_id: str, rel_path: str) -> tuple[str, str]:
    posix = rel_path.replace("\\", "/")
    if surface_id != "light_examples":
        return "必需桥接", "非示例源码中的 L4 块：按默认必需桥接处理"
    for prefix in BRIDGE_PREFIXES:
        if posix.startswith(prefix):
            return "必需桥接", f"应用实现目录 {prefix}**：功能依赖该 Python/外语言桥"
    return "可选扩展", "示例目录中的扩展演示：可标为扩展示例或走 --enable-l4"


def _iter_light_files(base: Path):
    if not base.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in sorted(dirnames) if d not in ("__pycache__", ".git", ".pytest_cache")]
        for fn in sorted(filenames):
            if fn.endswith(".light"):
                yield Path(dirpath) / fn


def scan_surface(surface_id: str, root: Path, rel_dir: str, present: bool):
    base = root / rel_dir
    info = {
        "id": surface_id,
        "dir": rel_dir,
        "present": bool(present and base.is_dir()),
        "files_scanned": 0,
        "files_with_hits": 0,
        "hits": 0,
        "by_language": {},
        "hit_list": [],
    }
    if not info["present"]:
        info["status"] = "目录不存在（跳过）"
        return info
    info["status"] = "scanned"
    for path in _iter_light_files(base):
        info["files_scanned"] += 1
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        block_no = 0
        file_hits = 0
        for lineno, raw in enumerate(lines, 1):
            stripped = raw.lstrip()
            if stripped.startswith("#"):
                continue
            m = HEAD_RE.match(raw)
            if not m:
                continue
            block_no += 1
            file_hits += 1
            lang = m.group(1)
            rel = path.relative_to(root).as_posix()
            module = rel[len(rel_dir):].lstrip("/")
            if module.endswith(".light"):
                module = module[:-6]
            cls, reason = classify(surface_id, rel)
            info["by_language"][lang] = info["by_language"].get(lang, 0) + 1
            info["hit_list"].append({
                "file": rel,
                "line": lineno,
                "module": module,
                "language": lang,
                "block_index": block_no,
                "text": raw.strip(),
                "classification": cls,
                "classification_reason": reason,
            })
        if file_hits:
            info["files_with_hits"] += 1
            info["hits"] += file_hits
    return info


def _summarize(surface: dict) -> dict:
    out = {k: v for k, v in surface.items() if k != "hit_list"}
    cls = {}
    for h in surface.get("hit_list", []):
        cls[h["classification"]] = cls.get(h["classification"], 0) + 1
    out["by_classification"] = cls
    return out


def scan_tests_excluded(root: Path) -> dict:
    """tests/ 作为排除样本：只记录原始提及次数，不计入 L4 源码命中。"""
    tests = root / "tests"
    if not tests.is_dir():
        return {"present": False, "note": "tests/ 不存在"}
    head_hits = 0
    head_files = set()
    mentions = 0
    light_hits = 0
    for path in tests.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix == ".light":
            try:
                for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if not raw.lstrip().startswith("#") and HEAD_RE.match(raw):
                        light_hits += 1
            except OSError:
                pass
            continue
        if path.suffix not in (".py", ".md"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw in text.splitlines():
            stripped = raw.lstrip()
            if stripped.startswith("#"):
                continue
            mentions += len(MENTION_RE.findall(raw))
            if HEAD_RE.match(raw):
                head_hits += 1
                head_files.add(path.relative_to(root).as_posix())
    return {
        "present": True,
        "note": "tests/ 字符串与测试样例不是源码命中，仅作排除样本透明登记；不计入任何源码面 hits",
        "head_pattern_hits_in_py_or_md": head_hits,
        "files_with_head_pattern_hits": sorted(head_files),
        "raw_mentions_anywhere": mentions,
        "light_files_with_block_header": light_hits,
    }


def scan_repo(root: Path, lightharness: Path | None, lightplugin: Path | None) -> dict:
    surfaces = []
    for sid, rel, _, _ in LIGHT_SURFACES:
        surfaces.append(scan_surface(sid, root, rel, True))
    for sid, rel, which in SIBLING_SURFACES:
        base = lightharness if which == "lightharness" else lightplugin
        if base is None:
            surfaces.append({
                "id": sid, "dir": rel, "present": False, "status": "未提供兄弟仓路径（跳过）",
                "files_scanned": 0, "files_with_hits": 0, "hits": 0,
                "by_language": {}, "hit_list": [],
            })
        else:
            # 兄弟仓的 file 字段保持相对兄弟仓根更直观；这里改用该仓根做相对化
            surf = scan_surface(sid, base, rel, True)
            # scan_surface 产出的 file 是相对兄弟仓根，符合预期（不带 light 前缀）
            surfaces.append(surf)

    all_hits = []
    for s in surfaces:
        all_hits.extend(s["hit_list"])

    # 3G2 线索：`导入` 形式的 Python 生态依赖（与 L4 块分开记账）
    python_adjacent = {}
    for sid, rel, which in SIBLING_SURFACES:
        base = lightharness if which == "lightharness" else lightplugin
        if base is None or not (base / rel).is_dir():
            python_adjacent[sid] = {"present": False}
            continue
        py_mods = {}
        import_re = re.compile(r"^\s*导入\s+([A-Za-z_][\w.]*)", re.M)
        py_names = {
            "sys", "os", "re", "time", "json", "math", "socket", "threading",
            "subprocess", "pathlib", "shutil", "inspect", "selectors", "errno",
            "uuid", "datetime", "base64", "hashlib", "csv", "collections",
            "itertools", "functools", "types", "struct", "io", "ssl", "http",
            "urllib", "asyncio", "queue", "random", "statistics", "copy",
            "tempfile", "glob", "fnmatch", "platform", "signal", "traceback",
            "warnings", "weakref", "dataclasses", "typing", "abc", "contextlib",
            "enum", "logging", "pickle", "sqlite3", "zlib", "gzip", "tarfile",
            "zipfile", "email", "html", "xml", "unicodedata", "locale",
            "decimal", "fractions", "numbers", "operator", "heapq", "bisect",
            "array", "string", "textwrap", "difflib", "pprint", "reprlib",
            "unittest", "codecs", "ctypes", "getpass", "configparser", "tracemalloc",
        }
        for p in _iter_light_files(base / rel):
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for mm in import_re.finditer(src):
                mod = mm.group(1).split(".")[0]
                if mod not in py_names:
                    continue  # 只登记 Python 生态名；光明模块/中文名不算 3G2 线索
                py_mods.setdefault(mod, {"files": set(), "count": 0})
                py_mods[mod]["files"].add(p.name)
                py_mods[mod]["count"] += 1
        python_adjacent[sid] = {
            "present": True,
            "note": "`导入 <Python生态名>` 属 3G2，不是 L4 块；仅作相邻线索登记",
            "modules": {
                k: {"count": v["count"], "files": sorted(v["files"])}
                for k, v in sorted(py_mods.items())
            },
            "total_import_lines": sum(v["count"] for v in py_mods.values()),
        }

    return {
        "schema": SCHEMA,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(root),
        "siblings": {
            "lightharness": str(lightharness) if lightharness else None,
            "lightplugin": str(lightplugin) if lightplugin else None,
        },
        "rules": {
            "header_regex": HEAD_RE.pattern,
            "exclude": ["行首 # 注释", "只扫 .light 源码", "tests/ 不计入命中"],
            "classification": {
                "必需桥接": "examples/packages/**、examples/real_project/** 以及非示例源码命中",
                "可选扩展": "其余 examples/** 示例（可标为扩展示例或走 --enable-l4）",
            },
        },
        "summary": {
            "surfaces": {s["id"]: _summarize(s) for s in surfaces},
            "total_hits_in_source_surfaces": len(all_hits),
            "total_files_with_hits": len({(s["id"], h["file"]) for s in surfaces for h in s["hit_list"]}),
            "by_classification": {
                cls: sum(1 for h in all_hits if h["classification"] == cls)
                for cls in ("必需桥接", "可选扩展")
            },
        },
        "hits": [
            {**h, "surface": s["id"]}
            for s in surfaces
            for h in s["hit_list"]
        ],
        "tests_excluded": scan_tests_excluded(root),
        "python_ecosystem_imports_3g2": python_adjacent,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ADR-0C L4 显式扩展引用扫描（只读）")
    ap.add_argument("--root", default=None, help="light 仓根目录（默认脚本上两级）")
    ap.add_argument("--lightharness", default=None,
                    help="lightharness 仓目录（默认 <root>/../lightharness）")
    ap.add_argument("--lightplugin", default=None,
                    help="lightplugin 仓目录（默认 <root>/../lightplugin）")
    ap.add_argument("--json", dest="json_out", default=None, help="输出 JSON 路径（省略则打印）")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
    if not root.is_dir():
        print(f"l4_scan: root 不存在: {root}", file=sys.stderr)
        return 2
    lh = Path(args.lightharness).resolve() if args.lightharness else (root.parent / "lightharness")
    lp = Path(args.lightplugin).resolve() if args.lightplugin else (root.parent / "lightplugin")
    lh_arg = lh if lh.is_dir() else None
    lp_arg = lp if lp.is_dir() else None

    report = scan_repo(root, lh_arg, lp_arg)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="\n")
        s = report["summary"]
        print("[l4_scan] 已写入 %s" % out)
        for sid, surf in s["surfaces"].items():
            print("[l4_scan] %-22s hits=%-3s files=%-3s scanned=%s"
                  % (sid, surf.get("hits"), surf.get("files_with_hits"), surf.get("files_scanned")))
        print("[l4_scan] 分类: %s；tests 排除: 行首形态 %d 处 / 原始提及 %d 处"
              % (s["by_classification"],
                 report["tests_excluded"].get("head_pattern_hits_in_py_or_md", 0),
                 report["tests_excluded"].get("raw_mentions_anywhere", 0)))
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
