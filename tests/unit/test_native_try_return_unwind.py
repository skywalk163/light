# -*- coding: utf-8 -*-
"""T-1279 门禁：原生 codegen `尝试` 块内控制流出口清理 try 栈 + 溢出保护。

## 根因（lightharness T-1274 排查 Linux x64 原生产物启动 SIGSEGV 时定位）

1. `src/llvm/codegen_typed.py` 的 `_gen_typed_try` 只在 try 体「不以终止语句结尾」
   时才发 `dv_try_pop()`；而 `返回`/`跳出`/`继续` 直接从 try 体里跳走时没有按
   当前活跃 try 深度弹栈 → 每次 `尝试: ... 返回 X` 都让全局 `__dv_try_level` 泄漏 +1。
2. 泄漏累积到 `MAX_TRY_DEPTH (16)` 后，`dv_try_push()` 返回 NULL，生成的代码直接
   `call i32 @setjmp(ptr %ptr)` 不判空 → 空指针解引用 SIGSEGV（RC=-11）。

## 修法

- codegen 维护词法活跃帧栈 `_try_frames`（进入 try/with 时压入当时的循环嵌套深度）：
  * `返回`（同步段落、类方法、协程、生成器全部出口）→ 弹净当前全部活跃帧；
  * `跳出`/`继续` → 只弹被跨出的当前循环体内的帧（外层循环外的 try 不动）；
  * try/with 的正常出口、catch/finally 既有行为保持不变。
- 溢出加固：`dv_try_push()` 返回值判空；NULL 时走 `try_overflow`/`with_overflow`
  出口——用既有 runtime 符号 `dv_str` + `dv_write_error` + `dv_exit(1)` 写 stderr
  诊断并安全终止，绝不生成 `setjmp(NULL)`。

## 测试口径

全部真编译 + 真运行（经 `_t6b_native_helper.py` 子进程，缺 clang 时 skip）。
最小复现（20 次 `尝试` 内 `返回`）修复前 rc=139/-1073741819，修复后 rc=0 输出 OK。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests._native_helpers import require_clang  # noqa: E402

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        # 与其它原生腿测试同口径：有 MSVC/SDK 就补 INCLUDE/LIB
        try:
            from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env
            inc, lib = _find_msvc_env()
            if inc:
                env["INCLUDE"] = inc
            if lib:
                env["LIB"] = lib
        except Exception:
            pass
    return env


def _write(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _lines(text: str):
    return [ln.strip() for ln in text.replace("\r", "").split("\n") if ln.strip()]


def _native_run(d: Path, name: str, text: str, timeout: int = 300):
    """真编译 + 真运行，返回 (rc, stdout, stderr)；缺 clang 时 skip 而非 collect error。"""
    require_clang()
    src = _write(d, name + ".light", text)
    exe = d / (name + ".exe")
    proc = subprocess.run(
        [sys.executable, _HELPER, str(src), str(exe)],
        capture_output=True, timeout=timeout + 60, env=_env(), cwd=_ROOT,
    )
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", "replace"),
        proc.stderr.decode("utf-8", "replace"),
    )


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1279_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 最小复现（任务卡原文）
_REPRO_MINIMAL = """段落 返回在尝试里(值):
  尝试:
    返回 值
  捕获 异常 e:
    返回 假

段落 主():
  设 i 为 0
  当 i < 20:
    设 r 为 返回在尝试里(真)
    设 i 为 i + 1
  打印("OK")
  返回 0
"""


def test_minimal_repro_try_return_no_leak(ascii_tmp):
    """最小复现：循环 20 次 `尝试` 内 `返回`，断言 rc=0 且输出 OK。"""
    rc, out, err = _native_run(ascii_tmp, "min_repro", _REPRO_MINIMAL)
    assert rc == 0, f"最小复现失败 rc={rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}"
    assert _lines(out) == ["OK"], f"stdout 不符: {out!r}"


# ---------------------------------------------------------------- 嵌套/捕获/else-finally 组合
_PROBE_COMBO = """段落 嵌套返回():
  尝试:
    尝试:
      返回 1
    捕获 异常 e:
      返回 2
  捕获 异常 e:
    返回 3
  返回 4

段落 捕获后返回():
  尝试:
    抛出 运行时错误("boom")
    返回 1
  捕获 异常 e:
    返回 2

段落 组合(模式):
  设 r 为 0
  尝试:
    如果 模式 == 1:
      抛出 运行时错误("boom")
    r = 10
  捕获 异常 e:
    r = 20
  最终:
    r = r + 1
  否则:
    r = r + 100
  返回 r

段落 主():
  设 i 为 0
  设 s 为 0
  当 i < 20:
    s = s + 嵌套返回()
    s = s + 捕获后返回()
    s = s + 组合(i % 2)
    i = i + 1
  打印("S=" + 转字符串(s))
  返回 0
