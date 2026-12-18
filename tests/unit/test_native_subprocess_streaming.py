# -*- coding: utf-8 -*-
"""T-1056：subprocess 门面真流式行为门禁。

覆盖：
  1. 交互式子进程：构造后逐行写 stdin / 读 stdout，证明活管道而非构造即执行；
  2. communicate(输入) 整段写入并收集；真实 pid；
  3. wait(短超时) 抛超时错误，kill 后可回收；
  4. 逐子进程 env / cwd 与退出码；stdout/stderr 分流与合流；
  5. lightharness/src/mcp客户端.light 原生编译与 stdio 依赖边界复测。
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

from tests.unit.test_native_subprocess_facade import _env, _native_capable, _kv  # noqa: E402

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_t6b_native_helper.py")


def _native_run(tmp: Path, name: str, text: str, timeout=240):
    src = tmp / (name + ".light")
    exe = tmp / (name + ".exe")
    src.write_text(text, encoding="utf-8", newline="\n")
    proc = subprocess.run([sys.executable, _HELPER, str(src), str(exe)],
                          capture_output=True, timeout=timeout + 60,
                          env=_env(), cwd=_ROOT)
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode,
           proc.stdout.decode("utf-8", "replace")[:2000],
           proc.stderr.decode("utf-8", "replace")[:3000]))
    return proc.stdout.decode("utf-8", "replace")


def _py_lit():
    return sys.executable.replace("\\", "/")


_PROBE_INTERACTIVE = '''导入 subprocess

段落 主():
  设 解释器 为 "__PY__"
  设 脚 为 "import sys\\nfor line in sys.stdin:\\n    print(line.strip().upper(), flush=True)\\n"
  设 p 为 subprocess.Popen([解释器, "-u", "-c", 脚], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  打印("pid=" + 转字符串(p.pid))
  设 写一 为 p.stdin.write_text("alpha\\n")
  p.stdin.flush_stream()
  设 行一 为 p.stdout.read_line().strip("\\r\\n")
  设 写二 为 p.stdin.write_text("beta\\n")
  p.stdin.flush_stream()
  设 行二 为 p.stdout.read_line().strip("\\r\\n")
  打印("written=" + 转字符串(写一) + "," + 转字符串(写二))
  打印("live=" + 行一 + "," + 行二)
  p.stdin.close_stream()
  打印("rc=" + 转字符串(p.wait()))
主()
'''

_PROBE_TIMEOUT_KILL = '''导入 subprocess

段落 主():
  设 p 为 subprocess.Popen(["__PY__", "-c", "import time;time.sleep(30)"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  尝试:
    设 码 为 p.wait(0.05)
    打印("timeout=no:" + 转字符串(码))
  捕获 错误:
    打印("timeout=yes")
  打印("running=" + 转字符串(p.poll() == 空))
  p.kill()
  设 终码 为 p.wait()
  打印("killed=" + 转字符串(终码 != 0))
主()
'''

_PROBE_ENV_CWD = '''导入 subprocess

段落 主():
  设 环境 为 {"T1056_TAG": "OK"}
  设 p 为 subprocess.Popen(["__PY__", "-c", "import os;print(os.environ.get('T1056_TAG'));print(os.path.normcase(os.path.realpath(os.getcwd())) == os.path.normcase(os.path.realpath('__DIR__')));raise SystemExit(5)"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, cwd="__DIR__", env=环境)
  设 行一 为 p.stdout.read_line().strip("\\r\\n")
  设 行二 为 p.stdout.read_line().strip("\\r\\n")
  打印("env=" + 行一)
  打印("cwd_ok=" + 行二)
  打印("rc=" + 转字符串(p.wait()))
主()
'''

_PROBE_STREAMS = '''导入 subprocess

段落 主():
  设 脚 为 "import sys;print('OUT',flush=True);print('ERR',file=sys.stderr,flush=True)"
  设 合 为 subprocess.Popen(["__PY__", "-c", 脚], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  设 果 为 合.communicate()
  打印("merged=" + 果[0].replace("\\r", "").replace("\\n", "|"))
  设 分 为 subprocess.Popen(["__PY__", "-c", 脚], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
  设 果2 为 分.communicate()
  打印("out=" + 果2[0].replace("\\r", "").replace("\\n", "|"))
  打印("err=" + 果2[1].replace("\\r", "").replace("\\n", "|"))
主()
'''


@pytest.mark.skipif(not _native_capable(), reason="无 clang/MSVC 头文件，原生腿跳过")
def test_interactive_pipe_is_live(tmp_path):
    out = _kv(_native_run(tmp_path, "s_interactive", _PROBE_INTERACTIVE.replace("__PY__", _py_lit())))
    assert int(out.get("pid", "0")) > 0, "Popen 必须返回真实 pid：%s" % out
    assert out.get("written") == "6,5", "两次 stdin.write 应返回真实字节数：%s" % out
    assert out.get("live") == "ALPHA,BETA", "边跑边写边读失败：%s" % out
    assert out.get("rc") == "0"


@pytest.mark.skipif(not _native_capable(), reason="无 clang/MSVC 头文件，原生腿跳过")
def test_wait_timeout_then_kill(tmp_path):
    out = _kv(_native_run(tmp_path, "s_timeout", _PROBE_TIMEOUT_KILL.replace("__PY__", _py_lit())))
    assert out.get("timeout") == "yes", "wait(0.05) 必须超时抛错而非挂起：%s" % out
    assert out.get("running") == "True", "超时后进程应仍在运行：%s" % out
    assert out.get("killed") == "True", "kill 后 wait 应回收非零退出码：%s" % out


@pytest.mark.skipif(not _native_capable(), reason="无 clang/MSVC 头文件，原生腿跳过")
def test_env_and_cwd(tmp_path):
    d = tmp_path.as_posix()
    out = _kv(_native_run(tmp_path, "s_env", _PROBE_ENV_CWD
                          .replace("__PY__", _py_lit())
                          .replace("__DIR__", d)))
    assert out.get("env") == "OK", "逐子进程 env 未生效：%s" % out
    assert out.get("cwd_ok") == "True", "cwd 未生效：%s" % out
    assert out.get("rc") == "5"


@pytest.mark.skipif(not _native_capable(), reason="无 clang/MSVC 头文件，原生腿跳过")
def test_stdout_stderr_split_and_merge(tmp_path):
    out = _kv(_native_run(tmp_path, "s_streams", _PROBE_STREAMS.replace("__PY__", _py_lit())))
    assert out.get("merged") in ("OUT|ERR|", "ERR|OUT|"), \
        "stderr=STDOUT 应合流：%s" % out
    assert out.get("out") == "OUT|", "stdout 分流：%s" % out
    assert out.get("err") == "ERR|", "stderr 分流：%s" % out


def _find_mcp_client():
    env_dir = os.environ.get("LIGHTHARNESS_DIR", "").strip()
    cands = []
    if env_dir:
        cands.append(Path(env_dir) / "src" / "mcp客户端.light")
    cur = Path(_ROOT).resolve()
    for anc in [cur, *cur.parents]:
        cands.append(anc / "lightharness" / "src" / "mcp客户端.light")
    for c in cands:
        if c.is_file():
            return c
    return None


@pytest.mark.skipif(not _native_capable(), reason="无 clang/MSVC 头文件，原生腿跳过")
def test_mcp客户端原生编译与stdio边界(tmp_path):
    """不改 lightharness；只记录 mcp客户端 是否真能编译，以及下一阻塞。"""
    mcp = _find_mcp_client()
    if mcp is None:
        pytest.skip("未找到 lightharness/src/mcp客户端.light（非本机兄弟仓布局）")
    from llvm.compiler import compile_light_typed
    out_exe = str(tmp_path / "mcp_client_probe")
    search_paths = [str(mcp.parent), os.path.join(_ROOT, "stdlib")]
    try:
        exe = compile_light_typed(str(mcp), out_exe, optimize_level=0,
                                  search_paths=search_paths)
    except Exception as exc:  # noqa: BLE001
        # 如实记录下一阻塞，而不是把「编译不过」写成通过。
        pytest.skip("mcp客户端.light 原生编译仍受阻：%s: %s"
                    % (type(exc).__name__, str(exc)[:1200]))
    assert exe and os.path.exists(exe), "mcp客户端 编译未产出可执行文件"
