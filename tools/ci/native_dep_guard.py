#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""光明原生化依赖门禁：扫描 .light 入口的依赖闭包，命中 Python 生态依赖即失败。

方法（对齐 docs/光明原生化路线图.md §1）：
  1. 从入口 .light 出发，正则提取导入语句（从 X 导入 / 导入 X / 导 X 自 Y / 导入 符号 从 X /
     导入 Python: X（显式标记为 Python 依赖）），按文件内行号记录引用点；
  2. 对每个导入模块名，尝试在「当前文件目录 → 入口目录 → 入口上级 src → <root>/stdlib 及其子目录」
     查找 `<模块名>.light`；找到则加入闭包继续扫描；
  3. 找不到 .light 源时，用 ``importlib.util.find_spec`` 判断是否为 Python 生态模块（含内建/标准库/
     三方包）；命中即记为 Python 依赖（逐项列出模块 / 引入方 file:line / 引用点数）；
  4. 白名单 ``--allow``（默认空）中的模块记为 allowed=True，不导致失败。

用法::
    python tools/ci/native_dep_guard.py --entry ../lightharness/src/总入口.light --root .
    python tools/ci/native_dep_guard.py --entry X.light --json
    python tools/ci/native_dep_guard.py --entry X.light --allow allow.txt

退出码：0 无（非白名单的）Python 生态依赖 / 1 命中即列项失败 / 2 参数或读取错误。
纯 Python 标准库实现，不联网；不修改任何文件。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

SCHEMA = "light.native_dep_guard/v1"

_IDENT = r"[^\s《》,，。：:；;（）()]+"


def _strip_comment(line: str) -> str:
    """去掉行内 # 注释（粗略：不处理引号内的 #，对导入行足够）。"""
    out = []
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            out.append(c)
            if c == quote:
                quote = None
        else:
            if c in ("\"", "'"):
                quote = c
                out.append(c)
            elif c == "#":
                break
            else:
                out.append(c)
        i += 1
    return "".join(out)


def extract_imports_from_source(source: str):
    """返回 [(module_name, lineno, line_text)]；module_name 为 'Python:xxx' 表示显式 Python 嵌入导入。"""
    results = []
    for lineno, raw in enumerate(source.splitlines(), 1):
        if raw[:1] in (" ", "\t"):
            continue  # 只统计模块顶层导入（与 ModuleResolver 口径一致）
        line = _strip_comment(raw).strip()
        if not line:
            continue
        # 从 X 导入 ... / 从《X》导入 ...
        m = re.match(r"^从\s*《?\s*(%s)" % _IDENT, line)
        if m:
            results.append((m.group(1).strip("。"), lineno, raw.strip()))
            continue
        # 导 别名 自 X / 导 别名 自《X》
        m = re.match(r"^导\s+(%s)\s+自\s*《?\s*(%s)" % (_IDENT, _IDENT), line)
        if m:
            results.append((m.group(2).strip("。"), lineno, raw.strip()))
            continue
        # 导入 ...
        if line.startswith("导入") and not line.startswith("导入导"):
            tail = line[2:].strip()
            m = re.match(r"^(Python|C)\s*[：:]\s*(.*)$", tail)
            if m:
                lang, rest = m.group(1), m.group(2).strip()
                if lang == "Python":
                    name = rest.split()[0] if rest.split() else ""
                    results.append(("Python:" + (name or "?"), lineno, raw.strip()))
                continue
            # 倒装：导入 符号 从 X
            m = re.search(r"从\s*《?\s*(%s)" % _IDENT, tail)
            if m:
                results.append((m.group(1).strip("。"), lineno, raw.strip()))
                continue
            for part in re.split(r"[，,]", tail):
                part = part.strip().rstrip("。").strip()
                if not part:
                    continue
                mm = re.match(r"^《?\s*(%s)" % _IDENT, part)
                if mm:
                    results.append((mm.group(1).strip("。"), lineno, raw.strip()))
    return results


def _find_light(module_name: str, from_dir: Path, search_roots):
    """在 from_dir 与 search_roots 中查 `<module>.light`（支持只读库目录子目录递归）。"""
    rel = module_name.replace(".", "/")
    # 先找 from_dir 平层（入口同目录模块优先）
    cand = from_dir / (module_name + ".light")
    if cand.is_file():
        return cand.resolve()
    cand = from_dir / (module_name.replace(".", "/") + ".light")
    if cand.is_file():
        return cand.resolve()
    for root in search_roots:
        root = Path(root)
        if not root.is_dir():
            continue
        cand = root / (module_name + ".light")
        if cand.is_file():
            return cand.resolve()
        if root.name in ("stdlib", "contrib"):
            # 子目录模块（如 分布式/节点网络）
            for p in root.rglob("*.light"):
                if p.stem == module_name.replace(".", "/").split("/")[-1] and p.stem == module_name:
                    return p.resolve()
            for p in root.rglob(rel + ".light"):
                if p.is_file():
                    return p.resolve()
    return None


def _python_spec(module_name: str):
    base = module_name.split(".")[0]
    try:
        spec = importlib.util.find_spec(base)
    except Exception:
        return None
    if spec is None:
        return None
    if spec.origin:
        return spec.origin
    if base in sys.builtin_module_names:
        return "builtin"
    return "found"


