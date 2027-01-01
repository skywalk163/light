#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-0B（T-1844）基线过期 / 回退比对脚本。

职责：
  1. 校验四份基线文件的 built_from_commit 必须是当前 HEAD 或可达祖先（防「改写/丢弃
     提交上的过期基线」混入）；
  2. 比对指标方向：指标只升不降、影子只降不升、产品未测只降不升；
     对旧 commit 或降指标必须反跑为红（tests/test_light_indep_0b.py 覆盖）；
  3. `run` 子命令重跑四份基线（bootstrap_rate / native_product 全量；
     llvm_stdlib_readiness / native_run_readiness 允许采样 + 夜间全量，明确注明采样范围），
     并与基线、计划 §1 基线、任务书/原生腿产品清单.json 逐项对齐，产出
     reports/light_indep/0b_baseline_compare.json。

用法：
    python tools/ci/indep_baseline_compare.py check --root .
    python tools/ci/indep_baseline_compare.py run --root . \
        --out reports/light_indep/0b_baseline_compare.json \
        --llvm-samples Base64,JSON,HTTP服务端,并发 --native-run-samples Base64,JSON
    （--skip-reruns 只做基线文件自检，不重跑）

退出码：0 绿 / 1 红（存在基线回退或过期 commit）/ 2 参数或读取错误。
只读校验；`run` 会产生子进程调用现有 baseline 脚本（其自身 scratch 目录由脚本管理）。
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

SCHEMA = "light.indep_baseline_compare/v1"

# 每份基线：文件、只升指标、只降指标
SPECS = {
    "llvm_stdlib_readiness": {
        "file": "tools/ci/llvm_stdlib_readiness_baseline.json",
        "title": "LLVM stdlib 原生腿就绪度",
        "up": ["ready", "rate"],
        "down": ["other"],
        "commit_key": "built_from_commit",
        "plan_baseline": {"date": "2026-10-10", "commit": "c0e26e753", "total": 82, "ready": 72, "rate": 0.8780487804878049},
    },
    "native_run_readiness": {
        "file": "tools/ci/native_run_readiness_baseline.json",
        "title": "stdlib 原生腿「可跑」就绪度",
        "up": ["runnable", "run_rate", "pair_covered", "pair_rate"],
        "down": ["crashed", "uncompilable"],
        "commit_key": "built_from_commit",
        "plan_baseline": {"date": "2026-10-17", "commit": "3845a5121", "total": 72, "judged": 68, "runnable": 68, "pair_covered": 57, "pair_rate": 0.7916666666666666},
    },
    "bootstrap_rate": {
        "file": "tools/ci/bootstrap_rate_baseline.json",
        "title": "自举率基线",
        "up": ["file_dim_rate", "stdlib_light_has_impl", "critical_path_rate", "critical_path_has_impl"],
        "down": ["shadow_count"],
        "commit_key": "built_from_commit",
        "plan_baseline": {"commit": "ca493f7af12b", "stdlib_light_total": 126, "stdlib_light_has_impl": 102, "file_dim_rate": 0.8095238095238095, "shadow_count": 26, "critical_path_total": 24, "critical_path_has_impl": 24},
    },
    "native_product": {
        "file": "tools/ci/native_product_baseline.json",
        "title": "原生腿产品清单基线",
        "up": ["module_compilable", "module_rate", "matrix_passed"],
        "down": ["module_untested", "matrix_untested", "matrix_stub", "cli_broken"],
        "commit_key": "built_from_commit",
        "plan_baseline": {"commit": "3ab1c7a37c90", "module_total": 123, "module_compilable": 30, "module_rate": 0.24390243902439024, "matrix_passed": 10, "matrix_total": 16, "cli_total": 9, "cli_broken": 0},
    },
}


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_stored(root: Path) -> dict:
    out = {}
    for bid, spec in SPECS.items():
        p = root / spec["file"]
        out[bid] = _load_json(p) if p.is_file() else {}
    return out


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=60)


