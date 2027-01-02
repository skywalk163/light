# -*- coding: utf-8 -*-
"""T-1870（ADR-3G1）：lightpub 原生验证脚本、报告与 ADR 验收测试。"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "ci" / "indep_lightpub_verify.py"
REPORT = ROOT / "reports" / "light_indep" / "3g1_lightpub_status.json"
INVENTORY = ROOT / "reports" / "light_indep" / "0b_lightpub_inventory.csv"
ADR = ROOT / "docs" / "独立化" / "ADR-3G1-lightpub原生验证.md"

HEADER = ["库名", "文档路径", "文档状态", "py实现路径", "py第三方依赖",
          "py标准库依赖", "匹配键", "分类", "证据"]


def _load_inventory():
    with INVENTORY.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _run_script(tmp_path: Path, rows: list[dict], extra: list[str], timeout: int = 120):
    inv = tmp_path / "inv.csv"
    with inv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in HEADER})
    out = tmp_path / "out.json"
    cmd = [sys.executable, str(SCRIPT), "--repo", str(ROOT), "--inventory", str(inv),
           "--out", str(out), *extra]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout)
    assert p.returncode == 0, f"script rc={p.returncode}\nstdout={p.stdout}\nstderr={p.stderr}"
    return json.loads(out.read_text(encoding="utf-8"))


def _row(name, cls="需补门面"):
    return {"库名": name, "文档路径": f"docs/lightpub/{name}.md", "文档状态": "可用",
            "py实现路径": "", "py第三方依赖": "", "py标准库依赖": "",
            "匹配键": name, "分类": cls, "证据": f"test:{name}"}


def test_full_report_covers_inventory_and_is_honest():
    d = json.loads(REPORT.read_text(encoding="utf-8"))
    inv_names = [r["库名"].strip() for r in _load_inventory()]
    assert d["schema"] == "light.indep.lightpub_native_status/v1"
    assert d["task"] == "T-1870"
    assert d["methodology"]["inventory_rows"] == 114 == len(inv_names)
    assert d["methodology"]["docs_lightpub_md_count"] == 109
    assert d["methodology"]["stdlib_lightpub_python_module_count"] == 54
    assert d["methodology"]["stdlib_lightpub_light_count"] == 0
    assert "109" in d["methodology"]["disclaimer"] and "54" in d["methodology"]["disclaimer"]
    assert "不承诺" in d["methodology"]["disclaimer"]
    assert d["methodology"]["mode"] in ("full_attempted", "degraded_budget")
    assert d["methodology"]["budget_seconds"] == 120.0

    rows = d["rows"]
    names = [r["name"] for r in rows]
    assert len(rows) == 114 and len(names) == len(set(names)) == 114
    assert names == inv_names
    by = {r["name"]: r for r in rows}

    # 阶段 0 分类输入原样保留
    assert d["counts"]["stage0_classification"] == {
        "仅文档规划、无实现": 59, "需补门面": 38, "原生可编": 5,
        "明确拒绝": 7, "待确认": 5,
    }

    # 每行必须有状态/原因/证据命令/日志摘要，且绝不允许静默回退
    for r in rows:
        assert r["native_status"].strip()
        assert r["reason"].strip()
        assert r["evidence_command"].strip()
        assert r["evidence_summary"].strip()
        assert r["fallback_allowed"] is False
    assert sum(d["counts"]["native_status"].values()) == 114
    assert d["counts"]["native_status"] == {
        k: sum(1 for r in rows if r["native_status"] == k)
        for k in d["counts"]["native_status"]
    }
    assert d["counts"]["verified_native"] == 12
    assert d["counts"]["unverified_or_not_native"] == 102
    assert d["counts"]["with_native_light"] == 14

    # 5 个核心原生库对拍通过（逐字一致）
    core = ["JSON", "哈希", "数据结构", "文件系统", "正则表达式"]
    for n in core:
        r = by[n]
        assert r["stage0_classification"] == "原生可编"
        assert r["native_light_path"] == f"stdlib/{n}.light"
        assert r["native_status"] == "对拍通过", r
        assert r["probe_kind"] == "parity_expected"
        assert "逐字一致" in r["reason"]
        assert r["stdout"]
    assert d["counts"]["native_status"]["对拍通过"] == 5
    assert sorted(d["counts"]["native_status"]) == sorted(set(r["native_status"] for r in rows))

    # 导入烟测 7 项不冒充完整对拍
    smoke = ["XML", "协程", "字符串处理", "线程", "HTTP服务端", "加密", "日期时间"]
    for n in smoke:
        r = by[n]
        assert r["native_status"] == "可编可跑（导入烟测，未完整对拍）", r
        assert r["probe_kind"] == "import_smoke"
        assert "IMPORT_OK" in r["stdout"]
        assert "未做完整语义对拍" in r["reason"]
    assert d["counts"]["native_status"]["可编可跑（导入烟测，未完整对拍）"] == 7

    # 两个真实失败必须如实记录，不能算通过
    assert by["CSV"]["native_status"] == "不可原生"
    assert "CSV读取" in by["CSV"]["reason"]
    assert by["Socket"]["native_status"] == "不可原生"
    assert "Socket.py" in by["Socket"]["reason"]

    # 无 .light / 仅文档 / 拒绝 / 待确认显式标注，且没有任何“通过”字样
    for r in rows:
        if not r["native_light_path"]:
            assert "通过" not in r["native_status"]
            if r["stage0_classification"] == "仅文档规划、无实现":
                assert r["native_status"] == "无实现（仅文档规划）"
            elif r["stage0_classification"] == "明确拒绝":
                assert r["native_status"].startswith("明确拒绝")
            elif r["stage0_classification"] == "需补门面":
                assert r["native_status"] == "缺纯光明门面（仅Python桥接，未回退）"
            elif r["stage0_classification"] == "待确认":
                assert r["native_status"].startswith("未验证")
    passed = {r["name"] for r in rows
              if r["native_status"] in ("对拍通过", "可编可跑（导入烟测，未完整对拍）")}
    assert passed == set(core + smoke)
    assert "未回退" in by["Socket"]["reason"] or "Python" in by["Socket"]["reason"]

    # 清单口径与 ADR 声明一致
    doc = ADR.read_text(encoding="utf-8")
    for needle in ("109", "54", "0 个", "114", "不承诺", "超预算", "未验证", "git add -f"):
        assert needle in doc, needle


def test_native_json_parity_probe_really_runs(tmp_path):
    d = _run_script(tmp_path, [_row("JSON", "原生可编")],
                    ["--budget-seconds", "60", "--probe-timeout", "30"])
    assert d["methodology"]["inventory_rows"] == 1
    assert d["methodology"]["mode"] == "full_attempted"
    r = d["rows"][0]
    assert r["native_status"] == "对拍通过"
    assert r["probe_kind"] == "parity_expected"
    assert r["stdout"].strip() == '1:2:{"x": 1}'
    assert d["counts"]["verified_native"] == 1
    assert "3g1" not in r["evidence_command"] or "indep_lightpub_verify.py" in r["evidence_command"]


def test_native_import_smoke_xml_is_not_full_parity(tmp_path):
    d = _run_script(tmp_path, [_row("XML", "需补门面")],
                    ["--budget-seconds", "60", "--probe-timeout", "30"])
    r = d["rows"][0]
    assert r["native_status"] == "可编可跑（导入烟测，未完整对拍）"
    assert r["probe_kind"] == "import_smoke"
    assert "IMPORT_OK" in r["stdout"]
    assert "未做完整语义对拍" in r["reason"]
    assert d["counts"]["verified_native"] == 1


def test_budget_exhaustion_marks_unverified_not_pass(tmp_path):
    d = _run_script(tmp_path, [_row("JSON", "原生可编"), _row("哈希", "原生可编")],
                    ["--budget-seconds", "0", "--budget-note", "unit-budget-zero"])
    assert d["methodology"]["mode"] == "degraded_budget"
    assert d["methodology"]["budget_note"] == "unit-budget-zero"
    assert d["methodology"]["executed_probe_count"] == 0
    assert d["counts"]["verified_native"] == 0
    for r in d["rows"]:
        assert r["native_status"] == "未验证（超预算降级）"
        assert r["probe_kind"] == "skipped_budget"
        assert r["fallback_allowed"] is False
        assert "未运行" in r["evidence_summary"]
        assert r["stage0_classification"] == "原生可编"


def test_no_light_rows_keep_stage0_classification(tmp_path):
    rows = [
        _row("测试虚拟库A", "仅文档规划、无实现"),
        _row("测试虚拟库B", "明确拒绝"),
        _row("测试虚拟库C", "需补门面"),
        _row("测试虚拟库D", "待确认"),
    ]
    d = _run_script(tmp_path, rows, ["--budget-seconds", "1"])
    assert d["counts"]["verified_native"] == 0
    got = {r["name"]: r for r in d["rows"]}
    assert got["测试虚拟库A"]["native_status"] == "无实现（仅文档规划）"
    assert got["测试虚拟库B"]["native_status"].startswith("明确拒绝")
    assert got["测试虚拟库C"]["native_status"] == "缺纯光明门面（仅Python桥接，未回退）"
    assert got["测试虚拟库D"]["native_status"].startswith("未验证")
    for r in d["rows"]:
        assert r["fallback_allowed"] is False
        assert "通过" not in r["native_status"]
        assert r["native_light_path"] == ""


def test_only_filter_does_not_silently_pass_others(tmp_path):
    d = _run_script(tmp_path, [_row("JSON", "原生可编"), _row("XML", "需补门面")],
                    ["--only", "JSON", "--budget-seconds", "0"])
    got = {r["name"]: r for r in d["rows"]}
    assert got["JSON"]["native_status"] == "未验证（超预算降级）"
    assert got["XML"]["native_status"] == "未验证（本次 --only 未选中）"
    assert d["counts"]["verified_native"] == 0
    assert "通过" not in got["JSON"]["native_status"]
    assert "通过" not in got["XML"]["native_status"]