def scan(entry: Path, root: Path, allow=None, extra_search=None):
    allow = set(allow or [])
    entry = entry.resolve()
    root = root.resolve()
    search_roots = []
    if extra_search:
        search_roots.extend(str(Path(p).resolve()) for p in extra_search)
    search_roots.extend([
        str(entry.parent),
        str(entry.parent.parent / "src"),
        str(root / "stdlib"),
        str(root / "contrib"),
    ])
    # 去重保序
    seen = set()
    search_roots = [s for s in search_roots if not (s in seen or seen.add(s))]

    queue = [entry]
    visited = set()
    closure_modules = []
    python_refs = {}  # module -> {"refs": [...], "spec": str|None}
    unresolved = {}   # module -> refs

    while queue:
        cur = queue.pop(0)
        cur = cur.resolve()
        if cur in visited:
            continue
        visited.add(cur)
        try:
            src = cur.read_text(encoding="utf-8-sig")
        except Exception as e:
            raise RuntimeError(f"读取失败 {cur}: {e}")
        closure_modules.append(cur.name)
        for mod, lineno, text in extract_imports_from_source(src):
            if not mod:
                continue
            if mod.startswith("Python:"):
                rec = python_refs.setdefault(mod, {"refs": [], "spec": "explicit 导入 Python"})
                rec["refs"].append({"file": _rel(cur, root, entry), "line": lineno, "text": text})
                continue
            found = _find_light(mod, cur.parent, search_roots)
            if found is not None:
                if found not in visited:
                    queue.append(found)
                continue
            spec = _python_spec(mod)
            if spec is not None:
                rec = python_refs.setdefault(mod, {"refs": [], "spec": spec})
                rec["refs"].append({"file": _rel(cur, root, entry), "line": lineno, "text": text})
            else:
                unresolved.setdefault(mod, []).append(
                    {"file": _rel(cur, root, entry), "line": lineno, "text": text})

    deps = []
    ok = True
    for mod in sorted(python_refs):
        rec = python_refs[mod]
        allowed = mod in allow
        if not allowed:
            ok = False
        deps.append({
            "module": mod,
            "allowed": allowed,
            "points": len(rec["refs"]),
            "spec": rec["spec"],
            "references": rec["refs"],
        })
    return {
        "schema": SCHEMA,
        "ok": ok,
        "entry": str(entry),
        "root": str(root),
        "closure_light_count": len(visited),
        "closure_modules": closure_modules,
        "python_dependencies": deps,
        "unresolved": [{"module": k, "points": len(v), "references": v} for k, v in sorted(unresolved.items())],
        "allow": sorted(allow),
    }


def _rel(path: Path, root: Path, entry: Path):
    for base in (root, entry.parent.parent, entry.parent):
        try:
            return path.relative_to(base).as_posix()
        except Exception:
            pass
    return path.as_posix()


def load_allow(path):
    if not path:
        return set()
    p = Path(path)
    if not p.is_file():
        raise RuntimeError(f"白名单文件不存在: {p}")
    out = set()
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.add(s.split()[0])
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="光明原生化依赖门禁（扫描 .light 依赖闭包的 Python 生态依赖）")
    ap.add_argument("--entry", default=None, help="入口 .light 文件（默认 <root>/../lightharness/src/总入口.light）")
    ap.add_argument("--root", default=None, help="light 仓根目录（默认本脚本上两级）")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--allow", default=None, help="白名单文件（默认空；每行一个模块名，# 注释）")
    ap.add_argument("--extra-search", action="append", default=None, help="额外 .light 搜索目录（可重复）")
    args = ap.parse_args(argv)
    try:
        root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
        if args.entry:
            entry = Path(args.entry)
        else:
            entry = root.parent / "lightharness" / "src" / "总入口.light"
        if not entry.is_file():
            raise RuntimeError(f"入口 .light 不存在: {entry}")
        allow = load_allow(args.allow)
        result = scan(entry, root, allow=allow, extra_search=args.extra_search)
    except Exception as e:  # noqa: BLE001
        if args.json:
            print(json.dumps({"schema": SCHEMA, "ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        else:
            print(f"[原生依赖门禁] 参数/读取错误: {e}")
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"[原生依赖门禁] 入口: {result['entry']}")
        print(f"[原生依赖门禁] 闭包 .light 模块数: {result['closure_light_count']}")
        deps = result["python_dependencies"]
        if not deps:
            print("[原生依赖门禁] 通过：依赖闭包内无 Python 生态依赖。")
        else:
            for d in deps:
                mark = "ALLOWED" if d["allowed"] else "HIT"
                print(f"  [{mark}] {d['module']}  （引用点 {d['points']}，spec={d['spec']}）")
                for ref in d["references"]:
                    print(f"      {ref['file']}:{ref['line']}  {ref['text']}")
            if result["ok"]:
                print("[原生依赖门禁] 通过：全部 Python 生态依赖均在 --allow 白名单内。")
            else:
                print("[原生依赖门禁] 失败：命中非白名单 Python 生态依赖（exit 1）。")
        if result["unresolved"]:
            print(f"[原生依赖门禁] 提示：{len(result['unresolved'])} 个未解析到 .light 且非 Python 生态的名字（不计入门禁）:")
            for u in result["unresolved"][:20]:
                print(f"      {u['module']}（引用点 {u['points']}）")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