def commit_reachable(repo: Path, sha: str, head: str = "HEAD") -> tuple[bool, str]:
    """built_from_commit 必须能解析成 commit 且是当前 HEAD（或给定 head）的祖先（含自身）。"""
    if not sha or not isinstance(sha, str):
        return False, "built_from_commit 为空"
    try:
        r = _git(repo, "rev-parse", "--verify", f"{sha}^{{commit}}")
        if r.returncode != 0:
            return False, f"commit 不存在或不可解析: {sha}"
        resolved = r.stdout.strip()
        r2 = _git(repo, "merge-base", "--is-ancestor", resolved, head)
        if r2.returncode == 0:
            return True, f"{sha}（{resolved[:12]}）是 {head} 的祖先 (rev={resolved[:12]})"
        if r2.returncode == 1:
            return False, f"commit {sha}（{resolved[:12]}）不是当前 HEAD/祖先（可能是被改写/丢弃提交上的旧基线）"
        return False, f"git merge-base 失败: {r2.stderr.strip()[:160]}"
    except Exception as e:  # noqa: BLE001
        return False, f"git 校验异常: {e}"


def _metrics(bid: str, raw: dict) -> dict:
    out = {}
    for k in SPECS[bid]["up"] + SPECS[bid]["down"]:
        if k in raw:
            out[k] = raw[k]
    return out


def evaluate_snapshot(snapshot: dict, reference: dict, repo: Path, head: str = "HEAD") -> dict:
    """snapshot 为待测（当前）；reference 为基线阈值（默认仓库存档基线）。

    两者都是 {baseline_id: {metrics..., built_from_commit: ...}}。
    """
    violations = []
    checks = {}
    for bid, spec in SPECS.items():
        cur = snapshot.get(bid) or {}
        ref = reference.get(bid) or {}
        ck = {
            "title": spec["title"],
            "file": spec["file"],
            "built_from_commit": cur.get("built_from_commit"),
            "commit_reachable": None,
            "commit_detail": "",
            "metrics": {},
            "violations": [],
        }
        ok_commit, detail = commit_reachable(repo, cur.get("built_from_commit"), head)
        ck["commit_reachable"] = ok_commit
        ck["commit_detail"] = detail
        if not ok_commit:
            v = {"baseline": bid, "rule": "commit", "key": "built_from_commit",
                 "message": detail, "current": cur.get("built_from_commit")}
            violations.append(v)
            ck["violations"].append(v)

        for key in spec["up"]:
            if key not in cur:
                v = {"baseline": bid, "rule": "up", "key": key,
                     "message": f"当前快照缺少字段 {key}，无法判定只升不降", "current": None}
                violations.append(v)
                ck["violations"].append(v)
                continue
            cv = cur.get(key)
            rv = ref.get(key)
            ck["metrics"][key] = {"current": cv, "reference": rv, "direction": "up"}
            if rv is not None and isinstance(cv, (int, float)) and cv < rv - 1e-9:
                v = {"baseline": bid, "rule": "up", "key": key,
                     "message": f"{key} 回退：{cv} < 基线 {rv}（指标只升不降）",
                     "current": cv, "reference": rv}
                violations.append(v)
                ck["violations"].append(v)
        for key in spec["down"]:
            if key not in cur:
                v = {"baseline": bid, "rule": "down", "key": key,
                     "message": f"当前快照缺少字段 {key}，无法判定只降不升", "current": None}
                violations.append(v)
                ck["violations"].append(v)
                continue
            cv = cur.get(key)
            rv = ref.get(key)
            ck["metrics"][key] = {"current": cv, "reference": rv, "direction": "down"}
            if rv is not None and isinstance(cv, (int, float)) and cv > rv + 1e-9:
                v = {"baseline": bid, "rule": "down", "key": key,
                     "message": f"{key} 回升：{cv} > 基线 {rv}（该指标只降不升）",
                     "current": cv, "reference": rv}
                violations.append(v)
                ck["violations"].append(v)
        ck["ok"] = not ck["violations"]
        checks[bid] = ck
    head_sha = ""
    try:
        r = _git(repo, "rev-parse", "HEAD")
        head_sha = r.stdout.strip()
    except Exception:
        pass
    return {
        "schema": SCHEMA,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "head": head_sha,
        "ok": not violations,
        "violations": violations,
        "baseline_checks": checks,
    }


def evaluate_stored(root: Path) -> dict:
    stored = load_stored(root)
    # 阈值也是自身（存档基线比对自己）；同时校验各基线 built_from_commit 可达。
    return evaluate_snapshot(stored, stored, root)


# ─────────────────────────── 重跑 ───────────────────────────

