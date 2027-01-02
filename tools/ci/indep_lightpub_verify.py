#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-1870（ADR-3G1）：lightpub 清单逐库原生腿验证。

读取阶段 0（0B）产出 `reports/light_indep/0b_lightpub_inventory.csv`（114 行：
文档 109 项 + stdlib/lightpub 54 个 Python 模块去重），逐库给出原生腿状态：

  * 有 `stdlib/<库>.light` 或 `stdlib/lightpub/<库>.light` 的条目：真实调用
    `src.indep.native_runner`（llvm-typed 原生可执行）编译并运行探针：
      - 5 个阶段 0「原生可编」核心库（JSON/哈希/数据结构/文件系统/正则表达式）
        使用带期望输出的对拍探针（输出逐字相等才算对拍通过）；
      - 其余有 `.light` 的条目只做导入/启动烟测（可编可跑；不冒充完整语义对拍）。
  * 无 `.light` 的条目：按阶段 0 分类显式标记（仅文档规划 / 明确拒绝 /
    缺纯光明门面 / 待确认），不静默回退 Python，也不写通过。
  * 超预算降级：候选按「核心可编库 → lightharness 闭包同名模块 → 其余」排序；
    预算耗尽后剩余候选明确标 `未验证（超预算降级）`，保留阶段 0 分类，不冒充已验证。

口径纪律：`docs/lightpub` 109 篇文档 != `stdlib/lightpub` 54 个 Python 模块
!= `stdlib/lightpub` 0 个 `.light` 实现；报告分列计数，不承诺 100/109 全绿。
只读清单/标准库，不修改产品实现。
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import sys
import tempfile
import time
from pathlib import Path

SCHEMA = "light.indep.lightpub_native_status/v1"
TASK = "T-1870"

CORE_PROBES = {
    "JSON": (
        '''从 JSON 导入 解析JSON, 序列化JSON
段落 主:
  设 v 为 解析JSON("{\\"a\\":1,\\"b\\":[2,3]}")
  设 a 为 字典获取(v, "a", -1) 加 0
  设 b 为 字典获取(v, "b", 空)
  打印(转字符串(a) 加上 ":" 加上 转字符串(长(b)) 加上 ":" 加上 序列化JSON(["x": a]))
''',
        '1:2:{"x": 1}\n',
    ),
    "哈希": (
        '''从 哈希 导入 SHA256, Base64编码
段落 主:
  打印(SHA256("abc"))
  打印(Base64编码("abc"))
''',
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad\nYWJj\n",
    ),
    "数据结构": (
        '''从 数据结构 导入 创建栈, 压入, 弹出, 栈大小
段落 主:
  设 s 为 创建栈()
  压入(s, 1)
  压入(s, 2)
  打印(转字符串(栈大小(s)) 加上 ":" 加上 转字符串(弹出(s)))
''',
        "2:[1]\n",
    ),
    "文件系统": (
        '''从 文件系统 导入 写入文件, 读取文件
段落 主:
  写入文件("__PROBE_FILE__", "FS_OK")
  打印(读取文件("__PROBE_FILE__"))
''',
        "FS_OK\n",
    ),
    "正则表达式": (
        '''从 正则表达式 导入 验证数字
段落 主:
  打印(转字符串(验证数字("12345")))
  打印(转字符串(验证数字("abc")))
''',
        "真\n假\n",
    ),
}


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _norm(s: str, limit: int = 600) -> str:
    s = (s or "").replace("\r\n", "\n").strip()
    if len(s) > limit:
        s = s[:limit] + "…"
    return s


def _find_light(repo: Path, name: str) -> str | None:
    for rel in (f"stdlib/{name}.light", f"stdlib/lightpub/{name}.light"):
        if (repo / rel).is_file():
            return rel
    return None


def _load_lh_names(repo: Path) -> set[str]:
    p = repo / "reports" / "light_indep" / "0b_lh_stdlib_inventory.csv"
    names: set[str] = set()
    if p.is_file():
        try:
            with p.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    n = (row.get("库名") or row.get("名称") or "").strip()
                    if n:
                        names.add(n)
        except OSError:
            pass
    return names


