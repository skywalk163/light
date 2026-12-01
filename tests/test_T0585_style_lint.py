# -*- coding: utf-8 -*-
"""T-0585：`light ai lint --style=工程体|教学体` 文体收敛 linter。

验收口径（任务卡）：
* 规则表从 ``spec/light.spec.json`` 的 ``keywords[].主形式`` / ``别名`` 派生，
  不新造第二份词表；spec 没登记的 初始化 / 读取文件 **不猜**；
* 工程体：`试/捕/掷` 提示改为 `尝试/捕获/抛出`；教学体反向；
* 只告警不阻塞：即使有告警，CLI 退出码也是 0（用法错才是 2）；
* 反跑：故意把 `尝试` 写进教学体文件必须告警；
* 不扫 stdlib/。

测试一半直接调纯模块，一半走真实 CLI 子进程（外部 Agent 消费的是
stdout / stderr / 退出码三样东西）。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ai_strict
from ai_strict import (
    STYLE_CODE,
    StyleError,
    StrictSpecError,
    check_style,
    check_style_report,
    style_rules,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = REPO_ROOT / "spec" / "light.spec.json"

ENGINEERING = "工程体"
TEACHING = "教学体"

REQUIRED_DIAGNOSTIC_FIELDS = (
    "code", "severity", "stage", "line", "column",
    "message", "hint", "fixes", "candidates", "provisional",
)


def _run_lint(*argv, cwd=None, env=None):
    """跑真实 CLI，返回 CompletedProcess（UTF-8 解码后的文本）。"""
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "cli.light", "ai", "lint", *argv],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(cwd or REPO_ROOT), timeout=180, env=env,
    )


# --------------------------------------------------------------------------- #
# 纯模块：规则表与判定
# --------------------------------------------------------------------------- #

def test_规则表只从spec派生异常处理三对():
    pairs = style_rules()
    got = {(p.main, p.alias) for p in pairs}
    assert got == {("试", "尝试"), ("捕", "捕获"), ("掷", "抛出")}
    # spec 未登记 aliases 的两对不猜（卡面红线）
    words = {w for pair in got for w in pair}
    assert "初始化" not in words
    assert "读取文件" not in words


def test_工程体_教学写法全部告警且给出可套用修复():
    source = "试:\n  印(1)\n捕 错:\n  印(错)\n掷 \"炸\"\n"
    findings = check_style(source, style=ENGINEERING)
    assert [(f.line, f.actual, f.expected) for f in findings] == [
        (1, "试", "尝试"),
        (3, "捕", "捕获"),
        (5, "掷", "抛出"),
    ]
    assert all(f.code == STYLE_CODE for f in findings)
    assert all(f.style_kind == ENGINEERING for f in findings)
    assert [f.to_dict()["severity"] for f in findings] == ["warning"] * 3
    assert all(f.fixes == (f.expected,) for f in findings)


def test_教学体_工程写法全部告警():
    source = "尝试:\n  印(1)\n捕获 错:\n  印(错)\n抛出 \"炸\"\n"
    findings = check_style(source, style=TEACHING)
    assert [(f.line, f.actual, f.expected) for f in findings] == [
        (1, "尝试", "试"),
        (3, "捕获", "捕"),
        (5, "抛出", "掷"),
    ]
    assert all(f.style_kind == TEACHING for f in findings)


def test_教学体文件里故意写尝试必须告警():
    source = "试:\n  印(1)\n尝试:\n  印(2)\n"
    findings = check_style(source, style=TEACHING)
    assert len(findings) == 1
    assert findings[0].line == 3
    assert findings[0].actual == "尝试"
    assert findings[0].expected == "试"


def test_关键字当标识符用不告警():
    # lightharness 里真实出现过的写法：单字关键字被当变量名 / 形参。
    source = (
        "设 例 为 1\n"
        "如果 例 != 0:\n"
        "  设 遍 为 例\n"
        "段落 规范化(文本, 遍):\n"
        "  返回 遍\n"
    )
    assert check_style(source, style=ENGINEERING) == []
    assert check_style(source, style=TEACHING) == []


def test_注释和字符串里的写法不告警():
    source = '# 试:\n打印("尝试 / 捕获")\n'
    assert check_style(source, style=ENGINEERING) == []
    assert check_style(source, style=TEACHING) == []


def test_位置精确到行列且end_column开区间():
    source = "设 甲 为 1\n  试:\n    印(甲)\n"
    [finding] = check_style(source, style=ENGINEERING)
    assert (finding.line, finding.column, finding.end_column) == (2, 3, 4)
    assert source.splitlines()[1][2:3] == "试"


def test_非法文体抛StyleError():
    with pytest.raises(StyleError):
        check_style("试:\n", style="文言体")


def test_spec读不到抛StrictSpecError而不是静默空表():
    with pytest.raises(StrictSpecError):
        check_style("试:\n", style=ENGINEERING,
                    spec_path=REPO_ROOT / "spec" / "不存在的.spec.json")


def test_to_dict兼容ai_check_json字段并另加style_kind():
    [finding] = check_style("试:\n", style=ENGINEERING)
    data = finding.to_dict()
    for field in REQUIRED_DIAGNOSTIC_FIELDS:
        assert field in data
    assert data["style_kind"] == ENGINEERING
    assert data["actual"] == "试"
    assert data["expected"] == "尝试"
    assert data["fixes"] == ["尝试"]


def test_报告带规则条数():
    report = check_style_report("试:\n", style=ENGINEERING)
    assert report.rule_count == 3
    assert report.style == ENGINEERING
    assert len(report.findings) == 1


# --------------------------------------------------------------------------- #
# 真实 CLI
# --------------------------------------------------------------------------- #

def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_cli_工程体干净目录零告警且退出码0(tmp_path):
    _write(tmp_path / "a.light", "尝试:\n  印(1)\n捕获 错:\n  印(错)\n")
    result = _run_lint("--style=工程体", str(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "扫描 1 个文件" in result.stdout
    assert "共 0 处风格告警" in result.stdout


def test_cli_教学体干净目录零告警且退出码0(tmp_path):
    _write(tmp_path / "a.light", "试:\n  印(1)\n捕 错:\n  印(错)\n")
    result = _run_lint("--style=教学体", str(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "共 0 处风格告警" in result.stdout


def test_cli_反跑_教学体文件写尝试告警但退出码仍0(tmp_path):
    target = _write(tmp_path / "a.light", "试:\n  印(1)\n尝试:\n  印(2)\n")
    result = _run_lint("--style=教学体", str(target))
    assert result.returncode == 0, result.stderr
    assert "D204" in result.stdout
    assert "尝试" in result.stdout
    assert "共 1 处风格告警" in result.stdout


def test_cli_json单对象且字段形状兼容(tmp_path):
    target = _write(tmp_path / "a.light", "试:\n  印(1)\n")
    result = _run_lint("--style=工程体", "--json", str(target))
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip())     # stdout 只能有一个 JSON 对象
    assert payload["schema_version"] == 1
    assert payload["ok"] is True
    assert payload["style"] == ENGINEERING
    assert payload["style_kind"] == ENGINEERING
    assert payload["rule_count"] == 3
    [diag] = payload["diagnostics"]
    for field in REQUIRED_DIAGNOSTIC_FIELDS:
        assert field in diag
    assert diag["code"] == STYLE_CODE
    assert diag["severity"] == "warning"
    assert diag["style_kind"] == ENGINEERING
    assert diag["expected"] == "尝试"
    assert diag["fix_edits"][0]["replacement"] == "尝试"


def test_cli_用法错退出码2(tmp_path):
    result = _run_lint("--style=文言体", str(tmp_path))
    assert result.returncode == 2

    result = _run_lint("--style=工程体", str(tmp_path / "不存在.light"))
    assert result.returncode == 2
    assert "路径不存在" in result.stderr


def test_cli_默认文体读light_toml(tmp_path):
    _write(tmp_path / "light.toml", '[linter]\nstyle = "教学体"\n')
    _write(tmp_path / "a.light", "尝试:\n  印(1)\n")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    result = _run_lint("--json", "a.light", cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip())
    assert payload["style"] == TEACHING
    assert len(payload["diagnostics"]) == 1


def test_cli不扫stdlib目录(tmp_path):
    _write(tmp_path / "stdlib" / "旧.light", "试:\n  印(1)\n")
    _write(tmp_path / "src" / "新.light", "尝试:\n  印(1)\n")
    result = _run_lint("--style=工程体", "--json", str(tmp_path))
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip())
    assert payload["files"] == 1
    assert payload["diagnostics"] == []


# --------------------------------------------------------------------------- #
# 真实仓语料：工程体零告警 / 教学体零告警
# --------------------------------------------------------------------------- #

def test_真实lightharness工程体零告警():
    root = REPO_ROOT.parent / "lightharness" / "src"
    if not root.is_dir():
        pytest.skip("本机没有 ../lightharness/src（跨仓语料，按卡面跳过）")
    result = _run_lint("--style=工程体", "--json", str(root))
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip())
    assert payload["diagnostics"] == []
    assert payload["files"] > 0


def test_真实教学体语料零告警():
    for name in ("L0_core", "L1_baihua"):
        root = REPO_ROOT / "examples" / name
        if not root.is_dir():
            pytest.skip(f"examples/{name} 不存在")
        result = _run_lint("--style=教学体", "--json", str(root))
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout.strip())
        assert payload["diagnostics"] == [], f"{name} 应为教学体零告警"
        assert payload["files"] > 0
