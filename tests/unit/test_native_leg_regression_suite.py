# -*- coding: utf-8 -*-
"""原生腿回归集（T-1328）——近一周编译器/内建修复的统一最小复现入口。

定位
----
把 2026-12-18~25 期间在 light 仓修掉的编译器/运行时/内建缺陷，收敛为一份
「可独立整跑」的原生腿回归套件：每个修复一条最小复现，真走
`compile_light_typed` 编译成可执行文件并在本机真实运行，断言输出/退出码/不挂起。

约定
----
* 复用仓内既有 `_t6a_native_helper.py`（--compile-only）做编译，运行由本文件
  直接拉起产物（便于注入 stdin、设置短超时，挂起即红）。
* 本机无 clang 时按仓内惯例 `require_clang()` → pytest.skip（不 error）。
* 不读源码字符串冒充真跑；所有断言都来自「修复前会失败 / 修复后通过」的语义。
* 对应修复卡、既有测试与缺口说明见 `docs/原生腿回归集.md`。

单独运行：
    python -m pytest -q tests/unit/test_native_leg_regression_suite.py
"""
from __future__ import annotations

import os
import socket as py_socket
import subprocess
import sys
from pathlib import Path

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests._native_helpers import require_clang  # noqa: E402

_HELPER = os.path.join(_HERE, "_t6a_native_helper.py")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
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


def _lines(raw) -> list:
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    return [ln for ln in text.split("\n") if ln != ""]


def _kv(lines) -> dict:
    out = {}
    for ln in lines:
        if "=" in ln:
            k, v = ln.split("=", 1)
            out[k] = v
    return out


def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


_EXE_SUFFIX = ".exe" if os.name == "nt" else ""


