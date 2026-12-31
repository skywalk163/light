#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""光明 1.0 语义冻结面门禁（只读抽取 + 基线比对）。

冻结面（四类，全部从仓内真源实测抽取，不手写清单）：

* ``l0_core_chars``    —— L0 永久冻结核心字：``docs/language/l0-core.md`` 的表格行；
* ``keywords_by_layer``—— 各层关键字/保留字：``src/keywords.py`` 的 ``KEYWORDS_*`` 集合字面量；
* ``builtin_names``    —— 内建名集合：``src/linter/builtins.py`` 兜底清单 +
  ``src/code_generator.py`` 的 ``builtin_map`` 键 + ``src/keywords.py`` 的
  ``BUILTIN_TYPES`` + 字面量名 − 剔除名单（与 ``get_builtin_names()`` 同口径）；
* ``stdlib_modules``   —— ``stdlib/**/*.light`` 模块名（相对 stdlib 的 posix 路径，去掉 ``.light``）。

用法::

    python tools/ci/semantic_freeze_check.py                # 对比仓内 baseline，一致 exit 0
    python tools/ci/semantic_freeze_check.py --json         # 机器可读结果
    python tools/ci/semantic_freeze_check.py --root PATH    # 指定仓根（夹具测试）
    python tools/ci/semantic_freeze_check.py --write-baseline PATH   # 由脚本生成 baseline

退出码：0 一致 / 1 有差异（逐项列出）/ 2 参数或基线读取错误。

红线：本脚本只读 ``src/`` 与 ``docs/``，不写任何源码；只用 Python 标准库，不联网。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path

SCHEMA = "light.semantic_freeze.baseline/v1"
DEFAULT_BASELINE = Path(__file__).resolve().parent / "semantic_freeze_baseline.json"

# keywords.py 中按层登记的集合名（顺序即报告顺序）
KEYWORD_LAYERS = (
    "KEYWORDS_DEFINE",
    "KEYWORDS_CONDITION",
    "KEYWORDS_LOOP",
    "KEYWORDS_FUNCTION",
    "KEYWORDS_TYPE",
    "KEYWORDS_EXCEPTION",
    "KEYWORDS_CLASS",
    "KEYWORDS_MODULE",
    "KEYWORDS_ASYNC",
    "KEYWORDS_GENERATOR",
    "KEYWORDS_MATCH",
    "KEYWORDS_CONTEXT",
    "KEYWORDS_EMBED",
    "KEYWORDS_FFI",
    "KEYWORDS_DECORATOR",
    "KEYWORDS_LOGIC",
    "KEYWORDS_SPECIAL",
    "KEYWORDS_RESERVED",
)


class ExtractError(Exception):
    """源文件缺失或结构无法解析。"""


def _read_text(path: Path) -> str:
    if not path.is_file():
        raise ExtractError(f"缺少真源文件: {path}")
    return path.read_text(encoding="utf-8-sig")


def _sha256_items(items) -> str:
    payload = "\n".join(sorted(items)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _face(items, source_file: str, detail: str):
    items = sorted(items)
    return {
        "count": len(items),
        "sha256": _sha256_items(items),
        "source": {"file": source_file, "detail": detail},
        "items": items,
    }


# ---------------------------------------------------------------------------
# 1. L0 核心字（docs/language/l0-core.md）
# ---------------------------------------------------------------------------
def _strip_code(cell: str) -> str:
    s = cell.strip()
    if s.startswith("`") and s.endswith("`") and len(s) >= 2:
        s = s[1:-1]
    return s


def extract_l0_core(root: Path):
    rel = "docs/language/l0-core.md"
    text = _read_text(root / rel)
    chars = []
    lines = []
    for lineno, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not (s.startswith("|") and s.endswith("|")):
            continue
        cells = [c.strip() for c in s[1:-1].split("|")]
        if len(cells) < 2:
            continue
        ch = _strip_code(cells[0])
        if len(ch) != 1:
            continue
        if ch in ("字", "-", "关键字") or set(ch) <= set("-: "):
            continue
        chars.append(ch)
        lines.append(lineno)
    if not chars:
        raise ExtractError(f"{rel} 中未解析到 L0 核心字表格行")
    face = _face(chars, rel, "表格行 `| `字` | 语义 |`（逐行 lineno 见 lines）")
    face["source"]["lines"] = lines
    return face, chars


# ---------------------------------------------------------------------------
# 2. 各层关键字（src/keywords.py 的集合字面量）
# ---------------------------------------------------------------------------
def _literal_set(node):
    try:
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("set", "frozenset") and len(node.args) == 1):
            val = ast.literal_eval(node.args[0])
        else:
            val = ast.literal_eval(node)
    except Exception:
        return None
    return val if isinstance(val, (set, frozenset)) else None


