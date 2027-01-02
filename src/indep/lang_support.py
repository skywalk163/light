#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2F（T-1859）：独立编译器语言覆盖支持层。

职责：
  * 高频内建别名归一化（AST 级，仅改调用名；不重写 src 转译后端基线）；
  * 已知问题口径（docs/known_issues.md R135-A：语义分析器 v3 67/102 节点、
    21.1% 假阳性）——独立编译器不沿用该语义分析器；
  * 供 tools/ci/indep_lang_coverage.py 复用的静态支持分类辅助。

硬口径：
  * 只在 AST 调用节点上做安全的别名映射；模块自定义/显式导入的同名符号不覆盖；
  * 不伪造支持矩阵；未覆盖项明确标 partial/missing。
"""

from __future__ import annotations

import dataclasses
from typing import Any

SCHEMA = "light.indep.lang_support/v1"
KNOWN_ISSUES_SOURCE = "docs/known_issues.md:46（R135-A 残留登记）"
SEMANTIC_ANALYZER_V3_NODE_COVERAGE = "67/102"
SEMANTIC_ANALYZER_V3_FALSE_POSITIVE_RATE = "21.1%（63/298 文件）"
INDEP_COMPILER_USES_SEMANTIC_ANALYZER = False

# 高频内建别名归一化：把闭包中实际出现、但 typed codegen 未注册的调用名
# 映射到已支持的同义内建名（只做名字归一化，不改变语义实现）。
# 注意：仅当模块没有自定义段落/显式导入同名符号时才生效（避免劫持用户定义）。
BUILTIN_ALIASES: dict[str, str] = {
    "去空白": "去除空白",
    "去除首尾空白": "去除空白",
    "去空格": "去除空白",
    "去除左侧空白": "lstrip",
    "去除右侧空白": "rstrip",
    "字符串对齐右": "右对齐",
    "字符串对齐左": "左对齐",
    "字符串计数": "计数",
    "路径连接": "连接路径",
}

# 说明：字典值列表（runtime dv_dict_values 已存在但 codegen_typed 未注册分支）、
# 字典项列表、字符串全数字、创建临时目录等仍为缺口，不在此做假别名。
KNOWN_UNREGISTERED_BUILTINS: dict[str, str] = {
    "字典值列表": "runtime_typed.c 已有 dv_dict_values，但 codegen_typed.py 未注册内置分支（codegen 文件不在 T-1859 paths）",
    "字典项列表": "runtime_typed.c 无 dv_dict_items 对应符号",
    "字符串全数字": "codegen_typed.py 未注册字符串全数字分支",
    "创建临时目录": "codegen_typed.py/ runtime 未注册创建临时目录原生分支",
}


def _collect_shadowed_names(module: Any) -> set[str]:
    """收集模块内自定义段落/类名与显式导入名；别名映射不得覆盖它们。"""
    shadowed: set[str] = set()
    try:
        for seg in getattr(module, "segments", None) or []:
            n = getattr(seg, "name", None)
            if n:
                shadowed.add(str(n))
        for cls in getattr(module, "classes", None) or []:
            n = getattr(cls, "name", None)
            if n:
                shadowed.add(str(n))
        for imp in getattr(module, "imports", None) or []:
            for n in getattr(imp, "names", None) or []:
                if n:
                    shadowed.add(str(n))
        # 变量声明/参数同名同样视为影子符号（保守：模块内任一声明都不劫持）
        for node in _walk_nodes(module, set()):
            if type(node).__name__ in ("VariableDeclaration", "Parameter", "Assignment"):
                n = getattr(node, "name", None)
                if isinstance(n, str) and n:
                    shadowed.add(n)
    except Exception:
        pass
    return shadowed


def _iter_child_nodes(node: Any, seen: set[int]):
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return
    oid = id(node)
    if oid in seen:
        return
    seen.add(oid)
    for f in dataclasses.fields(node):
        try:
            val = getattr(node, f.name)
        except Exception:
            continue
        yield val


def _walk_nodes(obj: Any, seen: set[int]):
    if obj is None:
        return
    if isinstance(obj, (str, int, float, bool, bytes)):
        return
    if isinstance(obj, (list, tuple, set)):
        for x in obj:
            yield from _walk_nodes(x, seen)
        return
    if isinstance(obj, dict):
        for x in obj.values():
            yield from _walk_nodes(x, seen)
        return
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        yield obj
        for child in _iter_child_nodes(obj, seen):
            yield from _walk_nodes(child, seen)


def rewrite_builtin_aliases(module: Any) -> dict:
    """在已适配的 ast_nodes.Module 上做内建别名归一化（返回统计）。"""
    shadowed = _collect_shadowed_names(module)
    rewritten: list[dict] = []
    seen: set[int] = set()
    for node in _walk_nodes(module, seen):
        if type(node).__name__ != "FunctionCall":
            continue
        try:
            name_node = getattr(node, "name", None)
            if name_node is None or not hasattr(name_node, "name"):
                continue
            # 仅改写带括号的真实调用；不带括号的裸标识符可能是变量/零参段落引用
            if not getattr(node, "带括号", False):
                continue
            old = getattr(name_node, "name", None)
            if not isinstance(old, str) or old not in BUILTIN_ALIASES:
                continue
            if old in shadowed:
                continue
            new = BUILTIN_ALIASES[old]
            name_node.name = new
            rewritten.append({"from": old, "to": new})
        except Exception:
            continue
    return {"rewritten": rewritten, "count": len(rewritten), "shadowed": sorted(shadowed)}


def normalize_source(module: Any) -> dict:
    """兼容入口：返回 rewrite_builtin_aliases 的统计。"""
    return rewrite_builtin_aliases(module)