"""


def test_nested_catch_and_else_finally_return(ascii_tmp):
    """嵌套 try 内返回、抛错被捕获后再返回、尝试-否则-最终 组合：循环 20 轮不泄漏。"""
    rc, out, err = _native_run(ascii_tmp, "combo", _PROBE_COMBO)
    assert rc == 0, f"组合探针失败 rc={rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}"
    # 每轮 = 嵌套返回 1 + 捕获后返回 2 + 组合(偶数 111 / 奇数 21)；10 偶 + 10 奇 → 1380
    assert _lines(out) == ["S=1380"], f"stdout 不符: {out!r}"


# ---------------------------------------------------------------- 跳出 / 继续 跨 try 出口
_PROBE_BREAK_CONTINUE = """段落 主():
  设 total 为 0
  设 i 为 0
  当 i < 20:
    设 j 为 0
    当 j < 5:
      尝试:
        j = j + 1
        如果 j == 1:
          跳出
      捕获 异常 e:
        j = 99
    设 total 为 total + 1
    i = i + 1
  设 s 为 0
  设 k 为 0
  当 k < 40:
    尝试:
      k = k + 1
      如果 k <= 20:
        继续
      s = s + 1
    捕获 异常 e:
      s = -100
  打印("total=" + 转字符串(total))
  打印("s=" + 转字符串(s))
  返回 0
"""


def test_break_continue_in_try_unwind(ascii_tmp):
    """`尝试` 内 `跳出`/`继续` 20+ 次，逐次弹栈不泄漏（否则 16 次即溢出）。"""
    rc, out, err = _native_run(ascii_tmp, "break_continue", _PROBE_BREAK_CONTINUE)
    assert rc == 0, f"跳出/继续探针失败 rc={rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}"
    assert _lines(out) == ["total=20", "s=20"], f"stdout 不符: {out!r}"


# ---------------------------------------------------------------- 类方法返回入口
_PROBE_CLASS = """类 盒:
  段落 取值(x):
    尝试:
      返回 x
    捕获 异常 e:
      返回 -1

设 b 为 新建 盒()
设 i 为 0
设 s 为 0
当 i < 20:
  s = s + b.取值(1)
  i = i + 1
打印("s=" + 转字符串(s))
"""


def test_class_method_return_in_try(ascii_tmp):
    """类方法里的 `尝试: ... 返回` 出口同样弹栈。"""
    rc, out, err = _native_run(ascii_tmp, "class_ret", _PROBE_CLASS)
    assert rc == 0, f"类方法探针失败 rc={rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}"
    assert _lines(out) == ["s=20"], f"stdout 不符: {out!r}"


# ---------------------------------------------------------------- 协程段落返回入口
_PROBE_ASYNC = """异步 段落 异步取():
  尝试:
    返回 7
  捕获 异常 e:
    返回 -1

异步 段落 主流程():
  设 i 为 0
  设 s 为 0
  当 i < 20:
    设 v 为 等待 异步取()
    s = s + v
    i = i + 1
  打印("s=" + 转字符串(s))

异步 运行 主流程()。
"""


def test_async_segment_return_in_try(ascii_tmp):
    """协程段落里的 `尝试: ... 返回` 出口同样弹栈。"""
    rc, out, err = _native_run(ascii_tmp, "async_ret", _PROBE_ASYNC)
    assert rc == 0, f"协程探针失败 rc={rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}"
    assert _lines(out) == ["s=140"], f"stdout 不符: {out!r}"


# ---------------------------------------------------------------- 溢出保护（达到 MAX_TRY_DEPTH）
_PROBE_OVERFLOW = """段落 深递归(n):
  尝试:
    如果 n <= 0:
      返回 0
    返回 深递归(n - 1)
  捕获 异常 e:
    返回 -1

段落 主():
  设 r 为 深递归(20)
  打印("r=" + 转字符串(r))
  返回 0
"""


def test_try_depth_overflow_is_diagnostic_not_sigsegv(ascii_tmp):
    """构造 20 层嵌套 try（上限 16）：不得 SIGSEGV；应可诊断并安全终止。"""
    rc, out, err = _native_run(ascii_tmp, "overflow", _PROBE_OVERFLOW)
    assert rc not in (-11, 139, -1073741819, 3221225477, 0xC0000005), (
        f"溢出路径仍以崩溃收场 rc={rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}"
    )
    assert rc == 1, f"溢出应安全退出码 1，实际 rc={rc}\nSTDERR:\n{err}"
    assert "MAX_TRY_DEPTH" in err or "嵌套深度超过上限" in err, (
        f"缺少可诊断溢出信息:\n{err!r}"
    )


# ---------------------------------------------------------------- 结构守门 + 行尾
def test_structure_guards_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")

    # try 栈词法帧跟踪
    assert "self._try_frames = []" in cg
    assert "self._try_frames.append(len(self._loop_break_labels))" in cg
    assert "def _emit_active_try_pops" in cg
    assert "def _loop_exit_try_count" in cg
    # 返回/跳出/继续 出口调用弹栈
    assert "self._emit_active_try_pops(self._active_try_count())" in cg
    assert "_gen_typed_break" in cg and "_gen_typed_continue" in cg
    # 溢出判空：不得直接 setjmp(NULL)
    assert "try_overflow" in cg and "with_overflow" in cg
    assert "icmp eq ptr {jmp_buf_ptr}, null" in cg
    assert "dv_write_error" in cg and "dv_exit(i32 1)" in cg
    # 上限口径保留（不允许靠调大 MAX_TRY_DEPTH 掩盖泄漏）
    assert "#define MAX_TRY_DEPTH 16" in rt
    assert "return NULL;" in rt

    # 行尾：仓库 blob 应为 LF
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__), Path(_ROOT) / "docs" / "原生腿能力边界.md"):
        raw = path.read_bytes()
        assert b"\r\n" not in raw, f"应为 LF 行尾: {path}"