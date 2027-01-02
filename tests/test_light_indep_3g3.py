# -*- coding: utf-8 -*-
"""T-1872（3G3 / ADR-3G3）：无 Python CI 矩阵测试。

覆盖：
- 已提交矩阵报告结构、平台齐全、缺平台标 untested、镜像定义区分、反跑证据齐全；
- 反跑门禁：任何依赖客户 Python/clang 的步骤成功时校验必须变红（validate_report/纯函数）；
- 客户干净 PATH 审计：PATH 含 python/clang 或系统目录必须报违规；
- 反跑 CLI 实跑：python 命中 shim exit 97，clang 不可解析非 0；
- workflow 静态接入：轨道 B 独立化测试、矩阵脚本、反跑步骤、真实干净容器且不 apt/pip 安装；
- TLS 生产接线能力检测：未合入 3C2a 时报告标 unverified，不伪造通过。
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "ci" / "indep_ci_matrix.py"
REPORT_REL = ROOT / "reports" / "light_indep" / "3g3_matrix.json"
WORKFLOW = ROOT / ".github" / "workflows" / "indep-matrix.yml"


def _load_module():
    spec = importlib.util.spec_from_file_location("indep_ci_matrix_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


G3 = _load_module()


def _load_report() -> dict:
    return json.loads(REPORT_REL.read_text(encoding="utf-8"))


def test_committed_report_passes_validation_and_marks_missing_platforms():
    report = _load_report()
    errors = G3.validate_report(report, ROOT)
    assert errors == [], "\n".join(errors)
    assert report["schema"] == "light.indep.ci_matrix/v1"
    assert report["task"] == "T-1872" and report["adr"] == "ADR-3G3"

    platforms = report["platforms"]
    for key in ("macos-x86_64", "macos-arm64", "linux-x86_64", "linux-aarch64", "windows-x86_64"):
        assert key in platforms, f"缺少平台 {key}"

    # 非宿主平台必须标 untested 且写明原因，绝不能冒充通过。
    host_key = report["host"]["platform_key"]
    for key, entry in platforms.items():
        if key == host_key:
            continue
        assert entry["status"] == "untested", f"{key} 非宿主平台应标 untested"
        assert entry.get("reason"), f"{key} untested 缺少原因"
        assert not entry.get("checks"), f"{key} untested 不应有 checks"
    assert report["summary"]["failed_platforms"] == []
    assert report["summary"]["overall"] in ("partial", "passed")

    # 探针源码纯光明（无 L4）且标记登记一致。
    probes = report["probes"]
    assert set(probes) == {"io", "json", "http", "tls"}
    for name, meta in probes.items():
        assert meta["pure_light_no_l4"] is True
        assert meta["marker"] == G3.PROBE_MARKERS[name]


def test_report_uses_distinct_images_and_contains_anti_run_evidence():
    report = _load_report()
    images = report["image_definitions"]
    assert "python" in images["dev_ci"]["allowed"]
    for forbidden in ("python", "python3", "py", "clang", "clang++"):
        assert forbidden in images["client_clean"]["forbidden"]
    assert images["client_clean"]["runtime_python"] is False
    assert images["client_clean"]["runtime_clang"] is False

    host_key = report["host"]["platform_key"]
    host = report["platforms"][host_key]
    assert host["image_kind"] == "client_clean"
    assert host["isolation"] == "sanitized_path_python_shim"
    checks = host["checks"]
    for cname in ("io", "json", "http", "tls"):
        assert checks[cname]["image_kind"] == "client_clean"
    for cname in ("native_dep_guard", "baseline_stale_check"):
        assert checks[cname]["image_kind"] == "dev_ci"
    for cname in ("anti_run_python", "anti_run_clang"):
        assert checks[cname]["image_kind"] == "client_clean"

    # 已通过的客户探针必须带编译/运行证据；反跑必须记录预期失败。
    for cname in ("io", "json", "http"):
        if checks[cname]["status"] == "passed":
            assert checks[cname]["compile_rc"] == 0
            assert checks[cname]["run_rc"] == 0
            assert checks[cname]["marker_found"] is True
    py = checks["anti_run_python"]
    assert py["status"] == "passed"
    assert py["rc"] == G3.SHIM_HIT_EXIT_CODE == 97
    assert py["shim_hits"] >= 1
    cl = checks["anti_run_clang"]
    assert cl["status"] == "passed"
    assert cl["resolved"] is None
    assert cl["rc"] not in (0, None)
    # 正常客户运行阶段 shim 必须 0 命中。
    assert checks["shim_zero_hits"]["status"] == "passed"
    assert checks["shim_zero_hits"]["hits"] == 0
    # 本机模拟不是真实容器/独立 OS，不能宣称已验证真实干净容器。
    assert report["host"]["real_clean_container_or_os_verified"] is False


def test_validate_report_turns_red_on_dishonest_mutations():
    base = _load_report()
    assert G3.validate_report(copy.deepcopy(base), ROOT) == []

    # 1) 缺少平台登记
    r = copy.deepcopy(base)
    r["platforms"].pop("linux-x86_64", None)
    assert any("缺少平台登记" in e for e in G3.validate_report(r, ROOT))

    # 2) 非宿主 untested 平台冒充 passed
    r = copy.deepcopy(base)
    alien = next(k for k, v in r["platforms"].items() if v["status"] == "untested")
    r["platforms"][alien].update({"status": "passed", "checks": {}, "executed_at": "2026-01-01T00:00:00+08:00"})
    errs = G3.validate_report(r, ROOT)
    assert any(alien in e for e in errs), errs

    # 3) 开发/CI 镜像冒充客户镜像
    r = copy.deepcopy(base)
    r["platforms"][r["host"]["platform_key"]]["checks"]["io"]["image_kind"] = "dev_ci"
    errs = G3.validate_report(r, ROOT)
    assert any("不得用开发/CI 镜像冒充客户镜像" in e for e in errs), errs

    # 4) 反跑 Python 依赖若成功（rc=0/无命中）则门禁变红
    r = copy.deepcopy(base)
    r["platforms"][r["host"]["platform_key"]]["checks"]["anti_run_python"].update(
        {"status": "passed", "rc": 0, "shim_hits": 0})
    errs = G3.validate_report(r, ROOT)
    assert any("anti_run_python" in e for e in errs), errs
    assert G3.evaluate_anti_run_step("python", 0, None, 0, "")["status"] == "failed"

    # 5) 反跑 clang 若可解析或成功退出则门禁变红
    r = copy.deepcopy(base)
    r["platforms"][r["host"]["platform_key"]]["checks"]["anti_run_clang"].update(
        {"status": "passed", "resolved": "/usr/bin/clang", "rc": 0})
    errs = G3.validate_report(r, ROOT)
    assert any("anti_run_clang" in e for e in errs), errs
    assert G3.evaluate_anti_run_step("clang", 0, None, 0, "")["status"] == "failed"
    assert G3.evaluate_anti_run_step("clang", 127, None, 0, "")["status"] == "passed"

    # 6) 标 passed 的探针缺少运行证据
    r = copy.deepcopy(base)
    r["platforms"][r["host"]["platform_key"]]["checks"]["io"]["compile_rc"] = 1
    errs = G3.validate_report(r, ROOT)
    assert any("io" in e for e in errs), errs

    # 7) 缺少必需检查项
    r = copy.deepcopy(base)
    r["platforms"][r["host"]["platform_key"]]["checks"].pop("anti_run_clang", None)
    errs = G3.validate_report(r, ROOT)
    assert any("checks 缺少" in e for e in errs), errs

    # 8) summary 与 platforms 不一致
    r = copy.deepcopy(base)
    r["summary"]["failed_platforms"] = ["windows-x86_64"]
    assert any("summary.failed_platforms" in e for e in G3.validate_report(r, ROOT))


def test_anti_run_cli_python_and_clang_steps_fail():
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "anti-run", "--root", str(ROOT), "--json"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=90,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["status"] == "passed"
    assert d["python"]["status"] == "passed"
    assert d["python"]["rc"] == 97 and d["python"]["shim_hits"] >= 1
    assert "light-python-shim" in d["python"]["stderr"]
    assert d["clang"]["status"] == "passed"
    assert d["clang"]["resolved"] is None
    assert d["clang"]["rc"] not in (0, None)
    assert d["clean_path_audit"]["ok"] is True
    assert d["clean_path_audit"]["violations"] == []


def test_clean_path_audit_rejects_python_clang_and_system_dirs(tmp_path):
    shim_dir = tmp_path / "shims"
    log = tmp_path / "hits.log"
    G3.install_shims(shim_dir, log)
    clean_bin = tmp_path / "clean_bin"
    clean_bin.mkdir()
    # 只有 shim + 白名单工具（sh）→ 审计通过
    sh_path = __import__("shutil").which("sh")
    if sh_path:
        os.symlink(sh_path, clean_bin / "sh")
    clean_path = os.pathsep.join([str(shim_dir), str(clean_bin)])
    audit = G3.audit_clean_path(clean_path, shim_dir)
    assert audit["ok"] is True, audit["violations"]
    assert audit["clang_resolved"] is None
    assert audit["python_entries"]["python3"] is not None
    assert str(Path(audit["python_entries"]["python3"]).parent) == str(shim_dir.resolve())

    # 放入假 python3 / clang → 必须违规
    (clean_bin / "python3").write_text("#!/bin/sh\necho real-python\n", encoding="utf-8")
    (clean_bin / "clang").write_text("#!/bin/sh\necho clang\n", encoding="utf-8")
    os.chmod(clean_bin / "python3", 0o755)
    os.chmod(clean_bin / "clang", 0o755)
    bad = G3.audit_clean_path(clean_path, shim_dir)
    assert bad["ok"] is False
    assert any("python3" in v for v in bad["violations"])
    assert any("clang" in v for v in bad["violations"])

    # PATH 含系统目录 /usr/bin 也必须违规
    sys_audit = G3.audit_clean_path(os.pathsep.join([str(shim_dir), "/usr/bin"]), shim_dir)
    assert sys_audit["ok"] is False
    assert any("/usr/bin" in v for v in sys_audit["violations"])


def test_check_report_cli_green_and_red(tmp_path):
    r_ok = subprocess.run(
        [sys.executable, str(SCRIPT), "check-report", "--root", str(ROOT),
         "--report", str(REPORT_REL)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=90,
    )
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "ok=True" in r_ok.stdout

    # 篡改：把 untested 平台写成 passed → check-report 必须 exit 1
    bad = _load_report()
    alien = next(k for k, v in bad["platforms"].items() if v["status"] == "untested")
    bad["platforms"][alien] = {
        "status": "passed", "platform": alien, "checks": {},
        "executed_at": "2026-01-02T00:00:00+08:00",
    }
    bad_path = tmp_path / "bad_report.json"
    bad_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    r_bad = subprocess.run(
        [sys.executable, str(SCRIPT), "check-report", "--root", str(ROOT),
         "--report", str(bad_path)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=90,
    )
    assert r_bad.returncode == 1
    assert "ERROR" in r_bad.stdout

    r_missing = subprocess.run(
        [sys.executable, str(SCRIPT), "check-report", "--root", str(ROOT),
         "--report", str(tmp_path / "nope.json")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=90,
    )
    assert r_missing.returncode == 2


def test_workflow_wires_track_b_tests_matrix_and_real_clean_container():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    # 轨道 B 独立化测试接入
    assert "tests/test_light_indep_*.py" in text
    assert "track-b-tests:" in text
    # 矩阵脚本执行 / 反跑 / 报告校验三件套
    assert "tools/ci/indep_ci_matrix.py anti-run" in text
    assert "tools/ci/indep_ci_matrix.py run" in text
    assert "tools/ci/indep_ci_matrix.py check-report" in text
    # 真实干净容器：ubuntu:24.04、无网络、先断言 python/clang/pip 不存在
    assert "ubuntu:24.04" in text
    assert "docker run --rm --network none" in text
    seg_start = text.index("真实客户干净容器")
    seg_end = text.index("上传矩阵报告", seg_start)
    segment = text[seg_start:seg_end]
    assert "command -v python3" in segment
    assert "command -v clang" in segment
    assert "command -v pip3" in segment
    assert "CLIENT_CLEAN_CONTAINER_OK" in segment
    # 干净容器步骤内不得安装 Python/clang 或使用 Python 编排
    assert "apt-get install" not in segment
    assert "pip install" not in segment
    assert "work/client-bin/g3_io" in segment


def test_probe_sources_are_pure_light_and_use_markers():
    sources = G3.probe_sources(18080, 18443)
    assert set(sources) == {"io", "json", "http", "tls"}
    for name, src in sources.items():
        assert G3.PROBE_MARKERS[name] in src
        for forbidden in ("引 Python", "引 Py", "引 C", "导 Python", "导入 Python"):
            assert forbidden not in src, f"{name} 探针含 L4/Python 依赖: {forbidden}"
        assert "17777" not in src or name == "http"  # 参数确实注入
    assert "http://127.0.0.1:18080/probe" in sources["http"]
    assert "https://localhost:18443/probe" in sources["tls"]


def test_tls_capability_gate_does_not_mask_missing_dependency(tmp_path):
    # 未合入 3C2a 的基线：必须判为未就绪并携带阻塞原因
    fake = tmp_path / "repo"
    (fake / "src" / "llvm").mkdir(parents=True)
    (fake / "src" / "llvm" / "compiler.py").write_text(
        "def get_link_libs():\n    return ['-lm', '-pthread']\n", encoding="utf-8")
    ready, reason = G3.tls_production_ready(fake)
    assert ready is False
    assert "3C2a" in reason or "T-1867" in reason

    # 合入 3C2a 特征后：判定就绪
    (fake / "src" / "llvm" / "compiler.py").write_text(
        "def get_link_libs():\n    return ['-lmbedtls', '-lmbedx509', '-lmbedcrypto']\n"
        "def resolve_posix_tls_assets():\n    pass\n"
        "# -DLIGHT_TLS_MBEDTLS\n", encoding="utf-8")
    ready2, _ = G3.tls_production_ready(fake)
    assert ready2 is True

    # 报告诚实性：当前基线若未就绪，tls 不能是 passed
    report = _load_report()
    host = report["platforms"][report["host"]["platform_key"]]
    current_ready, _ = G3.tls_production_ready(ROOT)
    if not current_ready:
        assert host["checks"]["tls"]["status"] == "unverified"
        assert host["checks"]["tls"].get("reason")
        assert host["checks"]["tls"].get("blocked_by") == ["T-1867", "ADR-3C2a"]


def test_run_refuses_to_masquerade_foreign_platform(tmp_path):
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "run", "--root", str(ROOT),
         "--platform", "windows-x86_64", "--report", str(tmp_path / "should_not_write.json")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 2
    assert "拒绝冒充" in r.stderr
    assert not (tmp_path / "should_not_write.json").exists()
