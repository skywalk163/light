# -*- coding: utf-8 -*-
"""T-0789 · CI 对 Windows/macOS 的红绿都要计数（「门禁有牙」的回归用例）。

## 这张卡要治什么

不是某条用例红，而是**整类红绿没有人记账**：

1. 矩阵 job 级 `continue-on-error: ${{ matrix.os != 'ubuntu-latest' }}` 把 Windows/macOS
   的 8 个 job 整块放行——红也不拦，流水线照样绿；
2. 4 处可执行的 `|| true` 后面只有 `test -f xxx.xml`，只证明「junit 产出了」，
   不证明用例通过；
3. 验收不看环境红台账，卡面写「两平台全绿」在 CI 结构上无法证伪。

## 本文件钉住三件事

- **放行可解除**：`workflow_dispatch` 的 `ci_canary=true` 时非 Linux job 真红；
- **计数真发生**：unit/integration junit 进跨平台闸门，输出里有逐平台 failed 数；
- **豁免有期限**：台账每条带到期日，缺/过期即红（不是永久豁免）。

## 为什么断言要读文件而不是只读函数

这些牙长在 workflow 的**接线**上：脚本再对，没接进 `run:` 也是零效果。
所以既测 `ci_judge_env_reds.py` 的 gate/lint 行为，也测 `ci.yml` 的接线形状。
"""

import datetime
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CI_YML = os.path.join(ROOT, ".github", "workflows", "ci.yml")
JUDGE = os.path.join(ROOT, "tests", "ci_judge_env_reds.py")
LEDGER = os.path.join(ROOT, "tests", "ci_environment_reds.txt")
KNOWN = os.path.join(ROOT, "docs", "known-issues", "README.md")
README = os.path.join(ROOT, "README.md")
BADGE_SVG = os.path.join(ROOT, "docs", "ci_badge.svg")
BADGE_JSON = os.path.join(ROOT, "docs", "ci_badge.json")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _step_block(name):
    """取 ci.yml 里某个 `- name: X` 到下一个 `- name:` 之间的整块（含自己的 name 行）。"""
    text = _read(CI_YML)
    start = text.index(f"- name: {name}")
    nxt = text.find("\n      - name:", start + 1)
    nxt2 = text.find("\n      - uses:", start + 1)
    ends = [x for x in (nxt, nxt2) if x != -1]
    return text[start:min(ends)] if ends else text[start:]


def _run_judge(*args, env_extra=None):
    env = dict(os.environ)
    env.pop("PYTEST_CURRENT_TEST", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, JUDGE, *args],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", env=env,
    )


def _write_junit(path, failed=(), passed=()):
    """junit 夹具：失败用例写 failure 子节点，通过用例只有 testcase。

    name 直接写完整 nodeid（`tests/x.py::Class::test_y`），因为闸门的还原逻辑
    见到 `::` 就不再按 classname 猜文件——夹具因此不依赖仓库里真有这个文件。
    """
    cases = []
    for nid in failed:
        cases.append(f'<testcase classname="" name="{nid}"><failure message="fixture"/></testcase>')
    for nid in passed:
        cases.append(f'<testcase classname="" name="{nid}"/>')
    path.write_text(
        f'<testsuite name="fixture" tests="{len(cases)}">{"".join(cases)}</testsuite>',
        encoding="utf-8",
    )


