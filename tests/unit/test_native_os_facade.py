# -*- coding: utf-8 -*-
"""T-1034：批A收口-门面03 —— os 门面补齐 replace/getpid（含原生 runtime/codegen）。

## 背景

`lightharness/src/会话存储.light:90/195` 使用 `os.replace`（原子替换索引）与
`os.getpid()`（临时文件唯一后缀）；`stdlib/os.light` 原先只导出 `getenv`/`setenv`，
原生腿既无 replace 也无 getpid 内建。

## 本轮实现（三条链路，缺一不可）

1. `stdlib/os.light`：导出并实现 `replace` / `getpid` 段落（纯光明转发，非空壳）；
2. `src/llvm/codegen_typed.py`：`替换文件` → `dv_replace_file`（失败抛 IOException）、
   `进程号` → `dv_getpid`；声明 `@dv_replace_file` / `@dv_getpid`；
3. `src/llvm/runtime_typed.c`：`dv_replace_file`（POSIX `rename(2)` 原子覆盖；Windows
   `MoveFileExA(MOVEFILE_REPLACE_EXISTING)` —— CRT `rename()` 目标存在会失败，不能
   复用 `dv_rename_file`）、`dv_getpid`（POSIX `getpid` / Windows `_getpid`）。

## 口径声明

* 成功：`os.replace` 覆盖目标、源消失；门面返回 `真`（真 Python `os.replace` 返回
  `None`，调用方按 lightharness 用法忽略返回值即可）。
* 失败：原生腿抛 `IOException`，可被 `尝试/捕获 异常 e` 接住；src 腿真 Python
  `os.replace` 抛 `OSError` 子类（`FileNotFoundError` 等）—— 类名差异已声明，
  两腿「失败即抛、可捕获」的行为一致。
* `getpid()`：两腿都返回**当前运行进程**的真实 PID（正整数）；原生 exe 与 src 腿
  Python 进程各自等于被 `subprocess.Popen` 拉起的进程 pid（本文件断言）。
"""
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env  # noqa: E402

# 本机若未装 MSVC/Windows SDK，原生腿无法编译 runtime_typed.c（clang 找不到
# stdio.h）；这不是 os 门面功能故障。源码腿/结构门禁仍全量执行，有 SDK 的 CI
# 上原生用例照常真跑。
_NATIVE_SKIP = pytest.mark.skipif(
    os.name == "nt" and not _find_msvc_env()[0],
    reason="未定位到 MSVC/Windows SDK 头，无法编译原生运行时",
)

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        inc, lib = _find_msvc_env()
        if inc:
            env["INCLUDE"] = inc
        if lib:
            env["LIB"] = lib
    return env


def _lines(raw: bytes):
    return raw.decode("utf-8", "replace").replace("\r", "").strip().split("\n")


def _posix(path):
    """嵌进 .light 源码的路径：统一正斜杠，避免反斜杠转义。"""
    return str(path).replace("\\", "/")


def _src_run_file(src_path, timeout=180):
    proc = subprocess.run(
        [sys.executable, os.path.join("cli", "light.py"), "run", str(src_path)],
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
    )
    if proc.returncode != 0:
        raise AssertionError(
            "src 腿运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
               proc.stderr.decode("utf-8", "replace")[:2500])
        )
    return _lines(proc.stdout)


def _native_run_file(src_path, exe_path, timeout=300):
    proc = subprocess.run(
        [sys.executable, _HELPER, str(src_path), str(exe_path)],
        capture_output=True, timeout=timeout + 60, env=_env(), cwd=_ROOT,
    )
    if proc.returncode != 0:
        raise AssertionError(
            "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
               proc.stderr.decode("utf-8", "replace")[:3000])
        )
    return _lines(proc.stdout)


def _write_probe(ascii_tmp, name, text):
    p = ascii_tmp / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


@pytest.fixture
def ascii_tmp():
    """全 ASCII 临时目录：原生 runtime 的 fopen 走 ACP，Windows 下中文路径打不开。

    不用 pytest 的 tmp_path —— 其目录名带测试函数名（中文），会把路径变成非 ASCII。
    """
    with tempfile.TemporaryDirectory(prefix="_t1034_os_") as d:
        yield Path(d)


# ── 探针：os.replace 覆盖已有目标 + 失败抛异常可捕获 ──────────────────────────

_REPLACE_PROBE = '''从 os 导入 replace, getpid
从 文件系统 导入 写入文件, 文件存在, 读取文件

段落 调用失败(临时路径, 目标路径):
  replace(临时路径, 目标路径)
  返回 真

段落 主:
  设 甲 为 {src}
  设 乙 为 {dst}
  写入文件(甲, "新内容-T1034")
  写入文件(乙, "旧内容-T1034")
  设 替换返回 为 replace(甲, 乙)
  输出("dst=" 加上 读取文件(乙))
  输出("src_exists=" 加上 转字符串(文件存在(甲)))
  尝试:
    调用失败({missing}, 乙)
    输出("fail_branch=not_raised")
  捕获 异常 e:
    输出("fail_branch=raised")
  输出("dst_after_fail=" 加上 读取文件(乙))
'''


