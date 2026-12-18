# -*- coding: utf-8 -*-
"""T-1056：stdlib/subprocess.light 真流式 Popen 门面（导出面 + 两腿对拍）。

T-1033 的门面基于 system() 批量采集；本卡基于 T-1054 原生进程/管道内建
升级为真流式：真实 pid、可写 stdin、边跑边读 stdout/stderr、wait 超时、
terminate/kill、逐子进程 env/cwd。T-1055 让关键字实参按形参名绑定，
所以两腿可用同一份带 kwargs 的 Light 源码对拍。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (_ROOT, os.path.join(_ROOT, "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

FACADE_LIGHT = os.path.join(_ROOT, "stdlib", "subprocess.light")
_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_t6b_native_helper.py")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env
        inc, lib = _find_msvc_env()
        if inc:
            env["INCLUDE"] = inc
        if lib:
            env["LIB"] = lib
    return env


def _native_capable():
    try:
        from llvm.compiler import find_clang
        if not find_clang():
            return False
    except Exception:
        return False
    if os.name == "nt" and not os.environ.get("INCLUDE"):
        from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env
        inc, _lib = _find_msvc_env()
        if not inc:
            return False
    return True


# 两腿对拍探针：只用 Python subprocess 也有的接口。
PROBE_TWO_LEG = '''导入 subprocess

段落 去回车(文本):
  设 组 为 文本.split("\\r")
  设 结果 为 ""
  设 i 为 0
  当 i < 长(组):
    设 结果 为 结果 加上 组[i]
    设 i 为 i 加上 1
  返回 结果

段落 压平(文本):
  如果 是空(文本):
    返回 ""
  设 净 为 去回车(文本)
  设 组 为 净.split("\\n")
  设 结果 为 ""
  设 i 为 0
  当 i < 长(组):
    如果 组[i] != "":
      如果 结果 != "":
        设 结果 为 结果 加上 "|"
      设 结果 为 结果 加上 组[i]
    设 i 为 i 加上 1
  返回 结果

段落 主():
  打印("pipe=" + 转字符串(subprocess.PIPE))
  打印("stdout_const=" + 转字符串(subprocess.STDOUT))
  设 解释器 为 "__PY__"
  设 命令 为 [解释器, "-c", "import sys;print(1);sys.stdout.flush();print(2,file=sys.stderr);sys.exit(3)"]
  设 p1 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  设 果1 为 p1.communicate()
  打印("merged_out=" + 压平(果1[0]))
  打印("merged_err=[" + 压平(果1[1]) + "]")
  打印("rc=" + 转字符串(p1.wait()))
  打印("poll=" + 转字符串(p1.poll()))
  打印("returncode=" + 转字符串(p1.returncode))
  设 p2 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
  设 果2 为 p2.communicate()
  打印("comm_out=" + 压平(果2[0]))
  打印("comm_err=" + 压平(果2[1]))
  打印("comm_rc=" + 转字符串(p2.returncode))
  返回 0
主()
'''

# 原生腿专有：真实 pid、stdin 可写、整段 communicate(输入)、命令不存在退出码。
PROBE_NATIVE_ONLY = '''导入 subprocess

段落 主():
  设 解释器 为 "__PY__"
  设 命令 为 [解释器, "-c", "import sys;print(sys.stdin.read().strip().upper())"]
  设 p 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  打印("pid_pos=" + 转字符串(p.pid > 0))
  设 写数 为 p.stdin.write_text("abc\\n")
  p.stdin.close_stream()
  设 流 为 p.stdout
  打印("written=" + 转字符串(写数))
  打印("in_out=" + 流.read_line().strip("\\r\\n"))
  打印("in_rc=" + 转字符串(p.wait()))
  设 q 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  设 果 为 q.communicate("xyz\\n")
  打印("comm_in=" + 果[0].strip("\\r\\n"))
  打印("comm_in_rc=" + 转字符串(q.returncode))
  设 空子 为 subprocess.Popen(["/nonexistent_t1056_xyz"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  设 缺码 为 空子.wait()
  打印("missing_nonzero=" + 转字符串(缺码 != 0))
  返回 0
主()
'''

PROBE_SIGNAL = '''导入 subprocess

段落 主():
  设 解释器 为 "__PY__"
  设 命令 为 [解释器, "-c", "import os,signal;os.kill(os.getpid(),signal.SIGTERM)"]
  设 p 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  打印("sig_rc=" + 转字符串(p.wait()))
  返回 0
主()
'''

_BOOL_REPR = {"真": "True", "假": "False"}


def _kv(out):
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = _BOOL_REPR.get(v.strip(), v.strip())
    return d


def _native_run(src_text, timeout=240):
    env = _env()
    with tempfile.TemporaryDirectory(prefix="_t1056_native_") as d:
        src = os.path.join(d, "main.light")
        with open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write(src_text)
        exe = os.path.join(d, "main")
        proc = subprocess.run(
            [sys.executable, _HELPER, src, exe],
            capture_output=True, timeout=timeout + 60, env=env, cwd=_ROOT)
    if proc.returncode != 0:
        raise AssertionError(
            "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (proc.returncode,
               proc.stdout.decode("utf-8", "replace"),
               proc.stderr.decode("utf-8", "replace")[:3000]))
    return proc.stdout.decode("utf-8", "replace")


def _src_run(src_text, timeout=180):
    env = _env()
    with tempfile.TemporaryDirectory(prefix="_t1056_src_") as d:
        src = os.path.join(d, "main.light")
        with open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write(src_text)
        proc = subprocess.run(
            [sys.executable, os.path.join("cli", "light.py"), "run", src],
            capture_output=True, timeout=timeout, env=env, cwd=_ROOT)
    if proc.returncode != 0:
        raise AssertionError(
            "src 腿运行失败 rc=%d\nSTDERR:\n%s"
            % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:2500]))
    return proc.stdout.decode("utf-8", "replace")


def test_facade_is_pure_non_shell():
    with open(FACADE_LIGHT, encoding="utf-8") as f:
        text = f.read()
    assert "\r\n" not in text, "stdlib/subprocess.light 必须保持 LF"
    assert "纯光明实现" in text
    code_lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code_lines.append(raw)
    code = "\n".join(code_lines)

    for name in ("PIPE", "STDOUT", "Popen"):
        assert re.search(r"^导出\s+.*\b%s\b" % name, code, re.M), \
            "导出面缺 %s" % name
    assert re.search(r"^段落\s+PIPE\s*\(\s*\)\s*:", code, re.M)
    assert re.search(r"^段落\s+STDOUT\s*\(\s*\)\s*:", code, re.M)
    assert re.search(r"^类\s+Popen\s*:", code, re.M)
    assert re.search(r"^  段落\s+构造\(", code, re.M)
    for name in ("wait", "poll", "communicate", "terminate", "kill"):
        assert re.search(r"^  段落\s+%s\(" % name, code, re.M), \
            "Popen 缺 %s" % name
    for name in ("readline", "readlines", "取文本", "全部文本", "write", "flush", "close"):
        assert re.search(r"^  段落\s+%s\(" % name, code, re.M), \
            "流缺 %s" % name

    assert not re.search(r"^\s*(导入|从)\s+", code, re.M), \
        "纯光明门面不得导入 Python 模块或其它 stdlib"
    assert "启动进程(" in code, "门面必须委托 T-1054 原生进程内建"
    assert "system()" not in code, "批量 system() 门面已升级，不得回退"
    assert "执行命令(" not in code, "门面不得走 shell 批量采集"

    for needle in ("真流式", "pid", "wait(超时)", "非 UTF-8", "命令不存在"):
        assert needle in text, "头部缺边界说明：%s" % needle


@pytest.mark.skipif(not _native_capable(), reason="未找到 clang/MSVC 头文件，跳过原生腿真跑")
def test_two_legs_match():
    native = _kv(_native_run(PROBE_TWO_LEG.replace("__PY__", sys.executable)))
    src = _kv(_src_run(PROBE_TWO_LEG.replace("__PY__", sys.executable)))

    keys = ("pipe", "stdout_const", "merged_out", "merged_err", "rc", "poll",
            "returncode", "comm_out", "comm_err", "comm_rc")
    for key in keys:
        assert key in native, "原生腿缺输出项 %s：%s" % (key, native)
        assert key in src, "src 腿缺输出项 %s：%s" % (key, src)
        assert native[key] == src[key], \
            "两腿分歧 %s：native=%s src=%s" % (key, native, src)

    assert native["pipe"] == "-1"
    assert native["stdout_const"] == "-2"
    assert native["merged_out"] == "1|2", "stderr=STDOUT 合流应进 stdout：%s" % native
    assert native["merged_err"] == "[]"
    assert native["rc"] == "3"
    assert native["poll"] == "3"
    assert native["returncode"] == "3"
    assert native["comm_out"] == "1"
    assert native["comm_err"] == "2"
    assert native["comm_rc"] == "3"


@pytest.mark.skipif(not _native_capable(), reason="未找到 clang/MSVC 头文件，跳过原生腿真跑")
def test_native_pid_stdin_communicate():
    out = _kv(_native_run(PROBE_NATIVE_ONLY.replace("__PY__", sys.executable)))
    assert out.get("pid_pos") == "True", "真实 pid 必须 > 0：%s" % out
    assert out.get("written") == "4", "stdin.write 返回真实写入字节数：%s" % out
    assert out.get("in_out") == "ABC", "stdin 写入应被子进程读到：%s" % out
    assert out.get("in_rc") == "0"
    assert out.get("comm_in") == "XYZ", "communicate(输入) 应写入并收集：%s" % out
    assert out.get("comm_in_rc") == "0"
    assert out.get("missing_nonzero") == "True", "命令不存在应是非零退出码"


@pytest.mark.skipif(os.name == "nt", reason="Windows 无 POSIX 信号退出语义")
@pytest.mark.skipif(not _native_capable(), reason="未找到 clang/MSVC 头文件，跳过原生腿真跑")
def test_native_signal_exit_code():
    native = _kv(_native_run(PROBE_SIGNAL.replace("__PY__", sys.executable)))
    src = _kv(_src_run(PROBE_SIGNAL.replace("__PY__", sys.executable)))
    assert native.get("sig_rc") == "-15", \
        "被 SIGTERM 杀死应按 Python 口径返回 -15：%s" % native
    assert src.get("sig_rc") == "-15"
