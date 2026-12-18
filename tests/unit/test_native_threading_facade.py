# -*- coding: utf-8 -*-
"""T-1032 门禁：stdlib/threading.light 纯光明最小门面。

覆盖：
  1. 文件非 decl 0 空壳、保持 LF、导出 Lock/Thread/local、零 Python 导入；
  2. 原生腿与转译腿（Python 真 threading）双腿对拍：
     Lock 的 acquire/acquire(阻塞=假)/release/locked 与 `使用 ... 为` 上下文语义，
     local 的属性写入/更新/读取，Thread 的 start/join/is_alive 与参数化目标执行；
  3. 原生腿探针不依赖 Python 互操作，直接由本仓编译器编译运行。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (_ROOT, os.path.join(_ROOT, "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

FACADE_LIGHT = os.path.join(_ROOT, "stdlib", "threading.light")

PROBE = '''导入 threading
段落 干活(路径):
  写入文件(路径, "thread-ok")
  返回 7
段落 主():
  设 l 为 threading.Lock()
  打印("before=" + 转字符串(l.locked()))
  打印("acq=" + 转字符串(l.acquire()))
  打印("locked=" + 转字符串(l.locked()))
  打印("trybusy=" + 转字符串(l.acquire(假)))
  打印("trytimeout=" + 转字符串(l.acquire(真, 0.05)))
  设 释放返回 为 l.release()
  打印("after=" + 转字符串(l.locked()))
  使用 l 为 锁句柄:
    打印("in_locked=" + 转字符串(l.locked()))
  打印("out_locked=" + 转字符串(l.locked()))
  设 loc 为 threading.local()
  设 loc.根 为 "/tmp/abc"
  设 loc.数 为 7
  设 loc.根 为 "/tmp/def"
  打印("loc_root=" + 转字符串(loc.根))
  打印("loc_num=" + 转字符串(loc.数))
  设 t 为 threading.Thread(空, 干活, 空, ["__OUT__"])
  设 t.daemon 为 真
  t.start()
  t.join()
  打印("alive_after=" + 转字符串(t.is_alive()))
  打印("thread_file=" + 读取文件("__OUT__"))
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


def _native_run(src_text, timeout=180):
    helper = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "_t6b_native_helper.py")
    env = dict(os.environ)
    try:
        with tempfile.TemporaryDirectory(prefix="_t1032_native_") as d:
            src = os.path.join(d, "main.light")
            with open(src, "w", encoding="utf-8", newline="\n") as f:
                f.write(src_text)
            exe = os.path.join(d, "main")
            proc = subprocess.run(
                [sys.executable, helper, src, exe],
                capture_output=True, timeout=timeout + 60, env=env, cwd=_ROOT,
            )
    except subprocess.TimeoutExpired:
        raise AssertionError("原生腿编译/运行超时（>%ss）" % timeout)
    if proc.returncode != 0:
        raise AssertionError(
            "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (proc.returncode,
               proc.stdout.decode("utf-8", "replace"),
               proc.stderr.decode("utf-8", "replace")[:3000]))
    return proc.stdout.decode("utf-8", "replace")


def _src_run(src_text, timeout=120):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    with tempfile.TemporaryDirectory(prefix="_t1032_src_") as d:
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


def test_light_is_pure_non_shell():
    with open(FACADE_LIGHT, encoding="utf-8") as f:
        text = f.read()
    assert "\r\n" not in text, "stdlib/threading.light 必须保持 LF"
    assert "纯光明实现" in text
    code_lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code_lines.append(raw)
    code = "\n".join(code_lines)
    assert re.search(r"^类\s+Lock\s*:", code, re.M), "缺少 Lock 类实现"
    assert re.search(r"^类\s+Thread\s*:", code, re.M), "缺少 Thread 类实现"
    assert re.search(r"^类\s+local\s*:", code, re.M), "缺少 local 类实现"
    assert re.search(r"^导出\s+.*Lock", code, re.M), "导出面缺 Lock"
    assert re.search(r"^导出\s+.*Thread", code, re.M), "导出面缺 Thread"
    assert re.search(r"^导出\s+.*\blocal\b", code, re.M), "导出面缺 local"
    assert not re.search(r"^\s*(导入|从)\s+", code, re.M), \
        "纯光明门面不得导入 Python 模块或其它 stdlib"
    assert "文件监控线程(" in code and "等待线程(" in code, \
        "Thread 应委托原生线程内建（文件监控线程/等待线程）"


def test_lock_local_thread_two_legs_match():
    native_out = os.path.join(tempfile.gettempdir(),
                              "t1032_native_%d.txt" % os.getpid())
    src_out = os.path.join(tempfile.gettempdir(),
                           "t1032_src_%d.txt" % os.getpid())
    for path in (native_out, src_out):
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        native = _kv(_native_run(PROBE.replace("__OUT__", native_out.replace("\\", "/"))))
        src = _kv(_src_run(PROBE.replace("__OUT__", src_out.replace("\\", "/"))))
    finally:
        for path in (native_out, src_out):
            try:
                os.remove(path)
            except OSError:
                pass

    keys = (
        "before", "acq", "locked", "trybusy", "trytimeout", "after",
        "in_locked", "out_locked", "loc_root", "loc_num",
        "alive_after", "thread_file",
    )
    for key in keys:
        assert key in native, "原生腿缺输出项 %s：%s" % (key, native)
        assert key in src, "src 腿缺输出项 %s：%s" % (key, src)
        assert native[key] == src[key], \
            "两腿分歧 %s：native=%s src=%s" % (key, native[key], src[key])

    assert native["before"] == "False"
    assert native["acq"] == "True"
    assert native["locked"] == "True"
    assert native["trybusy"] == "False", "已持有锁时非阻塞 acquire 应返回假"
    assert native["trytimeout"] == "False", "已持有锁时带超时 acquire 应超时返回假"
    assert native["after"] == "False"
    assert native["in_locked"] == "True", "使用锁进入临界区时 locked 应为真"
    assert native["out_locked"] == "False", "退出上下文后锁应已释放"
    assert native["loc_root"] == "/tmp/def", "local 属性应可写入并更新"
    assert native["loc_num"] == "7"
    assert native["alive_after"] == "False", "join 后线程不应存活"
    assert native["thread_file"] == "thread-ok", "Thread 目标应在子线程中执行并传参"
