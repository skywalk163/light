# -*- coding: utf-8 -*-
"""T-0540（光明 0.4.3）验收：把 lightharness 实测里的三处断裂修成可判定契约。

1. ``ai check --json`` 相对路径不再假「文件不存在」（冷启动 60/60 假阴性）；
2. 臆造赋值关键字落 D122 真码 + 可套用修复，不再退化成 L0000 / 超时；
3. LightAgentBench 的字面判据必须在 prompt 里出现过，并固化三条静默错判回归题；
4. ``ai builtins --json`` 给 agent 一个机器可查的名字接口（拼错给最近名）。

全部走真实 CLI / 真实 spec / 真实 tasks.jsonl，不靠 mock 自己的实现。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI = REPO_ROOT / "cli" / "light.py"
TASKS = REPO_ROOT / "benchmarks" / "light_agent" / "tasks.jsonl"
SPEC = REPO_ROOT / "spec" / "light.spec.json"


def _run(*args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT), str(REPO_ROOT / "src"), env.get("PYTHONPATH", "")]
    )
    env["PYTHONIOENCODING"] = "utf-8"
    env["LIGHT_ERROR_CORPUS"] = "off"
    return subprocess.run(
        [sys.executable, str(CLI), *args], cwd=cwd or str(REPO_ROOT),
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120,
    )


def _json_from(proc: subprocess.CompletedProcess) -> dict:
    assert proc.stdout.strip(), proc.stderr
    return json.loads(proc.stdout)


def test_ai_check_relative_path_is_resolved_against_caller_cwd(tmp_path):
    """相对路径 + 调用方 cwd：退出码 0，且不再出现「文件不存在」。"""
    (tmp_path / "目标.light").write_text("设 甲 为 1\n打印(甲)\n", encoding="utf-8")
    proc = _run("ai", "check", "--json", "--fast", "目标.light", cwd=str(tmp_path))
    payload = _json_from(proc)
    assert proc.returncode == 0, payload
    assert payload["file"] == "目标.light", "file 字段保持原输入，兼容旧 consumer"
    assert payload["resolved_path"] == str(tmp_path / "目标.light")
    assert all("文件不存在" not in d["message"] for d in payload["diagnostics"])


def test_relative_and_absolute_check_agree_on_diagnostics(tmp_path):
    """同一文件相对/绝对路径调用，诊断数组逐字段一致。"""
    (tmp_path / "目标.light").write_text("设 甲 为 1\n打印(甲)\n", encoding="utf-8")
    rel = _json_from(_run("ai", "check", "--json", "--fast", "目标.light",
                          cwd=str(tmp_path)))
    abs_ = _json_from(_run("ai", "check", "--json", "--fast",
                           str(tmp_path / "目标.light"), cwd=str(tmp_path)))
    assert rel["diagnostics"] == abs_["diagnostics"]
    assert rel["ok"] == abs_["ok"] is True


def test_hallucinated_assignment_keyword_gets_d122_and_fix(tmp_path):
    """`令 x 为 1` 不再落 L0000；给 D122 与整行可套用替换。"""
    (tmp_path / "臆造.light").write_text("令 计数 为 1\n打印(计数)\n", encoding="utf-8")
    proc = _run("ai", "check", "--json", "--fast", "臆造.light", cwd=str(tmp_path))
    payload = _json_from(proc)
    codes = [item["code"] for item in payload["diagnostics"]]
    assert "D122" in codes, payload
    assert "L0000" not in codes, payload
    finding = next(item for item in payload["diagnostics"] if item["code"] == "D122")
    assert finding["line"] == 1 and finding["column"] == 1
    assert finding["fix_edits"][0]["replacement"] == "设 计数 为 1"


def test_spec_exposes_all_d1xx_and_d2xx_codes():
    """AGENTS.md 说 spec 是单一事实源——D 码必须真的进 spec。"""
    data = json.loads(SPEC.read_text(encoding="utf-8"))
    codes = {item["code"] for item in data["diagnostics"]}
    assert {f"D{n:03d}" for n in range(101, 123)} <= codes
    assert {"D201", "D202", "D203"} <= codes


def test_ai_builtins_json_is_machine_queryable():
    """全量可查、拼错给最近名、结果只来自 spec。"""
    all_payload = _json_from(_run("ai", "builtins", "--json"))
    assert all_payload["schema_version"] == 1
    assert all_payload["count"] == len(all_payload["items"]) > 1000

    hit = _json_from(_run("ai", "builtins", "转整数", "--json"))
    assert hit["found"] is True
    assert hit["matches"][0]["module"] == "内置核心转换"

    miss = _json_from(_run("ai", "builtins", "整数", "--json"))
    assert miss["found"] is False
    assert "转整数" in miss["closest"]


def test_benchmark_contains_assertions_are_grounded_in_prompt():
    """5 条曾「能跑但 pass@1 红」的题，字面判据必须先在 prompt 里出现。"""
    targets = {"LA-005", "LA-009", "LA-013", "LA-018", "LA-020"}
    rows = [json.loads(line) for line in TASKS.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    by_id = {row["id"]: row for row in rows}
    assert targets <= set(by_id)
    for task_id in targets:
        row = by_id[task_id]
        for spec in row["expected"]["files"]:
            for token in spec.get("contains", []):
                assert token in row["prompt"], (
                    f"{task_id} 判据 {token!r} 未出现在 prompt（agent 无从得知）"
                )


def test_agent_entry_docs_have_no_frozen_v61_promise():
    """v4–v7 已冻结；入口文档不得再拿 v6.1「已排期」糊弄 agent。"""
    stale = "已排期 v6.1"
    for rel in ("AGENTS.md", "skills/light/SKILL.md", "llms.txt",
                "docs/AI编程指南.md", "docs/ai/compact.md", "docs/ai/standard.md"):
        assert stale not in (REPO_ROOT / rel).read_text(encoding="utf-8"), rel


def test_silent_miscompile_regressions_are_in_benchmark():
    """T-0529/T-0537/T-0444 的静默错判要有回归题，判 stdout 而非只看 rc。"""
    rows = [json.loads(line) for line in TASKS.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    by_id = {row["id"]: row for row in rows}
    expected_stdout = {"LA-121": "3", "LA-122": "假假", "LA-123": "42"}
    for task_id, stdout in expected_stdout.items():
        row = by_id[task_id]
        assert row["expected"]["stdout_equals"] == stdout
        assert row["stub"]["attempts"], f"{task_id} 缺离线桩答案"