def _replace_probe_text(ascii_tmp):
    src = ascii_tmp / "replace_src.txt"
    dst = ascii_tmp / "replace_dst.txt"
    missing = ascii_tmp / "missing_src.txt"

    def q(p):
        s = _posix(p)
        return '"' + s.replace('"', '\\"') + '"'

    return _REPLACE_PROBE.format(
        missing=q(missing), src=q(src), dst=q(dst),
    )


_EXPECTED_REPLACE = [
    "dst=新内容-T1034",          # 已有目标被覆盖（Windows 走 MoveFileExA 才能成立）
    "src_exists=假",             # 源文件已被改名走
    "fail_branch=raised",        # 源不存在 → 抛异常，被 尝试/捕获 接住
    "dst_after_fail=新内容-T1034",  # 失败不破坏目标
]


# ── 探针：getpid 真实进程号（打印两次并自比较） ──────────────────────────────

_PID_PROBE = '''从 os 导入 getpid

段落 主:
  设 一 为 getpid()
  设 二 为 getpid()
  输出("pid=" 加上 转字符串(一))
  如果 一 == 二:
    输出("same=yes")
  否则:
    输出("same=no")
'''


def _parse_pid(lines):
    pid_line = [l for l in lines if l.startswith("pid=")]
    assert len(pid_line) == 1, "探针未输出唯一 pid 行：%s" % (lines,)
    pid = int(pid_line[0][len("pid="):].strip())
    return pid


# ── 一、stdlib/os.light 门面 ─────────────────────────────────────────────────

class TestOsLight门面:
    def test_导出门面且非空壳_LF行尾(self):
        p = os.path.join(_ROOT, "stdlib", "os.light")
        raw = open(p, "rb").read()
        assert b"\r\n" not in raw, "stdlib/os.light 被转成了 CRLF（红线）"
        text = raw.decode("utf-8")
        assert "导出 getenv setenv" in text, "既有 getenv/setenv 导出被破坏"
        assert "导出 replace getpid" in text, "缺少 replace/getpid 导出"
        assert "段落 replace(源, 目标):" in text, "os.light 缺 replace 段落（空壳）"
        assert "段落 getpid():" in text, "os.light 缺 getpid 段落（空壳）"
        # 纯光明转发：replace 转发 `替换文件` 内建、getpid 转发 `进程号` 内建
        i = text.find("段落 replace(源, 目标):")
        assert "替换文件(源, 目标)" in text[i:i + 300]
        j = text.find("段落 getpid():")
        assert "进程号()" in text[j:j + 120]

    def test_既有getenv_setenv段落仍在(self):
        text = open(os.path.join(_ROOT, "stdlib", "os.light"), encoding="utf-8").read()
        assert "段落 getenv(名, 默认 等于 \"\"):" in text
        assert "段落 setenv(名, 值):" in text


# ── 二、源码级守（原生链路真的接上了，不是文档声明） ────────────────────────

class Test源码级守:
    def _codegen(self):
        return open(os.path.join(_ROOT, "src", "llvm", "codegen_typed.py"),
                    encoding="utf-8").read()

    def _runtime(self):
        return open(os.path.join(_ROOT, "src", "llvm", "runtime_typed.c"),
                    encoding="utf-8").read()

    def test_codegen_声明dv_replace_file与dv_getpid(self):
        src = self._codegen()
        assert "declare i32 @dv_replace_file(ptr, ptr)" in src
        assert "declare i64 @dv_getpid()" in src

    def test_codegen_replace分支调用dv_replace_file且失败抛异常(self):
        src = self._codegen()
        i = src.find("if name in ('替换文件', 'replace_file', 'os_replace'):")
        assert i > 0, "codegen 找不到 替换文件/replace 内建分支"
        j = src.find("if name in ('进程号', 'getpid', 'get_pid'):", i)
        assert j > i, "找不到 replace 分支的结束边界"
        body = src[i:j]
        assert "call i32 @dv_replace_file" in body
        assert "dv_create_exception_with_cause" in body
        assert "dv_throw_exception" in body
        assert "IOException" in body

    def test_codegen_getpid分支调用dv_getpid(self):
        src = self._codegen()
        i = src.find("if name in ('进程号', 'getpid', 'get_pid'):")
        assert i > 0, "codegen 找不到 进程号/getpid 内建分支"
        j = src.find("if name in ('当前目录'", i)
        assert j > i
        body = src[i:j]
        assert "call i64 @dv_getpid()" in body

    def test_runtime_dv_replace_file跨平台覆盖语义(self):
        rt = self._runtime()
        i = rt.find("int dv_replace_file(const char* src, const char* dst) {")
        assert i > 0, "runtime 找不到 dv_replace_file 定义"
        j = rt.find("\n}", i)
        assert j > i
        body = rt[i:j]
        # T-1138 把 UTF-8 路径改为 MoveFileExW；两个形状都必须是覆盖式 API，
        # 兼容 T-1138 合入前后的基线（CRT rename 目标存在会失败）。
        assert ("MoveFileExW" in body or "MoveFileExA" in body) \
            and "MOVEFILE_REPLACE_EXISTING" in body, \
            "Windows 侧必须是覆盖式 MoveFileExW/A（CRT rename 目标存在会失败）"
        assert "rename(src, dst)" in body, "POSIX 侧必须走 rename(2) 原子覆盖"

    def test_runtime_dv_getpid跨平台实现(self):
        rt = self._runtime()
        i = rt.find("int64_t dv_getpid(void) {")
        assert i > 0, "runtime 找不到 dv_getpid 定义"
        j = rt.find("\n}", i)
        assert j > i
        body = rt[i:j]
        assert "_getpid" in body, "Windows 侧缺 _getpid"
        assert "getpid()" in body.replace("_getpid()", ""), "POSIX 侧缺 getpid()"


