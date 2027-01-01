#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-0G CLI 兼容矩阵校验工具（T-1849，纯标准库）。

职责：
1. 从 ``cli/light.py`` 顶层 argparse 子命令解析器静态提取真实子命令集合
   （并补上 ``src/feedback_collector.py::setup_feedback_subparser`` 动态注册的
   ``feedback``），不导入、不执行 CLI，避免依赖测试环境。
2. 校验 ``reports/light_indep/0g_cli_matrix.json``：
   - 实际子命令零遗漏、零多余；卡面 22 条全部在矩阵中登记；
   - 每行都有归属（owner）、目标阶段（target_stage）、分类与依据；
   - 汇总计数与逐行数据一致；
   - --stdlib-dir 契约、两个 Python runner 替换方案、lightharness 修改预算、
     D13 native_stubs 策略、D12 发布链衔接、测试基线复跑口径字段齐全。
3. 校验 ``reports/light_indep/0g_plugin_py_deps.json`` 覆盖 JEPA / DSH插件桥 /
   运行时Python / HARNESS_NATIVE_RUNTIME 分支等已知依赖。

用法::

    python tools/ci/indep_cli_matrix.py --check
    python tools/ci/indep_cli_matrix.py --check --json
    python tools/ci/indep_cli_matrix.py --print-subcommands

退出码：0 校验通过；1 校验失败；2 参数或文件读取错误。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter
from pathlib import Path

SCHEMA_MATRIX = "light.indep.cli_matrix.v1"
SCHEMA_PLUGIN_DEPS = "light.indep.plugin_py_deps.v1"

CARD_SUBCOMMANDS = [
    "ai", "ast", "check", "compile", "doc", "fmt", "harness", "init",
    "install", "lsp", "patch", "pkg", "profile", "publish", "py2light",
    "repl", "spec", "symbols", "test", "tokens", "tutorial", "type-check",
]
EXPECTED_ACTUAL_SUBCOMMANDS = sorted(CARD_SUBCOMMANDS + ["run", "feedback"])
VALID_CATEGORIES = (
    "native_no_python",
    "python_compat_explicit",
    "defer_or_delete",
)
VALID_PLUGIN_CLASSES = ("must_native", "python_compat", "test_only")
REQUIRED_PLUGIN_IDS = (
    "jepa-harness-py-hashlib",
    "dsh-bridge-test-harness-py",
    "runtime-python-plugin-default-interpreter",
    "host-native-runtime-env-branches",
)
MATRIX_REL = Path("reports/light_indep/0g_cli_matrix.json")
PLUGIN_REL = Path("reports/light_indep/0g_plugin_py_deps.json")
ADR_REL = Path("docs/独立化/ADR-0G-CLI与runner兼容面D10.md")


# ---------------------------------------------------------------------------
# 静态提取
# ---------------------------------------------------------------------------

def _add_parser_names(tree: ast.AST, var_name: str) -> list[str]:
    names = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_parser"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == var_name
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            names.append(node.args[0].value)
    return names


def _top_level_subparser_var(tree: ast.Module) -> str:
    """找出顶层 subparsers 变量：绑定 add_subparsers 且拥有最多 add_parser 子命令。"""
    candidates = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "add_subparsers"):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    candidates.append(target.id)
    if not candidates:
        raise ValueError("cli/light.py 未找到顶层 add_subparsers 赋值")
    best = max(candidates, key=lambda v: len(_add_parser_names(tree, v)))
    return best


def extract_feedback_subcommands(repo_root: Path) -> list[str]:
    fb = repo_root / "src" / "feedback_collector.py"
    if not fb.is_file():
        return []
    tree = ast.parse(fb.read_text(encoding="utf-8"), filename=str(fb))
    names = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "setup_feedback_subparser":
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "add_parser"
                        and sub.args
                        and isinstance(sub.args[0], ast.Constant)
                        and isinstance(sub.args[0].value, str)):
                    names.append(sub.args[0].value)
    return names


