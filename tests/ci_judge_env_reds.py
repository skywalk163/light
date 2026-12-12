# -*- coding: utf-8 -*-
"""light-merge Windows 本机门禁「环境红」判据脚本（R90-B）。

为什么要有它：
  Windows 本机 LM 全量长期有若干条**与本轮改动无因果关系**的红（环境/负载归因），
  但一直靠人肉分辨「存量 / 环境 / 真回归」；而 `多平台矩阵.py --mode lm-full
  --refresh-local` 会把新基线写进 latest 再自比，「新增红 0」是自比、恒为 0、没有意义。
  本脚本把判据固定下来：对拍**上一份时间戳基线**（不是 latest），台账内的红容忍，
  台账外的红 = 回归红。

判据：
  新增红 = 本轮失败集合 − 基线失败集合（基线缺省 = 环境红台账全集）
  新增红 == 0 → rc 0（绿）；> 0 → rc 1（红）

子命令：
  judge       对拍本轮失败集合与基线，输出报告 + 退出码
  self-check  对 R89 基线（2026-09-24-003348）重放，须输出新增红 0；
              并做反向演示（注入 1 条合成红必须被识别）证明判据不是 no-op
  gate        CI 跨平台闸门：吃多份 junit（unit/integration/root…），逐平台计数；
              台账内红豁免、台账外新增红判红、台账过期判红（T-0789）
  lint        台账体检：每条必须有到期日、不得过期、nodeid 不得重复（T-0789）

输入：
  --current   junit XML（*.xml，pytest --junitxml 产物）或失败集合 JSON
  --baseline  基线 JSON（`lightharness/reports/本机lm基线_<ts>.json`）；缺省取台账全集
  --ledger    台账路径（缺省 tests/ci_environment_reds.txt）

退出码：0=绿 / 1=存在新增红（或台账过期/缺到期日） / 2=参数或 IO 错误
"""
import argparse
import datetime
import json
import os
import sys
import xml.etree.ElementTree as ET

_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LEDGER = os.path.join(_HERE, "ci_environment_reds.txt")

# self-check 用的历史基线（R89 收口时的 Windows 全量）
DEFAULT_SELF_CHECK_BASELINE = os.path.join(
    _HERE, "..", "..", "lightharness", "reports", "本机lm基线_2026-09-24-003348.json")


# ── 台账 ────────────────────────────────────────────────────────────────────
def load_ledger(path=DEFAULT_LEDGER):
    """解析环境红台账 → (nodeids: set[str], meta: list[dict])

    台账格式（tab 分隔，与 lightharness 对齐，T-0789 起加第 6 列到期日）：
        <编号>\t<nodeid>\t<类别>\t<是否负载敏感 0/1>\t<说明>\t<到期日 YYYY-MM-DD>
    以 `#` 开头的行为注释，不解析。

    第 6 列缺失时 due 为空串，由 lint/gate 判红——台账不许变成永久豁免。
    """
    nodeids, meta = set(), []
    if not os.path.isfile(path):
        return nodeids, meta
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            eid = parts[0].strip()
            nodeid = parts[1].strip()
            if not nodeid:
                continue
            category = parts[2].strip() if len(parts) > 2 else ""
            load_sensitive = (parts[3].strip() if len(parts) > 3 else "0") in ("1", "true", "True")
            note = parts[4].strip() if len(parts) > 4 else ""
            due = parts[5].strip() if len(parts) > 5 else ""
            nodeids.add(nodeid)
            meta.append({"id": eid, "nodeid": nodeid, "category": category,
                         "load": load_sensitive, "note": note, "due": due})
    return nodeids, meta


def parse_due(value):
    """到期日 → date；空/格式错/非法日期一律 None（由 lint/gate 判红）。"""
    s = str(value or "").strip()
    if not s:
        return None
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:
        return None


def ledger_due_report(meta, today=None):
    """台账到期体检：返回 (missing, malformed, expired)。

    - missing：没有第 6 列（或为空）；
    - malformed：写了但 parse 不了（比如 2026/12/31、2026-13-01）；
    - expired：合法到期日 < today（到期日当天仍算有效）。
    """
    today = today or datetime.date.today()
    missing, malformed, expired = [], [], []
    for m in meta:
        due_date = parse_due(m.get("due"))
        if not str(m.get("due") or "").strip():
            missing.append(m)
        elif due_date is None:
            malformed.append(m)
        elif due_date < today:
            expired.append(m)
    return missing, malformed, expired