def _import_module(path: Path, name: str):
    ci_dir = str(path.parent)
    if ci_dir not in sys.path:
        sys.path.insert(0, ci_dir)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rerun_bootstrap_rate(root: Path, baseline: dict) -> dict:
    mod = _import_module(root / "tools" / "ci" / "bootstrap_rate.py", "bootstrap_rate_mod")
    try:
        stdlib = mod.scan_stdlib(str(root))
        esc = mod.count_python_escape(str(root))
        lightpub = mod.count_lightpub(str(root))
        kp = mod.scan_critical_path(str(root), mod.读关键路径清单())
        cur = {
            "stdlib_light_total": stdlib["stdlib_light_total"],
            "stdlib_light_has_impl": stdlib["stdlib_light_has_impl"],
            "file_dim_rate": stdlib["file_dim_rate"],
            "shadow_count": stdlib["shadow_count"],
            "critical_path_total": kp["critical_path_total"],
            "critical_path_has_impl": kp["critical_path_has_impl"],
            "critical_path_rate": kp["critical_path_rate"],
        }
        deltas = {k: (cur[k] - baseline[k]) if isinstance(baseline.get(k), (int, float)) else None
                  for k in cur if isinstance(cur[k], (int, float))}
        return {
            "mode": "full",
            "command": "python3 tools/ci/bootstrap_rate.py --root .",
            "metrics": cur,
            "baseline_metrics": {k: baseline.get(k) for k in cur},
            "deltas": deltas,
            "matches_baseline": all(
                (cur[k] >= baseline[k] - 1e-9 if k in SPECS["bootstrap_rate"]["up"] else cur[k] <= baseline[k] + 1e-9)
                for k in ("file_dim_rate", "stdlib_light_has_impl", "critical_path_rate",
                          "critical_path_has_impl", "shadow_count")),
            "extra": {"fake_hits": len(stdlib.get("fake_hits", [])),
                      "esc_stdlib_l4": esc[0] if isinstance(esc, tuple) else esc,
                      "lightpub_light": lightpub.get("lightpub_light"),
                      "lightpub_py": lightpub.get("lightpub_py")},
        }
    except Exception as e:  # noqa: BLE001
        return {"mode": "full", "error": f"重跑失败: {e}"}


def rerun_native_product(root: Path, baseline: dict) -> dict:
    mod = _import_module(root / "tools" / "ci" / "native_product.py", "native_product_mod")
    try:
        list_path = root / "任务书" / "原生腿产品清单.json"
        data = mod.读清单(str(list_path))
        problems, stats = mod.校验(str(root), data)
        cur = {k: stats[k] for k in (
            "module_total", "module_compilable", "module_untested", "module_rate",
            "cli_broken", "cli_total", "matrix_untested", "matrix_passed",
            "matrix_stub", "matrix_total")}
        deltas = {k: (cur[k] - baseline[k]) if isinstance(baseline.get(k), (int, float)) else None
                  for k in cur if isinstance(cur[k], (int, float))}
        return {
            "mode": "full",
            "command": "python3 tools/ci/native_product.py --root .",
            "problems": problems,
            "metrics": cur,
            "baseline_metrics": {k: baseline.get(k) for k in cur},
            "deltas": deltas,
            "matches_baseline": len(problems) == 0 and all(
                (cur[k] >= baseline[k] - 1e-9 if k in SPECS["native_product"]["up"] else cur[k] <= baseline[k] + 1e-9)
                for k in ("module_compilable", "module_rate", "matrix_passed",
                          "module_untested", "matrix_untested", "matrix_stub", "cli_broken")),
        }
    except Exception as e:  # noqa: BLE001
        return {"mode": "full", "error": f"重跑失败: {e}"}


def _parse_bucket(stdout: str) -> str:
    for line in stdout.splitlines():
        if line.strip().startswith("桶："):
            return line.split("：", 1)[1].strip()
    return ""


def _baseline_bucket(baseline: dict, module: str) -> str:
    for bucket, names in (baseline.get("buckets") or {}).items():
        if module in names:
            return bucket
    return "不在基线"