def _run_probe(repo: Path, name: str, light_rel: str, tmp_root: Path, timeout: float):
    """真实编译并运行原生探针，返回 (ok, kind, detail, stdout, error)。"""
    sys.path.insert(0, str(repo))
    from src.indep import native_runner as nr  # 延迟导入，保证 --repo 生效

    probe_dir = Path(tempfile.mkdtemp(prefix="lh_native_", dir=str(tmp_root)))
    probe_file = probe_dir / "probe_verify.light"  # 不与应用库同名，避免遮蔽导入模块
    if name in CORE_PROBES:
        kind = "parity_expected"
        src, expected = CORE_PROBES[name]
        if name == "文件系统":
            src = src.replace("__PROBE_FILE__", str(probe_dir / "fs_probe.txt"))
    else:
        kind = "import_smoke"
        expected = None
        src = f'导入 {name}\n段落 主:\n  打印("IMPORT_OK")\n'
    probe_file.write_text(src, encoding="utf-8", newline="\n")
    t0 = time.perf_counter()
    try:
        r = nr.run_native_file(
            str(probe_file), stdlib_dir=str(repo / "stdlib"),
            timeout=timeout, optimize_level=0,
        )
    except Exception as e:  # 编译/运行失败必须显式记录，绝不当作通过
        return False, kind, f"{type(e).__name__}: {_norm(str(e), 500)}", "", _norm(str(e), 500)
    dt = round(time.perf_counter() - t0, 3)
    rc = r.get("rc")
    out = r.get("stdout") or ""
    err = r.get("stderr") or ""
    if rc != 0:
        return False, kind, f"rc={rc} ({dt}s): {_norm(err or out, 500)}", out, _norm(err, 500)
    if kind == "parity_expected":
        if out == expected:
            return True, kind, f"对拍输出逐字一致（{dt}s）: {out!r}", out, ""
        return False, kind, f"对拍不一致（{dt}s）: 期望 {expected!r} 实际 {out!r}", out, ""
    if "IMPORT_OK" in out:
        return True, kind, f"原生可编可跑（导入烟测 {dt}s，未做完整语义对拍）", out, ""
    return False, kind, f"烟测未输出 IMPORT_OK（rc=0, {dt}s）: {out!r}", out, ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="T-1870 ADR-3G1 lightpub 原生腿验证")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--inventory", default="reports/light_indep/0b_lightpub_inventory.csv")
    ap.add_argument("--out", default="reports/light_indep/3g1_lightpub_status.json")
    ap.add_argument("--budget-seconds", type=float, default=90.0)
    ap.add_argument("--probe-timeout", type=float, default=30.0)
    ap.add_argument("--only", default="", help="只验证指定库名（逗号分隔）；仍输出完整清单行")
    ap.add_argument("--budget-note", default="")
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve()
    inv_path = (repo / args.inventory).resolve() if not os.path.isabs(args.inventory) else Path(args.inventory)
    out_path = (repo / args.out).resolve() if not os.path.isabs(args.out) else Path(args.out)
    if not inv_path.is_file():
        print(f"[3g1] 缺少阶段 0 清单: {inv_path}", file=sys.stderr)
        return 2
    with inv_path.open(encoding="utf-8-sig", newline="") as f:
        inv_rows = list(csv.DictReader(f))
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    lh_names = _load_lh_names(repo)

    doc_count = len([p for p in (repo / "docs" / "lightpub").glob("*.md")
                     if p.name.lower() != "readme.md"]) if (repo / "docs" / "lightpub").is_dir() else 0
    py_mods = [p for p in (repo / "stdlib" / "lightpub").glob("*.py") if not p.name.startswith("_")] \
        if (repo / "stdlib" / "lightpub").is_dir() else []
    lpub_light_count = len(list((repo / "stdlib" / "lightpub").glob("*.light"))) \
        if (repo / "stdlib" / "lightpub").is_dir() else 0

    # 为有 .light 的候选排序：核心 5 → lightharness 闭包同名 → 其余（清单顺序）
    candidates = []
    for i, row in enumerate(inv_rows):
        name = (row.get("库名") or "").strip()
        if not name:
            continue
        light_rel = _find_light(repo, name)
        if light_rel:
            if name in CORE_PROBES:
                pri = (0, list(CORE_PROBES).index(name), i)
            elif name in lh_names:
                pri = (1, i, i)
            else:
                pri = (2, i, i)
            candidates.append((pri, name, light_rel))
    candidates.sort(key=lambda x: x[0])

    results: dict[str, dict] = {}
    t_start = time.perf_counter()
    executed = 0
    stopped_by_budget = False
    tmp_root = Path(tempfile.mkdtemp(prefix="lightpub_verify_"))
    try:
        for _pri, name, light_rel in candidates:
            if only and name not in only:
                # --only 模式下其他候选不耗预算，交给下方通用未验证/阶段0标记
                continue
            elapsed = time.perf_counter() - t_start
            if elapsed >= args.budget_seconds:
                stopped_by_budget = True
                results[name] = {
                    "native_status": "未验证（超预算降级）",
                    "reason": f"验证预算 {args.budget_seconds:g}s 用尽（已耗时 {elapsed:.1f}s），"
                              "保留阶段 0 分类，未运行原生验证",
                    "evidence_command": f'python3 tools/ci/indep_lightpub_verify.py --only "{name}" --budget-seconds 60',
                    "evidence_summary": "未运行（超预算降级；不冒充通过）",
                    "probe_kind": "skipped_budget",
                    "stdout": "", "error": "",
                    "fallback_allowed": False,
                }
                continue
            ok, kind, detail, out, err = _run_probe(repo, name, light_rel, tmp_root, args.probe_timeout)
            executed += 1
            if ok:
                status = "对拍通过" if kind == "parity_expected" else "可编可跑（导入烟测，未完整对拍）"
            else:
                status = "不可原生"
            results[name] = {
                "native_status": status,
                "reason": detail,
                "evidence_command": f'python3 tools/ci/indep_lightpub_verify.py --only "{name}" --budget-seconds 60',
                "evidence_summary": detail,
                "probe_kind": kind,
                "stdout": _norm(out, 300),
                "error": _norm(err, 300),
                "fallback_allowed": False,
            }
    finally:
        import shutil
        shutil.rmtree(tmp_root, ignore_errors=True)

    rows_out = []
    status_counts: dict[str, int] = {}
    for row in inv_rows:
        name = (row.get("库名") or "").strip()
        if not name:
            continue
        cls = (row.get("分类") or "").strip()
        light_rel = _find_light(repo, name)
        entry = {
            "name": name,
            "doc_path": (row.get("文档路径") or "").strip(),
            "doc_status": (row.get("文档状态") or "").strip(),
            "py_impl_path": (row.get("py实现路径") or "").strip(),
            "python_deps_third_party": (row.get("py第三方依赖") or "").strip(),
            "python_deps_stdlib": (row.get("py标准库依赖") or "").strip(),
            "stage0_classification": cls,
            "native_light_path": light_rel or "",
            "fallback_allowed": False,
        }
        if name in results:
            entry.update(results[name])
        elif only:
            entry.update({
                "native_status": "未验证（本次 --only 未选中）",
                "reason": "本次 --only 过滤未验证该库；保留清单记录",
                "evidence_command": f'python3 tools/ci/indep_lightpub_verify.py --only "{name}" --budget-seconds 60',
                "evidence_summary": "未运行（--only 过滤）",
                "probe_kind": "not_selected",
                "stdout": "", "error": "",
                "fallback_allowed": False,
            })
        elif cls == "仅文档规划、无实现":
            entry.update({
                "native_status": "无实现（仅文档规划）",
                "reason": "阶段 0 分类=仅文档规划、无实现；既有文档无 py/.light 实现，不存在可原生对象",
                "evidence_command": f"阶段0清单行：{row.get('库名')} → {row.get('证据','')}",
                "evidence_summary": _norm(row.get("证据") or "仅文档规划、无实现", 300),
                "probe_kind": "not_applicable",
                "stdout": "", "error": "", "fallback_allowed": False,
            })
        elif cls == "明确拒绝":
            entry.update({
                "native_status": "明确拒绝（仅Python桥接，不回退）",
                "reason": "阶段 0 分类=明确拒绝：依赖 Python 生态/三方包，明确不做原生替代，保留 Python 桥接",
                "evidence_command": f"阶段0清单行：{row.get('库名')} → {row.get('证据','')}",
                "evidence_summary": _norm(row.get("证据") or "明确拒绝", 300),
                "probe_kind": "rejected_python_only",
                "stdout": "", "error": "", "fallback_allowed": False,
            })
        elif cls == "需补门面":
            entry.update({
                "native_status": "缺纯光明门面（仅Python桥接，未回退）",
                "reason": "阶段 0 分类=需补门面且未发现对应 .light；不静默回退 Python，登记后续补门面",
                "evidence_command": f"阶段0清单行：{row.get('库名')} → {row.get('证据','')}",
                "evidence_summary": _norm(row.get("证据") or "需补门面", 300),
                "probe_kind": "missing_facade",
                "stdout": "", "error": "", "fallback_allowed": False,
            })
        elif cls == "待确认":
            entry.update({
                "native_status": "未验证（待确认，无 .light 门面）",
                "reason": "阶段 0 分类=待确认且无 .light 实现；未验证，不写通过",
                "evidence_command": f"阶段0清单行：{row.get('库名')} → {row.get('证据','')}",
                "evidence_summary": _norm(row.get("证据") or "待确认", 300),
                "probe_kind": "unverified_pending",
                "stdout": "", "error": "", "fallback_allowed": False,
            })
        elif cls == "原生可编":
            entry.update({
                "native_status": "不可原生（阶段 0 声称原生可编但缺 .light 文件）",
                "reason": "未找到 stdlib/<名>.light 或 stdlib/lightpub/<名>.light；登记为待修复，不伪装通过",
                "evidence_command": f"阶段0清单行：{row.get('库名')} → {row.get('证据','')}",
                "evidence_summary": "缺 .light 实现文件",
                "probe_kind": "missing_light",
                "stdout": "", "error": "", "fallback_allowed": False,
            })
        else:
            entry.update({
                "native_status": "未验证（阶段 0 分类未识别）",
                "reason": f"分类 {cls!r} 未在脚本映射内；显式标未验证",
                "evidence_command": f"阶段0清单行：{row.get('库名')}",
                "evidence_summary": "未验证",
                "probe_kind": "unknown_class",
                "stdout": "", "error": "", "fallback_allowed": False,
            })
        status_counts[entry["native_status"]] = status_counts.get(entry["native_status"], 0) + 1
        rows_out.append(entry)

    elapsed_total = round(time.perf_counter() - t_start, 3)
    verified_names = [r["name"] for r in rows_out if r["native_status"] in
                      ("对拍通过", "可编可跑（导入烟测，未完整对拍）")]
    report = {
        "schema": SCHEMA,
        "task": TASK,
        "title": "ADR-3G1 lightpub 原生验证",
        "generated_at": _now(),
        "source_inventory": args.inventory,
        "methodology": {
            "inventory_rows": len(inv_rows),
            "docs_lightpub_md_count": doc_count,
            "stdlib_lightpub_python_module_count": len(py_mods),
            "stdlib_lightpub_light_count": lpub_light_count,
            "disclaimer": "文档 109 项 != Python 模块 54 个 != stdlib/lightpub 0 个 .light；"
                          "原生替代只按实际 .light 编译/运行/对拍结果计数，不承诺 100/109 全绿；"
                          "不可原生项不静默回退 Python。",
            "probe_rule": "核心 5 库用带期望输出的对拍探针（逐字相等）；其余 .light 导入烟测；"
                          "无 .light 按阶段 0 分类显式标未验证/缺门面/拒绝；超预算候选标未验证。",
            "budget_seconds": args.budget_seconds,
            "budget_note": args.budget_note,
            "mode": "full_attempted" if not stopped_by_budget else "degraded_budget",
            "executed_probe_count": executed,
            "elapsed_seconds": elapsed_total,
        },
        "counts": {
            "stage0_classification": _count_by(rows_out, "stage0_classification"),
            "native_status": status_counts,
            "with_native_light": sum(1 for r in rows_out if r["native_light_path"]),
            "verified_native": len(verified_names),
            "unverified_or_not_native": len(rows_out) - len(verified_names),
        },
        "verified_native_names": verified_names,
        "rows": rows_out,
        "unverified_disclosure": (
            "仅统计真实执行成功项；未验证/不可原生/无实现/明确拒绝/缺门面均显式标注，"
            "没有静默回退 Python，也没有把阶段 0 文档数当实现数。"
        ),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    print(json.dumps({
        "status": "ok",
        "out": str(out_path),
        "rows": len(rows_out),
        "verified_native": len(verified_names),
        "mode": report["methodology"]["mode"],
        "counts": status_counts,
    }, ensure_ascii=False))
    return 0


def _count_by(rows, key):
    d = {}
    for r in rows:
        v = r.get(key, "")
        d[v] = d.get(v, 0) + 1
    return d


if __name__ == "__main__":
    raise SystemExit(main())