# ── 失败集合 ────────────────────────────────────────────────────────────────
def load_failures_from_junit(xml_path):
    """从 pytest --junitxml 产物取失败/错误用例的 nodeid。

    junit 只给 classname（点分）+ name，没有 file 属性，需要还原成
    pytest 风格的 nodeid 才能与台账/基线对拍（`tests/x.py::Class::test_y`）。
    还原规则：把 classname 按点拆开拼成路径试文件系统——
      · 全部段拼起来 + ".py" 存在 → 最后一段是文件名（模块级函数）；
      · 否则最后一段是类名，去掉它再拼，并把类名插回 nodeid。
    """
    repo_root = os.path.dirname(_HERE)
    root = ET.parse(xml_path).getroot()
    out = []
    for tc in root.iter("testcase"):
        if not any(child.tag in ("failure", "error") for child in tc):
            continue
        cls = tc.get("classname") or ""
        name = tc.get("name") or ""
        if "::" in name:
            out.append(name)
            continue
        parts = cls.split(".") if cls else []
        file_part, cls_part = "", None
        if parts:
            cand = os.path.join(repo_root, *parts) + ".py"
            if os.path.isfile(cand):
                file_part = "/".join(parts) + ".py"
            elif len(parts) >= 2:
                file_part = "/".join(parts[:-1]) + ".py"
                cls_part = parts[-1]
            else:
                file_part = parts[0] + ".py"
        nodeid = f"{file_part}::{cls_part}::{name}" if cls_part else (
            f"{file_part}::{name}" if file_part else name)
        out.append(nodeid)
    return out