def _native_compile(tmp_path: Path, name: str, text: str, timeout: int = 300) -> Path:
    """编译成原生可执行文件并返回路径；缺 clang 时 skip，编译失败直接红。"""
    require_clang()
    src = _write(tmp_path, name + ".light", text)
    exe = tmp_path / (name + "_bin" + _EXE_SUFFIX)
    try:
        proc = subprocess.run(
            [sys.executable, _HELPER, str(src), str(exe), "--compile-only"],
            capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("原生编译超时（%ss）：%s" % (timeout, name))
    assert proc.returncode == 0 and exe.exists(), (
        "原生编译失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode,
           proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    return exe


def _run_exe(exe: Path, stdin_bytes: bytes = b"", timeout: int = 60, env=None):
    try:
        return subprocess.run(
            [str(exe)], input=stdin_bytes, capture_output=True,
            timeout=timeout, env=env if env is not None else _env(), cwd=_ROOT,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("原生程序运行超时（%ss，疑似挂起）：%s" % (timeout, exe.name))


def _run_light(tmp_path: Path, name: str, text: str, stdin_bytes: bytes = b"",
               timeout: int = 60, env=None):
    exe = _native_compile(tmp_path, name, text)
    return _run_exe(exe, stdin_bytes=stdin_bytes, timeout=timeout, env=env)


def _ok_lines(tmp_path: Path, name: str, text: str, stdin_bytes: bytes = b"",
              timeout: int = 60) -> list:
    proc = _run_light(tmp_path, name, text, stdin_bytes=stdin_bytes, timeout=timeout)
    assert proc.returncode == 0, (
        "%s 运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (name, proc.returncode,
           proc.stdout.decode("utf-8", "replace")[:2000],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    return _lines(proc.stdout.decode("utf-8", "replace"))


# ============================================================================
# T-1035：文件句柄 readline 到 EOF 返回空串（修复前死循环/挂起）
# ============================================================================

def test_t1035_readline_eof_loop_terminates(tmp_path):
    p = (tmp_path / "loop.txt").as_posix()
    src = '''段落 主:
  设 路径 为 "%s"
  设 写句柄 为 open(路径, "w", encoding="utf-8")
  写句柄.write("一\\n二\\n三")
  写句柄.close()
  设 读句柄 为 open(路径, "r", encoding="utf-8")
  设 行 为 读句柄.readline()
  设 计数 为 0
  当 行 != "":
    设 内容 为 行.rstrip("\\r\\n")
    输出("ROW=" 加上 内容)
    设 计数 为 计数 + 1
    设 行 为 读句柄.readline()
  输出("END_COUNT=" 加上 转字符串(计数))
  读句柄.close()
''' % p
    out = _ok_lines(tmp_path, "t1035_loop", src, timeout=30)
    assert out == ["ROW=一", "ROW=二", "ROW=三", "END_COUNT=3"], out


# ============================================================================
# T-1036：类方法形参写回 / 空值比较 / dict REF 解引用 / keys / re / 切片
# ============================================================================

_T1036_PROBE = r'''从 re 导入 re_搜索

类 累加器:
  设 计数 等于 0

  段落 构造():
    设 己.计数 为 0

  段落 记到(列表参数):
    列表参数.追加(1)
    设 己.计数 为 己.计数 + 1

  段落 内层(列表参数):
    己.记到(列表参数)

  段落 外层(列表参数):
    己.内层(列表参数)

段落 主:
  设 空值 为 空
  如果 空值 == 空:
    输出("NULL_EQ_NULL=T")
  否则:
    输出("NULL_EQ_NULL=F")
  如果 空值 != 空:
    输出("NULL_NE_NULL=T")
  否则:
    输出("NULL_NE_NULL=F")
  如果 "" == 空:
    输出("EMPTYSTR_EQ_NULL=T")
  否则:
    输出("EMPTYSTR_EQ_NULL=F")
  如果 非 (1 == 2):
    输出("NOT_CMP=T")
  否则:
    输出("NOT_CMP=F")
  设 字典 为 ["a": "x", "n": 1]
  如果 字典["a"] == "x":
    输出("DICT_STR_EQ=T")
  否则:
    输出("DICT_STR_EQ=F")
  如果 字典获取(字典, "缺失") == 空:
    输出("DICT_MISS_EQ_NULL=T")
  否则:
    输出("DICT_MISS_EQ_NULL=F")
  如果 长(字典.keys()) == 2:
    输出("DICT_KEYS_LEN=T")
  否则:
    输出("DICT_KEYS_LEN=F")
  如果 列表包含(字典.keys(), "a"):
    输出("DICT_KEYS_HAS=T")
  否则:
    输出("DICT_KEYS_HAS=F")
  设 引用包 为 ["$ref": "#/$defs/pos"]
  输出("REF_SLICE=[" 加上 引用包["$ref"][8:] 加上 "]")
  如果 引用包["$ref"].开头("#/$defs/"):
    输出("REF_STARTS=T")
  否则:
    输出("REF_STARTS=F")
  如果 [1, 2] == [1, 2]:
    输出("LIST_EQ=T")
  否则:
    输出("LIST_EQ=F")
  如果 ["a": 1] == ["a": 1]:
    输出("DICT_EQ=T")
  否则:
    输出("DICT_EQ=F")
  设 无匹配 为 re_搜索("[0-9]+", "abcdef")
  如果 无匹配 == 空:
    输出("RE_NOMATCH_EQ_NULL=T")
  否则:
    输出("RE_NOMATCH_EQ_NULL=F")
  设 有匹配 为 re_搜索("[0-9]+", "ab123")
  如果 有匹配 == "123":
    输出("RE_MATCH_VAL=T")
  否则:
    输出("RE_MATCH_VAL=F")
  如果 有匹配 == 空:
    输出("RE_MATCH_EQ_NULL=T")
  否则:
    输出("RE_MATCH_EQ_NULL=F")
  设 累 为 累加器()
  设 项 为 []
  累.记到(项)
  输出("METHOD_DIRECT_LEN=" 加上 转字符串(长(项)))
  累.外层(项)
  输出("METHOD_NESTED_LEN=" 加上 转字符串(长(项)))
  输出("METHOD_COUNT=" 加上 转字符串(累.计数))
'''


def test_t1036_null_compare_dict_ref_and_class_writeback(tmp_path):
    out = _ok_lines(tmp_path, "t1036", _T1036_PROBE)
    assert out == [
        "NULL_EQ_NULL=T", "NULL_NE_NULL=F", "EMPTYSTR_EQ_NULL=F", "NOT_CMP=T",
        "DICT_STR_EQ=T", "DICT_MISS_EQ_NULL=T", "DICT_KEYS_LEN=T", "DICT_KEYS_HAS=T",
        "REF_SLICE=[pos]", "REF_STARTS=T", "LIST_EQ=T", "DICT_EQ=T",
        "RE_NOMATCH_EQ_NULL=T", "RE_MATCH_VAL=T", "RE_MATCH_EQ_NULL=F",
        "METHOD_DIRECT_LEN=1", "METHOD_NESTED_LEN=2", "METHOD_COUNT=2",
    ], out


# ============================================================================
# T-1055：类构造关键字实参按形参名绑定（换序/混合/模块类调用）
# ============================================================================

_T1055_PROBE = '''类 点:
  构造(a, b, c = 9):
    如果 是空(c):
      设 c 为 9
    设 己.a 为 a
    设 己.b 为 b
    设 己.c 为 c

段落 配对(n, m):
  返回 转字符串(n) + "-" + 转字符串(m)

段落 主:
  设 p1 为 点(b = 2, a = 1)
  打印("R1=" + 转字符串(p1.a) + "," + 转字符串(p1.b) + "," + 转字符串(p1.c))
  设 p2 为 点(1, c = 3, b = 2)
  打印("R2=" + 转字符串(p2.a) + "," + 转字符串(p2.b) + "," + 转字符串(p2.c))
  设 p3 为 点(c = 7, b = 5, a = 4)
  打印("R3=" + 转字符串(p3.a) + "," + 转字符串(p3.b) + "," + 转字符串(p3.c))
  打印("SEG=" + 配对(m = "M", n = "N"))

主()
'''


def test_t1055_class_ctor_kwargs_by_name(tmp_path):
    out = _ok_lines(tmp_path, "t1055", _T1055_PROBE)
    assert out == ["R1=1,2,9", "R2=1,2,3", "R3=4,5,7", "SEG=N-M"], out


# ============================================================================
# T-1056 / T-1064 / T-1054：subprocess 真流式管道 + 启动失败语义
# ============================================================================

_T1056_INTERACTIVE = '''导入 subprocess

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

_T1056_ENV_CWD = '''导入 subprocess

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

_T1064_MISSING_CMD = '''导入 subprocess

段落 主():
  设 p 为 subprocess.Popen(["/nonexistent/__no_such_t1328__"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
  打印("pid_positive=" + 转字符串(p.pid > 0))
  设 码 为 p.wait()
  打印("wait_nonzero=" + 转字符串(码 != 0))
  打印("wait_code=" + 转字符串(码))
主()
'''


def test_t1056_subprocess_streaming_pipe_live(tmp_path):
    py = sys.executable.replace("\\", "/")
    out = _kv(_ok_lines(tmp_path, "t1056_interactive",
                        _T1056_INTERACTIVE.replace("__PY__", py)))
    assert int(out.get("pid", "0")) > 0, out
    assert out.get("written") == "6,5", out
    assert out.get("live") == "ALPHA,BETA", out
    assert out.get("rc") == "0", out


def test_t1056_subprocess_env_cwd_and_exit_code(tmp_path):
    py = sys.executable.replace("\\", "/")
    d = tmp_path.as_posix()
    src = _T1056_ENV_CWD.replace("__PY__", py).replace("__DIR__", d)
    out = _kv(_ok_lines(tmp_path, "t1056_env", src))
    assert out.get("env") == "OK", out
    assert out.get("cwd_ok") in ("True", "真"), out
    assert out.get("rc") == "5", out


@pytest.mark.skipif(os.name == "nt", reason="POSIX 腿语义：fork/exec 失败返回 pid>0 + wait 码 127；Windows spawn 语义不同（见文档缺口）")
def test_t1064_spawn_failure_returns_proc_not_hang(tmp_path):
    """T-1064 共享语义（POSIX 腿）：不存在的命令 spawn 后 wait 快速返回非零(127)，
    不挂起；Windows 专属部分（CREATE_UNICODE_ENVIRONMENT / stdin writable）见文档缺口。"""
    out = _kv(_ok_lines(tmp_path, "t1064_missing", _T1064_MISSING_CMD, timeout=20))
    assert out.get("pid_positive") in ("True", "真"), out
    assert out.get("wait_nonzero") in ("True", "真"), out
    assert out.get("wait_code") == "127", out


# ============================================================================
# T-1057：截取到末尾（无显式导入的原生内建）
# ============================================================================

_T1057_PROBE = '''段落 主:
  输出("S01=" 加上 截取到末尾("abcdef", 0))
  输出("S02=" 加上 截取到末尾("abcdef", 2))
  输出("S03=" 加上 截取到末尾("abcdef", 6))
  输出("S04=" 加上 截取到末尾("abcdef", 7))
  输出("S06=" 加上 截取到末尾("abcdef", -1))
  输出("S07=" 加上 截取到末尾("abcdef", -3))
  输出("S08=" 加上 截取到末尾("abcdef", -6))
  输出("S10=" 加上 截取到末尾("中文abc", 0))
  输出("S11=" 加上 截取到末尾("中文abc", 1))
  输出("S12=" 加上 截取到末尾("中文abc", 2))
  输出("S15=" 加上 截取到末尾("中文abc", -3))
  输出("S17=" 加上 截取到末尾("", 0))
  输出("S20=" 加上 截取("abcdef", 1, 4))
  设 s 为 最后索引("中文/路径.tar.gz", "/")
  输出("S22=" 加上 截取到末尾("中文/路径.tar.gz", s + 1))
  返回 0
'''


def test_t1057_builtin_slice_to_end(tmp_path):
    out = _ok_lines(tmp_path, "t1057", _T1057_PROBE)
    assert out == [
        "S01=abcdef", "S02=cdef", "S03=", "S04=", "S06=f", "S07=def", "S08=abcdef",
        "S10=中文abc", "S11=文abc", "S12=abc", "S15=abc", "S17=", "S20=bcd",
        "S22=路径.tar.gz",
    ], out


# ============================================================================
# T-1072：取可选（dict/list/对象/类型不符/默认值语义）
# ============================================================================

_T1072_PROBE = '''类 盒子:
  构造:
    设 己.名 为 "甲"
    设 己.数 为 0
    设 己.旗 为 假

段落 描述(值):
  如果 是空(值):
    返回 "空"
  如果 是布尔(值):
    如果 值:
      返回 "真"
    否则:
      返回 "假"
  如果 是字典(值):
    返回 "字典"
  如果 是列表(值):
    返回 "列表:" 加上 转文本(长(值))
  返回 转文本(值)

段落 主:
  设 配置 为 {"a": 1, "中文键": "值", "假值": 假, "零": 0, "空值": 空, "列表": [1, 2], "嵌套": {"b": "深层"}}
  设 盒 为 新建 盒子()
  设 整数表 为 {0: "零键", 7: "七"}
  输出("01=" 加上 描述(取可选(配置, "a")))
  输出("02=" 加上 描述(取可选(配置, "中文键")))
  输出("03=" 加上 描述(取可选(配置, "缺失")))
  输出("04=" 加上 描述(取可选(配置, "缺失", "默认")))
  输出("05=" 加上 描述(取可选(配置, "假值", "默认")))
  输出("06=" 加上 描述(取可选(配置, "零", 9)))
  输出("07=" 加上 描述(取可选(配置, "空值", "默认")))
  输出("08=" 加上 描述(取可选(配置, "列表", "默认")))
  输出("10=" 加上 描述(取可选(取可选(配置, "嵌套"), "b", "x")))
  输出("11=" 加上 描述(取可选(取可选(配置, "缺失"), "b", "x")))
  输出("12=" 加上 描述(取可选(整数表, 0)))
  输出("13=" 加上 描述(取可选(整数表, 7)))
  输出("14=" 加上 描述(取可选(整数表, 5, "无")))
  输出("15=" 加上 描述(取可选(配置, 0, "类型不符")))
  输出("17=" 加上 描述(取可选(整数表, "0", "类型不符")))
  输出("18=" 加上 描述(取可选(盒, "名", "默认")))
  输出("19=" 加上 描述(取可选(盒, "数", 9)))
  输出("20=" 加上 描述(取可选(盒, "旗", "默认")))
  输出("21=" 加上 描述(取可选(盒, "没有", "默认")))
  输出("23=" 加上 描述(取可选([1, 2], 0, "默认")))
  输出("28=" 加上 描述(取可选(配置, "空值", "默认")))
  输出("29=" 加上 描述(取可选({}, "x", 假)))
  输出("31=" 加上 描述(取可选(配置, "零")))
  输出("32=" 加上 描述(取可选(盒, "旗")))
'''


def test_t1072_builtin_take_optional(tmp_path):
    out = _ok_lines(tmp_path, "t1072", _T1072_PROBE)
    assert out == [
        "01=1", "02=值", "03=空", "04=默认", "05=假", "06=0", "07=空", "08=列表:2",
        "10=深层", "11=x", "12=零键", "13=七", "14=无", "15=类型不符", "17=类型不符",
        "18=甲", "19=0", "20=假", "21=默认", "23=默认", "28=空", "29=假", "31=0", "32=假",
    ], out


# ============================================================================
# T-1082：深拷贝 / 主目录 / 删目录树 / 句柄状态 / 排序列表 五件套
# ============================================================================

def test_t1082_builtins_batch(tmp_path):
    stat_file = tmp_path / "fstat.bin"
    stat_file.write_bytes(b"ABCDEFGH")
    stat_p = stat_file.as_posix()
    rmtree_target = tmp_path / "rmtree_target"
    (rmtree_target / "sub" / "deep").mkdir(parents=True)
    for rel in ("a.txt", "sub/b.txt", "sub/deep/c.txt"):
        (rmtree_target / rel).write_text("x", encoding="utf-8")
    rm_p = rmtree_target.as_posix()
    src = '''段落 名字键(x):
  返回 x["名"]

段落 主:
  设 原 为 {"a": {"b": [1, 2, {"d": 3}]}, "s": "文", "n": 7}
  设 副 为 深拷贝(原)
  副["a"]["b"][0] 为 99
  副["a"]["b"][2]["d"] 为 77
  输出("OB=" 加上 转文本(原["a"]["b"][0]))
  输出("OD=" 加上 转文本(原["a"]["b"][2]["d"]))
  输出("CB=" 加上 转文本(副["a"]["b"][0]))
  输出("CD=" 加上 转文本(副["a"]["b"][2]["d"]))
  设 数 为 [3, 1, 2]
  设 表 为 [{"名":"乙"}, {"名":"甲"}, {"名":"丙"}]
  设 n 为 排序列表(数)
  设 r 为 排序列表(数, 真)
  设 k 为 排序列表(表, 假, 名字键)
  设 kr 为 排序列表(表, 真, 名字键)
  输出("N=" 加上 转文本(n[0]) 加上 转文本(n[1]) 加上 转文本(n[2]))
  输出("R=" 加上 转文本(r[0]) 加上 转文本(r[1]) 加上 转文本(r[2]))
  输出("K=" 加上 转文本(k[0]["名"]) 加上 转文本(k[1]["名"]) 加上 转文本(k[2]["名"]))
  输出("KR=" 加上 转文本(kr[0]["名"]) 加上 转文本(kr[1]["名"]) 加上 转文本(kr[2]["名"]))
  输出("ORIGN0=" 加上 转文本(数[0]))
  输出("EMPTY=" 加上 转文本(长(排序列表([]))))
  尝试:
    设 bad 为 排序列表([3, "a"])
    输出("MIX=no-throw")
  捕获 错误:
    输出("MIX=throw")
  结束。
  设 h 为 主目录()
  输出("HOME_NONEMPTY=" 加上 转文本(是空(h) == 假))
  设 fh 为 打开文件("%(stat)s", "rb")
  设 st 为 句柄状态(fh)
  输出("SZ=" 加上 转文本(st["st_size"]))
  输出("BADSTAT=" 加上 转文本(是空(句柄状态(-999))))
  输出("RM_BEFORE=" 加上 转文本(文件存在("%(rm)s")))
  删目录树("%(rm)s")
  输出("RM_AFTER=" 加上 转文本(文件存在("%(rm)s")))
''' % {"stat": stat_p, "rm": rm_p}
    out = _ok_lines(tmp_path, "t1082", src)
    assert out == [
        "OB=1", "OD=3", "CB=99", "CD=77",
        "N=123", "R=321", "K=丙乙甲", "KR=甲乙丙", "ORIGN0=3", "EMPTY=0", "MIX=throw",
        "HOME_NONEMPTY=真", "SZ=8", "BADSTAT=真", "RM_BEFORE=真", "RM_AFTER=假",
    ], out
    assert not rmtree_target.exists()


# ============================================================================
# T-1093：嵌套段继承所属模块 + 8 个打开标志常量
# ============================================================================

_T1093_PROBE = '''段落 解析技能文件(文本):
  返回 "解析:" 加上 文本

段落 收集目录技能(名):
  段落 执行():
    返回 解析技能文件(名)
  返回 执行()

段落 造资源请求(名):
  返回 "req:" 加上 名

段落 绑定资源调用(名):
  设 造请求值 为 造资源请求
  段落 调用函数():
    返回 造请求值(名) 加上 "|" 加上 造资源请求("直呼")
  返回 调用函数

段落 主:
  输出("A=" 加上 收集目录技能("条目"))
  设 f 为 绑定资源调用("r")
  输出("D=" 加上 f())
  输出("rd=" 加上 转字符串(只读()))
  输出("wr=" 加上 转字符串(只写()))
  输出("cr=" 加上 转字符串(_light_builtin.新建()))
  输出("tr=" 加上 转字符串(截断()))
  输出("ap=" 加上 转字符串(追加()))
  输出("ex=" 加上 转字符串(独占()))
  输出("bin=" 加上 转字符串(二进制()))
  输出("nf=" 加上 转字符串(不跟随符号链接()))
'''


def test_t1093_nested_segment_and_open_flags(tmp_path):
    out = _kv(_ok_lines(tmp_path, "t1093", _T1093_PROBE))
    assert out.get("A") == "解析:条目", out
    assert out.get("D") == "req:r|req:直呼", out
    assert int(out["rd"]) == os.O_RDONLY
    assert int(out["wr"]) == os.O_WRONLY
    assert int(out["cr"]) == getattr(os, "O_CREAT", 512)
    assert int(out["tr"]) == getattr(os, "O_TRUNC", 1024)
    assert int(out["ap"]) == os.O_APPEND
    assert int(out["ex"]) == getattr(os, "O_EXCL", 2048)
    assert int(out["bin"]) == getattr(os, "O_BINARY", 0)
    # T-1331：Windows CRT 无 O_NOFOLLOW，原生腿「不跟随符号链接」按 0（不支持→无标志）；
    # POSIX 腿必须等于平台 os.O_NOFOLLOW（Linux 256 / macOS 256）。
    expect_nf = os.O_NOFOLLOW if hasattr(os, "O_NOFOLLOW") else 0
    assert int(out["nf"]) == expect_nf


# ============================================================================
# T-1102：低级打开族 builtin + 全局变量持函数值调用
# ============================================================================

_T1102_LOWLEVEL = '''段落 主:
  设 路径 为 "__PATH__"
  设 标志 为 只写() + _light_builtin.新建() + 截断() + 二进制()
  设 fd 为 低级打开(路径, 标志, 384)
  输出("fdok=" 加上 转字符串(fd >= 0))
  设 数据 为 b"AB\\nCD\\x1aEF"
  设 写数 为 低级写(fd, 数据)
  输出("wrote=" 加上 转字符串(写数))
  低级关闭(fd)
  设 重关 为 0
  尝试:
    低级关闭(fd)
  捕获 错误:
    重关 = 重关 + 1
  输出("reclose=" 加上 转字符串(重关))
  设 rfd 为 低级打开(路径, 只读() + 二进制(), 384)
  设 读回 为 低级读(rfd, 64)
  输出("rlen=" 加上 转字符串(长度(读回)))
  输出("eq=" 加上 转字符串(读回 == 数据))
  输出("eof=" 加上 转字符串(长度(低级读(rfd, 64))))
  低级关闭(rfd)
  设 捕获数 为 0
  尝试:
    设 bad 为 低级打开("__MISSING__", 只读(), 384)
  捕获 错误:
    捕获数 = 捕获数 + 1
  输出("openerr=" 加上 转字符串(捕获数))
'''

_T1102_GLOBAL = '''设 f 为 空
设 非函数 为 空

段落 甲(x):
  返回 "甲:" 加上 x

段落 乙(x):
  返回 "乙:" 加上 x

段落 设置(值):
  全局 f
  设 f 为 值
  返回 真

段落 调用器(x):
  全局 f
  如果 f != 空:
    返回 f(x)
  返回 "空"

段落 清空():
  全局 f
  设 f 为 空
  返回 真

段落 试调非函数():
  全局 非函数
  尝试:
    返回 非函数("x")
  捕获 错误:
    返回 "抛错"
  返回 "没抛"

段落 主:
  输出("空=" 加上 调用器("q"))
  设置(甲)
  输出("一=" 加上 调用器("a"))
  设置(乙)
  输出("二=" 加上 调用器("b"))
  设 局部 为 甲
  输出("局=" 加上 局部("z"))
  局部 为 乙
  输出("局2=" 加上 局部("z"))
  清空()
  输出("再空=" 加上 调用器("c"))
  输出("非函=" 加上 试调非函数())
'''


def test_t1102_lowlevel_open_family(tmp_path):
    path_p = (tmp_path / "low.bin").as_posix()
    missing_p = (tmp_path / "__no_such_dir_t1328__" / "x.bin").as_posix()
    src = _T1102_LOWLEVEL.replace("__PATH__", path_p).replace("__MISSING__", missing_p)
    out = _ok_lines(tmp_path, "t1102_low", src)
    assert out == [
        "fdok=真", "wrote=8", "reclose=1", "rlen=8", "eq=真", "eof=0", "openerr=1",
    ], out
    assert (tmp_path / "low.bin").read_bytes() == b"AB\nCD\x1aEF"


def test_t1102_global_function_value_call(tmp_path):
    out = _ok_lines(tmp_path, "t1102_global", _T1102_GLOBAL)
    assert out == [
        "空=空", "一=甲:a", "二=乙:b", "局=甲:z", "局2=乙:z", "再空=空", "非函=抛错",
    ], out


# ============================================================================
# T-1105：原子替换语义（覆盖已有目标、失败不破坏目标、中文路径）
# ============================================================================

def test_t1105_atomic_replace(tmp_path):
    d = tmp_path / "atomic"
    d.mkdir()
    cn = d / "中文 目录"
    cn.mkdir()
    (d / "源一.txt").write_text("新内容-甲", encoding="utf-8", newline="\n")
    (d / "源二.txt").write_text("新内容-乙\n", encoding="utf-8", newline="\n")
    (d / "目标二.txt").write_text("旧内容-应被原子覆盖", encoding="utf-8", newline="\n")
    (cn / "源 三.txt").write_text("新内容-丙", encoding="utf-8", newline="\n")
    (cn / "目标 三.txt").write_text("旧的丙", encoding="utf-8", newline="\n")
    (d / "源四.txt").write_text("不该被移动", encoding="utf-8", newline="\n")
    (d / "源目录").mkdir()
    (d / "被目录覆盖.txt").write_text("占位", encoding="utf-8", newline="\n")
    src = '''段落 主:
  原子替换("%(src1)s", "%(dst1)s")
  输出("ABSENT_OK")
  原子替换("%(src2)s", "%(dst2)s")
  输出("OVERWRITE_OK")
  原子替换("%(src3)s", "%(dst3)s")
  输出("CNSPACE_OK")
  设 缺源 为 0
  尝试:
    原子替换("%(missing_src)s", "%(dst_x)s")
  捕获 错误:
    缺源 = 缺源 + 1
  输出("MISSSRC=" 加上 转字符串(缺源))
  设 缺父 为 0
  尝试:
    原子替换("%(src4)s", "%(bad_parent)s")
  捕获 错误:
    缺父 = 缺父 + 1
  输出("MISSPARENT=" 加上 转字符串(缺父))
  设 目录源 为 0
  尝试:
    原子替换("%(srcdir)s", "%(dstdir)s")
  捕获 错误:
    目录源 = 目录源 + 1
  输出("DIRSRC=" 加上 转字符串(目录源))
''' % {
        "src1": (d / "源一.txt").as_posix(), "dst1": (d / "目标一 新.txt").as_posix(),
        "src2": (d / "源二.txt").as_posix(), "dst2": (d / "目标二.txt").as_posix(),
        "src3": (cn / "源 三.txt").as_posix(), "dst3": (cn / "目标 三.txt").as_posix(),
        "missing_src": (d / "缺源.txt").as_posix(), "dst_x": (d / "缺源目标.txt").as_posix(),
        "src4": (d / "源四.txt").as_posix(),
        "bad_parent": (d / "缺父目录").as_posix() + "/目标.txt",
        "srcdir": (d / "源目录").as_posix(), "dstdir": (d / "被目录覆盖.txt").as_posix(),
    }
    out = _ok_lines(tmp_path, "t1105", src)
    assert out == [
        "ABSENT_OK", "OVERWRITE_OK", "CNSPACE_OK",
        "MISSSRC=1", "MISSPARENT=1", "DIRSRC=1",
    ], out
    assert not (d / "源一.txt").exists()
    assert (d / "目标一 新.txt").read_text(encoding="utf-8") == "新内容-甲"
    assert (d / "目标二.txt").read_text(encoding="utf-8") == "新内容-乙\n"
    assert (cn / "目标 三.txt").read_text(encoding="utf-8") == "新内容-丙"
    assert not (d / "缺源目标.txt").exists()
    assert (d / "源四.txt").exists()
    assert not (d / "被目录覆盖.txt").read_text(encoding="utf-8").startswith("目录")


# ============================================================================
# T-1108：捕获块内 continue 缺终止 / 类内无前缀兄弟段落调用 / 路径存在
# ============================================================================

def test_t1108_continue_catch_sibling_and_path_exists(tmp_path):
    d = tmp_path / "t1108"
    d.mkdir()
    (d / "目录 一").mkdir()
    (d / "文件 一.txt").write_text("x", encoding="utf-8", newline="\n")
    broken = (d / "断链").as_posix()
    if os.name != "nt":
        os.symlink((d / "并不存在").as_posix(), broken)
    else:
        # T-1331：Windows 普通权限建不了符号链接；探针照样会打印 P_B 行，此前靠
        # broken="" 让 expect 少一项 → 实际多出 `P_B=假` 永远对不上。改为指向不存在
        # 路径：仍验证「路径存在(不存在)=假」，与 expect 的 P_B=假 对齐。
        broken = (d / "不存在").as_posix()
    src = '''段落 主:
  设 计 为 0
  尝试:
    抛出 错误("x")
  捕获 错误:
    跳过。
  结束。
  尝试:
    抛出 错误("y")
  捕获 错误:
  结束。
  设 循环计 为 0
  设 表 为 [1, 2, 3]
  遍历 项 之 表:
    尝试:
      如果 项 == 2:
        抛出 错误("skip")
      循环计 = 循环计 + 10
    捕获 错误:
      跳过。
    结束。
  尝试:
    抛出 错误("z")
  捕获 错误:
    跳过。
  结束。
  设 后续 为 41
  打印("计=" + 转字符串(计))
  打印("循环计=" + 转字符串(循环计))
  打印("后续=" + 转字符串(后续 + 1))
  设 a 为 新建 甲()
  打印("B=" + 转字符串(a.丙(1)))
  打印("C=" + 转字符串(a.丁(2)))
  打印("D=" + 转字符串(a.戊(0, 4)))
  打印("P_F=" + 转字符串(路径存在("%(f)s")))
  打印("P_D=" + 转字符串(路径存在("%(dir)s")))
  打印("P_M=" + 转字符串(路径存在("%(miss)s")))
  打印("P_B=" + 转字符串(路径存在("%(broken)s")))
  打印("FX=" + 转字符串(文件存在("%(f)s")))
  打印("DX=" + 转字符串(目录存在("%(dir)s")))
''' % {"f": (d / "文件 一.txt").as_posix(), "dir": (d / "目录 一").as_posix(),
       "miss": (d / "不存在").as_posix(), "broken": broken}
    # 类定义拼在探针最前面
    cls = '''类 甲:
  段落 乙(x):
    返回 x + 1
  段落 丙(x):
    返回 乙(x)
  段落 丁(x):
    返回 己.乙(x)
  段落 戊(x, 次):
    设 和 为 0
    设 i 为 0
    当 i < 次:
      如果 i % 2 == 0:
        和 = 和 + 乙(i)
      否则:
        和 = 和 + 己.乙(i)
      i = i + 1
    返回 和

'''
    out = _ok_lines(tmp_path, "t1108", cls + src)
    expect = ["计=0", "循环计=20", "后续=42", "B=2", "C=3", "D=10",
              "P_F=真", "P_D=真", "P_M=假"]
    if broken:
        expect.append("P_B=假")
    expect += ["FX=真", "DX=真"]
    assert out == expect, out


# ============================================================================
# T-1113：是负零 / T-1118：rjust/ljust/center
# ============================================================================

_T1113_PROBE = '''段落 主:
  设 负一 为 -0.0
  设 负二 为 0.0 乘以 -1.0
  设 正零 为 0.0
  打印("N1=" + 转字符串(是负零(负一)))
  打印("N2=" + 转字符串(是负零(负二)))
  打印("N3=" + 转字符串(是负零(-0.0)))
  打印("Z1=" + 转字符串(是负零(正零)))
  打印("Z2=" + 转字符串(是负零(0)))
  打印("Z3=" + 转字符串(是负零(-0)))
  打印("Z4=" + 转字符串(是负零(-1.0)))
  打印("Z5=" + 转字符串(是负零(1.0)))
  打印("Z6=" + 转字符串(是负零("-0.00")))
  打印("Z7=" + 转字符串(是负零(空)))
  打印("D=" + 转字符串(是负零(负一) != 是负零(正零)))
  打印("F=" + 转字符串(-1.5))
'''


def test_t1113_is_negative_zero(tmp_path):
    out = _ok_lines(tmp_path, "t1113", _T1113_PROBE)
    assert out == [
        "N1=真", "N2=真", "N3=真",
        "Z1=假", "Z2=假", "Z3=假", "Z4=假", "Z5=假", "Z6=假", "Z7=假",
        "D=真", "F=-1.5",
    ], out


_T1118_PROBE = '''段落 对齐右(文本, 宽度, 填充符):
  返回 文本.rjust(宽度, 填充符)
段落 对齐左(文本, 宽度, 填充符):
  返回 文本.ljust(宽度, 填充符)
段落 对齐中(文本, 宽度, 填充符):
  返回 文本.center(宽度, 填充符)
段落 主:
  打印("R1=" + "7".rjust(3, "0"))
  打印("R2=" + 对齐右("x", 4, "-"))
  打印("R3=" + "ab".rjust(5))
  打印("R4=" + "abcdef".rjust(3, "."))
  打印("L1=" + "ab".ljust(5, "."))
  打印("L2=" + 对齐左("x", 4, "-"))
  打印("L3=" + "ab".ljust(5))
  打印("L4=" + "abcdef".ljust(3, "."))
  打印("C1=" + "ab".center(6, "-"))
  打印("C2=" + "7".center(3, "0"))
  打印("C3=" + 对齐中("ab", 4))
  打印("C4=" + "abcdef".center(3, "."))
'''


def test_t1118_string_align_methods(tmp_path):
    out = _ok_lines(tmp_path, "t1118", _T1118_PROBE)
    assert out == [
        "R1=007", "R2=---x", "R3=   ab", "R4=abcdef",
        "L1=ab...", "L2=x---", "L3=ab   ", "L4=abcdef",
        "C1=--ab--", "C2=070", "C3= ab ", "C4=abcdef",
    ], out


# ============================================================================
# T-1121：创建目录（嵌套绝对路径 + 中文目录名；POSIX 腿覆盖共享语义）
# ============================================================================

def test_t1121_makedirs_nested_utf8(tmp_path):
    target = tmp_path.as_posix() + "/a/b/中文作业"
    src = '''段落 主:
  打印("R1=" + 转字符串(创建目录("%(t)s")))
  打印("E1=" + 转字符串(目录存在("%(t)s")))
  打印("R2=" + 转字符串(创建目录("%(t)s")))
  打印("E2=" + 转字符串(目录存在("%(t)s")))
''' % {"t": target}
    out = _ok_lines(tmp_path, "t1121", src)
    assert out == ["R1=0", "E1=真", "R2=0", "E2=真"], out
    assert Path(target).is_dir()


# ============================================================================
# T-1122 重命名/复制文件 + T-1123 文本/冻结/复制目录/查找目录列表
# ============================================================================

def test_t1122_rename_and_copy_builtins(tmp_path):
    src = (tmp_path / "src.txt").as_posix()
    moved = (tmp_path / "moved.txt").as_posix()
    copied = (tmp_path / "copied.txt").as_posix()
    missing = (tmp_path / "missing.txt").as_posix()
    missing_dst = (tmp_path / "missing_dst.txt").as_posix()
    probe = '''段落 主:
  写入文件("%(src)s", "hello-rename-copy")
  设 r1 为 重命名("%(src)s", "%(moved)s")
  输出("R1=" 加上 转字符串(r1))
  输出("SRC=" 加上 转字符串(文件存在("%(src)s")))
  输出("MOVED=" 加上 转字符串(文件存在("%(moved)s")))
  设 r2 为 复制文件("%(moved)s", "%(copied)s")
  输出("R2=" 加上 转字符串(r2))
  输出("COPIED=" 加上 转字符串(文件存在("%(copied)s")))
  输出("CONTENT=" 加上 读取文件("%(copied)s"))
  设 r3 为 重命名("%(missing)s", "%(missing_dst)s")
  输出("R3=" 加上 转字符串(r3))
  设 r4 为 复制文件("%(missing)s", "%(missing_dst)s")
  输出("R4=" 加上 转字符串(r4))
''' % {"src": src, "moved": moved, "copied": copied,
       "missing": missing, "missing_dst": missing_dst}
    out = _ok_lines(tmp_path, "t1122", probe)
    kv = _kv(out)
    assert kv.get("R1") == "0" and kv.get("R2") == "0", out
    assert kv.get("CONTENT") == "hello-rename-copy", out
    assert kv.get("R3") not in (None, "0") and kv.get("R4") not in (None, "0"), out
    assert not Path(src).exists() and Path(moved).exists() and Path(copied).exists()
    assert Path(copied).read_text(encoding="utf-8") == "hello-rename-copy"


def test_t1123_text_freeze_and_dir_builtins(tmp_path):
    root_dir = tmp_path / "srcroot"
    sub = root_dir / "sub"
    sub.mkdir(parents=True)
    (root_dir / "a.txt").write_text("A", encoding="utf-8", newline="\n")
    (root_dir / "b.log").write_text("B", encoding="utf-8", newline="\n")
    (sub / "c.txt").write_text("C", encoding="utf-8", newline="\n")
    dst_dir = tmp_path / "dstroot"
    src_p = root_dir.as_posix()
    dst_p = dst_dir.as_posix()
    probe = '''段落 主:
  输出("T1=" 加上 文本(123))
  输出("T2=" 加上 文本(真))
  输出("T3=" 加上 文本("abc"))
  设 原 为 ["甲": ["乙": 1]]
  设 副 为 冻结(原)
  副["甲"]["乙"] = 2
  输出("FZ=" 加上 文本(原["甲"]["乙"]))
  设 r 为 复制目录("%(src)s", "%(dst)s")
  输出("COPY=" 加上 转字符串(r))
  输出("DST_A=" 加上 转字符串(读取文件("%(dst)s/a.txt")))
  输出("DST_SUB_C=" 加上 转字符串(读取文件("%(dst)s/sub/c.txt")))
  设 顶层 为 查找目录列表("%(src)s", "*.txt", 假)
  输出("TOP_LEN=" 加上 转字符串(列表长度(顶层)))
  设 递归 为 查找目录列表("%(src)s", "*.txt", 真)
  输出("REC_LEN=" 加上 转字符串(列表长度(递归)))
  设 全部 为 查找目录列表("%(src)s")
  输出("ALL_LEN=" 加上 转字符串(列表长度(全部)))
''' % {"src": src_p, "dst": dst_p}
    out = _kv(_ok_lines(tmp_path, "t1123", probe))
    assert out.get("T1") == "123", out
    assert out.get("T2") in ("真", "True"), out
    assert out.get("T3") == "abc", out
    assert out.get("FZ") == "1", out
    assert out.get("COPY") == "0", out
    assert out.get("DST_A") == "A", out
    assert out.get("DST_SUB_C") == "C", out
    assert out.get("TOP_LEN") == "1", out
    assert out.get("REC_LEN") == "2", out
    assert out.get("ALL_LEN") == "3", out


# ============================================================================
# T-1126：stderr 写入 + socket 对象/跨平台常量/模块 getattr
# ============================================================================

_T1126_PROBE = '''段落 取值(候选):
  如果 类型(候选) == 类型(取值):
    返回 候选()
  返回 候选
导入 socket
导入 sys
设 AF_INET 为 取值(getattr(socket, "AF_INET", 空))
设 AF_UNIX 为 取值(getattr(socket, "AF_UNIX", 空))
设 SOCK_STREAM 为 取值(getattr(socket, "SOCK_STREAM", 空))
设 SOCK_DGRAM 为 取值(getattr(socket, "SOCK_DGRAM", 空))
设 SOL_SOCKET 为 取值(getattr(socket, "SOL_SOCKET", 空))
设 SO_REUSEADDR 为 取值(getattr(socket, "SO_REUSEADDR", 空))
设 SO_RCVBUF 为 取值(getattr(socket, "SO_RCVBUF", 空))
设 SO_SNDBUF 为 取值(getattr(socket, "SO_SNDBUF", 空))
设 TCP_NODELAY 为 取值(getattr(socket, "TCP_NODELAY", 空))
设 IPPROTO_TCP 为 取值(getattr(socket, "IPPROTO_TCP", 空))
设 造套接字 为 getattr(socket, "socket")
设 造对 为 getattr(socket, "socketpair")
设 平台 为 转字符串(getattr(sys, "platform", ""))
段落 主:
  打印("PLAT=" + 平台)
  打印("AF_INET=" + 转字符串(AF_INET))
  打印("SOCK_STREAM=" + 转字符串(SOCK_STREAM))
  打印("SOL_SOCKET=" + 转字符串(SOL_SOCKET))
  打印("SO_REUSEADDR=" + 转字符串(SO_REUSEADDR))
  打印("TCP_NODELAY=" + 转字符串(TCP_NODELAY))
  设 s 为 造套接字(AF_INET, SOCK_STREAM)
  s.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
  打印("REUSE_OK=" + 转字符串(s.getsockopt(SOL_SOCKET, SO_REUSEADDR) > 0))
  s.settimeout(2.0)
  打印("TO_SET=" + 转字符串(s.gettimeout() == 2.0))
  s.bind(("127.0.0.1", 0))
  s.listen(1)
  设 地址 为 s.getsockname()
  设 c 为 造套接字(AF_INET, SOCK_STREAM)
  c.connect(地址)
  设 对 为 s.accept()
  设 srv 为 对[0]
  c.send("hi")
  打印("TCP=" + 转字符串(srv.recv(2)))
  设 u1 为 造套接字(AF_INET, SOCK_DGRAM)
  u1.bind(("127.0.0.1", 0))
  设 u2 为 造套接字(AF_INET, SOCK_DGRAM)
  u2.sendto("abc", u1.getsockname())
  设 rf 为 u1.recvfrom(10)
  打印("UDP=" + 转字符串(rf[0]))
  设 用族 为 AF_INET
  如果 平台 != "win32":
    设 用族 为 AF_UNIX
  设 p 为 造对(用族, SOCK_STREAM)
  设 p0 为 p[0]
  设 p1 为 p[1]
  p0.send("xy")
  打印("PAIR=" + 转字符串(p1.recv(2)))
  写入错误("ERR_T1126_中文")
'''


def test_t1126_stderr_and_socket_object(tmp_path):
    proc = _run_light(tmp_path, "t1126", _T1126_PROBE, timeout=30)
    assert proc.returncode == 0, (
        "rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:2000],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    out = _kv(_lines(proc.stdout.decode("utf-8", "replace")))
    assert out.get("PLAT") == ("win32" if os.name == "nt" else "posix"), out
    assert int(out["AF_INET"]) == py_socket.AF_INET, out
    assert int(out["SOCK_STREAM"]) == py_socket.SOCK_STREAM, out
    assert int(out["SOL_SOCKET"]) == py_socket.SOL_SOCKET, out
    assert int(out["SO_REUSEADDR"]) == py_socket.SO_REUSEADDR, out
    assert int(out["TCP_NODELAY"]) == py_socket.TCP_NODELAY, out
    assert out.get("REUSE_OK") in ("True", "真"), out
    assert out.get("TO_SET") in ("True", "真"), out
    assert out.get("TCP") in ("hi", "b'hi'"), out
    assert out.get("UDP") in ("abc", "b'abc'"), out
    assert out.get("PAIR") in ("xy", "b'xy'"), out
    assert "ERR_T1126_中文" in proc.stderr.decode("utf-8", "replace")


# ============================================================================
# T-1129：连接方法碰撞 / 路径内建 REF 解引用 / dict 取值+字符串连接+嵌套内建
# ============================================================================

_T1129_PROBE = '''类 连线:
  段落 连接(甲, 乙):
    打印("CLASS_CONN=" + 甲 + ":" + 乙)

段落 造连线():
  返回 新建 连线()

段落 取串(文本):
  返回 文本 + ""

段落 拼路径(基, 段):
  返回 连接路径(基, 段)

段落 主:
  设 连线对象 为 造连线()
  连线对象.连接("a", "b")
  打印("STR_JOIN=" + "x".连接("y"))
  设 当前 为 绝对路径(".")
  设 盒 为 ["值": "子目录"]
  设 嵌套盒 为 ["内": ["值": "深层"]]
  设 变 为 盒["值"]
  打印("CWD=" + 当前)
  打印("DIRECT=" + 连接路径(当前, 盒["值"]))
  打印("VAR=" + 连接路径(当前, 变))
  打印("NEST=" + 绝对路径(连接路径(当前, 盒["值"])))
  打印("NEST_LIT=" + 绝对路径(连接路径(当前, "嵌套")))
  打印("NEST_MULTI=" + 连接路径(连接路径(当前, "a"), "b"))
  打印("NEST_MULTI_ABS=" + 绝对路径(连接路径(连接路径(当前, "a"), "b")))
  打印("ABS_REF=" + 绝对路径(盒["值"]))
  打印("DEEP=" + 连接路径(当前, 嵌套盒["内"]["值"]))
  打印("USER_FUNC=" + 拼路径(当前, 盒["值"]))
  打印("USER_STR=" + 取串(盒["值"]))
  设 路径盒 为 ["路径": "/a/b/c.txt"]
  打印("DIRNAME=" + 目录名(路径盒["路径"]))
  打印("BASENAME=" + 文件名(路径盒["路径"]))
'''


def test_t1129_connect_collision_and_path_dict_ref(tmp_path):
    out = _kv(_ok_lines(tmp_path, "t1129", _T1129_PROBE))
    cwd = _ROOT.replace("\\", "/")
    assert out.get("CLASS_CONN") == "a:b", out
    assert out.get("STR_JOIN") == "xy", out
    assert out.get("CWD") == cwd, out
    assert out.get("DIRECT") == cwd + "/子目录", out
    assert out.get("VAR") == cwd + "/子目录", out
    assert out.get("NEST") == cwd + "/子目录", out
    assert out.get("NEST_LIT") == cwd + "/嵌套", out
    assert out.get("NEST_MULTI") == cwd + "/a/b", out
    assert out.get("NEST_MULTI_ABS") == cwd + "/a/b", out
    assert out.get("ABS_REF") == cwd + "/子目录", out
    assert out.get("DEEP") == cwd + "/深层", out
    assert out.get("USER_FUNC") == cwd + "/子目录", out
    assert out.get("USER_STR") == "子目录", out
    assert out.get("DIRNAME") == "/a/b", out
    assert out.get("BASENAME") == "/a/b/c.txt".split("/")[-1], out


# ============================================================================
# T-1242 / T-1115：文本别名 / 可调用形参遮蔽 / 写入输出 / 读取行 / 读取N字节
# ============================================================================

_T1242_PROBE = '''段落 取节(文本, 上下文):
  返回 文本(上下文)

段落 生成节(上下文):
  返回 "节:" 加上 转字符串(上下文)

段落 主:
  打印(文本(123))
  打印(文本("甲乙"))
  打印(转字符串(456))
  打印(取节(生成节, 42))
  打印(文本(7))
  写入输出("甲")
  写入输出("乙")
  打印("")
  设 行 为 读取行()
  打印("行=[" 加上 行 加上 "]")
  设 块 为 读取N字节(4)
  打印("块=[" 加上 块 加上 "]")
  设 余 为 读取N字节(100)
  打印("余=[" 加上 余 加上 "]")
'''


def test_t1242_text_alias_callable_param_and_stdin(tmp_path):
    stdin_bytes = "第一行\nabcdef".encode("utf-8")
    out = _ok_lines(tmp_path, "t1242", _T1242_PROBE, stdin_bytes=stdin_bytes)
    assert out == [
        "123", "甲乙", "456", "节:42", "7", "甲乙",
        "行=[第一行]", "块=[abcd]", "余=[ef]",
    ], out


# ============================================================================
# T-1243：LLVM14 / Apple clang14 opaque pointers 默认编译链（默认 clang 真编译运行）
# ============================================================================

def test_t1243_default_clang_native_compile(tmp_path):
    """不指定 LIGHT_CLANG/CC，走默认 clang（Apple clang 14 即 LLVM14 场景）。
    若 opaque-pointer 兼容标志回退，这一步会在 IR 编译阶段失败（红）。"""
    env = _env()
    for k in ("LIGHT_CLANG", "CC", "CLANG"):
        env.pop(k, None)
    src = '段落 主:\n  打印("T1243_OK")\n'
    proc = _run_light(tmp_path, "t1243", src, timeout=60, env=env)
    assert proc.returncode == 0, (
        "默认 clang 原生编译/运行失败 rc=%d\nSTDERR:\n%s"
        % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:3000])
    )
    assert _lines(proc.stdout.decode("utf-8", "replace")) == ["T1243_OK"]


# ============================================================================
# T-1279：尝试块内返回/跳出/继续清理 try 栈，反复 20 轮不泄漏
# ============================================================================

_T1279_PROBE = '''段落 返回在尝试里(值):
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
'''


def test_t1279_try_return_unwind_no_leak(tmp_path):
    out = _ok_lines(tmp_path, "t1279", _T1279_PROBE, timeout=30)
    assert out == ["OK"], out


# ============================================================================
# 附加：T-1034 os.replace / getpid（os 门面原生语义）
# ============================================================================

_T1034_PROBE = '''从 os 导入 replace, getpid
从 文件系统 导入 写入文件, 文件存在, 读取文件

段落 调用失败(临时路径, 目标路径):
  replace(临时路径, 目标路径)
  返回 真

段落 主:
  设 甲 为 "%(src)s"
  设 乙 为 "%(dst)s"
  写入文件(甲, "新内容-T1034")
  写入文件(乙, "旧内容-T1034")
  replace(甲, 乙)
  输出("dst=" 加上 读取文件(乙))
  输出("src_exists=" 加上 转字符串(文件存在(甲)))
  尝试:
    调用失败("%(missing)s", 乙)
    输出("fail_branch=not_raised")
  捕获 异常 e:
    输出("fail_branch=raised")
  输出("dst_after_fail=" 加上 读取文件(乙))
  设 一 为 getpid()
  设 二 为 getpid()
  输出("pid_ok=" 加上 转字符串(一 > 0))
  输出("same=" 加上 转字符串(一 == 二))
'''


def test_t1034_os_replace_and_getpid(tmp_path):
    d = tmp_path / "os_facade"
    d.mkdir()
    src = _T1034_PROBE % {
        "src": (d / "replace_src.txt").as_posix(),
        "dst": (d / "replace_dst.txt").as_posix(),
        "missing": (d / "missing_src.txt").as_posix(),
    }
    out = _kv(_ok_lines(tmp_path, "t1034", src))
    assert out.get("dst") == "新内容-T1034", out
    assert out.get("src_exists") in ("假", "False"), out
    assert out.get("fail_branch") == "raised", out
    assert out.get("dst_after_fail") == "新内容-T1034", out
    assert out.get("pid_ok") in ("真", "True"), out
    assert out.get("same") in ("真", "True"), out


# ============================================================================
# 附加：dd41bf73 成员判断 在/不在/包含、repr、字符串截取别名
# ============================================================================

_DD41_PROBE = r'''段落 主:
  设 表 为 [1, 2, 3]
  设 字典 为 {"a": 1}
  设 串 为 "abc中文"
  打印("L1=" + 转字符串(2 在 表))
  打印("L2=" + 转字符串(9 在 表))
  打印("L3=" + 转字符串(9 不在 表))
  打印("L4=" + 转字符串("a" 在 字典))
  打印("L5=" + 转字符串("z" 在 字典))
  打印("L6=" + 转字符串("中" 在 串))
  打印("L7=" + 转字符串("无" 不在 串))
  打印("L8=" + 转字符串(表 包含 2))
  打印("L9=" + 转字符串(字典 包含 "a"))
  打印("LA=" + 转字符串(串 包含 "bc中"))
  打印("R1=" + repr("a'b"))
  打印("R2=" + repr("普通"))
  打印("R3=" + repr(42))
  打印("R4=" + repr(1.5))
  打印("R5=" + repr(1.0))
  打印("R6=" + repr(真) + "|" + repr(假) + "|" + repr(空))
  打印("R7=" + repr([1, "x"]))
  打印("R8=" + repr({"k": "v"}))
  打印("R9=" + repr("换\n行"))
  打印("S1=" + 字符串截取("abcdef", 1, 4))
  打印("S2=" + 字符串截取("中文测试", 1, 3))
  打印("S3=" + 截取("abcdef", 0, 2))
  打印("S4=" + 字符串截取("abcdef", 2))
  打印("S5=" + 字符串截取("abcdef", 4, 2))
'''


def test_dd41bf73_membership_repr_and_substr_aliases(tmp_path):
    out = _ok_lines(tmp_path, "dd41", _DD41_PROBE)
    assert out == [
        "L1=真", "L2=假", "L3=真", "L4=真", "L5=假", "L6=真", "L7=真",
        "L8=真", "L9=真", "LA=真",
        'R1="a\'b"', "R2='普通'", "R3=42", "R4=1.5", "R5=1.0",
        "R6=True|False|None", "R7=[1, 'x']", "R8={'k': 'v'}", "R9='换\\n行'",
        "S1=bcd", "S2=文测", "S3=ab", "S4=cdef", "S5=",
    ], out