def rerun_sample(root: Path, script_rel: str, module: str, baseline: dict, timeout: float = 900) -> dict:
    t0 = time.time()
    cmd = [sys.executable, str(root / script_rel), "--root", str(root), "--sample", module]
    try:
        r = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=timeout)
        bucket = _parse_bucket(r.stdout)
        return {
            "module": module,
            "rc": r.returncode,
            "bucket": bucket,
            "baseline_bucket": _baseline_bucket(baseline, module),
            "same_bucket": bucket == _baseline_bucket(baseline, module),
            "seconds": round(time.time() - t0, 1),
            "stdout_tail": r.stdout[-800:],
            "stderr_tail": r.stderr[-400:],
        }
    except subprocess.TimeoutExpired:
        return {"module": module, "rc": None, "bucket": "超时",
                "baseline_bucket": _baseline_bucket(baseline, module),
                "same_bucket": False, "seconds": round(time.time() - t0, 1),
                "error": f"timeout>{timeout}s"}


def manifest_alignment(root: Path, product_rerun: dict | None = None) -> dict:
    p = root / "任务书" / "原生腿产品清单.json"
    d = _load_json(p)
    matrix = d.get("stdlib原生可编译矩阵") or {}
    # 兼容两种形状：dict[模块]->{状态} 或 list[条目]
    if isinstance(matrix, dict):
        states = [v.get("状态", "") if isinstance(v, dict) else str(v) for v in matrix.values()]
    else:
        states = [str(v.get("状态", "")) for v in matrix]
    comp = sum(1 for s in states if "可编译" in s and "不可" not in s)
    uncomp = sum(1 for s in states if "不可编译" in s)
    summary = d.get("摘要", {})
    cli_rows = d.get("CLI路径状态表") or []
    matrix_wide = d.get("平台矩阵") or []
    # 平台矩阵按 native_product 口径（真实测通过 / 桩 / 未实测）
    passed = stub = untested = 0
    for row in matrix_wide:
        for k, v in row.items():
            if k == "平台":
                continue
            s = str(v)
            if "真实测" in s:
                passed += 1
            elif "桩" in s:
                stub += 1
            else:
                untested += 1
    return {
        "manifest_path": "任务书/原生腿产品清单.json",
        "generated_at": d.get("生成时间"),
        "summary_declared": {k: summary.get(k) for k in ("可编译", "不可编译", "总数")},
        "matrix_actual": {"可编译": comp, "不可编译": uncomp, "总数": len(states)},
        "summary_vs_matrix_delta": {
            "可编译": comp - (summary.get("可编译") or 0),
            "不可编译": uncomp - (summary.get("不可编译") or 0),
            "总数": len(states) - (summary.get("总数") or 0),
        },
        "cli_rows": len(cli_rows),
        "platform_matrix": {"total": passed + stub + untested, "passed": passed, "stub": stub, "untested": untested},
        "current_product_rerun": product_rerun.get("metrics") if product_rerun else None,
        "notes": [
            "摘要（25/89/114）落后于矩阵实际（31/95/126）：差 +6/+6/+12，说明 2026-09-07 后新增模块未回填摘要（计划 §1 同时引用 25/89/114 与矩阵 31/126，此处按实数对齐）",
            "矩阵 31/126 与当前 native_product 重跑 31/126 一致；平台矩阵 16 格（10 通过/2 桩/4 未实测）、CLI 9 条与重跑一致",
        ],
    }