def load_failures(path):
    """统一入口：按扩展名分派（.xml → junit；.json → 基线/列表）。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"失败集合文件不存在: {path}")
    if path.lower().endswith(".xml"):
        return load_failures_from_junit(path)
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        failed = data.get("failed")
        if failed is None:
            for key in ("failures", "red"):
                if key in data:
                    failed = data[key]
                    break
        if failed is None:
            raise ValueError(f"无法从 JSON 解析失败集合: {path}")
        data = failed
    if not isinstance(data, list):
        raise ValueError(f"失败集合必须是列表: {path}")
    out = []
    for x in data:
        if isinstance(x, dict):
            nid = x.get("id") or x.get("nodeid")
        else:
            nid = x
        if nid:
            out.append(str(nid).strip())
    return out


def junit_summary(xml_path):
    """junit 计数（闸门报告用）：total / failed / errors / skipped。

    与 load_failures_from_junit 分开：那边只关心「哪些 nodeid 红」，
    这边要回答「这个平台跑了多少、红了多少」，两个口径互不替代。
    """
    root = ET.parse(xml_path).getroot()
    total = failed = errors = skipped = 0
    for tc in root.iter("testcase"):
        total += 1
        tags = {child.tag for child in tc}
        if "failure" in tags:
            failed += 1
        if "error" in tags:
            errors += 1
        if "skipped" in tags:
            skipped += 1
    return {"total": total, "failed": failed, "errors": errors,
            "skipped": skipped, "red": failed + errors}


# ── 判据核心 ────────────────────────────────────────────────────────────────
def judge(current, baseline):
    cur, base = set(current), set(baseline)
    return {
        "new_reds": cur - base,
        "env_reds_present": cur & base,
        "recovered": base - cur,
        "counts": {"current": len(cur), "baseline": len(base),
                   "new": len(cur - base), "present": len(cur & base),
                   "recovered": len(base - cur)},
    }


def _print_report(result, baseline_label):
    c = result["counts"]
    print("=" * 64)
    print("[Windows LM 环境红判据] 新增红对拍报告")
    print("-" * 64)
    print(f"  基线来源          : {baseline_label}")
    print(f"  本轮失败数        : {c['current']}")
    print(f"  基线失败数        : {c['baseline']}")
    print(f"  命中基线/台账     : {c['present']} 条")
    print(f"  已恢复(基线有本轮无): {c['recovered']} 条")
    print(f"  ** 新增红 **      : {c['new']} 条")
    if result["new_reds"]:
        print("  新增红清单（疑似回归，必须逐条给解释）:")
        for f in sorted(result["new_reds"]):
            print(f"    x {f}")
    if result["env_reds_present"]:
        print("  命中基线/台账:")
        for f in sorted(result["env_reds_present"]):
            print(f"    . {f}")
    print("-" * 64)
    print(f"  判据结论          : "
          f"{'绿（新增红 = 0）' if c['new'] == 0 else '红（存在新增红）'}")
    print("=" * 64)


# ── 子命令 ──────────────────────────────────────────────────────────────────
def cmd_judge(args):
    try:
        current = load_failures(args.current)
    except Exception as e:
        print(f"[错误] 读取当前失败集合失败: {e}", file=sys.stderr)
        return 2
    ledger_ids, _ = load_ledger(args.ledger)
    if args.baseline:
        try:
            baseline = load_failures(args.baseline)
            label = args.baseline
        except Exception as e:
            print(f"[错误] 读取基线失败: {e}", file=sys.stderr)
            return 2
    else:
        baseline = ledger_ids
        label = f"环境红台账 ({os.path.basename(args.ledger)})，{len(ledger_ids)} 条"
    _print_report(judge(current, baseline), label)
    return 0 if not (set(current) - set(baseline)) else 1


def cmd_self_check(args):
    """对历史基线重放 + 反向演示，证明判据可复现且不是 no-op。"""
    print("[self-check] 重放历史基线 + 反向演示")
    all_ok = True

    base_path = args.baseline or DEFAULT_SELF_CHECK_BASELINE
    if os.path.isfile(base_path):
        baseline = load_failures(base_path)
        print(f"  历史基线: {os.path.basename(base_path)}（{len(baseline)} 条失败）")
        r = judge(baseline, baseline)
        n = r["counts"]["new"]
        status = "PASS" if n == 0 else "FAIL"
        all_ok = all_ok and (n == 0)
        print(f"  [{status}] 基线自对拍: 失败 {r['counts']['current']} / 新增红 {n}")
    else:
        print(f"  [WARN] 历史基线不存在，跳过重放: {base_path}")

    # 反向演示：台账之外注入 1 条合成红，必须被识别为新增红
    ledger_ids, _ = load_ledger(args.ledger)
    print(f"  台账条目数: {len(ledger_ids)}")
    synthetic = sorted(ledger_ids) + ["tests/test_合成_new_regression.py::test_never_exists"]
    demo = judge(synthetic, ledger_ids)
    if demo["counts"]["new"] == 1:
        print(f"  [PASS] 反向演示: 注入 1 条合成红 → 正确识别新增红 {demo['counts']['new']} 条")
    else:
        print(f"  [FAIL] 反向演示: 应识别 1 条，实际 {demo['counts']['new']}", file=sys.stderr)
        all_ok = False

    print("=" * 64)
    print(f"[self-check] 结论: {'全部通过' if all_ok else '存在失败'}")
    print("=" * 64)
    return 0 if all_ok else 1


def _today_from_arg(args):
    if getattr(args, "today", None):
        d = parse_due(args.today)
        if d is None:
            print(f"[错误] --today 不是合法日期（要 YYYY-MM-DD）: {args.today}",
                  file=sys.stderr)
            return None
        return d
    return datetime.date.today()


def cmd_gate(args):
    """CI 跨平台闸门：多份 junit 逐平台计数 + 台账豁免 + 到期检查。

    设计口径（T-0789）：
      - 「计数」优先：即使台账外的红不该阻塞合并，也必须先把它打印出来；
      - 「豁免」有边界：只豁免台账内的 nodeid，台账外一律算新增红；
      - 「豁免」有期限：台账过期/缺到期日，同样判红（不允许永久豁免）。
    """
    today = _today_from_arg(args)
    if today is None:
        return 2
    if not os.path.isfile(args.ledger):
        print(f"[错误] 台账不存在: {args.ledger}", file=sys.stderr)
        return 2

    ledger_ids, meta = load_ledger(args.ledger)
    per, current = [], set()
    for spec in args.junit:
        if "=" not in spec:
            print(f"[错误] --junit 需写成 label=path: {spec}", file=sys.stderr)
            return 2
        label, path = spec.split("=", 1)
        if not os.path.isfile(path):
            # 缺 junit = 那一步整步没跑起来。不 return 2——「没跑」本身就是要计的红，
            # 但必须显式出现在报告里，不能静默当成 0 failed。
            per.append({"label": label, "path": path, "stats": None,
                        "failed": [], "missing": True})
            continue
        try:
            failed_ids = load_failures_from_junit(path)
            stats = junit_summary(path)
        except Exception as e:  # noqa: BLE001
            print(f"[错误] 解析 junit 失败: {label} -> {path}: {e}", file=sys.stderr)
            return 2
        per.append({"label": label, "path": path, "stats": stats,
                    "failed": failed_ids, "missing": False})
        current |= set(failed_ids)

    missing, malformed, expired = ledger_due_report(meta, today)
    new = current - ledger_ids
    hit = current & ledger_ids

    print("=" * 64)
    print(f"[跨平台环境红闸门] {args.label or '(未命名平台)'}")
    print("-" * 64)
    for item in per:
        s = item["stats"]
        if item.get("missing") or s is None:
            print(f"  {item['label']:<12}: MISSING（junit 未产出，{item['path']}）")
            continue
        print(f"  {item['label']:<12}: {s['red']} failed / {s['total']} collected"
              f"（failure {s['failed']} + error {s['errors']}，skipped {s['skipped']}）")
    print(f"  合计失败          : {len(current)}")
    print(f"  台账内豁免        : {len(hit)}")
    print(f"  ** 台账外新增红 **: {len(new)}")
    print(f"  台账到期体检      : {len(meta)} 条（缺到期日 {len(missing)} /"
          f" 格式错 {len(malformed)} / 已过期 {len(expired)}）")
    if new:
        print("  新增红清单（疑似回归，必须逐条给解释）:")
        for nid in sorted(new):
            print(f"    x {nid}")
    if expired:
        print("  已过期台账（到期未销账，先复跑再决定续期或删条目）:")
        for m in expired:
            print(f"    ! {m['id']}  due={m['due']}  {m['nodeid']}")
    if missing or malformed:
        print("  到期日不合规（必须补 YYYY-MM-DD）:")
        for m in missing:
            print(f"    ? {m['id']}  缺到期日  {m['nodeid']}")
        for m in malformed:
            print(f"    ? {m['id']}  格式错={m['due']}  {m['nodeid']}")
    missing_junit = [i["label"] for i in per if i.get("missing")]
    if missing_junit:
        print("  junit 未产出（该步没跑起来，按 red 计）: " + ", ".join(missing_junit))
    print("-" * 64)
    ok = not (new or missing or malformed or expired or missing_junit)
    print(f"  判据结论          : {'绿（台账外新增红 = 0，台账未过期）' if ok else '红'}")
    print("=" * 64)
    return 0 if ok else 1


def cmd_lint(args):
    """台账体检：每条必须有到期日、日期合法、未过期、nodeid 不重复。"""
    today = _today_from_arg(args)
    if today is None:
        return 2
    if not os.path.isfile(args.ledger):
        print(f"[错误] 台账不存在: {args.ledger}", file=sys.stderr)
        return 2
    _, meta = load_ledger(args.ledger)
    missing, malformed, expired = ledger_due_report(meta, today)

    seen, dup = set(), []
    for m in meta:
        if m["nodeid"] in seen:
            dup.append(m)
        seen.add(m["nodeid"])

    print("=" * 64)
    print(f"[环境红台账体检] {os.path.basename(args.ledger)}")
    print("-" * 64)
    print(f"  条目数            : {len(meta)}")
    print(f"  缺到期日          : {len(missing)}")
    print(f"  到期日格式错      : {len(malformed)}")
    print(f"  已过期            : {len(expired)}（today={today.isoformat()}）")
    print(f"  nodeid 重复       : {len(dup)}")
    for m in missing:
        print(f"    ? {m['id']} 缺到期日: {m['nodeid']}")
    for m in malformed:
        print(f"    ? {m['id']} 格式错={m['due']}: {m['nodeid']}")
    for m in expired:
        print(f"    ! {m['id']} 已过期 due={m['due']}: {m['nodeid']}")
    for m in dup:
        print(f"    ! {m['id']} 重复 nodeid: {m['nodeid']}")
    print("-" * 64)
    ok = not (missing or malformed or expired or dup)
    print(f"  结论              : {'通过' if ok else '不通过'}")
    print("=" * 64)
    return 0 if ok else 1


def build_parser():
    p = argparse.ArgumentParser(description="light-merge Windows 门禁环境红判据脚本")
    sub = p.add_subparsers(dest="cmd", required=True)

    j = sub.add_parser("judge", help="对拍本轮失败集合与基线")
    j.add_argument("--current", required=True, help="junit XML 或失败集合 JSON")
    j.add_argument("--baseline", default=None, help="基线 JSON（缺省=台账全集）")
    j.add_argument("--ledger", default=DEFAULT_LEDGER, help="台账路径")
    j.set_defaults(func=cmd_judge)

    s = sub.add_parser("self-check", help="重放历史基线 + 反向演示")
    s.add_argument("--baseline", default=None, help="历史基线 JSON（缺省=R89 基线）")
    s.add_argument("--ledger", default=DEFAULT_LEDGER, help="台账路径")
    s.set_defaults(func=cmd_self_check)

    g = sub.add_parser("gate", help="CI 跨平台闸门：逐平台计数 + 台账豁免 + 到期检查")
    g.add_argument("--junit", action="append", default=[], required=True,
                   metavar="LABEL=PATH", help="可重复；label 用于报告（unit/integration/root）")
    g.add_argument("--ledger", default=DEFAULT_LEDGER, help="台账路径")
    g.add_argument("--label", default="", help="平台标签（如 Windows · Python 3.11）")
    g.add_argument("--today", default=None, help="覆盖当天（YYYY-MM-DD，测试用）")
    g.set_defaults(func=cmd_gate)

    l = sub.add_parser("lint", help="台账体检：到期日必填、不得过期、nodeid 不重复")
    l.add_argument("--ledger", default=DEFAULT_LEDGER, help="台账路径")
    l.add_argument("--today", default=None, help="覆盖当天（YYYY-MM-DD，测试用）")
    l.set_defaults(func=cmd_lint)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