# ── 三、原生腿行为：replace ──────────────────────────────────────────────────

@_NATIVE_SKIP
class Test原生腿replace:
    def test_覆盖已有目标且失败抛异常可捕获(self, ascii_tmp):
        text = _replace_probe_text(ascii_tmp)
        src = _write_probe(ascii_tmp, "probe_replace.light", text)
        out = _native_run_file(src, ascii_tmp / "probe_replace.exe")
        assert out == _EXPECTED_REPLACE, "原生腿 replace 输出不符：%s" % out

    def test_两腿逐行一致(self, ascii_tmp):
        # 两腿各用自己的文件目录，避免互相影响
        d_nat = ascii_tmp / "native"
        d_src = ascii_tmp / "src"
        d_nat.mkdir()
        d_src.mkdir()
        t_nat = _replace_probe_text(d_nat)
        t_src = _replace_probe_text(d_src)
        p_nat = _write_probe(d_nat, "probe_replace.light", t_nat)
        p_src = _write_probe(d_src, "probe_replace.light", t_src)
        nat = _native_run_file(p_nat, d_nat / "probe_replace.exe")
        sr = _src_run_file(p_src)
        assert nat == _EXPECTED_REPLACE and sr == _EXPECTED_REPLACE, \
            "两腿不一致：native=%s src=%s" % (nat, sr)
        assert nat == sr


# ── 四、getpid：与真实进程号同口径（两腿各自等于被拉起进程的 pid） ─────────

class TestGetpid真实进程号:
    @_NATIVE_SKIP
    def test_原生exe_getpid等于自身进程pid(self, ascii_tmp):
        src = _write_probe(ascii_tmp, "probe_pid.light", _PID_PROBE)
        exe = ascii_tmp / "probe_pid.exe"
        compiled_out = _native_run_file(src, exe)
        assert "same=yes" in compiled_out and _parse_pid(compiled_out) > 0, \
            "getpid 非正整数或两次调用不稳定：%s" % compiled_out
        assert os.path.exists(exe), "原生腿未产出可执行文件"

        proc = subprocess.Popen([str(exe)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=_env(), cwd=_ROOT)
        out, err = proc.communicate(timeout=180)
        assert proc.returncode == 0, err.decode("utf-8", "replace")[:1500]
        lines = _lines(out)
        pid = _parse_pid(lines)
        assert pid == proc.pid, "getpid()=%d 与真实进程 pid=%d 不一致" % (pid, proc.pid)
        assert "same=yes" in lines

    def test_src腿_getpid等于cli进程pid(self, ascii_tmp):
        src = _write_probe(ascii_tmp, "probe_pid_src.light", _PID_PROBE)
        proc = subprocess.Popen(
            [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_env(), cwd=_ROOT,
        )
        out, err = proc.communicate(timeout=180)
        assert proc.returncode == 0, err.decode("utf-8", "replace")[:1500]
        lines = _lines(out)
        pid = _parse_pid(lines)
        assert pid == proc.pid, "src 腿 getpid()=%d 与真实进程 pid=%d 不一致" % (pid, proc.pid)
        assert "same=yes" in lines

    @_NATIVE_SKIP
    def test_两腿pid均为正整数(self, ascii_tmp):
        src = _write_probe(ascii_tmp, "probe_pid_pos.light", _PID_PROBE)
        nat = _native_run_file(src, ascii_tmp / "probe_pid_pos.exe")
        sr = _src_run_file(src)
        assert _parse_pid(nat) > 0 and _parse_pid(sr) > 0


# ── 五、回归：os 门面 getenv/setenv 行为不被破坏 ─────────────────────────────

@_NATIVE_SKIP
def test_原生腿_os门面setenv后getenv可取回(ascii_tmp):
    text = textwrap.dedent('''\
        从 os 导入 setenv, getenv

        段落 主:
          设 设值返回 为 setenv("T1034_OS_FACADE_KEY", "val-ok")
          输出("setenv_ret=" 加上 转字符串(设值返回))
          输出("getenv=" 加上 getenv("T1034_OS_FACADE_KEY", "DEF"))
          输出("missing_def=" 加上 getenv("T1034_OS_FACADE_MISSING", "DEF2"))
        ''')
    src = _write_probe(ascii_tmp, "probe_env.light", text)
    out = _native_run_file(src, ascii_tmp / "probe_env.exe")
    assert out == ["setenv_ret=真", "getenv=val-ok", "missing_def=DEF2"], out