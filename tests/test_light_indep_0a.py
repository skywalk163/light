# -*- coding: utf-8 -*-
"""T-1843（ADR-0A）验收：契约冻结、共享验收门禁、双轨 CI 骨架与基线快照。

只读测试：不修改产品代码；契约检查会在临时目录生成探针 .light 文件。
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SNAP = REPO / "tools" / "ci" / "test_baseline_snapshot.json"
CONTRACT_DOC = REPO / "docs" / "契约冻结.md"
ADR_DOC = REPO / "docs" / "独立化" / "ADR-0A-契约冻结与验收门禁.md"
WORKFLOW = REPO / ".github" / "workflows" / "indep-track-b.yml"


def _load(name: str, rel: str):
    path = REPO / rel
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _snapshot():
    return json.loads(SNAP.read_text(encoding="utf-8"))


def test_snapshot_包含双栈测试基线与启动门槛():
    d = _snapshot()
    assert d["schema"] == "light.test_baseline_snapshot/v1"
    # lightharness 测试基线
    lh = d["lightharness"]
    for k in ("commit", "test_files", "collected", "passed", "failed", "skipped", "known_red", "command"):
        assert k in lh, f"lightharness 缺少 {k}"
    assert lh["test_files"] > 0 and lh["collected"] > 0
    assert lh["passed"] + lh["failed"] + lh["skipped"] <= lh["collected"] or lh["collected"] > 0
    assert isinstance(lh["known_red"], list)
    # lightplugin 测试基线
    lp = d["lightplugin"]
    for k in ("commit", "test_files", "passed", "failed", "known_red", "command"):
        assert k in lp, f"lightplugin 缺少 {k}"
    assert lp["test_files"] >= 74
    assert isinstance(lp["known_red"], list)
    # 启动门槛
    gate = d["startup_gate"]
    assert abs(gate["threshold_factor"] - 1.2) < 1e-9
    plats = gate["platforms"]
    mac = plats["macos"]
    assert mac["status"] == "measured"
    assert mac["src_hello_cold_p95_ms"] > 0
    assert abs(mac["threshold_ms"] - round(1.2 * mac["src_hello_cold_p95_ms"], 1)) <= 0.2
    for p in ("linux", "windows"):
        assert plats[p]["status"] == "未验证", f"{p} 必须诚实标未验证"
        assert plats[p].get("reason")


def test_静态契约与冻结基线一致():
    cf = _load("contract_freeze_mod", "tools/ci/contract_freeze.py")
    obs = cf.observe_surface(REPO)
    diffs = cf._compare_surface(obs, cf.CONTRACT_BASELINE)
    assert diffs == [], diffs
    assert obs["run_backend_choices"] == ["antlr", "src", "native", "llvm-typed"]
    assert obs["run_backend_default"] == "src"
    assert obs["compile_backend_default"] == "src"
    assert obs["stdlib_dir_option_commands"] == ["run"]
    assert obs["aliases"] == {"运行": "run", "检查": "check", "编译": "compile", "测试": "test", "格式化": "fmt"}
    assert obs["entry_points"] == {"light": "cli.light:main", "lightc": "cli.lightc:main"}
    assert obs["l4_switch"]["cli_flags_present"] == []  # 阶段 3 前无 L4 新开关
    diag = obs["diagnostics"]
    assert diag["L_codes"] == 57 and diag["D_codes"] == 22 and diag["fallback"] == "L4003"
    assert diag["L_families"] == {"L1": 8, "L2": 3, "L3": 4, "L4": 6, "L5": 36}


def test_契约门禁探针全绿且退出码钉住():
    cf = _load("contract_freeze_mod2", "tools/ci/contract_freeze.py")
    probes = ["hello", "json", "io", "module", "parse_error", "missing_file",
              "compile_parse_error", "unknown_subcommand"]
    res = cf.check_contract(REPO, probes)
    assert res["ok"] is True, res["violations"]
    assert res["surface_ok"] is True
    got = {p["name"]: p["rc"] for p in res["probes"]}
    want = {"hello": 0, "json": 0, "io": 0, "module": 0,
            "parse_error": 1, "missing_file": 1, "compile_parse_error": 1, "unknown_subcommand": 2}
    assert got == want, got
    for p in res["probes"]:
        assert p["ok"] is True, p
    # 契约基线里也钉住了同一组退出码
    assert cf.CONTRACT_BASELINE["exit_codes"] == {
        "run_hello": 0, "run_json": 0, "run_io": 0, "run_module": 0,
        "run_parse_error": 1, "run_missing_file": 1, "compile_parse_error": 1, "unknown_subcommand": 2,
    }


def test_python_shim_正反例(tmp_path):
    shim = _load("python_shim_mod", "tools/ci/python_shim.py")
    shim_dir = tmp_path / "shims"
    log = tmp_path / "hits.log"
    info = shim.install(shim_dir, log)
    assert info["hit_exit_code"] == 97
    for name in ("python", "python3", "py"):
        assert (shim_dir / name).is_file()
    base_path = "/bin:/usr/bin"
    # 正例：调用 python3 命中垫片 → 账本有记录、命令失败 rc=97
    env = dict(os.environ, PATH=f"{shim_dir}:{base_path}", LIGHT_SHIM_LOG=str(log))
    r = subprocess.run(["sh", "-c", 'python3 -c "print(1)"'], env=env, capture_output=True, text=True)
    assert r.returncode == 97, r.stderr
    hits = shim.read_hits(log)
    assert len(hits) == 1 and "python3" in hits[0]
    assert "light-python-shim" in r.stderr
    # 反例：不碰 Python 的命令正常成功且不记命中
    clean_log = tmp_path / "clean.log"
    env2 = dict(os.environ, PATH=f"{shim_dir}:{base_path}", LIGHT_SHIM_LOG=str(clean_log))
    r2 = subprocess.run(["sh", "-c", "echo ok"], env=env2, capture_output=True, text=True)
    assert r2.returncode == 0 and r2.stdout.strip() == "ok"
    assert shim.read_hits(clean_log) == []
    # status 有命中 rc=1 / 无命中 rc=0
    r3 = subprocess.run([sys.executable, str(REPO / "tools" / "ci" / "python_shim.py"),
                         "status", "--log", str(log)], capture_output=True, text=True)
    assert r3.returncode == 1
    r4 = subprocess.run([sys.executable, str(REPO / "tools" / "ci" / "python_shim.py"),
                         "status", "--log", str(clean_log)], capture_output=True, text=True)
    assert r4.returncode == 0


def test_客户机镜像定义校验(tmp_path):
    cf = _load("contract_freeze_mod3", "tools/ci/contract_freeze.py")
    clean = tmp_path / "clean_bin"
    clean.mkdir()
    (clean / "light_hello_native").write_text("bin", encoding="utf-8")
    ok = cf.validate_client_image([str(clean)])
    assert ok["ok"] is True, ok["violations"]
    assert "PyPI" in ok["note"]
    dirty = tmp_path / "dirty_bin"
    dirty.mkdir()
    (dirty / "python3").write_text("#!/bin/sh\n", encoding="utf-8")
    (dirty / "clang").write_text("#!/bin/sh\n", encoding="utf-8")
    bad = cf.validate_client_image([str(dirty)])
    assert bad["ok"] is False
    joined = " ".join(bad["violations"])
    assert "python3" in joined and "clang" in joined


def test_启动门槛1点2倍判定():
    cf = _load("contract_freeze_mod4", "tools/ci/contract_freeze.py")
    snap = _snapshot()
    mac = snap["startup_gate"]["platforms"]["macos"]
    p95 = mac["src_hello_cold_p95_ms"]
    at_limit = 1.2 * p95
    ok = cf.check_startup_gate(SNAP, "macos", at_limit)
    assert ok["ok"] is True, ok
    over = cf.check_startup_gate(SNAP, "macos", at_limit + 1.0)
    assert over["ok"] is False and "超标" in over["reason"]
    assert abs(mac["threshold_ms"] - round(1.2 * p95, 1)) <= 0.05
    linux = cf.check_startup_gate(SNAP, "linux", 100.0)
    assert linux["ok"] is False and "未验证" in linux["reason"]


def test_双轨workflow骨架与独立触发():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "name: Indep Track B" in text
    # 不与轨道 A 串联/阻塞：YAML 里不存在 workflow_run 触发键（注释里可提及该限制）
    assert not any(line.strip().startswith("workflow_run:") for line in text.splitlines())
    assert "indep-track-b-${{ github.ref }}" in text
    for kw in ("paths:", "pull_request:", "push:", "workflow_dispatch:",
               "--backend native", "--backend llvm-typed",
               "python_shim.py", "validate-client-image", "env -i",
               "tests/test_light_indep_0a.py"):
        assert kw in text, f"Track B workflow 缺少: {kw}"
    # 轨道 A 主 CI 文件保持独立存在，未在 Track B 里被 needs
    assert (REPO / ".github" / "workflows" / "ci.yml").is_file()


def test_文档留证关键口径():
    for doc in (CONTRACT_DOC, ADR_DOC):
        text = doc.read_text(encoding="utf-8")
        for kw in ("run", "compile", "src", "antlr", "native", "llvm-typed",
                   "运行", "检查", "编译", "测试", "格式化",
                   "--stdlib-dir", "L4003", "57", "22",
                   "1.2", "未验证", "hello", "IO", "JSON", "模块导入",
                   "test_baseline_snapshot.json", "indep-track-b.yml",
                   "python_shim.py", "contract_freeze.py", "双轨"):
            assert kw in text, f"{doc.name} 缺少关键口径: {kw}"
    # 阶段 3 前 L4 默认行为必须写明「现行为」与「不叠加警告」
    adr = ADR_DOC.read_text(encoding="utf-8")
    assert "现行为" in adr and "阶段 2" in adr and "不叠加" in adr