def extract_cli_subcommands(repo_root: Path) -> list[str]:
    """返回 cli/light.py 顶层子命令名（源码顺序），含动态注册的 feedback。"""
    cli = repo_root / "cli" / "light.py"
    tree = ast.parse(cli.read_text(encoding="utf-8"), filename=str(cli))
    var = _top_level_subparser_var(tree)
    names = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_parser"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == var
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            names.append(node.args[0].value)
    # 动态注册：setup_feedback_subparser(subparsers)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "setup_feedback_subparser"):
            names.extend(extract_feedback_subcommands(repo_root))
    # 保序去重
    seen = set()
    out = []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def extract_chinese_aliases(repo_root: Path) -> dict[str, str]:
    cli = repo_root / "cli" / "light.py"
    tree = ast.parse(cli.read_text(encoding="utf-8"), filename=str(cli))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Name) and target.id == "中文子命令别名"
                        and isinstance(node.value, ast.Dict)):
                    out = {}
                    for k, v in zip(node.value.keys, node.value.values):
                        if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
                            out[str(k.value)] = str(v.value)
                    return out
    return {}


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def validate_matrix(matrix: dict, repo_root: Path) -> list[str]:
    errors: list[str] = []
    if matrix.get("schema") != SCHEMA_MATRIX:
        errors.append("matrix schema 应为 %s，实际 %r" % (SCHEMA_MATRIX, matrix.get("schema")))
    commands = matrix.get("commands")
    if not isinstance(commands, list) or not commands:
        return errors + ["matrix.commands 缺失或为空"]

    actual = extract_cli_subcommands(repo_root)
    expected = list(EXPECTED_ACTUAL_SUBCOMMANDS)
    if sorted(actual) != expected:
        errors.append("CLI 实际子命令与 0G 冻结集合不一致: actual=%r expected=%r" % (sorted(actual), expected))

    names = [c.get("command") for c in commands]
    if len(names) != len(set(names)):
        errors.append("matrix.commands 存在重复 command")
    missing = sorted(set(actual) - set(names))
    extra = sorted(set(names) - set(actual))
    if missing:
        errors.append("矩阵遗漏实际子命令: %s" % missing)
    if extra:
        errors.append("矩阵包含 CLI 不存在的子命令: %s" % extra)
    if len(commands) != 24:
        errors.append("矩阵应全量登记 24 行（22 卡面 + run + feedback），实际 %d" % len(commands))

    card_rows = [c for c in commands if c.get("card_listed") is True]
    card_names = {c.get("command") for c in card_rows}
    if card_names != set(CARD_SUBCOMMANDS):
        errors.append("card_listed 行与卡面 22 条集合不一致: 缺少=%s 多余=%s" % (
            sorted(set(CARD_SUBCOMMANDS) - card_names),
            sorted(card_names - set(CARD_SUBCOMMANDS))))
    if len(card_rows) != 22:
        errors.append("card_listed 行数应为 22，实际 %d" % len(card_rows))

    stage_legend = matrix.get("stage_legend") or {}
    for c in commands:
        cmd = c.get("command", "?")
        if c.get("category") not in VALID_CATEGORIES:
            errors.append("%s 分类非法: %r" % (cmd, c.get("category")))
        if not str(c.get("owner") or "").strip():
            errors.append("%s 缺少归属 owner" % cmd)
        if not str(c.get("target_stage") or "").strip():
            errors.append("%s 缺少目标阶段 target_stage" % cmd)
        elif c.get("target_stage") not in stage_legend:
            errors.append("%s target_stage=%r 不在 stage_legend" % (cmd, c.get("target_stage")))
        if not str(c.get("rationale") or "").strip():
            errors.append("%s 缺少分类依据 rationale" % cmd)
        if not str(c.get("current_entry") or "").strip():
            errors.append("%s 缺少 current_entry" % cmd)

    expected_counts = Counter(c.get("category") for c in commands)
    summary = matrix.get("summary") or {}
    if summary.get("actual_total") != len(commands):
        errors.append("summary.actual_total=%r 与行数 %d 不一致" % (summary.get("actual_total"), len(commands)))
    if summary.get("card_listed_total") != len(card_rows):
        errors.append("summary.card_listed_total=%r 与 card_listed 行数 %d 不一致" % (
            summary.get("card_listed_total"), len(card_rows)))
    if summary.get("by_category") != dict(sorted(expected_counts.items())):
        errors.append("summary.by_category=%r 与逐行统计 %r 不一致" % (
            summary.get("by_category"), dict(sorted(expected_counts.items()))))

    # 卡面 22 条口径说明必须存在
    disc = matrix.get("card_discrepancy") or {}
    if disc.get("card_declared_subcommands") != 22 or disc.get("actual_parser_subcommands") != 24:
        errors.append("card_discrepancy 必须记录卡面 22 / 实际 24 的口径差异")

    # 别名冻结
    aliases = (matrix.get("aliases_and_defaults") or {}).get("chinese_subcommand_aliases")
    real_aliases = extract_chinese_aliases(repo_root)
    if aliases != real_aliases:
        errors.append("中文子命令别名冻结值与 cli/light.py 不一致: matrix=%r code=%r" % (aliases, real_aliases))
    cs = (matrix.get("aliases_and_defaults") or {}).get("console_scripts") or {}
    if "light" not in cs or "lightc" not in cs:
        errors.append("aliases_and_defaults.console_scripts 必须冻结 light 与 lightc")

    # --stdlib-dir 契约
    sd = matrix.get("stdlib_dir_contract") or {}
    if sd.get("flag") != "--stdlib-dir" or sd.get("accepted_by") != ["run"]:
        errors.append("stdlib_dir_contract 必须冻结 --stdlib-dir 仅由 run 注册")
    for key in ("frozen_invariants", "resolution_order_when_absent_or_invalid",
                "backend_matrix", "contract_tests", "invalid_or_missing_dir"):
        if not sd.get(key):
            errors.append("stdlib_dir_contract 缺少字段 %s" % key)

    # runner 替换
    runners = matrix.get("runners") or []
    by_id = {r.get("id"): r for r in runners if isinstance(r, dict)}
    for rid in ("lightharness", "lightplugin"):
        r = by_id.get(rid)
        if not r:
            errors.append("runners 缺少 %s 替换方案" % rid)
            continue
        if "运行.py" not in str(r.get("current_path", "")):
            errors.append("%s.current_path 应指向 运行.py" % rid)
        rep = r.get("replacement") or {}
        if not rep.get("steps") or not rep.get("target_form"):
            errors.append("%s.replacement 缺少 steps/target_form" % rid)
        entry = str(rep.get("no_python_acceptance_entry") or "")
        if not entry or "运行.py" in entry:
            errors.append("%s 无 Python 验收入口不得是 运行.py" % rid)
        hooks = " ".join(r.get("contract_hooks") or [])
        if "原生入口" not in hooks or "运行Web服务器" not in hooks or "T-1247" not in hooks:
            errors.append("%s.contract_hooks 必须衔接 原生入口.light / 运行Web服务器.light / T-1247 契约" % rid)
        if not r.get("acceptance_gate"):
            errors.append("%s 缺少 acceptance_gate" % rid)

    # 修改预算
    budget = matrix.get("lightharness_modification_budget") or {}
    files_max = budget.get("files_max")
    lines_max = budget.get("lines_max")
    if not isinstance(files_max, int) or files_max > 10:
        errors.append("lightharness 修改预算 files_max=%r 必须为整数且 ≤10" % files_max)
    if not isinstance(lines_max, int) or lines_max > 500:
        errors.append("lightharness 修改预算 lines_max=%r 必须为整数且 ≤500" % lines_max)
    planned = budget.get("planned_files") or []
    if not planned:
        errors.append("lightharness 修改预算缺少 planned_files")
    else:
        if len(planned) != budget.get("planned_files_count"):
            errors.append("planned_files_count 与 planned_files 数量不一致")
        total = sum(int(p.get("est_lines", 0)) for p in planned)
        if total != budget.get("planned_lines_total"):
            errors.append("planned_lines_total=%r 与逐项合计 %d 不一致" % (
                budget.get("planned_lines_total"), total))
        if len(planned) > files_max:
            errors.append("planned_files=%d 超出 files_max=%d" % (len(planned), files_max))
        if total > lines_max:
            errors.append("planned_lines=%d 超出 lines_max=%d" % (total, lines_max))
    if not budget.get("allowed_scope") or not budget.get("forbidden_scope"):
        errors.append("修改预算必须写明 allowed_scope 与 forbidden_scope")

    # D13 / D12 / 基线
    ns = matrix.get("native_stubs_policy") or {}
    if ns.get("decision_ref") != "D13" or ns.get("selected_option") not in (
            "upstreamize", "explicit_fork", "deprecate_and_replace"):
        errors.append("native_stubs_policy 必须登记 D13 三选一决策")
    if not ns.get("exit_criteria") or not ns.get("interim_rule"):
        errors.append("native_stubs_policy 缺少 exit_criteria/interim_rule")

    rc = matrix.get("release_chain_d12") or {}
    if "build_native_release.py" not in str(rc.get("script", "")):
        errors.append("release_chain_d12 必须指向 build_native_release.py")
    if not rc.get("g_0g_integration_points") or not rc.get("no_python_acceptance_rule"):
        errors.append("release_chain_d12 缺少衔接点或验收规则")

    base = matrix.get("baseline_snapshot_rerun") or {}
    for key in ("snapshot_schema", "required_fields", "commands", "rerun_criteria"):
        if not base.get(key):
            errors.append("baseline_snapshot_rerun 缺少 %s" % key)
    return errors


