# -*- coding: utf-8 -*-
"""T-1033 门禁：stdlib/subprocess.light 纯光明最小门面（Popen/PIPE/STDOUT/流读写）。

覆盖：
  1. 文件非 decl 0 空壳、保持 LF、导出 PIPE/STDOUT/Popen、零 Python 导入；
  2. 双腿对拍（原生腿门面 vs 转译腿真 Python subprocess）：
     PIPE/STDOUT 常量值、stdout 捕获、stderr 合并（2>&1）与分列、readline/
     readlines 游标语义、wait/poll/returncode；
  3. 原生腿专有子集（转译腿无对应 API，故只跑原生）：整段 stdin（`输入文本`）、
     取文本(n)/剩余文本 的分段读、命令不存在时的 127 退出码、`stdin` 恒为 空；
  4. 门面头部必须如实登记最小缺口（spawn+pipe 内建）与已知边界，防「静默降级」
     被后人删掉。

设计约束（都来自原生腿实测，不是风格偏好）：
  - 原生腿 `己` 不能作为实参传给别的对象、列表按值复制，所以门面只能「构造即
    执行 + 内存流」，做不到「流对象回调 Popen」的懒执行；
  - 原生 codegen 把 `read`/`write`/`close` 当文件句柄内建截走
    （src/llvm/codegen_typed.py:3154-3192），门面流的读取 API 因此叫
    `取文本`/`全部文本`/`剩余文本`，`read()`/`write()`/`close()` 在原生腿不可用；
  - 类构造的关键字实参按**出现顺序**绑定（不按形参名），故探针按
    mcp客户端.light 的实参顺序书写。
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

# 双腿对拍探针：只用 Python subprocess 也有的接口（PIPE/STDOUT/Popen/stdout/
# stderr/communicate/wait/poll/returncode），所以同一份源码两条腿都能跑。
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
  设 净 为 去回车(文本)
  设 组 为 净.split("\\n")
  设 结果 为 ""
  设 i 为 0
  当 i < 长(组):
    如果 i > 0:
      设 结果 为 结果 加上 "|"
    设 结果 为 结果 加上 组[i]
    设 i 为 i 加上 1
  返回 结果

段落 连行(行组):
  设 结果 为 ""
  设 i 为 0
  遍历 行 之 行组:
    如果 i > 0:
      设 结果 为 结果 加上 "#"
    设 结果 为 结果 加上 压平(行)
    设 i 为 i 加上 1
  返回 结果

段落 主():
  打印("pipe=" + 转字符串(subprocess.PIPE))
  打印("stdout_const=" + 转字符串(subprocess.STDOUT))
  设 解释器 为 "__PY__"
  设 命令 为 [解释器, "-c", "import sys;print(1);sys.stdout.flush();print(2,file=sys.stderr);sys.exit(3)"]
  设 p1 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  设 流1 为 p1.stdout
  设 行1 为 流1.readline()
  设 行2 为 流1.readline()
  设 行3 为 流1.readline()
  打印("line1=" + 压平(行1))
  打印("line2=" + 压平(行2))
  打印("line3=[" + 压平(行3) + "]")
  打印("rc=" + 转字符串(p1.wait()))
  打印("poll=" + 转字符串(p1.poll()))
  打印("returncode=" + 转字符串(p1.returncode))
  设 p2 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
  设 果2 为 p2.communicate()
  打印("comm_out=" + 压平(果2[0]))
  打印("comm_err=" + 压平(果2[1]))
  打印("comm_rc=" + 转字符串(p2.returncode))
  设 p3 为 subprocess.Popen(命令, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  设 流3 为 p3.stdout
  设 行组 为 流3.readlines()
  打印("lines_len=" + 转字符串(长(行组)))
  打印("lines=" + 连行(行组))
  设 码3 为 p3.wait()
  打印("lines_rc=" + 转字符串(码3))
  返回 0
主()
'''

# 原生腿专有探针：`输入文本`（整段 stdin）、取文本/剩余文本、命令不存在、stdin 空。
# 注意全部按位置传参——原生类构造的关键字实参按出现顺序绑定，混用会错位。
PROBE_NATIVE_ONLY = '''导入 subprocess

段落 去回车(文本):
  设 组 为 文本.split("\\r")
  设 结果 为 ""
  设 i 为 0
  当 i < 长(组):
    设 结果 为 结果 加上 组[i]
    设 i 为 i 加上 1
  返回 结果

段落 压平(文本):
  设 净 为 去回车(文本)
  设 组 为 净.split("\\n")
  设 结果 为 ""
  设 i 为 0
  当 i < 长(组):
    如果 i > 0:
      设 结果 为 结果 加上 "|"
    设 结果 为 结果 加上 组[i]
    设 i 为 i 加上 1
  返回 结果

段落 主():
  设 解释器 为 "__PY__"
  设 命令 为 [解释器, "-c", "import sys;print(sys.stdin.read().strip().upper())"]
  设 p 为 subprocess.Popen(命令, subprocess.PIPE, subprocess.PIPE, subprocess.STDOUT, 真, 1, 空, 空, "abc\\n")
  设 流 为 p.stdout
  打印("in_out=" + 压平(流.全部文本()))
  打印("in_rc=" + 转字符串(p.wait()))
  设 q 为 subprocess.Popen([解释器, "-c", "print(12345)"], subprocess.PIPE, subprocess.PIPE, subprocess.STDOUT, 真, 1)
  设 流2 为 q.stdout
  打印("part1=[" + 流2.取文本(2) + "]")
  打印("part2=[" + 压平(流2.剩余文本()) + "]")
  设 空子 为 subprocess.Popen(["/nonexistent_t1033_xyz"], subprocess.PIPE, subprocess.PIPE, subprocess.STDOUT, 真, 1)
  打印("missing_rc=" + 转字符串(空子.wait()))
  打印("stdin_null=" + 转字符串(空子.stdin == 空))
  打印("missing_out=[" + 压平(空子.stdout.全部文本()) + "]")
  返回 0
主()
'''

# 原生腿退出码解码的 POSIX 信号分支：system() 的 wait status 低 8 位是信号号，
# 门面按 Python 口径返回负信号号（-15），而不是 shell 的 128+15。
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


def _clang_available():
    try:
        from llvm.compiler import find_clang
        return bool(find_clang())
    except Exception:
        return False


def _native_run(src_text, timeout=240):
    env = dict(os.environ)
    with tempfile.TemporaryDirectory(prefix="_t1033_native_") as d:
        src = os.path.join(d, "main.light")
        with open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write(src_text)
        exe = os.path.join(d, "main")
        proc = subprocess.run(
            [sys.executable, _HELPER, src, exe],
            capture_output=True, timeout=timeout + 60, env=env, cwd=_ROOT,
        )
    if proc.returncode != 0:
        raise AssertionError(
            "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (proc.returncode,
               proc.stdout.decode("utf-8", "replace"),
               proc.stderr.decode("utf-8", "replace")[:3000]))
    return proc.stdout.decode("utf-8", "replace")


def _src_run(src_text, timeout=180):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    with tempfile.TemporaryDirectory(prefix="_t1033_src_") as d:
        src = os.path.join(d, "main.light")
        with open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write(src_text)
        proc = subprocess.run(
            [sys.executable, os.path.join("cli", "light.py"), "run", src],
            capture_output=True, timeout=timeout, env=env, cwd=_ROOT,
        )
    if proc.returncode != 0:
        raise AssertionError(
            "src 腿运行失败 rc=%d\nSTDERR:\n%s"
            % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:2000]))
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

    assert re.search(r"^导出\s+.*\bPIPE\b", code, re.M), "导出面缺 PIPE"
    assert re.search(r"^导出\s+.*\bSTDOUT\b", code, re.M), "导出面缺 STDOUT"
    assert re.search(r"^导出\s+.*\bPopen\b", code, re.M), "导出面缺 Popen"
    assert re.search(r"^段落\s+PIPE\s*\(\s*\)\s*:", code, re.M), "PIPE 须为零参取值段"
    assert re.search(r"^段落\s+STDOUT\s*\(\s*\)\s*:", code, re.M), "STDOUT 须为零参取值段"
    assert re.search(r"^类\s+Popen\s*:", code, re.M), "缺少 Popen 类实现"
    assert re.search(r"^  段落\s+构造\(", code, re.M), "Popen 缺构造"
    for name in ("wait", "poll", "communicate", "terminate"):
        assert re.search(r"^  段落\s+%s\(" % name, code, re.M), \
            "Popen 缺 %s" % name
    assert re.search(r"^  段落\s+readline\(", code, re.M), "流缺 readline"
    assert re.search(r"^  段落\s+readlines\(", code, re.M), "流缺 readlines"
    assert re.search(r"^  段落\s+取文本\(", code, re.M), "流缺 取文本"

    # 纯光明：不得导入任何模块（Python 生态 / 其它 stdlib 都不行）
    assert not re.search(r"^\s*(导入|从)\s+", code, re.M), \
        "纯光明门面不得导入 Python 模块或其它 stdlib"

    # 非空壳：真实委托到唯一可用的进程内建
    assert "执行命令(" in code, "门面必须委托原生 执行命令 内建，不得只声明"
    assert "system()" in text, "头部须如实标注底层只有 system()"

    # 头部如实登记最小缺口与关键边界，防止后人把「降级」写成「已支持」
    for needle in ("最小缺口", "fork+execvp", "pipe(2)", "waitpid",
                   "TerminateProcess", "批量采集门面",
                   "`read()`", "`write()`", "`close()`"):
        assert needle in text, "头部缺边界说明：%s" % needle


@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_two_legs_match():
    native = _kv(_native_run(PROBE_TWO_LEG.replace("__PY__", sys.executable)))
    src = _kv(_src_run(PROBE_TWO_LEG.replace("__PY__", sys.executable)))

    keys = ("pipe", "stdout_const", "line1", "line2", "line3", "rc", "poll",
            "returncode", "comm_out", "comm_err", "comm_rc",
            "lines_len", "lines", "lines_rc")
    for key in keys:
        assert key in native, "原生腿缺输出项 %s：%s" % (key, native)
        assert key in src, "src 腿缺输出项 %s：%s" % (key, src)
        assert native[key] == src[key], \
            "两腿分歧 %s：native=%s src=%s" % (key, native[key], src[key])

    # 常量值与 Python 一致
    assert native["pipe"] == "-1"
    assert native["stdout_const"] == "-2"
    # 真子进程输出 + 退出码（不是空壳）
    assert native["line1"] == "1|", "stdout 第一行应是子进程真输出"
    assert native["line2"] == "2|", "stderr=STDOUT 应合流到 stdout"
    assert native["line3"] == "[]", "读完后 readline 应返回空串（EOF）"
    assert native["rc"] == "3", "wait 应返回子进程真实退出码"
    assert native["poll"] == "3"
    assert native["returncode"] == "3"
    assert native["comm_out"] == "1|"
    assert native["comm_err"] == "2|", "stderr=PIPE 应独立捕获"
    assert native["comm_rc"] == "3"
    assert native["lines_len"] == "2"
    assert native["lines"] == "1|#2|"
    assert native["lines_rc"] == "3"


@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_native_batch_stdin_and_gaps():
    out = _kv(_native_run(PROBE_NATIVE_ONLY.replace("__PY__", sys.executable)))
    assert out.get("in_out") == "ABC|", \
        "输入文本 应作为整段 stdin 真正喂给子进程（实测：%s）" % out.get("in_out")
    assert out.get("in_rc") == "0"
    assert out.get("part1") == "[12]", "取文本(2) 应只取 2 个字符"
    assert out.get("part2") == "[345|]", "剩余文本 应返回游标之后的全部内容"
    # 命令不存在：原生腿走 shell（不抛 Python 的 FileNotFoundError）。
    # POSIX 的 sh 返回 127；Windows 的 cmd 返回 9009/1，故按平台判。
    rc = out.get("missing_rc")
    if os.name == "nt":
        assert rc not in (None, "", "0"), "Windows 上命令不存在必须是非零退出码：%s" % rc
    else:
        assert rc == "127", "POSIX 上 sh 对不存在的命令返回 127：%s" % rc
    # stderr=STDOUT：shell 的诊断必须如实出现在合流输出里，不抹掉
    assert out.get("missing_out", "[]") != "[]", \
        "命令不存在时应保留 shell 的 stderr（合流到 stdout）"
    # stdin=PIPE 但没有 输入文本：.stdin 必须是真空（不是空壳流对象）
    assert out.get("stdin_null") == "True"

@pytest.mark.skipif(os.name == "nt", reason="Windows 无 POSIX 信号退出语义")
@pytest.mark.skipif(not _clang_available(), reason="未找到 clang，跳过原生腿真跑")
def test_native_signal_exit_code():
    native = _kv(_native_run(PROBE_SIGNAL.replace("__PY__", sys.executable)))
    src = _kv(_src_run(PROBE_SIGNAL.replace("__PY__", sys.executable)))
    assert native.get("sig_rc") == "-15", \
        "被 SIGTERM 杀死应按 Python 口径返回 -15（实测：%s）" % native.get("sig_rc")
    assert src.get("sig_rc") == "-15"
    assert native.get("sig_rc") == src.get("sig_rc")
