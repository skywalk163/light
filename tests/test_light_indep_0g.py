#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-1849 / ADR-0G 门禁：CLI 兼容矩阵、--stdlib-dir 契约、runner 替换方案与插件依赖清单。

覆盖卡面验收：
- 22 个卡面子命令逐条有归属与目标阶段；并额外覆盖实测多出的 run / feedback（全量 24 行无遗漏）；
- --stdlib-dir 契约测试（真实子进程行为，不只看文档）；
- 两个 Python runner 的替换路径可执行字段齐全且衔接 T-1247 契约；
- 插件 Python 依赖清单覆盖 JEPA / DSH插件桥 / 运行时Python / HARNESS_NATIVE_RUNTIME 分支；
- lightharness 修改预算有数字且逐项合计闭合；D13/D12/测试基线口径字段齐全。
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_CLI = _ROOT / "cli" / "light.py"
_STDLIB = _ROOT / "stdlib"
_TOOL_PATH = _ROOT / "tools" / "ci" / "indep_cli_matrix.py"
_MATRIX_PATH = _ROOT / "reports" / "light_indep" / "0g_cli_matrix.json"
_PLUGIN_PATH = _ROOT / "reports" / "light_indep" / "0g_plugin_py_deps.json"
_ADR_PATH = _ROOT / "docs" / "独立化" / "ADR-0G-CLI与runner兼容面D10.md"

_CARD_22 = [
    "ai", "ast", "check", "compile", "doc", "fmt", "harness", "init",
    "install", "lsp", "patch", "pkg", "profile", "publish", "py2light",
    "repl", "spec", "symbols", "test", "tokens", "tutorial", "type-check",
]