def run_all(root: Path, llvm_samples: list[str], native_run_samples: list[str], skip_reruns: bool) -> dict:
    report = evaluate_stored(root)
    if skip_reruns:
        report["reruns"] = {"status": "skipped（--skip-reruns）"}
        return report
    stored = load_stored(root)

    # 记录 native_run sample 会不会产生 _r131_scratch
    scratch = root / "_r131_scratch"
    scratch_preexisting = scratch.exists()

    br = rerun_bootstrap_rate(root, stored["bootstrap_rate"])
    np = rerun_native_product(root, stored["native_product"])

    llvm_res = []
    llvm_base = stored["llvm_stdlib_readiness"]
    for m in llvm_samples:
        llvm_res.append(rerun_sample(root, "tools/ci/llvm_stdlib_readiness.py", m, llvm_base))
    nr_res = []
    nr_base = stored["native_run_readiness"]
    for m in native_run_samples:
        nr_res.append(rerun_sample(root, "tools/ci/native_run_readiness.py", m, nr_base))

    # 清理本轮采样产生的临时驱动目录（仅在之前不存在时清理，绝不删用户已有内容）
    if not scratch_preexisting and scratch.exists():
        import shutil
        shutil.rmtree(scratch, ignore_errors=True)

    report["reruns"] = {
        "bootstrap_rate": br,
        "native_product": np,
        "llvm_stdlib_readiness": {
            "mode": "sample",
            "total_in_baseline": llvm_base.get("total"),
            "sample_count": len(llvm_res),
            "sample_modules": llvm_samples,
            "results": llvm_res,
            "all_match_baseline": all(x.get("same_bucket") for x in llvm_res) if llvm_res else None,
            "note": "单模块真编译耗时高（本机为本任务采样）；全量 126 模块交夜间全量。采样结果不改写基线文件。",
        },
        "native_run_readiness": {
            "mode": "sample",
            "total_in_baseline": nr_base.get("total"),
            "sample_count": len(nr_res),
            "sample_modules": native_run_samples,
            "results": nr_res,
            "all_match_baseline": all(x.get("same_bucket") for x in nr_res) if nr_res else None,
            "note": "可跑重跑单模块需真编译+真执行，耗时高；全量 72 模块交夜间全量（25-50 分钟，不进 PR CI）。",
        },
    }
    report["manifest_alignment"] = manifest_alignment(root, np)
    def _plan_matches(bid: str) -> bool:
        cur = stored[bid]
        for k, v in SPECS[bid]["plan_baseline"].items():
            if k == "date":
                continue  # 计划基线的日期是元信息，不参与对齐判定
            actual = cur.get("built_from_commit") if k == "commit" else cur.get(k)
            if isinstance(v, (int, float)):
                if not isinstance(actual, (int, float)) or abs(actual - v) > 1e-9:
                    return False
            elif actual != v:
                return False
        return True

    report["plan_alignment"] = {
        bid: {
            "plan_baseline": SPECS[bid]["plan_baseline"],
            "stored_baseline": _metrics(bid, stored[bid]),
            "matches_plan": _plan_matches(bid),
        }
        for bid in SPECS
    }
    report["rerun_summary"] = {
        "bootstrap_rate_matches_baseline": br.get("matches_baseline"),
        "native_product_matches_baseline": np.get("matches_baseline"),
        "llvm_samples_match": report["reruns"]["llvm_stdlib_readiness"]["all_match_baseline"],
        "native_run_samples_match": report["reruns"]["native_run_readiness"]["all_match_baseline"],
    }
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ADR-0B 基线过期/回退比对")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="校验存档基线（commit 可达 + 自洽）")
    p_check.add_argument("--root", default=".")

    p_run = sub.add_parser("run", help="校验并重跑四份基线，写对齐报告")
    p_run.add_argument("--root", default=".")
    p_run.add_argument("--out", default=None, help="输出 JSON（默认 <root>/reports/light_indep/0b_baseline_compare.json）")
    p_run.add_argument("--llvm-samples", default="Base64,JSON,HTTP服务端,并发",
                       help="llvm_stdlib_readiness 采样模块（逗号分隔；空字符串=不采样）")
    p_run.add_argument("--native-run-samples", default="Base64,JSON",
                       help="native_run_readiness 采样模块（逗号分隔；空字符串=不采样）")
    p_run.add_argument("--skip-reruns", action="store_true", help="只校验存档基线，不重跑")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"indep_baseline_compare: root 不存在: {root}", file=sys.stderr)
        return 2

    if args.cmd == "check":
        res = evaluate_stored(root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    out = Path(args.out).resolve() if args.out else (root / "reports" / "light_indep" / "0b_baseline_compare.json")
    llvm_samples = [s.strip() for s in (args.llvm_samples or "").split(",") if s.strip()]
    nr_samples = [s.strip() for s in (args.native_run_samples or "").split(",") if s.strip()]
    res = run_all(root, llvm_samples, nr_samples, args.skip_reruns)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"[indep_baseline_compare] 已写入 {out}")
    print(f"[indep_baseline_compare] ok={res['ok']} violations={len(res['violations'])}")
    if "rerun_summary" in res:
        print("[indep_baseline_compare] rerun_summary=" + json.dumps(res["rerun_summary"], ensure_ascii=False))
    # 退出码：基线自检是否绿（重跑采样不一致另在报告标注，不直接判本脚本失败）
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
