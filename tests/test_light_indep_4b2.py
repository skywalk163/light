#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-4B2（T-1876）测试：semver/依赖图/锁文件，非空依赖夹具覆盖菱形/冲突/循环/缺失。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def run_light(tmp_path: Path, code: str, timeout: int = 120) -> subprocess.CompletedProcess:
    prog = tmp_path / "probe_4b2.light"
    prog.write_text(code, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    return subprocess.run(
        [sys.executable, "cli/light.py", "run", "--backend", "src", str(prog)],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=timeout,
    )


def fixture_catalog() -> dict:
    return {
        "schema_version": 2,
        "packages": {
            # 菱形依赖：A -> B,C；B -> D ^1.0.0；C -> D >=1.0.0 <2.0.0；D 多版本选最高 1.2.0
            "包A": {"version": "1.0.0", "dependencies": {"包B": "^1.0.0", "包C": "^1.0.0"}},
            "包B": {"version": "1.0.0", "dependencies": {"包D": "^1.0.0"}},
            "包C": {"version": "1.0.0", "dependencies": {"包D": ">=1.0.0 <2.0.0"}},
            "包D": [
                {"version": "1.0.0", "dependencies": {}},
                {"version": "1.2.0", "dependencies": {}},
            ],
            # 版本冲突：B 要 D ^1.0.0，C 要 D ^2.0.0
            "冲A": {"version": "1.0.0", "dependencies": {"冲B": "^1.0.0", "冲C": "^1.0.0"}},
            "冲B": {"version": "1.0.0", "dependencies": {"冲D": "^1.0.0"}},
            "冲C": {"version": "1.0.0", "dependencies": {"冲D": "^2.0.0"}},
            "冲D": [
                {"version": "1.2.0", "dependencies": {}},
                {"version": "2.1.0", "dependencies": {}},
            ],
            # 循环依赖：环A <-> 环B
            "环A": {"version": "1.0.0", "dependencies": {"环B": "^1.0.0"}},
            "环B": {"version": "1.0.0", "dependencies": {"环A": "^1.0.0"}},
            # 缺失依赖：缺A -> 不存在
            "缺A": {"version": "1.0.0", "dependencies": {"不存在": "^1.0.0"}},
            # 回溯：X 1.5.0 -> D ^2.0.0，X 1.0.0 -> D ^1.0.0；Y -> D ^1.0.0
            "回A": {"version": "1.0.0", "dependencies": {"回X": "^1.0.0", "回Y": "^1.0.0"}},
            "回X": [
                {"version": "1.5.0", "dependencies": {"回D": "^2.0.0"}},
                {"version": "1.0.0", "dependencies": {"回D": "^1.0.0"}},
            ],
            "回Y": {"version": "1.0.0", "dependencies": {"回D": "^1.0.0"}},
            "回D": [
                {"version": "1.2.0", "dependencies": {}},
                {"version": "2.1.0", "dependencies": {}},
            ],
            # 非空依赖声明：list of dict 与 list of string
            "列声明": {"version": "1.0.0", "dependencies": [
                {"name": "包D", "range": "~1.0.0"}, "包B@^1.0.0"]},
        },
    }


def test_semver_compare_and_ranges(tmp_path):
    code = '''从 包版本 导入 解析版本安全 比较版本 版本满足 最大满足版本 合法版本号 版本转字符串
导入 JSON。

段落 主:
  设 解析 为 解析版本安全("1.2.3-alpha.1+build.7")
  设 坏1 为 解析版本安全("01.2.3")
  设 坏2 为 解析版本安全("1.2")
  设 坏3 为 解析版本安全("1.2.3-")
  设 结果 为 {
    "parse_ok": 解析["ok"],
    "major": 解析["version"]["major"],
    "minor": 解析["version"]["minor"],
    "patch": 解析["version"]["patch"],
    "pre": 解析["version"]["prerelease"],
    "build": 解析["version"]["build"],
    "bad1": 坏1["ok"], "bad2": 坏2["ok"], "bad3": 坏3["ok"],
    "cmp_1_10": 比较版本("1.2.3", "1.10.0"),
    "cmp_pre": 比较版本("1.0.0-alpha", "1.0.0"),
    "cmp_pre2": 比较版本("1.0.0-alpha.1", "1.0.0-alpha.2"),
    "cmp_pre3": 比较版本("1.0.0-alpha.10", "1.0.0-alpha.2"),
    "cmp_eq": 比较版本("2.0.0+foo", "2.0.0+bar"),
    "caret_ok": 版本满足("1.2.3", "^1.2.3"),
    "caret_hi": 版本满足("1.9.0", "^1.2.3"),
    "caret_lo": 版本满足("1.2.2", "^1.2.3"),
    "caret_next": 版本满足("2.0.0", "^1.2.3"),
    "caret0_ok": 版本满足("0.2.9", "^0.2.3"),
    "caret0_no": 版本满足("0.3.0", "^0.2.3"),
    "caret00_ok": 版本满足("0.0.3", "^0.0.3"),
    "caret00_no": 版本满足("0.0.4", "^0.0.3"),
    "tilde_ok": 版本满足("1.2.9", "~1.2.3"),
    "tilde_no": 版本满足("1.3.0", "~1.2.3"),
    "range_ok": 版本满足("1.5.0", ">=1.2.0 <2.0.0"),
    "range_no": 版本满足("2.0.0", ">=1.2.0 <2.0.0"),
    "range_comma": 版本满足("1.2.0", ">=1.0.0, <2.0.0"),
    "wild_ok": 版本满足("1.9.9", "1.*"),
    "wild_no": 版本满足("2.0.0", "1.*"),
    "wild12_ok": 版本满足("1.2.9", "1.2.*"),
    "wild12_no": 版本满足("1.3.0", "1.2.*"),
    "exact_ok": 版本满足("1.2.3", "=1.2.3"),
    "exact_no": 版本满足("1.2.4", "1.2.3"),
    "or_ok": 版本满足("2.1.0", "^1.0.0 || ^2.0.0"),
    "or_no": 版本满足("3.0.0", "^1.0.0 || ^2.0.0"),
    "bad_ver": 版本满足("1.2", "^1.0.0"),
    "max": 最大满足版本(["1.0.0", "1.9.0", "1.2.0", "2.0.0"], "^1.0.0"),
    "max_none": 最大满足版本(["2.0.0"], "^1.0.0"),
    "legal": 合法版本号("1.2.3"),
    "illegal": 合法版本号("1.2"),
    "str": 版本转字符串(解析["version"])
  }
  打印(JSON.序列化JSON(结果))
'''
    p = run_light(tmp_path, code)
    assert p.returncode == 0, p.stderr
    d = json.loads(p.stdout.strip())
    assert d["parse_ok"] is True
    assert (d["major"], d["minor"], d["patch"]) == (1, 2, 3)
    assert d["pre"] == "alpha.1" and d["build"] == "build.7"
    assert d["bad1"] is False and d["bad2"] is False and d["bad3"] is False
    assert d["cmp_1_10"] == -1
    assert d["cmp_pre"] == -1
    assert d["cmp_pre2"] == -1
    assert d["cmp_pre3"] == 1
    assert d["cmp_eq"] == 0
    assert d["caret_ok"] is True and d["caret_hi"] is True
    assert d["caret_lo"] is False and d["caret_next"] is False
    assert d["caret0_ok"] is True and d["caret0_no"] is False
    assert d["caret00_ok"] is True and d["caret00_no"] is False
    assert d["tilde_ok"] is True and d["tilde_no"] is False
    assert d["range_ok"] is True and d["range_no"] is False
    assert d["range_comma"] is True
    assert d["wild_ok"] is True and d["wild_no"] is False
    assert d["wild12_ok"] is True and d["wild12_no"] is False
    assert d["exact_ok"] is True and d["exact_no"] is False
    assert d["or_ok"] is True and d["or_no"] is False
    assert d["bad_ver"] is False
    assert d["max"] == "1.9.0" and d["max_none"] == ""
    assert d["legal"] is True and d["illegal"] is False
    assert d["str"] == "1.2.3-alpha.1+build.7"


def test_dependency_graph_nonempty_fixtures(tmp_path):
    cat = tmp_path / "catalog.json"
    cat.write_text(json.dumps(fixture_catalog(), ensure_ascii=False), encoding="utf-8")
    code = f'''从 包依赖 导入 解析依赖图 解析依赖声明 检查目录包存在 目录包版本列表
导入 JSON。

段落 主:
  设 目录 为 JSON.读取JSON文件("{cat}")
  设 菱形 为 解析依赖图(目录, ["包A"])
  设 冲突 为 解析依赖图(目录, ["冲A"])
  设 循环 为 解析依赖图(目录, ["环A"])
  设 缺失 为 解析依赖图(目录, ["缺A"])
  设 回溯 为 解析依赖图(目录, ["回A"])
  设 声明表 为 解析依赖声明(["包B@^1.0.0", {{"name": "包D", "range": "~1.0.0"}}])
  设 声明字典 为 解析依赖声明({{"包B": "^1.0.0"}})
  设 结果 为 {{
    "diamond_ok": 菱形["ok"],
    "diamond": 菱形["resolved"],
    "conflict_ok": 冲突["ok"],
    "conflict_errors": 冲突["errors"],
    "cycle_ok": 循环["ok"],
    "cycle_errors": 循环["errors"],
    "missing_ok": 缺失["ok"],
    "missing_errors": 缺失["errors"],
    "backtrack_ok": 回溯["ok"],
    "backtrack": 回溯["resolved"],
    "list_decl_ok": 声明表["ok"],
    "list_decl": 声明表["deps"],
    "dict_decl_ok": 声明字典["ok"],
    "dict_decl": 声明字典["deps"],
    "has_missing_pkg": 检查目录包存在(目录, "不存在"),
    "d_versions": 目录包版本列表(目录, "包D")
  }}
  打印(JSON.序列化JSON(结果))
'''
    p = run_light(tmp_path, code)
    assert p.returncode == 0, p.stderr
    d = json.loads(p.stdout.strip())
    assert d["diamond_ok"] is True
    assert d["diamond"] == {"包A": "1.0.0", "包B": "1.0.0", "包C": "1.0.0", "包D": "1.2.0"}
    assert d["conflict_ok"] is False
    assert any("版本冲突" in e for e in d["conflict_errors"])
    assert any("冲D" in e for e in d["conflict_errors"])
    assert d["cycle_ok"] is False
    assert any("循环依赖" in e and "->" in e for e in d["cycle_errors"])
    assert d["missing_ok"] is False
    assert any("缺失依赖" in e and "不存在" in e for e in d["missing_errors"])
    # 回溯选择 X 1.0.0（而非 1.5.0）以满足 Y 对 D ^1.0.0 的约束
    assert d["backtrack_ok"] is True
    assert d["backtrack"]["回X"] == "1.0.0"
    assert d["backtrack"]["回D"] == "1.2.0"
    assert d["backtrack"]["回Y"] == "1.0.0"
    assert d["list_decl_ok"] is True
    assert d["list_decl"] == [{"name": "包B", "range": "^1.0.0"},
                              {"name": "包D", "range": "~1.0.0"}]
    assert d["dict_decl_ok"] is True
    assert d["dict_decl"] == [{"name": "包B", "range": "^1.0.0"}]
    assert d["has_missing_pkg"] is False
    assert len(d["d_versions"]) == 2


def test_lockfile_deterministic_and_reproducible_install(tmp_path):
    cat = tmp_path / "catalog.json"
    cat.write_text(json.dumps(fixture_catalog(), ensure_ascii=False), encoding="utf-8")
    lock_path = tmp_path / "duanpub.lock.json"
    code = f'''从 包依赖 导入 解析依赖图
从 包锁文件 导入 生成并锁定 校验锁文件 序列化锁文件 解析锁文件 写入锁文件 读取锁文件 可复现安装计划 锁文件版本表
导入 JSON。

段落 主:
  设 目录 为 JSON.读取JSON文件("{cat}")
  设 一 为 生成并锁定(目录, ["包A"])
  设 二 为 生成并锁定(目录, ["包A"])
  设 文本一 为 序列化锁文件(一["lock"])
  设 文本二 为 序列化锁文件(二["lock"])
  设 写 为 写入锁文件("{lock_path}", 一["lock"])
  设 读 为 读取锁文件("{lock_path}")
  设 往返一致 为 序列化锁文件(解析锁文件(文本一)) == 文本一
  设 计划好 为 可复现安装计划(一["lock"], 目录)
  设 坏1 为 JSON.解析JSON(文本一)
  设 坏2 为 JSON.解析JSON(文本一)
  设 坏3 为 JSON.解析JSON(文本一)
  设 目录缺版本 为 JSON.解析JSON(JSON.序列化JSON(目录))
  目录缺版本["packages"]["包D"] = [{{"version": "2.0.0", "dependencies": {{}}}}]
  设 计划缺 为 可复现安装计划(一["lock"], 目录缺版本)
  设 目录改依赖 为 JSON.解析JSON(JSON.序列化JSON(目录))
  目录改依赖["packages"]["包B"]["dependencies"] = {{"包D": "^1.1.0"}}
  设 计划改 为 可复现安装计划(一["lock"], 目录改依赖)
  设 目录缺包 为 JSON.解析JSON(JSON.序列化JSON(目录))
  目录缺包["packages"]["包B"] = 空
  设 计划缺包 为 可复现安装计划(一["lock"], 目录缺包)
  坏1["packages"]["包D"]["version"] = "坏版本"
  设 校验坏版本 为 校验锁文件(坏1)
  坏2["ordered"] = ["包D"]
  设 校验坏顺序 为 校验锁文件(坏2)
  坏3["format"] = "duanpub-lock/99"
  设 校验坏格式 为 校验锁文件(坏3)
  设 结果 为 {{
    "gen_ok": 一["ok"],
    "gen_errors": 一["errors"],
    "deterministic": 文本一 == 文本二,
    "roundtrip": 往返一致,
    "write_ok": 写["ok"],
    "read_eq": 序列化锁文件(读) == 文本一,
    "lock_format": 一["lock"]["format"],
    "ordered": 一["lock"]["ordered"],
    "versions": 锁文件版本表(一["lock"]),
    "plan_ok": 计划好["ok"],
    "plan": 计划好["plan"],
    "plan_missing_ok": 计划缺["ok"],
    "plan_missing_errors": 计划缺["errors"],
    "plan_missing_plan": 计划缺["plan"],
    "plan_changed_ok": 计划改["ok"],
    "plan_changed_errors": 计划改["errors"],
    "plan_nopkg_ok": 计划缺包["ok"],
    "plan_nopkg_errors": 计划缺包["errors"],
    "bad_version_errors": 校验坏版本,
    "bad_order_errors": 校验坏顺序,
    "bad_format_errors": 校验坏格式
  }}
  打印(JSON.序列化JSON(结果))
'''
    p = run_light(tmp_path, code)
    assert p.returncode == 0, p.stderr
    d = json.loads(p.stdout.strip())
    assert d["gen_ok"] is True and d["gen_errors"] == []
    assert d["deterministic"] is True
    assert d["roundtrip"] is True
    assert d["write_ok"] is True and d["read_eq"] is True
    assert d["lock_format"] == "duanpub-lock/1"
    assert d["ordered"] == ["包D", "包B", "包C", "包A"]
    assert d["versions"] == {"包A": "1.0.0", "包B": "1.0.0", "包C": "1.0.0", "包D": "1.2.0"}
    assert d["plan_ok"] is True and len(d["plan"]) == 4
    assert [x["name"] for x in d["plan"]] == ["包D", "包B", "包C", "包A"]
    assert d["plan"][0]["version"] == "1.2.0"
    assert d["plan_missing_ok"] is False and d["plan_missing_plan"] == []
    assert any("锁文件不可复现" in e and "包D@1.2.0" in e for e in d["plan_missing_errors"])
    assert d["plan_changed_ok"] is False
    assert any("依赖声明已变化" in e for e in d["plan_changed_errors"])
    assert d["plan_nopkg_ok"] is False
    assert any("锁文件不可复现" in e for e in d["plan_nopkg_errors"])
    assert any("锁定版本非法" in e or "版本" in e for e in d["bad_version_errors"])
    assert any("ordered 缺少包" in e for e in d["bad_order_errors"])
    assert any("不支持的锁文件格式" in e for e in d["bad_format_errors"])
    # 落盘锁文件确实在 tmp，可被 JSON 读取
    saved = json.loads(lock_path.read_text(encoding="utf-8"))
    assert saved["format"] == "duanpub-lock/1"
    assert saved["packages"]["包D"]["version"] == "1.2.0"
    assert saved["root"] == [{"name": "包A", "range": "*"}]


def test_fixture_nonempty_and_pure_light_boundaries():
    cat = fixture_catalog()
    nonempty = [n for n, item in cat["packages"].items()
                if (item if isinstance(item, dict) else item[0]).get("dependencies")]
    assert len(nonempty) >= 6, "夹具必须覆盖非空依赖"
    # 现有 15 包依赖为空：只作为空依赖边界断言，不拿来假验证依赖解析
    registry = json.loads((REPO / "registry" / "registry.json").read_text(encoding="utf-8"))
    assert registry["schema_version"] == 2 and len(registry["packages"]) == 15
    assert all(v["dependencies"] == [] for v in registry["packages"].values())
    for name in ("包版本.light", "包依赖.light", "包锁文件.light"):
        text = (REPO / "stdlib" / name).read_text(encoding="utf-8")
        assert "纯光明实现" in text.splitlines()[0], name
        code = "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
        for bad in ("import json", "import sys", "import os", "open(", "subprocess",
                    "pip ", "pypi", "导入 json", "导入 os", "import requests"):
            assert bad not in code, f"{name}: {bad}"
        assert "\r\n" not in text, f"{name}: CRLF"
    adr = (REPO / "docs/独立化/ADR-4B2-依赖图与锁文件.md").read_text(encoding="utf-8")
    for kw in ("菱形", "版本冲突", "循环依赖", "缺失依赖", "duanpub-lock/1", "未验证"):
        assert kw in adr