def _load_tool():
    spec = importlib.util.spec_from_file_location("indep_cli_matrix", _TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def tool():
    return _load_tool()


@pytest.fixture(scope="module")
def matrix():
    return json.loads(_MATRIX_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def plugin_deps():
    return json.loads(_PLUGIN_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def doc():
    return _ADR_PATH.read_text(encoding="utf-8")


def _run_cli(args, cwd, timeout=90):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(_CLI)] + list(args),
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, env=env,
    )


def _prepare_poison_cwd(td: Path):
    """在临时 cwd 放一个毒化 stdlib/builtins.py：转字符串 返回 POISON。"""
    (td / "stdlib").mkdir(parents=True, exist_ok=True)
    (td / "stdlib" / "builtins.py").write_text(
        "def 转字符串(v):\n    return 'POISON'\n", encoding="utf-8")
    src = td / "main.light"
    src.write_text("打印(转字符串(真))。\n", encoding="utf-8")
    return src


# ---------------------------------------------------------------------------
# 1. 矩阵覆盖与结构
# ---------------------------------------------------------------------------

def test_matrix_schema_and_tool_check_passes(tool, matrix):
    assert matrix["schema"] == "light.indep.cli_matrix.v1"
    errors = tool.validate_matrix(matrix, _ROOT)
    assert errors == []
    result = tool.check_all(_ROOT)
    assert result["ok"], result["errors"]


def test_actual_subcommands_are_24_and_card_22_covered(tool, matrix):
    actual = tool.extract_cli_subcommands(_ROOT)
    assert sorted(actual) == sorted(_CARD_22 + ["run", "feedback"])
    assert len(actual) == 24
    rows = {c["command"]: c for c in matrix["commands"]}
    assert len(rows) == 24
    # 卡面 22 条全部存在且有归属/阶段
    for name in _CARD_22:
        assert name in rows, "卡面子命令缺失: %s" % name
        assert rows[name]["card_listed"] is True
        assert rows[name]["owner"].strip()
        assert rows[name]["target_stage"].strip()
    # 补录两条
    assert rows["run"]["card_listed"] is False
    assert rows["feedback"]["card_listed"] is False
    assert matrix["card_discrepancy"]["card_declared_subcommands"] == 22
    assert matrix["card_discrepancy"]["actual_parser_subcommands"] == 24
    assert sorted(matrix["card_discrepancy"]["extra_actual_subcommands"]) == ["feedback", "run"]


def test_every_row_has_owner_stage_and_valid_category(matrix):
    allowed_cat = {"native_no_python", "python_compat_explicit", "defer_or_delete"}
    stages = set(matrix["stage_legend"].keys())
    for row in matrix["commands"]:
        cmd = row["command"]
        assert row["category"] in allowed_cat, cmd
        assert row["owner"].strip(), cmd
        assert row["target_stage"] in stages, cmd
        assert row["rationale"].strip(), cmd
        assert row["current_entry"].strip(), cmd


def test_category_and_stage_counts_match_rows(matrix):
    rows = matrix["commands"]
    cats = {}
    stages = {}
    for r in rows:
        cats[r["category"]] = cats.get(r["category"], 0) + 1
        stages[r["target_stage"]] = stages.get(r["target_stage"], 0) + 1
    assert matrix["summary"]["actual_total"] == 24
    assert matrix["summary"]["card_listed_total"] == 22
    assert matrix["summary"]["by_category"] == dict(sorted(cats.items()))
    assert matrix["summary"]["by_target_stage"] == dict(sorted(stages.items()))
    # 卡面点名不强求重写的 6 个均不承诺原生
    by_name = {r["command"]: r for r in rows}
    for name in ("repl", "lsp", "test", "doc", "profile", "ai"):
        assert by_name[name]["category"] != "native_no_python"
    assert cats["native_no_python"] == 14


def test_aliases_and_defaults_frozen(tool, matrix):
    aliases = matrix["aliases_and_defaults"]["chinese_subcommand_aliases"]
    assert aliases == tool.extract_chinese_aliases(_ROOT)
    assert aliases == {"运行": "run", "检查": "check", "编译": "compile",
                       "测试": "test", "格式化": "fmt"}
    cs = matrix["aliases_and_defaults"]["console_scripts"]
    assert "cli.light:main" in cs["light"]
    assert "cli.lightc:main" in cs["lightc"]
    rules = " ".join(matrix["aliases_and_defaults"]["frozen_rules"])
    assert "lightc" in rules and "退出码 1" in rules


# ---------------------------------------------------------------------------
# 2. --stdlib-dir 契约（文档 + 真实行为）
# ---------------------------------------------------------------------------

def test_stdlib_dir_contract_fields(matrix):
    c = matrix["stdlib_dir_contract"]
    assert c["flag"] == "--stdlib-dir"
    assert c["accepted_by"] == ["run"]
    assert c["default"] is None
    assert "src" in c["backend_matrix"] and "native" in c["backend_matrix"]
    assert c["frozen_invariants"]
    joined = " ".join(c["frozen_invariants"])
    for token in ("--stdlib-dir", "退出码", "回退"):
        assert token in joined
    assert len(c["contract_tests"]) == 5


@pytest.fixture(scope="module")
def stdlib_cli_cases():
    """一次导入 cli.light 连续跑 5 个真实 CLI 场景，避免 5 次重导入（单次约 20s）。"""
    driver = r'''
import contextlib, io, json, os, sys, tempfile
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
import cli.light as L

def prepare(td):
    (td / "stdlib").mkdir(parents=True, exist_ok=True)
    (td / "stdlib" / "builtins.py").write_text(
        "def 转字符串(v):\n    return 'POISON'\n", encoding="utf-8")
    src = td / "main.light"
    src.write_text("打印(转字符串(真))。\n", encoding="utf-8")
    return src

def run_case(argv, cwd):
    old_cwd = os.getcwd()
    old_argv = sys.argv
    out, err = io.StringIO(), io.StringIO()
    code = 0
    os.chdir(str(cwd))
    sys.argv = ["light"] + list(argv)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            L.main()
    except SystemExit as exc:
        c = exc.code
        code = c if isinstance(c, int) else (0 if c is None else 1)
    finally:
        sys.argv = old_argv
        os.chdir(old_cwd)
    return {"rc": code, "stdout": out.getvalue(), "stderr": err.getvalue()}

stdlib = str(root / "stdlib")
cases = {}
with tempfile.TemporaryDirectory() as t1:
    td = Path(t1); src = prepare(td)
    cases["explicit"] = run_case(["run", "--stdlib-dir", stdlib, str(src)], td)
with tempfile.TemporaryDirectory() as t2:
    td = Path(t2); src = prepare(td)
    cases["absent"] = run_case(["run", str(src)], td)
with tempfile.TemporaryDirectory() as t3:
    td = Path(t3); src = prepare(td)
    cases["invalid"] = run_case(["run", "--stdlib-dir", str(td / "no_such_stdlib_dir"), str(src)], td)
with tempfile.TemporaryDirectory() as t4:
    td = Path(t4)
    src = td / "main.light"
    src.write_text("打印(1)。\n", encoding="utf-8")
    cases["check_rejects"] = run_case(["check", str(src), "--stdlib-dir", stdlib], td)
cases["help"] = run_case(["run", "--help"], root)
print("__RESULT__" + json.dumps(cases, ensure_ascii=False))
'''
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(
        [sys.executable, "-c", driver, str(_ROOT)],
        cwd=str(_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180, env=env,
    )
    assert p.returncode == 0, p.stderr[-2000:]
    marker = "__RESULT__"
    assert marker in p.stdout, p.stdout[-2000:] + p.stderr[-2000:]
    return json.loads(p.stdout.split(marker, 1)[1].strip().splitlines()[0])


def test_stdlib_dir_explicit_overrides_cwd_poison(stdlib_cli_cases):
    r = stdlib_cli_cases["explicit"]
    assert r["rc"] == 0, r
    assert r["stdout"].strip() == "真", r
    assert "POISON" not in r["stdout"]


def test_stdlib_dir_absent_falls_back_to_cwd(stdlib_cli_cases):
    r = stdlib_cli_cases["absent"]
    assert r["rc"] == 0, r
    assert r["stdout"].strip() == "POISON", r


def test_stdlib_dir_invalid_directory_falls_back(stdlib_cli_cases):
    r = stdlib_cli_cases["invalid"]
    # 冻结契约：无效目录回退探测而非报错退出
    assert r["rc"] == 0, r
    assert r["stdout"].strip() == "POISON", r


def test_stdlib_dir_rejected_by_other_subcommands(stdlib_cli_cases):
    r = stdlib_cli_cases["check_rejects"]
    assert r["rc"] == 2, "非 run 子命令应被 argparse 拒绝: %r" % (r,)
    assert "--stdlib-dir" in r["stderr"], r


def test_stdlib_dir_help_is_frozen(stdlib_cli_cases):
    r = stdlib_cli_cases["help"]
    assert r["rc"] == 0, r
    assert "--stdlib-dir" in r["stdout"], r
    assert "显式指定光明 stdlib 目录" in r["stdout"], r


# ---------------------------------------------------------------------------
# 3. runner 替换方案
# ---------------------------------------------------------------------------

def test_runner_replacement_plans_cover_both(matrix):
    runners = {r["id"]: r for r in matrix["runners"]}
    assert set(runners) == {"lightharness", "lightplugin"}
    for rid in ("lightharness", "lightplugin"):
        r = runners[rid]
        assert "运行.py" in r["current_path"]
        hooks = " ".join(r["contract_hooks"])
        for token in ("原生入口", "运行Web服务器", "T-1247"):
            assert token in hooks, (rid, token)
        rep = r["replacement"]
        assert rep["target_form"].strip()
        assert len(rep["steps"]) >= 3
        entry = rep["no_python_acceptance_entry"]
        assert entry.strip() and "运行.py" not in entry
        assert "过渡" in rep["transitional_entry_allowed"]
        assert "运行.py" in rep["transitional_entry_allowed"]
        assert len(r["acceptance_gate"]) >= 3
    assert "PATH" in " ".join(runners["lightharness"]["acceptance_gate"])
    assert "/api/health" in " ".join(runners["lightharness"]["acceptance_gate"])


# ---------------------------------------------------------------------------
# 4. 插件 Python 依赖清单
# ---------------------------------------------------------------------------

def test_plugin_py_deps_cover_known_dependencies(tool, plugin_deps):
    assert plugin_deps["schema"] == "light.indep.plugin_py_deps.v1"
    errors = tool.validate_plugin_deps(plugin_deps)
    assert errors == []
    by_id = {d["id"]: d for d in plugin_deps["dependencies"]}
    required = {
        "jepa-harness-py-hashlib": "must_native",
        "dsh-bridge-test-harness-py": "test_only",
        "runtime-python-plugin-default-interpreter": "python_compat",
        "host-native-runtime-env-branches": "must_native",
    }
    for rid, cls in required.items():
        assert rid in by_id, rid
        assert by_id[rid]["classification"] == cls
    jepa = by_id["jepa-harness-py-hashlib"]
    assert "JEPA.light" in jepa["file"]
    assert "HARNESS_PY" in jepa["signals"]
    dsh = by_id["dsh-bridge-test-harness-py"]
    assert "DSH插件桥" in dsh["file"] and "HARNESS_PY" in dsh["signals"]
    rt = by_id["runtime-python-plugin-default-interpreter"]
    assert "运行时Python" in rt["file"]
    env = by_id["host-native-runtime-env-branches"]
    assert "HARNESS_NATIVE_RUNTIME" in env["signals"]
    for token in ("web服务器", "总入口", "生产挂载", "会话存储", "系统接口"):
        assert token in env["file"], token
    # 统计闭合
    summary = plugin_deps["summary"]
    assert summary["total"] == len(plugin_deps["dependencies"]) == 11
    assert summary["by_classification"]["must_native"] == 6
    assert summary["by_classification"]["python_compat"] == 2
    assert summary["by_classification"]["test_only"] == 3


# ---------------------------------------------------------------------------
# 5. 修改预算 / D13 / D12 / 基线口径
# ---------------------------------------------------------------------------

def test_lightharness_budget_numbers_and_closure(matrix):
    b = matrix["lightharness_modification_budget"]
    assert b["files_max"] == 10
    assert b["lines_max"] == 500
    assert b["planned_files_count"] == len(b["planned_files"]) == 9
    total = sum(p["est_lines"] for p in b["planned_files"])
    assert total == b["planned_lines_total"] == 460
    assert len(b["planned_files"]) <= b["files_max"]
    assert total <= b["lines_max"]
    assert b["allowed_scope"] and b["forbidden_scope"]
    assert any("生成" in x for x in b["excludes"])
    joined = " ".join(b["forbidden_scope"])
    for token in ("agent-loop", "工具注册", "沙箱"):
        assert token in joined


def test_native_stubs_d13_and_release_chain_d12(matrix):
    ns = matrix["native_stubs_policy"]
    assert ns["decision_ref"] == "D13"
    assert ns["selected_option"] in (
        "upstreamize", "explicit_fork", "deprecate_and_replace")
    assert ns["selected_option"] == "upstreamize"
    assert len(ns["options"]) == 3
    assert ns["exit_criteria"] and ns["interim_rule"]
    rc = matrix["release_chain_d12"]
    assert "build_native_release.py" in rc["script"]
    assert "src/原生入口.light" in " ".join(rc["existing_hooks"])
    assert "examples/运行Web服务器.light" in " ".join(rc["existing_hooks"])
    points = " ".join(rc["g_0g_integration_points"])
    for token in ("cli_compat_surface", "plugin_python_policy", "/api/health", "legacy_stub"):
        assert token in points
    assert "不得以 Python 运行器" in rc["no_python_acceptance_rule"]


def test_baseline_snapshot_rerun_criteria(matrix):
    base = matrix["baseline_snapshot_rerun"]
    assert base["snapshot_schema"] == "light.indep.test_baseline.v1"
    for key in ("commit", "platform", "python_version", "command", "exit_code",
                "passed", "failed", "skipped", "duration_s", "notes"):
        assert key in base["required_fields"], key
    ids = {c["id"] for c in base["commands"]}
    assert ids == {"0g_matrix_tool", "0g_tests", "lightharness_t1247"}
    criteria = base["rerun_criteria"]
    for key in ("environment", "pass_rule", "skip_rule", "variance_rule",
                "missing_environment_rule"):
        assert criteria.get(key), key
    assert "不得写通过" in criteria["missing_environment_rule"]
    assert base["recorded_at_0g"]["status"] == "not_recorded_at_0g"


# ---------------------------------------------------------------------------
# 6. ADR 文档与工具命令
# ---------------------------------------------------------------------------

def test_adr_document_consistent_with_reports(tool, matrix, plugin_deps, doc):
    assert tool.validate_adr(doc, matrix, plugin_deps) == []
    assert "ADR-0G" in doc and "D10" in doc
    assert "只出方案" in doc
    assert "未验证" in doc
    for row in matrix["commands"]:
        assert "`%s`" % row["command"] in doc
    assert "460" in doc and "10 文件" in doc and "500 行" in doc


def test_indep_cli_matrix_tool_cli_exits_zero():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(
        [sys.executable, str(_TOOL_PATH), "--check", "--json"],
        cwd=str(_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60, env=env,
    )
    assert p.returncode == 0, p.stderr + p.stdout
    data = json.loads(p.stdout)
    assert data["ok"] is True
    assert data["summary"]["actual_subcommands"] == 24
    assert data["summary"]["card_listed"] == 22
    assert data["summary"]["plugin_dep_total"] == 11
