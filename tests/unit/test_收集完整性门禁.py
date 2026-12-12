# -*- coding: utf-8 -*-
"""收集完整性门禁（T-0786）。

## 为什么要有这道门

`pytest tests` 是本仓最自然的一条全量入口，但它在 2026-12-12 之前**不可用**：
`tests/test_lsp_protocol_full.py` 是脚本式测试，模块顶层直接 `os.chdir` 并调用
`test(...)`，导入期就起 LSP 子进程；`pytestmark = skip` 只挡执行、挡不住导入，
一处导入期异常就把整场收集中断成 `Interrupted: 1 error during collection`。
被吞掉的后果是「任何『跑全量看看』的判断都拿到 Interrupted 而不是结论」。

## 两道检查

1. **静态守卫（快，永远跑）**：扫 `tests/**/test_*.py`，禁止模块级
   `os.chdir(...)` / `subprocess.*(...)` / `sys.exit(...)` / 直接调用本模块定义的
   函数。这些都是「导入即执行」的形状 —— 导入期不许干活。
2. **真收集（慢，标 slow）**：子进程跑一次
   `pytest --collect-only -q tests`，断言 rc==0、没有 collection error、
   收集数不低于基线（基线是本卡实测值向下取整，防「静默少收」）。

可用环境变量覆盖基线与超时：
    LIGHT_COLLECT_BASELINE=10800   # 收集数下限
    LIGHT_COLLECT_TIMEOUT=1800     # 真收集子进程超时（秒）
"""
import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

项目根 = Path(__file__).resolve().parents[2]
tests目录 = 项目根 / "tests"

# 实测值（2026-12-12）：macOS/Python 3.12 = 10833，Windows/Python 3.14 = 10956。
# 取 10800 作跨平台下限（向下取整，留少量平台差异余量）；真少收 30 条以上就红。
收集基线 = int(os.environ.get("LIGHT_COLLECT_BASELINE", "10800"))
收集超时 = int(os.environ.get("LIGHT_COLLECT_TIMEOUT", "1800"))

_收集数 = re.compile(r"(\d+)\s+tests?\s+collected")


def _顶层测试文件():
    for p in sorted(tests目录.rglob("test_*.py")):
        if "archive" in p.parts or "__pycache__" in p.parts:
            continue  # pyproject 的 addopts 已经 --ignore=tests/archive
        yield p


def _模块级违规(路径: Path):
    """返回 [(行号, 说明)]：该文件在模块顶层「导入即执行」的位置。

    只认会真的动状态/起子进程/退出的调用，不把 `sys.path.insert` 这类
    纯路径准备算进来（它们不改 cwd、不执行被测代码，是所有测试的既定约定）。
    """
    tree = ast.parse(路径.read_text(encoding="utf-8", errors="replace"))
    本文件函数 = {
        n.name for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    违规 = []
    for node in tree.body:
        if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)):
            continue
        call = node.value
        func = call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            对象, 方法 = func.value.id, func.attr
            if 对象 == "os" and 方法 == "chdir":
                违规.append((node.lineno, "模块级 os.chdir（会把整场测试的 cwd 改掉）"))
            elif 对象 == "subprocess":
                违规.append((node.lineno, f"模块级 subprocess.{方法}（导入即起子进程）"))
            elif 对象 == "sys" and 方法 == "exit":
                违规.append((node.lineno, "模块级 sys.exit（导入期退出进程）"))
        elif isinstance(func, ast.Name) and func.id in 本文件函数:
            违规.append((node.lineno, f"模块级调用本文件函数 {func.id}()（导入即执行用例）"))
    return 违规


def test_测试模块不许在导入期执行():
    """静态守卫：导入一个测试模块只应产生定义，不应产生副作用。"""
    问题 = []
    for p in _顶层测试文件():
        try:
            违规 = _模块级违规(p)
        except SyntaxError as e:
            问题.append(f"{p.relative_to(项目根)}: 语法错误 {e}")
            continue
        for 行号, 说明 in 违规:
            问题.append(f"{p.relative_to(项目根)}:{行号}: {说明}")
    assert not 问题, (
        "以下测试模块在导入期就执行动作，会打断 `pytest tests` 的收集，"
        "请挪进 main()/fixture/用例里：\n  " + "\n  ".join(问题)
    )


# 子进程 bootstrap：把仓库的 tests/ 预注册成命名空间包再调 pytest。
# 动机：本机 site-packages 里可能装着一个同名 `tests` 包（第三方发行包的测试目录），
# 常规包优先于命名空间包，会让 `from tests.unit.xxx import ...` 指向站外目录而
# ModuleNotFoundError —— 那是**环境**毛病，不是仓库的收集缺陷。预注册仓库这一份
# 等于把环境噪声按回原位，门禁判的仍然是被测仓库。
_BOOTSTRAP = r"""
import pathlib, sys, types

root = pathlib.Path(sys.argv[1]).resolve()
tests_dir = root / "tests"
pkg = types.ModuleType("tests")
pkg.__path__ = [str(tests_dir)]
pkg.__file__ = str(tests_dir)
sys.modules.setdefault("tests", pkg)

import pytest
sys.exit(pytest.main(["--collect-only", "-q", str(tests_dir)]))
"""


@pytest.mark.slow
@pytest.mark.timeout(收集超时 + 120)
def test_全量收集零错误且不少于基线():
    """真跑一次 `pytest --collect-only -q tests`：rc==0、无 error、数量不缩水。"""
    proc = subprocess.run(
        [sys.executable, "-c", _BOOTSTRAP, str(项目根)],
        cwd=str(项目根),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=收集超时,
    )
    输出 = (proc.stdout or "") + (proc.stderr or "")

    匹配 = _收集数.search(输出)
    收集数 = int(匹配.group(1)) if 匹配 else 0

    assert "errors during collection" not in 输出, (
        f"收集期仍有 error（rc={proc.returncode}）：\n" + 输出[-4000:]
    )
    assert proc.returncode == 0, (
        f"`pytest --collect-only -q tests` 退出码 {proc.returncode}（要求 0）：\n"
        + 输出[-4000:]
    )
    assert 收集数 >= 收集基线, (
        f"收集数 {收集数} < 基线 {收集基线}：疑似静默少收（文件被漏收/被 ignore）。"
        f"\n如确认是环境差异，用 LIGHT_COLLECT_BASELINE 显式覆盖并写明理由。"
        f"\n输出尾部：\n" + 输出[-3000:]
    )