def validate_plugin_deps(deps: dict) -> list[str]:
    errors: list[str] = []
    if deps.get("schema") != SCHEMA_PLUGIN_DEPS:
        errors.append("plugin deps schema 应为 %s，实际 %r" % (SCHEMA_PLUGIN_DEPS, deps.get("schema")))
    entries = deps.get("dependencies")
    if not isinstance(entries, list) or not entries:
        return errors + ["dependencies 缺失或为空"]
    ids = [e.get("id") for e in entries]
    if len(ids) != len(set(ids)):
        errors.append("dependencies id 重复")
    for rid in REQUIRED_PLUGIN_IDS:
        if rid not in ids:
            errors.append("缺少已知依赖条目 %s" % rid)
    by_id = {e.get("id"): e for e in entries}
    expect_cls = {
        "jepa-harness-py-hashlib": "must_native",
        "dsh-bridge-test-harness-py": "test_only",
        "runtime-python-plugin-default-interpreter": "python_compat",
        "host-native-runtime-env-branches": "must_native",
    }
    for rid, cls in expect_cls.items():
        if rid in by_id and by_id[rid].get("classification") != cls:
            errors.append("%s 分类应为 %s，实际 %r" % (rid, cls, by_id[rid].get("classification")))
    for e in entries:
        eid = e.get("id", "?")
        if e.get("classification") not in VALID_PLUGIN_CLASSES:
            errors.append("%s 分类非法: %r" % (eid, e.get("classification")))
        for key in ("file", "symbols", "current_behavior", "why", "target_action"):
            if not e.get(key):
                errors.append("%s 缺少字段 %s" % (eid, key))
    counts = Counter(e.get("classification") for e in entries)
    summary = deps.get("summary") or {}
    if summary.get("total") != len(entries):
        errors.append("summary.total 与条目数不一致")
    bycls = summary.get("by_classification") or {}
    for cls in VALID_PLUGIN_CLASSES:
        if bycls.get(cls, 0) != counts.get(cls, 0):
            errors.append("summary.by_classification[%s]=%r 与逐条统计 %d 不一致" % (
                cls, bycls.get(cls), counts.get(cls, 0)))
    covered = summary.get("known_required_covered") or {}
    for key in ("jepa_harness_py_hashlib", "dsh_bridge_test_harness_py",
                "runtime_python_default_interpreter", "harness_native_runtime_branches"):
        if covered.get(key) not in ids:
            errors.append("summary.known_required_covered 缺少 %s 映射" % key)
    return errors