def _write_ledger(path, entries):
    """entries: [(id, nodeid, category, due)]；due 为空串表示故意缺列。"""
    lines = ["# fixture ledger"]
    for eid, nid, cat, due in entries:
        line = f"{eid}\t{nid}\t{cat}\t0\tfixture entry"
        if due:
            line += f"\t{due}"
        lines.append(line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── 1. 放行有出口（canary） ────────────────────────────────────────────────
def test_非Linux放行可被ci_canary解除():
    text = _read(CI_YML)
    m = re.search(r"^    continue-on-error: (.+)$", text, re.M)
    assert m, "ci.yml 找不到 job 级 continue-on-error"
    expr = m.group(1)
    assert "matrix.os != 'ubuntu-latest'" in expr, "默认仍要放行非 Ubuntu（不阻塞合并）"
    assert "inputs.ci_canary" in expr, "反跑输入必须能解除放行，否则『放行』等于『永不判红』"


def test_workflow_dispatch声明布尔反跑输入():
    text = _read(CI_YML)
    start = text.index("workflow_dispatch:")
    end = text.index("workflow_call:", start)
    block = text[start:end]
    assert "ci_canary:" in block
    assert "type: boolean" in block
    assert "default: false" in block, "平时默认必须是 false，否则常规流水线会红"


def test_反跑矩阵收敛到单份windows():
    """反跑是「证明有牙」，不是再烧一遍 12 份矩阵：canary 时只留 windows × 3.11。"""
    text = _read(CI_YML)
    start = text.index("        os: ${{")
    end = text.index("    steps:", start)
    block = text[start:end]
    assert "inputs.ci_canary" in block
    assert 'fromJSON(\'["windows-latest"]\')' in block
    assert 'fromJSON(\'["3.11"]\')' in block
    # 常规矩阵不能被反跑口径吃掉
    assert 'fromJSON(\'["ubuntu-latest","windows-latest","macos-latest"]\')' in block


def test_反跑步骤只打非Linux且注入开关():
    block = _step_block("有牙反跑（注入必红用例，仅 workflow_dispatch）")
    assert "github.event_name == 'workflow_dispatch'" in block
    assert "inputs.ci_canary" in block
    assert "runner.os != 'Linux'" in block, "反跑只需证 Windows/macOS 会红，不必拖 Ubuntu"
    assert "CI_CANARY" in block


# ── 2. 反跑用例平时 skip、注入时真红 ──────────────────────────────────────
def test_反跑用例平时跳过():
    env = dict(os.environ)
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("CI_CANARY", None)
    env["PYTHONUTF8"] = "1"
    r = subprocess.run(
        [sys.executable, "-m", "pytest", os.path.abspath(__file__), "-q",
         "-k", "反跑注入", "-o", "addopts=", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", env=env,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "skipped" in r.stdout, "平时必须 skip，不能污染常规全量"


@pytest.mark.skipif(os.environ.get("CI_CANARY") != "1",
                    reason="反跑注入用例：只在 workflow_dispatch 的 ci_canary=true 时执行")
def test_反跑注入_必红():
    assert False, "CI 有牙反跑：这条用例故意失败；它红了才说明 Windows/macOS job 会真红"


def test_反跑用例注入后真红():
    env = dict(os.environ)
    env.pop("PYTEST_CURRENT_TEST", None)
    env["CI_CANARY"] = "1"
    env["PYTHONUTF8"] = "1"
    r = subprocess.run(
        [sys.executable, "-m", "pytest", os.path.abspath(__file__), "-q",
         "-k", "反跑注入", "-o", "addopts=", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", env=env,
    )
    assert r.returncode != 0, "注入 CI_CANARY=1 后必须真红，否则『有牙反跑』是装饰"
    assert "CI 有牙反跑" in (r.stdout + r.stderr)


# ── 3. 计数接线：unit/integration 产 junit 并进跨平台闸门 ──────────────────
def test_unit与integration都产junit():
    text = _read(CI_YML)
    assert "--junitxml=.ci/unit.xml" in text, "Unit Tests 不产 junit，跨平台就无从计数"
    assert "--junitxml=.ci/integration.xml" in text
    assert "os.makedirs('.ci', exist_ok=True)" in text, "Windows 默认 pwsh 下不能用 mkdir -p"


def test_跨平台闸门吃三份junit且always跑():
    block = _step_block("回归闸门（跨平台·计数 + 台账外新增红）")
    assert "if: always() && runner.os != 'Linux'" in block, "前面步骤红了也要把计数打出来"
    assert "--junit unit=.ci/unit.xml" in block
    assert "--junit integration=.ci/integration.xml" in block
    assert "--junit root=.ci/root_other.xml" in block
    assert "--ledger tests/ci_environment_reds.txt" in block
    # check_regression 失败不能吞掉台账闸门的输出
    assert "rc_reg=$?" in block and "rc_env=$?" in block


def test_跨平台junit随run上传留证():
    block = _step_block("上传跨平台 junit（计数留证）")
    assert "actions/upload-artifact" in block
    assert "path: .ci/*.xml" in block


# ── 4. 4 处可执行 || true 的审计口径 ──────────────────────────────────────
def test_可执行软放行正好5处且都有test_f兜底():
    lines = _read(CI_YML).splitlines()
    idx = [i for i, l in enumerate(lines) if "|| true" in l and not l.lstrip().startswith("#")]
    assert len(idx) == 5, f"可执行 || true 应为 5 处（实测 {len(idx)}），口径变了要重审整张卡"
    for i in idx:
        window = "\n".join(lines[i:i + 3])
        assert "test -f " in window, f"第 {i + 1} 行的 || true 后面没有 junit 存在性兜底"


def test_全文21次但16次只是注释():
    lines = _read(CI_YML).splitlines()
    total = [l for l in lines if "|| true" in l]
    comments = [l for l in total if l.lstrip().startswith("#")]
    assert len(total) == 21, "card 口径：全文 21 次出现"
    assert len(comments) == 16, "card 口径：16 次只在注释里、不产生放行效果"
    assert len(total) - len(comments) == 5


def test_known_issues写明21与5的口径():
    doc = _read(KNOWN)
    assert "21 次" in doc and "16 次" in doc and "5 处" in doc
    for step in ("End-to-End Tests", "Root Directory Tests (Linux)",
                 "Root Directory Tests (Cross-platform)", "Pure-Light Tests",
                 "覆盖率门禁（核心四文件·70% 硬门槛）"):
        assert step in doc, f"审计表缺少步骤：{step}"
    assert "ci_canary" in doc


# ── 5. 台账到期日 ──────────────────────────────────────────────────────────
def _ledger_entries():
    entries = []
    for line in _read(LEDGER).splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        entries.append({
            "id": parts[0].strip(), "nodeid": parts[1].strip(),
            "category": parts[2].strip() if len(parts) > 2 else "",
            "due": parts[5].strip() if len(parts) > 5 else "",
        })
    return entries


def test_台账每条都有到期日且未过期():
    today = datetime.date.today()
    entries = _ledger_entries()
    assert len(entries) >= 45, "台账条目数异常减少，先确认不是误删"
    bad = []
    for e in entries:
        if not e["due"]:
            bad.append(f"{e['id']} 缺到期日")
            continue
        try:
            due = datetime.date.fromisoformat(e["due"])
        except ValueError:
            bad.append(f"{e['id']} 到期日格式错={e['due']}")
            continue
        if due < today:
            bad.append(f"{e['id']} 已过期 due={e['due']}")
    assert not bad, "台账到期日不合规（过期即红是卡面要求）：\n" + "\n".join(bad)


def test_台账补登O0目录大小():
    hits = [e for e in _ledger_entries()
            if "test_O0_目录大小_受控目录" in e["nodeid"]]
    assert hits, "T-0599 的反例用例必须补登台账（卡面完成标准）"
    for e in hits:
        assert e["due"], "补登条目必须带到期日"
        assert datetime.date.fromisoformat(e["due"]) >= datetime.date.today()


def test_lint拒绝缺到期日(tmp_path):
    ledger = tmp_path / "ledger.txt"
    _write_ledger(ledger, [("X-01", "tests/a.py::test_a", "环境", "")])
    r = _run_judge("lint", "--ledger", str(ledger), "--today", "2026-12-12")
    assert r.returncode == 1
    assert "缺到期日" in r.stdout


def test_lint拒绝过期条目(tmp_path):
    ledger = tmp_path / "ledger.txt"
    _write_ledger(ledger, [("X-01", "tests/a.py::test_a", "环境", "2020-01-01")])
    r = _run_judge("lint", "--ledger", str(ledger), "--today", "2026-12-12")
    assert r.returncode == 1
    assert "已过期" in r.stdout


def test_真实台账lint通过():
    r = _run_judge("lint", "--ledger", LEDGER)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "结论              : 通过" in r.stdout


# ── 6. 跨平台闸门 gate 的三态 ─────────────────────────────────────────────
def _gate_fixture(tmp_path, failed, passed, due="2027-06-30"):
    ledger = tmp_path / "ledger.txt"
    _write_ledger(ledger, [("X-01", "tests/a.py::test_known", "环境", due)])
    junit = tmp_path / "unit.xml"
    _write_junit(junit, failed=failed, passed=passed)
    return ledger, junit


def test_gate_只命中台账时判绿且打印计数(tmp_path):
    ledger, junit = _gate_fixture(
        tmp_path, failed=["tests/a.py::test_known"], passed=["tests/a.py::test_ok"])
    r = _run_judge("gate", "--label", "Windows · Python 3.11",
                   "--junit", f"unit={junit}",
                   "--ledger", str(ledger), "--today", "2026-12-12")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 failed / 2 collected" in r.stdout, "计数必须逐平台可见"
    assert "台账内豁免        : 1" in r.stdout
    assert "台账外新增红 **: 0" in r.stdout


def test_gate_台账外新增红判红并点名(tmp_path):
    ledger, junit = _gate_fixture(
        tmp_path,
        failed=["tests/a.py::test_known", "tests/b.py::test_untracked"],
        passed=["tests/a.py::test_ok"])
    r = _run_judge("gate", "--label", "Windows · Python 3.11",
                   "--junit", f"unit={junit}",
                   "--ledger", str(ledger), "--today", "2026-12-12")
    assert r.returncode == 1
    assert "2 failed / 3 collected" in r.stdout
    assert "tests/b.py::test_untracked" in r.stdout


def test_gate_台账过期也判红(tmp_path):
    ledger, junit = _gate_fixture(tmp_path, failed=[], passed=["tests/a.py::test_ok"],
                                  due="2020-01-01")
    r = _run_judge("gate", "--label", "Windows · Python 3.11",
                   "--junit", f"unit={junit}",
                   "--ledger", str(ledger), "--today", "2026-12-12")
    assert r.returncode == 1, "没有失败也要因台账过期判红（不许永久豁免）"
    assert "已过期" in r.stdout


def test_gate_junit未产出按红计(tmp_path):
    ledger, _ = _gate_fixture(tmp_path, failed=[], passed=[])
    r = _run_judge("gate", "--junit", f"unit={tmp_path / 'nope.xml'}",
                   "--ledger", str(ledger), "--today", "2026-12-12")
    assert r.returncode == 1, "junit 缺失=该步没跑起来，不能静默当 0 failed"
    assert "MISSING" in r.stdout


def test_self_check仍可重放且不是noop():
    r = _run_judge("self-check", "--ledger", LEDGER)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "反向演示" in r.stdout and "正确识别新增红 1 条" in r.stdout


# ── 7. 徽章不再冒充实时状态 ───────────────────────────────────────────────
def test_徽章说明在徽章之上():
    readme = _read(README)
    note = readme.index("静态快照")
    badge_line = readme.index("[![CI 门禁")
    assert note < badge_line, "静态快照说明必须在徽章上方，视觉上不能仍是『绿=当前』"
    assert "非实时" in readme[badge_line:badge_line + 120]
    assert "actions/workflows/ci.yml" in readme[badge_line:badge_line + 160]


def test_徽章元数据声明非实时():
    data = json.loads(_read(BADGE_JSON))
    assert data["kind"] == "static-snapshot"
    assert data["generated_at"] == "2026-10-11"
    assert data["live_status_url"].startswith("https://github.com/")
    assert "非实时" in data["note"]
    svg = _read(BADGE_SVG)
    assert "静态快照" in svg and "非实时" in svg