def extract_keywords(root: Path):
    rel = "src/keywords.py"
    tree = ast.parse(_read_text(root / rel), filename=rel)
    found = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        name = node.targets[0].id
        if name not in KEYWORD_LAYERS:
            continue
        val = _literal_set(node.value)
        if val is None:
            raise ExtractError(f"{rel}:{node.lineno} {name} 不是集合字面量，无法静态抽取")
        found[name] = (sorted(str(x) for x in val), node.lineno)
    missing = [n for n in KEYWORD_LAYERS if n not in found]
    if missing:
        raise ExtractError(f"{rel} 缺少层集合: {missing}")
    layers = {}
    for name in KEYWORD_LAYERS:
        items, lineno = found[name]
        layers[name] = _face(items, rel, f"顶层赋值 {name}（第 {lineno} 行）")
    return layers


# ---------------------------------------------------------------------------
# 3. 内建名（与 src/linter/builtins.py::get_builtin_names 同口径的静态抽取）
# ---------------------------------------------------------------------------
def _assign_literal(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tg in node.targets:
                if isinstance(tg, ast.Name) and tg.id == name:
                    try:
                        val = ast.literal_eval(node.value)
                        if val is None and isinstance(node.value, ast.Call):
                            val = ast.literal_eval(node.value.args[0])
                        return val, node.lineno
                    except Exception:
                        return _literal_set(node.value), node.lineno
    return None, None


def extract_builtins(root: Path):
    rel_b = "src/linter/builtins.py"
    tree_b = ast.parse(_read_text(root / rel_b), filename=rel_b)
    curated, curated_line = _assign_literal(tree_b, "_CURATED_BUILTIN_NAMES")
    if not isinstance(curated, (set, frozenset)):
        raise ExtractError(f"{rel_b} 缺少 _CURATED_BUILTIN_NAMES 集合字面量")

    def _small_set(name):
        val, _ = _assign_literal(tree_b, name)
        return set(val) if isinstance(val, (set, frozenset)) else set()

    unspellable = _small_set("_UNSPELLABLE_NAMES")
    unresolvable = _small_set("_UNRESOLVABLE_ALIASES")
    removed_raw, _ = _assign_literal(tree_b, "_CURATED_REMOVED")
    removed = set(removed_raw.keys()) if isinstance(removed_raw, dict) else set()

    rel_k = "src/keywords.py"
    tree_k = ast.parse(_read_text(root / rel_k), filename=rel_k)
    builtin_types = set()
    for node in tree_k.body:
        if isinstance(node, ast.Assign):
            for tg in node.targets:
                if isinstance(tg, ast.Name) and tg.id == "BUILTIN_TYPES":
                    v = _literal_set(node.value)
                    if v is None:
                        raise ExtractError(f"{rel_k}:{node.lineno} BUILTIN_TYPES 不是集合字面量")
                    builtin_types = set(v)
    if not builtin_types:
        raise ExtractError(f"{rel_k} 缺少 BUILTIN_TYPES 集合字面量")

    rel_cg = "src/code_generator.py"
    tree_cg = ast.parse(_read_text(root / rel_cg), filename=rel_cg)
    bm_keys = set()
    bm_line = None
    for node in ast.walk(tree_cg):
        if isinstance(node, ast.Assign):
            for tg in node.targets:
                if isinstance(tg, ast.Attribute) and tg.attr == "builtin_map":
                    if isinstance(node.value, ast.Dict):
                        if bm_line is None:
                            bm_line = node.lineno
                        for k in node.value.keys:
                            if isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value:
                                bm_keys.add(k.value)
    if not bm_keys:
        raise ExtractError(f"{rel_cg} 未找到 self.builtin_map 字典字面量")

    names = set(curated)
    names |= bm_keys
    names |= builtin_types
    names |= {"真", "假", "空", "True", "False", "None"}
    names -= (unspellable | unresolvable | removed)
    detail = (
        f"{rel_b}::_CURATED_BUILTIN_NAMES(第 {curated_line} 行) + "
        f"{rel_cg} self.builtin_map(第 {bm_line} 行起) + {rel_k}::BUILTIN_TYPES "
        f"− _UNSPELLABLE_NAMES/_UNRESOLVABLE_ALIASES/_CURATED_REMOVED"
    )
    return _face(names, rel_b, detail)


# ---------------------------------------------------------------------------
# 4. stdlib 顶层/子目录模块名（stdlib/**/*.light）
# ---------------------------------------------------------------------------
def extract_stdlib(root: Path):
    stdlib = root / "stdlib"
    if not stdlib.is_dir():
        raise ExtractError(f"缺少 stdlib 目录: {stdlib}")
    mods = []
    for p in sorted(stdlib.rglob("*.light")):
        rel = p.relative_to(stdlib).with_suffix("").as_posix()
        mods.append(rel)
    if not mods:
        raise ExtractError(f"{stdlib} 下没有 .light 模块")
    return _face(mods, "stdlib", "递归 glob `stdlib/**/*.light`，模块名=相对路径去 .light")


# ---------------------------------------------------------------------------
# 抽取 & 比对
# ---------------------------------------------------------------------------
def extract_all(root: Path) -> dict:
    l0_face, _ = extract_l0_core(root)
    return {
        "schema": SCHEMA,
        "l0_core_chars": l0_face,
        "keywords_by_layer": extract_keywords(root),
        "builtin_names": extract_builtins(root),
        "stdlib_modules": extract_stdlib(root),
    }


def git_head(root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(root),
            capture_output=True, text=True, timeout=10,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return "unknown(no-git)"


def build_baseline(root: Path) -> dict:
    data = extract_all(root)
    data["generated_from_commit"] = git_head(root)
    return data


def _diff_face(name: str, base_face: dict, cur_face: dict) -> dict:
    base_items = set(base_face.get("items") or [])
    cur_items = set(cur_face.get("items") or [])
    added = sorted(cur_items - base_items)
    removed = sorted(base_items - cur_items)
    renames = []
    # 仅当「一进一出且数量相同」时给出改名候选，避免把普通增删误标为改名
    if added and removed and len(added) == len(removed):
        renames = [f"{a} → {b}" for a, b in zip(removed, added)]
    return {
        "face": name,
        "ok": not added and not removed,
        "added": added,
        "removed": removed,
        "renamed_candidates": renames,
        "baseline_count": len(base_items),
        "current_count": len(cur_items),
    }


def compare(baseline: dict, current: dict) -> dict:
    diffs = []
    l0 = _diff_face("l0_core_chars", baseline.get("l0_core_chars", {}), current["l0_core_chars"])
    diffs.append(l0)
    base_kw = baseline.get("keywords_by_layer", {}) or {}
    cur_kw = current["keywords_by_layer"]
    for layer in sorted(set(base_kw) | set(cur_kw)):
        if layer not in cur_kw:
            diffs.append({"face": f"keywords_by_layer.{layer}", "ok": False,
                          "added": [], "removed": sorted((base_kw.get(layer) or {}).get("items") or []),
                          "renamed_candidates": [], "baseline_count": (base_kw.get(layer) or {}).get("count", 0),
                          "current_count": 0})
            continue
        if layer not in base_kw:
            diffs.append({"face": f"keywords_by_layer.{layer}", "ok": False,
                          "added": cur_kw[layer]["items"], "removed": [],
                          "renamed_candidates": [], "baseline_count": 0,
                          "current_count": cur_kw[layer]["count"]})
            continue
        diffs.append(_diff_face(f"keywords_by_layer.{layer}", base_kw[layer], cur_kw[layer]))
    diffs.append(_diff_face("builtin_names", baseline.get("builtin_names", {}), current["builtin_names"]))
    diffs.append(_diff_face("stdlib_modules", baseline.get("stdlib_modules", {}), current["stdlib_modules"]))
    ok = all(d["ok"] for d in diffs)
    return {"ok": ok, "diffs": diffs}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="光明 1.0 语义冻结面门禁")
    ap.add_argument("--root", default=None, help="仓库根目录（默认：本脚本上两级目录）")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--baseline", default=None, help="baseline JSON 路径（默认 tools/ci/semantic_freeze_baseline.json）")
    ap.add_argument("--write-baseline", metavar="PATH", default=None,
                    help="由当前仓现状生成 baseline 到 PATH 后退出（不改 src/）")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
    try:
        if args.write_baseline:
            data = build_baseline(root)
            out = Path(args.write_baseline)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
                           encoding="utf-8", newline="\n")
            if args.json:
                print(json.dumps({"ok": True, "wrote": str(out), "generated_from_commit": data["generated_from_commit"],
                                  "counts": _counts(data)}, ensure_ascii=False, indent=2))
            else:
                print(f"[语义冻结门禁] 已由脚本生成 baseline: {out}")
            return 0

        current = extract_all(root)
        baseline_path = Path(args.baseline) if args.baseline else root / "tools/ci/semantic_freeze_baseline.json"
        if not baseline_path.is_file():
            raise ExtractError(f"baseline 不存在: {baseline_path}")
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        if baseline.get("schema") != SCHEMA:
            raise ExtractError(f"baseline schema 不匹配: {baseline.get('schema')!r} != {SCHEMA!r}")
        cmp_res = compare(baseline, current)
        result = {
            "ok": cmp_res["ok"],
            "schema": SCHEMA,
            "root": str(root),
            "baseline": str(baseline_path),
            "generated_from_commit": baseline.get("generated_from_commit"),
            "counts": _counts(current),
            "diffs": cmp_res["diffs"],
        }
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            if result["ok"]:
                print("[语义冻结门禁] 通过：四类冻结面与基线完全一致。")
                print(f"  L0 核心字 {result['counts']['l0_core_chars']} / "
                      f"关键字层 {result['counts']['keywords_layers']} 层 / "
                      f"内建名 {result['counts']['builtin_names']} / "
                      f"stdlib 模块 {result['counts']['stdlib_modules']}")
            else:
                print("[语义冻结门禁] 失败：冻结面与基线存在差异（exit 1）")
                for d in cmp_res["diffs"]:
                    if d["ok"]:
                        continue
                    print(f"  ✗ {d['face']}（基线 {d['baseline_count']} → 当前 {d['current_count']}）")
                    for x in d["added"]:
                        print(f"      新增: {x}")
                    for x in d["removed"]:
                        print(f"      删除: {x}")
                    if d["renamed_candidates"]:
                        print(f"      改名候选: {', '.join(d['renamed_candidates'])}")
        return 0 if result["ok"] else 1
    except ExtractError as e:
        if args.json:
            print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        else:
            print(f"[语义冻结门禁] 参数/读取错误: {e}")
        return 2
    except Exception as e:  # noqa: BLE001
        if args.json:
            print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False, indent=2))
        else:
            print(f"[语义冻结门禁] 参数/读取错误: {type(e).__name__}: {e}")
        return 2


def _counts(data: dict) -> dict:
    kw = data.get("keywords_by_layer", {}) or {}
    return {
        "l0_core_chars": (data.get("l0_core_chars") or {}).get("count", 0),
        "keywords_layers": len(kw),
        "builtin_names": (data.get("builtin_names") or {}).get("count", 0),
        "stdlib_modules": (data.get("stdlib_modules") or {}).get("count", 0),
    }


if __name__ == "__main__":
    sys.exit(main())
