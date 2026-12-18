# -*- coding: utf-8 -*-
"""T-1054：原生进程/管道/流句柄 runtime+codegen 内建门禁。

覆盖 T-1054 DoD：
  1. 启动真实子进程、真实 pid、stdout/stderr 管道读取、退出码；
  2. 通过 stdin 管道写入，子进程实读（活管道，不是批量采集）；
  3. wait(短超时) 不挂起（返回空），terminate 后可回收；
  4. read/write/close 方法名对文件句柄与流句柄按类型分派，不回归文件读取；
  5. POSIX 信号退出码（-SIG）在可用平台对拍；
  6. 源码级守：codegen 声明/分派齐全，runtime 有双平台实现。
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

from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env  # noqa: E402

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_t6b_native_helper.py")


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


def _clang_available():
    try:
        from llvm.compiler import find_clang
        if not find_clang():
            return False
    except Exception:
        return False
    # 本机有 clang 但没有 MSVC/SDK 头文件时，runtime_typed.c 连 stdio.h 都
    # 编不过；这种环境按平台能力明确 skip（远端 FreeBSD 有头文件，照常跑）。
    if os.name == "nt" and not os.environ.get("INCLUDE"):
        inc, _lib = _find_msvc_env()
        if not inc:
            return False
    return True


def _py_lit():
    """Windows 路径以正斜杠写入 Light 字符串，CreateProcessW 可接受。"""
    return sys.executable.replace("\\", "/")


def _native_run(tmp: Path, name: str, text: str, timeout=240):
    src = tmp / (name + ".light")
    exe = tmp / (name + ".exe")
    src.write_text(text, encoding="utf-8", newline="\n")
    proc = subprocess.run([sys.executable, _HELPER, str(src), str(exe)],
                          capture_output=True, timeout=timeout, env=_env(),
                          cwd=_ROOT)
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode,
           proc.stdout.decode("utf-8", "replace")[:2000],
           proc.stderr.decode("utf-8", "replace")[:4000]))
    raw = proc.stdout.decode("utf-8", "replace")
    return [ln.rstrip("\r") for ln in raw.replace("\r\n", "\n").strip().split("\n")]


def _kv(lines):
    out = {}
    for line in lines:
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _flatten(text: str) -> str:
    return "|".join(t.strip("\r") for t in text.split("\n") if t.strip("\r") != "")


# ── 探针：启动 / 管道读 / pid / 退出码 ──────────────────────────────────────
_PROBE_BASIC = '''段落 压平(文本):
  设 组 为 文本.split("\\n")
  设 结果 为 ""
  设 i 为 0
  当 i < 长(组):
    设 项 为 组[i].rstrip("\\r")
    如果 项 != "":
      如果 i > 0:
        设 结果 为 结果 加上 "|"
      设 结果 为 结果 加上 项
    设 i 为 i 加上 1
  返回 结果

段落 主:
  设 命令 为 ["__PY__", "-c", "import sys;print(1);sys.stdout.flush();print(2,file=sys.stderr);sys.exit(7)"]
  设 p 为 启动进程(命令, 1, 1, 1, 空, 空, 真)
  输出("pid=" + 转字符串(进程标识(p)))
  设 出 为 进程流(p, 1).readline()
  设 错 为 进程流(p, 2).readline()
  输出("out=" + 压平(出))
  输出("err=" + 压平(错))
  输出("rc=" + 转字符串(进程等候(p)))
  输出("poll=" + 转字符串(进程轮询(p)))
  进程流(p, 1).close()
  进程流(p, 2).close()
'''

# stdin 写入 + 活管道：构造只启动不阻塞，写一行后才读回
_PROBE_STDIN = '''段落 主:
  设 命令 为 ["__PY__", "-c", "import sys;print(sys.stdin.readline().strip().upper())"]
  设 p 为 启动进程(命令, 1, 1, 2, 空, 空, 真)
  设 入 为 进程流(p, 0)
  设 写数 为 入.write("ping\\n")
  入.close()
  设 行 为 进程流(p, 1).readline()
  输出("written=" + 转字符串(写数))
  输出("echo=" + 行.strip("\\r\\n"))
  输出("rc=" + 转字符串(进程等候(p)))
'''

# wait(短超时) 不挂起；terminate 清理
_PROBE_TIMEOUT = '''段落 主:
  设 p 为 启动进程(["__PY__", "-c", "import time;time.sleep(30)"], 空, 空, 空, 空, 空, 空)
  设 w 为 进程等候(p, 50)
  如果 是空(w):
    输出("timeout=yes")
  否则:
    输出("timeout=no:" + 转字符串(w))
  输出("killed=" + 转字符串(进程终止(p)))
  设 w2 为 进程等候(p, 3000)
  输出("after=" + 转字符串(w2))
'''

# 文件句柄 readline 不回归（runtime 分派不得把 FILE* 当流）
_PROBE_FILE = '''段落 主:
  设 路径 为 "__PATH__"
  设 w 为 open(路径, "w", encoding="utf-8")
  w.write("甲\\n乙\\n")
  w.close()
  设 f 为 open(路径, "r", encoding="utf-8")
  输出("line1=" + f.readline().strip("\\r\\n"))
  输出("all=" + f.read().strip("\\r\\n"))
  f.close()
'''

# POSIX 信号退出码（Windows 跳过）
_PROBE_SIGNAL = '''段落 主:
  设 p 为 启动进程(["__PY__", "-c", "import os,signal;os.kill(os.getpid(),signal.SIGTERM)"], 空, 空, 空, 空, 空, 空)
  输出("sig=" + 转字符串(进程等候(p, 5000)))
'''


@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_spawn_pipe_pid_exit_code(tmp_path):
    out = _kv(_native_run(tmp_path, "p_basic", _PROBE_BASIC.replace("__PY__", _py_lit())))
    assert int(out.get("pid", "0")) > 0, "必须是真实子进程 pid：%s" % out
    assert out.get("out") == "1", "stdout 管道应读到子进程真实输出：%s" % out
    assert out.get("err") == "2", "stderr 分流应独立读取：%s" % out
    assert out.get("rc") == "7", "退出码应为子进程真实 exit(7)：%s" % out
    assert out.get("poll") == "7"


@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_stdin_pipe_is_live(tmp_path):
    out = _kv(_native_run(tmp_path, "p_stdin", _PROBE_STDIN.replace("__PY__", _py_lit())))
    assert out.get("written") == "5", "stdin.write 应返回真实写入字节数：%s" % out
    assert out.get("echo") == "PING", "活管道 stdin 写入应被子进程读到：%s" % out
    assert out.get("rc") == "0"


@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_wait_timeout_and_kill(tmp_path):
    out = _kv(_native_run(tmp_path, "p_timeout", _PROBE_TIMEOUT.replace("__PY__", _py_lit())))
    assert out.get("timeout") == "yes", "wait(50ms) 必须超时返回空而非挂起：%s" % out
    assert out.get("killed") == "真", "terminate 应成功：%s" % out
    assert out.get("after") not in (None, "", "空"), "terminate 后 wait 必须能回收：%s" % out


@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_file_handle_not_regressed(tmp_path):
    d = (tmp_path / "data.txt").as_posix()
    out = _kv(_native_run(tmp_path, "p_file", _PROBE_FILE.replace("__PATH__", d)))
    assert out.get("line1") == "甲", "文件 readline 分派回归：%s" % out
    assert out.get("all") == "乙", "文件 read 分派回归：%s" % out


@pytest.mark.skipif(os.name == "nt", reason="Windows 无 POSIX 信号退出码")
@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_posix_signal_exit_code(tmp_path):
    out = _kv(_native_run(tmp_path, "p_signal", _PROBE_SIGNAL.replace("__PY__", _py_lit())))
    assert out.get("sig") == "-15", "SIGTERM 应按 Python 口径返回 -15：%s" % out


class Test源码级守:
    def test_codegen_声明并分派原生进程内建(self):
        src = open(os.path.join(_ROOT, "src", "llvm", "codegen_typed.py"),
                   encoding="utf-8").read()
        for decl in ("declare void @dv_process_spawn(",
                     "declare void @dv_process_stream(",
                     "declare void @dv_process_wait(",
                     "declare void @dv_pipe_create(",
                     "declare void @dv_stream_write(",
                     "declare void @dv_stream_readline("):
            assert decl in src, "codegen 缺声明 %s" % decl
        for name in ("启动进程", "进程流", "进程标识", "进程等候", "进程轮询",
                     "进程终止", "创建管道", "流写入", "流读取", "流关闭"):
            assert ("'%s'" % name) in src, "codegen 缺内建 %s" % name

    def test_runtime_双平台实现(self):
        rt = open(os.path.join(_ROOT, "src", "llvm", "runtime_typed.c"),
                  encoding="utf-8").read()
        for fn in ("void dv_process_spawn(", "void dv_process_wait(",
                   "void dv_process_terminate(", "dv_np_stream_readline_impl("):
            assert fn in rt, "runtime 缺 %s" % fn
        assert "#ifdef _WIN32" in rt and "CreateProcessW" in rt, \
            "缺 Windows CreatePipe/CreateProcess 路径"
        assert "fork()" in rt and "execvp(" in rt, "缺 POSIX fork/execvp 路径"
        assert "DV_LV_STREAM" in rt and "DV_LV_PROCESS" in rt, \
            "缺句柄类型分派标记"