def validate_adr(doc: str, matrix: dict, deps: dict) -> list[str]:
    errors: list[str] = []
    if not doc.strip():
        return ["ADR 文档为空"]
    for token in ("ADR-0G", "D10", "T-1247", "--stdlib-dir",
                  "lightharness/运行.py", "lightplugin/运行.py",
                  "src/原生入口.light", "examples/运行Web服务器.light",
                  "build_native_release.py", "native_stubs", "D12", "D13",
                  "22", "24", "run", "feedback", "未验证"):
        if token not in doc:
            errors.append("ADR 缺少关键内容: %s" % token)
    for c in matrix.get("commands", []):
        if "`%s`" % c["command"] not in doc:
            errors.append("ADR 缺少子命令说明: %s" % c["command"])
    budget = matrix.get("lightharness_modification_budget") or {}
    for token in (str(budget.get("files_max")), str(budget.get("lines_max")),
                  str(budget.get("planned_lines_total"))):
        if token not in doc:
            errors.append("ADR 未写明修改预算数字: %s" % token)
    for eid in REQUIRED_PLUGIN_IDS:
        if eid not in doc:
            errors.append("ADR 未引用插件依赖条目: %s" % eid)
    if "不实现替换" not in doc and "只出方案" not in doc:
        errors.append("ADR 必须声明不在本卡实现替换/改代码")
    return errors


