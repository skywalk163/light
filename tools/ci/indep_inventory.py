#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-0B（T-1844）盘点与基线工具：四份清单 + 闭包语言使用面。

产出（默认写到 --out-dir，默认 reports/light_indep/）：
  1. 0b_stdlib_inventory.csv          stdlib/*.light 顶层 121 + 子目录单列
  2. 0b_lightpub_inventory.csv        docs/lightpub 109 项 + stdlib/lightpub 54 个 .py 去重分类
  3. 0b_lh_stdlib_inventory.csv       lightharness/stdlib 96 .light（顶层 92 + 分布式 4）与 136 .py 摸底 + D8 漂移
  4. 0b_closure_lang_usage.json       lightharness 入口闭包语言使用面（guard 口径 + native_leg_paths 口径）

只读扫描：不修改产品代码/标准库实现；不伪造未测数据（未实测写「未验证/未测」）。
用法：
    python3 tools/ci/indep_inventory.py --root . --out-dir reports/light_indep
"""
from __future__ import annotations

import argparse
import ast
import collections
import csv
import datetime
import glob
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCHEMA_VERSION = "light.indep_inventory/v1"

# Python 生态标准库名（用于判定 .light 里的 `导入 <name>` 是否属 Python 生态依赖）
PY_STDLIB_NAMES = {
    "sys", "os", "re", "time", "json", "math", "socket", "threading", "subprocess",
    "pathlib", "shutil", "inspect", "selectors", "errno", "uuid", "datetime", "base64",
    "hashlib", "csv", "collections", "itertools", "functools", "types", "struct", "io",
    "ssl", "http", "urllib", "asyncio", "queue", "random", "statistics", "copy",
    "tempfile", "glob", "fnmatch", "platform", "signal", "traceback", "warnings",
    "weakref", "dataclasses", "typing", "abc", "contextlib", "enum", "logging",
    "pickle", "sqlite3", "zlib", "gzip", "tarfile", "zipfile", "email", "html", "xml",
    "unicodedata", "locale", "decimal", "fractions", "numbers", "operator", "heapq",
    "bisect", "array", "string", "textwrap", "difflib", "pprint", "reprlib", "unittest",
    "codecs", "ctypes", "getpass", "configparser", "tracemalloc",
}
PY_IMPORT_LINE_RE = re.compile(r"^\s*导入\s+([A-Za-z_][\w.]*)", re.M)
L4_HEAD_RE = re.compile(r"^\s*引\s*(Python|Py|C|Go|MoonBit)(?![A-Za-z0-9_])")


def _dump_csv(path: Path, fieldnames: list[str], rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _magic_strict(path: Path) -> bool:
    """与 tools/ci/bootstrap_rate.py::_是纯光明 一致的严格魔数口径：文件前两行含「纯光明实现」。"""
    first2 = _read_text(path).splitlines()[:2]
    return any("纯光明实现" in l for l in first2)


def _magic_loose(path: Path) -> bool:
    """全文件包含「纯光明实现」字样（用于对齐任务卡 lightharness 50 magic 口径）。"""
    return "纯光明实现" in _read_text(path)


def _light_python_dep_evidence(path: Path) -> list[str]:
    txt = _read_text(path)
    ev = []
    if L4_HEAD_RE.search(txt):
        ev.append("含 L4 引外语言块")
    mods = sorted({m.split(".")[0] for m in PY_IMPORT_LINE_RE.findall(txt) if m.split(".")[0] in PY_STDLIB_NAMES})
    if mods:
        ev.append("导入Python生态:" + ",".join(mods[:6]))
    head = "\n".join(txt.splitlines()[:12])
    dep_line = next((l.strip() for l in head.splitlines() if "依赖" in l), "")
    if dep_line and any(k in dep_line for k in ("pypinyin", "opencc", "pip", "第三方")):
        ev.append("头部声明第三方依赖:" + dep_line.lstrip("# ").strip())
    return ev


# ─────────────────────────── 一、stdlib/*.light 清单 ───────────────────────────

def inventory_stdlib(root: Path) -> tuple[list[dict], dict]:
    rows = []
    allp = sorted(Path(p) for p in glob.glob(str(root / "stdlib" / "**" / "*.light"), recursive=True))
    top = [p for p in allp if p.parent == root / "stdlib"]
    subs = [p for p in allp if p.parent != root / "stdlib"]
    counts = collections.Counter()

    for p in top + subs:
        rel = p.relative_to(root).as_posix()
        is_sub = p.parent != root / "stdlib"
        if is_sub:
            module = p.relative_to(root / "stdlib").as_posix()[:-6]
            level = "子目录"
        else:
            module = p.stem
            level = "顶层"
        magic = _magic_loose(p)
        strict = _magic_strict(p)
        same_py_path = p.with_suffix(".py")
        same_py = same_py_path.is_file()
        dep_ev = _light_python_dep_evidence(p)
        if magic:
            cls = "纯光明实现"
            evidence = "含「纯光明实现」魔数" + ("（前两行，严格口径）" if strict else "（魔数字样在文件内，全文件口径）")
        elif same_py:
            cls = "薄门面"
            evidence = f"无魔数；存在同名 {same_py_path.relative_to(root).as_posix()}"
        elif dep_ev:
            cls = "明确依赖 Python 生态"
            evidence = "；".join(dep_ev)
        else:
            cls = "需补门面"
            evidence = "无「纯光明实现」魔数、无同名 .py、未声明 Python 生态依赖"
        counts[(level, cls)] += 1
        rows.append({
            "模块": module,
            "路径": rel,
            "层级": level,
            "纯光明魔数": "是" if magic else "否",
            "首2行严格魔数": "是" if strict else "否",
            "同名py": "是" if same_py else "否",
            "Python生态依赖": "；".join(dep_ev),
            "分类": cls,
            "证据": evidence,
        })
    summary = {
        "top_total": len(top),
        "sub_total": len(subs),
        "total": len(allp),
        "top_classification": {
            cls: counts[("顶层", cls)] for cls in ("纯光明实现", "薄门面", "需补门面", "明确依赖 Python 生态")
        },
        "sub_files": [p.relative_to(root).as_posix() for p in subs],
        "magic_loose_top": sum(1 for r in rows if r["层级"] == "顶层" and r["纯光明魔数"] == "是"),
        "magic_strict_top": sum(1 for r in rows if r["层级"] == "顶层" and r["首2行严格魔数"] == "是"),
        "same_py_top": sum(1 for r in rows if r["层级"] == "顶层" and r["同名py"] == "是"),
        "same_py_without_magic_top": sum(1 for r in rows if r["层级"] == "顶层" and r["同名py"] == "是" and r["纯光明魔数"] == "否"),
    }
    return rows, summary


# ─────────────────────────── 二、lightpub 去重清单 ───────────────────────────

def _parse_lightpub_readme(root: Path) -> dict:
    readme = root / "docs" / "lightpub" / "README.md"
    docs = {}
    if not readme.is_file():
        return docs
    for line in _read_text(readme).splitlines():
        if not line.strip().startswith("|") or "[" not in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5:
            continue
        m = re.match(r"\[([^\]]+)\]\(([^)]+)\)", cells[0])
        if not m:
            continue
        docs[m.group(1)] = {
            "link": m.group(2),
            "status": cells[4],
            "priority": cells[2],
            "func_count": cells[3],
            "desc": cells[1],
        }
    return docs


def _py_imports(path: Path) -> tuple[list[str], list[str]]:
    src = _read_text(path)
    mods = set()
    try:
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    mods.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module.split(".")[0])
    except SyntaxError:
        for m in re.findall(r"^\s*(?:import|from)\s+([\w.]+)", src, re.M):
            mods.add(m.split(".")[0])
    third = sorted(m for m in mods if m not in sys.stdlib_module_names and m not in ("__future__",))
    std = sorted(m for m in mods if m in sys.stdlib_module_names)
    return third, std


def inventory_lightpub(root: Path, readiness: dict) -> tuple[list[dict], dict]:
    docs = _parse_lightpub_readme(root)
    py_dir = root / "stdlib" / "lightpub"
    pys = {}
    for p in sorted(glob.glob(str(py_dir / "*.py"))):
        p = Path(p)
        if p.name.startswith("_"):
            continue
        third, std = _py_imports(p)
        pys[p.stem] = {"path": p.relative_to(root).as_posix(), "third": third, "std": std}

    ready_bucket = set(readiness.get("buckets", {}).get("可编", []))
    # 按路径键（doc 链接文件名去后缀）与包名键（展示名/py 文件名）双键匹配
    doc_by_link = {v["link"][:-3] if v["link"].endswith(".md") else v["link"]: name
                   for name, v in docs.items()}
    matched_pys = set()
    rows = []

    def classify_doc(name: str, doc: dict, py: dict | None) -> tuple[str, str, str]:
        if name in ready_bucket:
            ev = "llvm_stdlib_readiness 基线「可编」名单命中"
            if (root / "stdlib" / f"{name}.light").is_file():
                ev += f"；且有 stdlib/{name}.light"
            return "原生可编", ev, f"路径键:{doc['link']}|包名键:{name}"
        if py is not None:
            if py["third"]:
                return "明确拒绝", "py 桥接依赖第三方 PyPI 包: " + ",".join(py["third"]), f"路径键:{doc['link']}|包名键:{name}"
            return "需补门面", "py 桥接仅依赖 Python 标准库: " + (",".join(py["std"][:6]) or "无第三方"), f"路径键:{doc['link']}|包名键:{name}"
        if doc["status"] == "🚧 规划中":
            return "仅文档规划、无实现", "README 实现状态=🚧 规划中；无 py 桥接、未入可编名单", f"路径键:{doc['link']}|包名键:{name}"
        # ✅ 可用但无 py 桥接、未入可编基线（如 XML：纯光明 .light 未重测）
        light_file = root / "stdlib" / f"{name}.light"
        if light_file.is_file() and _magic_strict(light_file):
            return "需补门面", f"纯光明 stdlib/{name}.light 存在但未在 llvm 基线实测（未验证，待重测）", f"路径键:{doc['link']}|包名键:{name}"
        return "需补门面", "README 状态=✅ 可用但无 py 桥接、未入可编基线（待确认实现载体）", f"路径键:{doc['link']}|包名键:{name}"

    for name, doc in docs.items():
        py = pys.get(name)
        if py is None:
            # 双键尝试：路径文件名（链接）对应 py 文件名
            link_stem = doc["link"][:-3] if doc["link"].endswith(".md") else doc["link"]
            if link_stem in pys:
                py = pys[link_stem]
                matched_pys.add(link_stem)
        if py is not None:
            matched_pys.add(name)
        cls, ev, key = classify_doc(name, doc, py)
        rows.append({
            "库名": name,
            "文档路径": f"docs/lightpub/{doc['link']}",
            "文档状态": doc["status"],
            "py实现路径": py["path"] if py else "",
            "py第三方依赖": ",".join(py["third"]) if py else "",
            "py标准库依赖": ",".join(py["std"]) if py else "",
            "匹配键": key,
            "分类": cls,
            "证据": ev,
        })

    # py-only（双键均未匹配到文档）→ 待确认
    for name in sorted(set(pys) - matched_pys):
        py = pys[name]
        rows.append({
            "库名": name,
            "文档路径": "",
            "文档状态": "无文档",
            "py实现路径": py["path"],
            "py第三方依赖": ",".join(py["third"]),
            "py标准库依赖": ",".join(py["std"]),
            "匹配键": "未匹配（路径键/包名键均无对应文档）",
            "分类": "待确认",
            "证据": "有 py 实现但 docs/lightpub 无同名/同路径文档；第三方依赖=" + (",".join(py["third"]) or "无"),
        })

    counts = collections.Counter(r["分类"] for r in rows)
    # 命名不一致双键匹配统计
    link_matched = [r for r in rows if r["py实现路径"] and not r["库名"] == Path(r["py实现路径"]).stem]
    summary = {
        "doc_total": len(docs),
        "doc_status": dict(collections.Counter(v["status"] for v in docs.values())),
        "py_total_non_underscore": len(pys),
        "dedup_total": len(rows),
        "classification": dict(counts),
        "doc_only_no_impl": sum(1 for r in rows if r["文档路径"] and not r["py实现路径"]),
        "link_package_name_mismatch_matched": len(link_matched),
        "unmatched_pending": [r["库名"] for r in rows if r["分类"] == "待确认"],
        "native_ready_evidence_hits": [r["库名"] for r in rows if r["分类"] == "原生可编"],
    }
    return rows, summary


# ─────────────────────────── 三、lightharness/stdlib 清单 ───────────────────────────

def inventory_lh_stdlib(root: Path, lh_root: Path, lh_stdlib: Path, readiness: dict) -> tuple[list[dict], dict]:
    buckets = readiness.get("buckets", {})
    bucket_of = {}
    for bname, names in buckets.items():
        for n in names:
            bucket_of.setdefault(n, bname)
    ready_bucket = set(buckets.get("可编", []))
    light_top = {Path(p).stem for p in glob.glob(str(root / "stdlib" / "*.light"))}

    allp = sorted(Path(p) for p in glob.glob(str(lh_stdlib / "**" / "*.light"), recursive=True))
    top = [p for p in allp if p.parent == lh_stdlib]
    subs = [p for p in allp if p.parent != lh_stdlib]
    rows = []
    for p in top + subs:
        rel = p.relative_to(lh_stdlib).as_posix()
        is_sub = p.parent != lh_stdlib
        name = p.stem
        magic_strict = _magic_strict(p)
        magic_loose = _magic_loose(p)
        same_py = p.with_suffix(".py").is_file()
        bucket = bucket_of.get(name) if not is_sub else None
        lh_only = (not is_sub) and name not in light_top
        if bucket == "可编":
            cls = "可编（同名基线证据）"
            evidence = f"light llvm_stdlib_readiness 基线同名桶=可编；lh 文件 {rel}"
        elif bucket == "明确拒绝":
            cls = "明确拒绝（同名基线证据）"
            evidence = "light llvm_stdlib_readiness 基线同名桶=明确拒绝"
        elif bucket == "其它错误":
            cls = "其它错误（同名基线证据）"
            evidence = "light llvm_stdlib_readiness 基线同名桶=其它错误（未验证）"
        elif magic_loose:
            cls = "未测（纯光明魔数，本轮未真编）"
            evidence = "含「纯光明实现」字样；未在 light 基线同名命中，本轮未真编（未验证）"
        else:
            cls = "需补门面"
            evidence = "无「纯光明实现」字样" + ("；有同名 .py（薄门面）" if same_py else "")
        rows.append({
            "模块": name,
            "路径": f"lightharness/stdlib/{rel}",
            "层级": "子目录" if is_sub else "顶层",
            "纯光明魔数(首2行)": "是" if magic_strict else "否",
            "含纯光明实现字样": "是" if magic_loose else "否",
            "同名py": "是" if same_py else "否",
            "light同名基线桶": bucket or ("不在基线" if not is_sub else "（子目录不适用）"),
            "lh独有": "是" if lh_only else "否",
            "分类": cls,
            "证据": evidence,
        })
    lh_top_names = {p.stem for p in top}
    drift = {
        "lh_top": len(top),
        "light_top": len(light_top),
        "overlap": len(lh_top_names & light_top),
        "lh_unique": sorted(lh_top_names - light_top),
        "light_unique_count": len(light_top - lh_top_names),
        "lh_recursive": len(allp),
        "lh_sub_files": [p.relative_to(lh_stdlib).as_posix() for p in subs],
        "lh_py_total": len(glob.glob(str(lh_stdlib / "**" / "*.py"), recursive=True)),
        "magic_loose_total": sum(1 for p in allp if _magic_loose(p)),
        "magic_strict_total": sum(1 for p in allp if _magic_strict(p)),
    }
    counts = collections.Counter(r["分类"] for r in rows)
    summary = {
        "total": len(rows),
        "top": len(top),
        "sub": len(subs),
        "py_total": drift["lh_py_total"],
        "magic_loose": drift["magic_loose_total"],
        "magic_strict": drift["magic_strict_total"],
        "classification": dict(counts),
        "drift_d8": drift,
        "compile_probe_mode": "静态摸底：复用 light llvm_stdlib_readiness 同名基线桶 + 魔数判据；lh 独有 5 个未测（未验证）",
    }
    return rows, summary


# ─────────────────────────── 四、入口闭包语言使用面 ───────────────────────────

def _load_guard_module(root: Path):
    p = root / "tools" / "ci" / "native_dep_guard.py"
    spec = importlib.util.spec_from_file_location("native_dep_guard_mod", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _guard_closure_paths(guard, entry: Path, root: Path) -> list[Path]:
    """复刻 native_dep_guard.scan 的 BFS 并保留文件路径；应与其 closure_light_count 一致。"""
    entry = entry.resolve()
    root = root.resolve()
    search_roots = []
    for s in (str(entry.parent), str(entry.parent.parent / "src"), str(root / "stdlib"), str(root / "contrib")):
        if s not in search_roots:
            search_roots.append(s)
    queue = [entry]
    visited = []
    seen = set()
    while queue:
        cur = queue.pop(0).resolve()
        if cur in seen:
            continue
        seen.add(cur)
        visited.append(cur)
        try:
            src = cur.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        for mod, _, _ in guard.extract_imports_from_source(src):
            if not mod or mod.startswith("Python:"):
                continue
            found = guard._find_light(mod, cur.parent, search_roots)
            if found is not None and found.resolve() not in seen:
                queue.append(found)
    return visited


def _native_leg_closure_paths(guard, entry: Path, lh_root: Path, light_root: Path):
    """按 native_leg_paths 搜索序（native_stubs → lh/src → lh/stdlib → light/stdlib）做 BFS。"""
    entry = entry.resolve()
    roots = [lh_root / "native_stubs", lh_root / "src", lh_root / "stdlib", light_root / "stdlib"]
    roots = [r for r in roots if r.is_dir()]
    queue = [entry]
    visited = []
    seen = set()
    unresolved = collections.Counter()

    def _find(mod, from_dir):
        cand = from_dir / (mod + ".light")
        if cand.is_file():
            return cand.resolve()
        cand = from_dir / (mod.replace(".", "/") + ".light")
        if cand.is_file():
            return cand.resolve()
        for r in roots:
            cand = r / (mod + ".light")
            if cand.is_file():
                return cand.resolve()
            if "." in mod:
                cand = r / (mod.replace(".", "/") + ".light")
                if cand.is_file():
                    return cand.resolve()
            for p in r.rglob("*.light"):
                if p.stem == mod.split(".")[-1]:
                    return p.resolve()
        return None

    while queue:
        cur = queue.pop(0).resolve()
        if cur in seen:
            continue
        seen.add(cur)
        visited.append(cur)
        try:
            src = cur.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        for mod, _, _ in guard.extract_imports_from_source(src):
            if not mod or mod.startswith("Python:"):
                continue
            found = _find(mod, cur.parent)
            if found is not None:
                if found not in seen:
                    queue.append(found)
            else:
                unresolved[mod] += 1
    return visited, dict(sorted(unresolved.items()))


def _display_path(p: Path, lh_root: Path, light_root: Path) -> str:
    try:
        return "lightharness/" + p.resolve().relative_to(lh_root.resolve()).as_posix()
    except ValueError:
        pass
    try:
        return "light/" + p.resolve().relative_to(light_root.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def _walk_ast_nodes(obj, counter: collections.Counter, seen: set):
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return
    if id(obj) in seen:
        return
    seen.add(id(obj))
    if isinstance(obj, (list, tuple, set)):
        for x in obj:
            _walk_ast_nodes(x, counter, seen)
        return
    if isinstance(obj, dict):
        for x in obj.values():
            _walk_ast_nodes(x, counter, seen)
        return
    t = type(obj).__name__
    if t not in ("str", "int", "float", "bool", "NoneType", "list", "dict", "tuple", "set"):
        counter[t] += 1
    slots = getattr(obj, "__slots__", None) or ()
    if isinstance(slots, str):
        slots = (slots,)
    for a in slots:
        try:
            _walk_ast_nodes(getattr(obj, a), counter, seen)
        except Exception:
            pass
    d = getattr(obj, "__dict__", None)
    if isinstance(d, dict):
        for v in d.values():
            _walk_ast_nodes(v, counter, seen)


CONSTRUCT_KEYWORDS = (
    "段落", "类", "如果", "否则", "遍历", "当", "尝试", "捕获", "匹配",
    "异步", "等待", "返回", "跳出", "跳过", "导入", "导出", "引", "设", "为",
)
CALL_RE = re.compile(r"(?<![A-Za-z0-9_.\u4e00-\u9fff])([A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*)\s*[（(]")


def _floor_builtins(root: Path) -> set[str]:
    try:
        out = subprocess.run([sys.executable, str(root / "tools" / "内置名清单.py"), "--floor"],
                             cwd=str(root), capture_output=True, text=True, timeout=120)
        d = json.loads(out.stdout)
        return set(d.get("内置名", []))
    except Exception:
        return set()


def closure_lang_usage(root: Path, lh_root: Path) -> dict:
    guard = _load_guard_module(root)
    entry = lh_root / "src" / "总入口.light"
    guard_paths = _guard_closure_paths(guard, entry, root)
    # 用 guard 官方 scan 对照闭包数
    try:
        official = guard.scan(entry, root)
        official_count = official.get("closure_light_count")
        official_deps = [d["module"] for d in official.get("python_dependencies", [])]
    except Exception:
        official_count = None
        official_deps = []
    leg_paths, leg_unresolved = _native_leg_closure_paths(guard, entry, lh_root, root)

    # 解析器
    sys.path.insert(0, str(root / "src"))
    try:
        from light_parser_v3 import LightParser  # type: ignore
    except Exception as e:  # pragma: no cover
        raise RuntimeError(f"无法导入 light_parser_v3: {e}")

    builtins = _floor_builtins(root)
    union = []
    for p in guard_paths + leg_paths:
        rp = p.resolve()
        if rp not in union:
            union.append(rp)
    guard_set = {p.resolve() for p in guard_paths}
    leg_set = {p.resolve() for p in leg_paths}

    per_file = []
    stats = {
        "guard": {"files": len(guard_set), "parsed_ok": 0, "parse_failed": 0, "node_classes": collections.Counter(),
                  "builtins": collections.Counter(), "imports": collections.Counter(), "constructs": collections.Counter()},
        "native_leg": {"files": len(leg_set), "parsed_ok": 0, "parse_failed": 0, "node_classes": collections.Counter(),
                       "builtins": collections.Counter(), "imports": collections.Counter(), "constructs": collections.Counter()},
    }
    parse_failures = []
    for p in union:
        disp = _display_path(p, lh_root, root)
        try:
            src = _read_text(p)
        except OSError:
            src = ""
        parse_ok = False
        node_counter = collections.Counter()
        if src:
            try:
                mod = LightParser().parse(src)
                parse_ok = mod is not None
                if parse_ok:
                    _walk_ast_nodes(mod, node_counter, set())
            except Exception as e:
                parse_ok = False
                parse_failures.append({"file": disp, "error": str(e)[:120]})
        if src and not parse_ok and not any(x["file"] == disp for x in parse_failures):
            parse_failures.append({"file": disp, "error": "parse 返回空"})

        file_builtins = collections.Counter()
        file_constructs = collections.Counter()
        code_lines = []
        for raw in src.splitlines():
            st = raw.strip()
            if not st or st.startswith("#"):
                continue
            code_lines.append(raw)
            for m in CALL_RE.finditer(raw):
                name = m.group(1)
                if name in builtins:
                    file_builtins[name] += 1
            for kw in CONSTRUCT_KEYWORDS:
                c = raw.count(kw)
                if c:
                    file_constructs[kw] += c
        imports = [m for m, _, _ in guard.extract_imports_from_source(src) if m and not m.startswith("Python:")]
        file_imports = collections.Counter(imports)
        l4_lines = sum(1 for l in code_lines if L4_HEAD_RE.match(l))

        per_file.append({
            "file": disp,
            "in_guard_closure": p in guard_set,
            "in_native_leg_closure": p in leg_set,
            "parse_ok": parse_ok,
            "l4_block_lines": l4_lines,
            "node_classes": dict(node_counter.most_common()),
        })
        for key in ("guard", "native_leg"):
            member = (p in guard_set) if key == "guard" else (p in leg_set)
            if not member:
                continue
            st = stats[key]
            if parse_ok:
                st["parsed_ok"] += 1
            else:
                st["parse_failed"] += 1
            st["node_classes"].update(node_counter)
            st["builtins"].update(file_builtins)
            st["imports"].update(file_imports)
            st["constructs"].update(file_constructs)

    out_stats = {}
    for key, st in stats.items():
        out_stats[key] = {
            "definition": ("guard 闭包：tools/ci/native_dep_guard.py（入口 lightharness/src/总入口.light，搜索序 entry→lh/src→light/stdlib→contrib）"
                           if key == "guard" else
                           "native_leg_paths 闭包：native_stubs→lh/src→lh/stdlib→light/stdlib（双轨隔离口径）"),
            "files": st["files"],
            "parsed_ok": st["parsed_ok"],
            "parse_failed": st["parse_failed"],
            "syntax_node_classes": dict(st["node_classes"].most_common()),
            "syntax_constructs": dict(st["constructs"].most_common()),
            "builtins": dict(st["builtins"].most_common()),
            "imports": dict(st["imports"].most_common()),
        }
    # 口径差异
    only_guard = sorted(_display_path(p, lh_root, root) for p in guard_set - leg_set)
    only_leg = sorted(_display_path(p, lh_root, root) for p in leg_set - guard_set)
    return {
        "schema": SCHEMA_VERSION,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "entry": _display_path(entry, lh_root, root),
        "closures": {
            "guard": {
                "count": len(guard_set),
                "official_scan_closure_light_count": official_count,
                "matches_official": official_count == len(guard_set),
                "plan_card_value": 131,
                "delta_vs_plan": len(guard_set) - 131,
                "python_dependencies": official_deps,
                "note": "任务卡初始值 131 为出题时口径；当前 main 实测值以本文件为准（差值为上游新增导入导致），不伪造 131",
            },
            "native_leg_paths": {
                "count": len(leg_set),
                "unresolved_modules": leg_unresolved,
                "search_roots": ["lightharness/native_stubs", "lightharness/src", "lightharness/stdlib", "light/stdlib"],
            },
            "only_in_guard": only_guard,
            "only_in_native_leg": only_leg,
        },
        "usage": out_stats,
        "parse_failures": parse_failures[:30],
        "known_issues": {
            "source": "docs/known_issues.md:46（R135-A 残留登记）",
            "semantic_analyzer_v3_node_coverage": "67/102",
            "v3_false_positive_rate": "21.1%（63/298 文件）",
            "note": "语义分析器 v3 分派覆盖 67/102 个 v3 节点类；真实语料未定义符号假阳性 21.1%（63/298 文件），编译链默认关闭语义分析",
        },
        "files": per_file,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ADR-0B 盘点与基线工具（只读扫描）")
    ap.add_argument("--root", default=None, help="light 仓根（默认脚本上两级）")
    ap.add_argument("--lightharness", default=None, help="lightharness 仓根（默认 <root>/../lightharness）")
    ap.add_argument("--out-dir", default=None, help="输出目录（默认 <root>/reports/light_indep）")
    ap.add_argument("--skip-closure", action="store_true", help="跳过闭包语言使用面（快速盘点）")
    ap.add_argument("--json-summary", default=None, help="把汇总 JSON 打印/写入到指定路径")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
    lh_root = Path(args.lightharness).resolve() if args.lightharness else (root.parent / "lightharness")
    out_dir = Path(args.out_dir).resolve() if args.out_dir else (root / "reports" / "light_indep")
    out_dir.mkdir(parents=True, exist_ok=True)

    readiness_path = root / "tools" / "ci" / "llvm_stdlib_readiness_baseline.json"
    readiness = json.loads(_read_text(readiness_path)) if readiness_path.is_file() else {}

    # 1) stdlib
    std_rows, std_sum = inventory_stdlib(root)
    _dump_csv(out_dir / "0b_stdlib_inventory.csv", list(std_rows[0].keys()) if std_rows else [], std_rows)

    # 2) lightpub
    lp_rows, lp_sum = inventory_lightpub(root, readiness)
    _dump_csv(out_dir / "0b_lightpub_inventory.csv", list(lp_rows[0].keys()) if lp_rows else [], lp_rows)

    # 3) lightharness/stdlib
    lh_stdlib = lh_root / "stdlib"
    if lh_stdlib.is_dir():
        lh_rows, lh_sum = inventory_lh_stdlib(root, lh_root, lh_stdlib, readiness)
        _dump_csv(out_dir / "0b_lh_stdlib_inventory.csv", list(lh_rows[0].keys()) if lh_rows else [], lh_rows)
    else:
        lh_rows, lh_sum = [], {"error": f"lightharness/stdlib 不存在: {lh_stdlib}"}

    # 4) closure language usage
    closure_sum = None
    closure_path = out_dir / "0b_closure_lang_usage.json"
    if not args.skip_closure and (lh_root / "src" / "总入口.light").is_file():
        closure = closure_lang_usage(root, lh_root)
        closure_path.write_text(json.dumps(closure, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        closure_sum = {
            "guard_count": closure["closures"]["guard"]["count"],
            "guard_matches_official": closure["closures"]["guard"]["matches_official"],
            "native_leg_count": closure["closures"]["native_leg_paths"]["count"],
            "guard_parsed_ok": closure["usage"]["guard"]["parsed_ok"],
            "guard_parse_failed": closure["usage"]["guard"]["parse_failed"],
            "guard_node_class_count": len(closure["usage"]["guard"]["syntax_node_classes"]),
            "guard_builtin_distinct": len(closure["usage"]["guard"]["builtins"]),
            "guard_import_distinct": len(closure["usage"]["guard"]["imports"]),
            "path": closure_path.relative_to(root).as_posix() if closure_path.is_relative_to(root) else str(closure_path),
        }

    summary = {
        "stdlib": std_sum,
        "lightpub": lp_sum,
        "lh_stdlib": lh_sum,
        "closure": closure_sum,
    }
    text = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    if args.json_summary:
        Path(args.json_summary).write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
