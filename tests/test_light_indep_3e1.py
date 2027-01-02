#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-3E1（T-1864）测试：ISO 日期时间/格式化/解析错误/基础时区偏移/农历历法原生路径 + 与 src 对拍。"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import native_runner as nr  # noqa: E402

PROGRAM = r'''从 日期时间 导入 解析ISO8601 创建日期时间 是否闰年 获取月份天数 从字符串
从 日期时间轻量 导入 当前时间戳 当前日期 获取年份
从 时间管理 导入 时间戳 时间戳毫秒 格式化时间
从 农历 导入 公历转农历 判断闰月
从 历法 导入 干支纪年 生肖 天干 地支 农历月名 农历日名 农历完整日期
设 d 为 解析ISO8601("2024-02-29T23:59:58")
打印(d.年())
打印(d.月())
打印(d.日())
打印(d.时())
打印(d.分())
打印(d.秒())
打印(d.星期())
打印(d.周几())
打印(d.季度())
打印(d.年中第几天())
打印(d.ISO8601())
打印(d.格式化("%Y/%m/%d %H:%M:%S"))
打印(d.格式化("%Y-%m-%dT%H:%M:%S.%f %z"))
设 d2 为 解析ISO8601("2024-01-02T03:04:05+08:00")
打印(d2.ISO8601())
设 d3 为 解析ISO8601("2024-01-02T03:04:05.500000")
打印(d3.ISO8601())
打印(d3.微秒())
设 d3b 为 解析ISO8601("2024-01-02T03:04:05+00:00")
打印(d3b.ISO8601())
设 d4 为 解析ISO8601("2024-12-31T01:02:03-05:00")
打印(d4.ISO8601())
设 d5 为 从字符串("2024-01-02 03:04:05")
打印(d5.ISO8601())
设 d6 为 创建日期时间(2023, 2, 28)
打印(d6.ISO8601())
打印(是否闰年(2024))
打印(是否闰年(1900))
打印(是否闰年(2000))
打印(获取月份天数(2024, 2))
打印(获取月份天数(2023, 2))
尝试:
  打印(解析ISO8601("2023-02-29T00:00:00"))
  打印("bad-date-accepted")
捕获 异常 e:
  打印("bad-date-caught")
尝试:
  打印(解析ISO8601("not-a-date"))
  打印("bad-fmt-accepted")
捕获 异常 e:
  打印("bad-fmt-caught")
尝试:
  打印(解析ISO8601("2024-13-01T00:00:00"))
  打印("bad-month-accepted")
捕获 异常 e:
  打印("bad-month-caught")
尝试:
  打印(解析ISO8601("2024-01-02T03:04:05+99:00"))
  打印("bad-tz-accepted")
捕获 异常 e:
  打印("bad-tz-caught")
尝试:
  打印(从字符串("2024-01-02", "%Y"))
  打印("bad-format-accepted")
捕获 异常 e:
  打印("bad-format-caught")
设 当前 为 时间戳()
打印(当前 > 1600000000.0)
打印(时间戳毫秒() > 1600000000000)
打印(格式化时间("%Y", 当前))
设 年 为 获取年份(当前)
打印(年 >= 2020)
打印(当前日期(当前) != "")
设 农 为 公历转农历(2024, 2, 10)
打印(农["lunar_year"])
打印(农["lunar_month"])
打印(农["lunar_day"])
打印(农["is_leap"])
打印(农["month_name"])
打印(农["day_name"])
打印(判断闰月(2024, 2))
打印(判断闰月(2023, 2))
打印(干支纪年(2024))
打印(生肖(2024))
打印(天干(0))
打印(地支(0))
打印(农历月名(1))
打印(农历月名(4, 真))
打印(农历日名(1))
打印(农历完整日期(2024, 1, 1))
'''

EXPECTED = [
    "2024", "2", "29", "23", "59", "58", "3", "周四", "1", "60",
    "2024-02-29T23:59:58", "2024/02/29 23:59:58",
    "2024-02-29T23:59:58.000000 ",
    "2024-01-02T03:04:05+08:00", "2024-01-02T03:04:05.500000", "500000",
    "2024-01-02T03:04:05+00:00",
    "2024-12-31T01:02:03-05:00", "2024-01-02T03:04:05", "2023-02-28T00:00:00",
    "真", "假", "真", "29", "28",
    "bad-date-caught", "bad-fmt-caught", "bad-month-caught", "bad-tz-caught",
    "bad-format-caught",
    "真", "真", "2027" if False else None,
    "真", "真",
    "2024", "1", "1", "假", "正月", "初一",
    "假", "真",
    "甲辰", "龙", "甲", "子", "正月", "闰四月", "初一", "甲辰龙年正月初一",
]


def _run_src(tmp_path: Path) -> subprocess.CompletedProcess:
    p = tmp_path / "dt_case.light"
    p.write_text(PROGRAM, encoding="utf-8", newline="\n")
    return subprocess.run(
        [sys.executable, str(REPO / "cli" / "light.py"), "run", "--backend", "src", str(p)],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180)


def _run_native(tmp_path: Path) -> dict:
    p = tmp_path / "dt_case.light"
    p.write_text(PROGRAM, encoding="utf-8", newline="\n")
    return nr.run_native_file(p, stdlib_dir=str(REPO / "stdlib"), timeout=180)


def test_datetime_lunar_native_match_src_and_expected(tmp_path):
    r_src = _run_src(tmp_path)
    assert r_src.returncode == 0, r_src.stderr
    r_nat = _run_native(tmp_path)
    assert r_nat["rc"] == 0, r_nat["stderr"]
    out_src = r_src.stdout.replace("\r\n", "\n").splitlines()
    out_nat = r_nat["stdout"].splitlines()
    # 当前年份随系统日期变化（跨年时仍有 >=2020 与日期格式两条断言）；其余逐行精确对拍
    assert len(out_src) == len(EXPECTED) == len(out_nat), (len(out_src), len(out_nat))
    for i, exp in enumerate(EXPECTED):
        if i == 32:  # 格式化时间("%Y", 当前) 随当前年份（当前 2027）
            assert re.fullmatch(r"20\d\d", out_src[i]), out_src[i]
            assert out_src[i] == out_nat[i], (i, out_src[i], out_nat[i])
        elif exp is not None:
            assert out_src[i] == exp, (i, out_src[i], exp)
            assert out_nat[i] == exp, (i, out_nat[i], exp)
    assert out_src == out_nat


def test_datetime_time_source_boundaries_and_no_silent_python_fallback():
    dt = (REPO / "stdlib" / "日期时间.light").read_text(encoding="utf-8")
    li = (REPO / "stdlib" / "历法.light").read_text(encoding="utf-8")
    tm = (REPO / "stdlib" / "time.light").read_text(encoding="utf-8")
    assert "引 Python" not in dt and "引 Python" not in li
    assert "纯光明实现" not in dt.splitlines()[0]
    assert "纯光明实现" not in li.splitlines()[0]
    assert "不支持的格式指令" in dt
    assert "降级边界" in dt
    assert "节气" in li and "未在原生腿降级范围" in li
    assert "预算" not in tm  # 仅确认未误改 time 模块内容（本卡未改 time.light）
    # 日期时间/历法不强声明纯光明门面，避免遮蔽同名 .py 完整实现（测试集兼容）
    assert not dt.startswith("# 纯光明实现")
    assert not li.startswith("# 纯光明实现")