def check_all(repo_root: Path) -> dict:
    errors: list[str] = []
    matrix_path = repo_root / MATRIX_REL
    plugin_path = repo_root / PLUGIN_REL
    adr_path = repo_root / ADR_REL
    for p in (matrix_path, plugin_path, adr_path):
        if not p.is_file():
            errors.append("缺少交付文件: %s" % p.relative_to(repo_root))
    if errors:
        return {"ok": False, "errors": errors}
    matrix = load_json(matrix_path)
    deps = load_json(plugin_path)
    doc = adr_path.read_text(encoding="utf-8")
    errors.extend(validate_matrix(matrix, repo_root))
    errors.extend(validate_plugin_deps(deps))
    errors.extend(validate_adr(doc, matrix, deps))
    return {
        "ok": not errors,
        "errors": errors,
        "summary": {
            "actual_subcommands": len(extract_cli_subcommands(repo_root)),
            "card_listed": (matrix.get("summary") or {}).get("card_listed_total"),
            "by_category": (matrix.get("summary") or {}).get("by_category"),
            "plugin_dep_total": (deps.get("summary") or {}).get("total"),
        },
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ADR-0G CLI 兼容矩阵校验（T-1849）")
    ap.add_argument("--root", default=None, help="仓库根目录（默认按脚本位置推导）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 结果")
    ap.add_argument("--check", action="store_true", help="校验矩阵与文档（默认动作）")
    ap.add_argument("--print-subcommands", action="store_true", help="只打印静态提取到的子命令")
    args = ap.parse_args(argv)
    if args.root:
        root = Path(args.root).resolve()
    else:
        root = Path(__file__).resolve().parents[2]
    if args.print_subcommands:
        names = extract_cli_subcommands(root)
        if args.json:
            print(json.dumps({"subcommands": names, "count": len(names)}, ensure_ascii=False))
        else:
            print("\n".join(names))
        return 0
    result = check_all(root)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result["ok"]:
            s = result["summary"]
            print("OK: 子命令 %s（卡面 %s）/ 分类 %s / 插件依赖 %s" % (
                s["actual_subcommands"], s["card_listed"], s["by_category"], s["plugin_dep_total"]))
        else:
            for err in result["errors"]:
                print("ERROR: %s" % err, file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
