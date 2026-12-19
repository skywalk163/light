# -*- coding: utf-8 -*-
"""T-1102：原生腿补齐 低级打开族内建 + 全局变量持有函数值的调用。

## 缺口 A：低级打开/低级读/低级写/低级关闭（对齐 stdlib/builtins.py:1860-1877）
- codegen `_gen_typed_builtin` 新增 4 个分派（中文名 + low_*/os_* 别名），
  声明并调用 runtime 的 dv_low_open / dv_low_read / dv_low_write / dv_low_close。
- runtime_typed.c：
  - 低级打开(路径, 标志位, 模式) -> 整数句柄；Windows `_open`、POSIX `open`；
    失败抛 IOException（不返回假句柄）。
  - 低级读(句柄, 字节数) -> bytes（LV_TYPE_BYTES，长度在 i64），EOF 返回空 bytes；
    Windows `_read`、POSIX `read`；失败/非法句柄/负长度抛 IOException。
  - 低级写(句柄, 字节) -> 实际写入字节数（int）；Windows `_write`、POSIX `write`；
    接受 bytes（对齐 Python 腿 os.write）与字符串（原生腿 str 即 UTF-8 字节流）。
  - 低级关闭(句柄) -> null；Windows `_close`、POSIX `close`；非法/已关闭句柄抛 IOException。
  - Windows 实测 UCRT 对越界/已关闭 fd 的 `_close/_read/_write` 走 invalid-parameter
    fail-fast（0xC0000409）而非返回 EBADF；故 runtime 登记经 dv_low_open 打开的 fd
    （另放行标准 0/1/2），非法句柄在进 CRT 之前就按 EBADF 抛可捕获异常。
- 与 Python 腿（light-merge/stdlib/builtins.py 同名四函数）逐条对拍：
  写→读→EOF→关闭；非法路径/非法句柄/重复关闭/负句柄/只读句柄写入 全部抛错；
  Windows 下用 二进制() 标志，数据含 \\n 与 0x1A，验证文本模式不会翻倍/截断。

## 缺口 B：全局变量持有函数值后被调用
- 根因：`_gen_typed_function_call` 的 `_is_var_callee` 只认 `_local_vars` 与
  `_current_func_params`，模块级全局变量（`设 f 为 空` / `全局 f`）不在其中，
  `f(x)` 被当成段落名去查注册表 → 「未定义的段落：f」（lightharness src/工具_bash.light
  的 会话沙箱读取器 即此形态）。
- 修法：`_is_var_callee` 增加 `func_name in self._globals`，落到底部 R118-A 函数值
  调用分派（dv_call_value；非函数值走 dv_throw_not_callable，不静默当空）。
- 覆盖：全局空→设置段落值→判空→调用→替换→再调用→清空；函数内局部变量持有
  函数值调用；非函数全局被调用必须抛错（可捕获）；带 `全局` 声明与不带声明的
  形态在两腿下逐一记录（不带声明时原生腿因 `_globals` 优先写全局槽，Python 腿
  按局部影子处理——现状记录，不在本卡改语义）。

## 回归
- 相关既有 native 单测见任务回报；本文件不依赖 lightharness 也能跑核心断言
  （双轨编译入口测试在缺 lightharness 兄弟仓时退回同引擎 compile_light_typed）。
"""
import importlib.util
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

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _find_llvm_mingw_root():
    import glob as _glob
    cands = []
    lc = os.environ.get("LIGHT_CLANG", "")
    if lc:
        p = Path(lc)
        if p.name.lower() in ("clang.exe", "clang", "clang++.exe", "clang++"):
            cands.append(p.parent.parent)
    for base in (r"C:\traework\duan", r"C:\llvm-mingw", r"C:\tools"):
        cands.extend(Path(d) for d in _glob.glob(os.path.join(base, "llvm-mingw*")))
    for root in cands:
        clang = root / "bin" / "clang.exe"
        inc = root / "include"
        if clang.is_file() and inc.is_dir():
            return root, clang, inc
    return None, None, None


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONPATH", None)
    if os.name == "nt" and not env.get("INCLUDE"):
        root, clang, inc = _find_llvm_mingw_root()
        if root is not None:
            env.setdefault("LIGHT_CLANG", str(clang))
            env["INCLUDE"] = str(inc)
        else:
            msvc_inc, msvc_lib = _find_msvc_env()
            if msvc_inc:
                env["INCLUDE"] = msvc_inc
            if msvc_lib:
                env["LIB"] = msvc_lib
    return env


def _lines(raw: bytes):
    return [ln.rstrip("\r") for ln in raw.decode("utf-8", "replace").strip().split("\n")]


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _native_run(src: Path, exe: Path, timeout=300):
    proc = subprocess.run(
        [sys.executable, _HELPER, str(src), str(exe)],
        capture_output=True, timeout=timeout + 60, env=_env(), cwd=_ROOT,
    )
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    return _lines(proc.stdout)


def _src_run(src: Path, timeout=180):
    proc = subprocess.run(
        [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
    )
    assert proc.returncode == 0, (
        "源码腿运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:2500])
    )
    return _lines(proc.stdout)


def _find_light_merge():
    cands = []
    if os.environ.get("LIGHT_MERGE"):
        cands.append(Path(os.environ["LIGHT_MERGE"]))
    p = Path(_ROOT).resolve()
    for _ in range(8):
        cands.append(p / "light-merge")
        cands.append(p.parent / "light-merge")
        if p.parent == p:
            break
        p = p.parent
    cands += [Path(r"G:\dswork\duan-light-merge\light-merge")]
    for c in cands:
        if (c / "stdlib" / "builtins.py").is_file():
            return c
    return None


def _find_lightharness():
    cands = []
    if os.environ.get("LIGHTHARNESS"):
        cands.append(Path(os.environ["LIGHTHARNESS"]))
    p = Path(_ROOT).resolve()
    for _ in range(8):
        cands.append(p / "lightharness")
        cands.append(p.parent / "lightharness")
        if p.parent == p:
            break
        p = p.parent
    cands += [
        Path(r"G:\dswork\duan-light-merge\lightharness"),
        Path(r"G:\dswork\lightharness"),
        Path("/opt/lightharness"),
    ]
    for c in cands:
        if (c / "src").is_dir() and (c / "stdlib").is_dir() and (c / "native_stubs" / "dual_track.py").is_file():
            return c
    return None


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1102_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 结构门禁
def test_structure_codegen_runtime_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    for s in (
        "if name in ('低级打开', 'low_open', 'os_open'):",
        "if name in ('低级读', 'low_read', 'os_read'):",
        "if name in ('低级写', 'low_write', 'os_write'):",
        "if name in ('低级关闭', 'low_close', 'os_close'):",
        "f'declare i64 @dv_low_open(ptr, i64, i64)'",
        "f'declare void @dv_low_read(ptr, ptr, i64)'",
        "f'declare void @dv_low_write(ptr, ptr, ptr)'",
        "f'declare void @dv_low_close(ptr, ptr)'",
        # 缺口 B：全局变量并入函数值调用判定
        "or func_name in self._globals)",
    ):
        assert s in cg, s
    for s in (
        "int64_t dv_low_open(const char* path, int64_t flags, int64_t mode)",
        "void dv_low_read(LightValue* result, LightValue* handle, int64_t count)",
        "void dv_low_write(LightValue* result, LightValue* handle, LightValue* data)",
        "void dv_low_close(LightValue* result, LightValue* handle)",
        # 双平台实现分支
        "fd = _open(path, (int)flags, (int)mode);",
        "fd = open(path, (int)flags, (mode_t)mode);",
        "got = (int64_t)_read(fd, buf, (unsigned int)count);",
        "got = (int64_t)read(fd, buf, (size_t)count);",
        "wrote = (int64_t)_write(fd, buf, (unsigned int)len);",
        "wrote = (int64_t)write(fd, buf, (size_t)len);",
        "rc = _close(fd);",
        "rc = close(fd);",
        # Windows CRT 非法 fd 防 fail-fast 登记表
        "static int dv_low_fd_valid(int fd)",
        "dv_low_fd_add(fd)",
        # 失败一律抛 IOException，不返回假句柄
        'dv_create_exception_with_cause(&exc, "IOException", msg, NULL);',
    ):
        assert s in rt, s
    # LF 行尾（已跟踪文件若工作区被 CRLF 检出，以 git HEAD blob 为准）
    for path in (Path(_CODEGEN), Path(_RUNTIME)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw
    assert b"\r\n" not in Path(__file__).read_bytes(), "新增测试文件应为 LF"


# ---------------------------------------------------------------- Python 腿基线
def test_python_leg_builtins_baseline(ascii_tmp):
    """直接调 light-merge/stdlib/builtins.py 的同名四函数，作为原生腿对拍基准。"""
    lm = _find_light_merge()
    if lm is None:
        pytest.skip("缺少 light-merge 仓（设置 LIGHT_MERGE 或放到同级目录）")
    spec = importlib.util.spec_from_file_location("_lm_builtins_t1102", str(lm / "stdlib" / "builtins.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for nm in ("低级打开", "低级读", "低级写", "低级关闭"):
        assert callable(getattr(mod, nm, None)), nm
    path = str(ascii_tmp / "py_low.bin")
    data = b"AB\nCD\x1aEF"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = mod.低级打开(path, flags, 0o600)
    assert isinstance(fd, int) and fd >= 0
    assert mod.低级写(fd, data) == len(data) == 8
    mod.低级关闭(fd)
    with pytest.raises(OSError):
        mod.低级关闭(fd)
    rfd = mod.低级打开(path, os.O_RDONLY | getattr(os, "O_BINARY", 0), 0o600)
    assert mod.低级读(rfd, 64) == data
    assert mod.低级读(rfd, 64) == b""
    with pytest.raises(OSError):
        mod.低级写(rfd, data)
    mod.低级关闭(rfd)
    with pytest.raises(OSError):
        mod.低级打开(str(ascii_tmp / "__no_such_dir_t1102__" / "x.bin"), os.O_RDONLY, 0o600)
    with pytest.raises(OSError):
        mod.低级读(999999, 8)
    with pytest.raises(OSError):
        mod.低级关闭(999999)


# ---------------------------------------------------------------- 缺口 A：低级打开族
def _lowlevel_probe(path_posix: str, missing_posix: str) -> str:
    return '''段落 主:
  设 路径 为 "%s"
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
  设 写错 为 0
  尝试:
    低级写(rfd, 数据)
  捕获 错误:
    写错 = 写错 + 1
  输出("writeerr=" 加上 转字符串(写错))
  设 读回 为 低级读(rfd, 64)
  输出("rlen=" 加上 转字符串(长度(读回)))
  输出("eq=" 加上 转字符串(读回 == 数据))
  设 空读 为 低级读(rfd, 64)
  输出("eof=" 加上 转字符串(长度(空读)))
  低级关闭(rfd)
  设 捕获数 为 0
  尝试:
    设 bad 为 低级打开("%s", 只读(), 384)
  捕获 错误:
    捕获数 = 捕获数 + 1
  输出("openerr=" 加上 转字符串(捕获数))
  设 坏关闭 为 0
  尝试:
    低级关闭(999999)
  捕获 错误:
    坏关闭 = 坏关闭 + 1
  输出("closeerr=" 加上 转字符串(坏关闭))
  设 负关 为 0
  尝试:
    低级关闭(-1)
  捕获 错误:
    负关 = 负关 + 1
  输出("negclose=" 加上 转字符串(负关))
  设 坏读 为 0
  尝试:
    设 x 为 低级读(999999, 8)
  捕获 错误:
    坏读 = 坏读 + 1
  输出("readerr=" 加上 转字符串(坏读))
''' % (path_posix, missing_posix)


def test_lowlevel_open_family_native_matches_python_leg(ascii_tmp):
    path_posix = (ascii_tmp / "low.bin").as_posix()
    missing_posix = (ascii_tmp / "__no_such_dir_t1102__" / "x.bin").as_posix()
    src = _write_probe(ascii_tmp, "low_level.light", _lowlevel_probe(path_posix, missing_posix))
    native = _native_run(src, ascii_tmp / "low_level.exe")
    source = _src_run(src)
    expected = [
        "fdok=真",
        "wrote=8",       # 二进制模式：\\n 不翻成 \\r\\n（否则 9）
        "reclose=1",
        "writeerr=1",
        "rlen=8",        # 二进制模式：0x1A 不被当 EOF（否则 6）
        "eq=真",
        "eof=0",
        "openerr=1",
        "closeerr=1",
        "negclose=1",
        "readerr=1",
    ]
    assert native == expected, native
    assert source == expected, source


# ---------------------------------------------------------------- 缺口 B：全局函数变量
_PROBE_GLOBAL = '''设 f 为 空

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
'''


def test_global_function_value_call_native_matches_python_leg(ascii_tmp):
    src = _write_probe(ascii_tmp, "global_fn.light", _PROBE_GLOBAL)
    native = _native_run(src, ascii_tmp / "global_fn.exe")
    source = _src_run(src)
    expected = ["空=空", "一=甲:a", "二=乙:b", "局=甲:z", "局2=乙:z", "再空=空"]
    assert native == expected, native
    assert source == expected, source


_PROBE_GLOBAL_NODECL = '''设 g 为 空

段落 甲(x):
  返回 "甲:" 加上 x

段落 无声明设置(值):
  设 g 为 值
  返回 真

段落 读g(x):
  全局 g
  如果 g != 空:
    返回 g(x)
  返回 "空"

段落 主:
  输出("前=" 加上 读g("x"))
  无声明设置(甲)
  输出("后=" 加上 读g("x"))
'''


def test_global_function_value_without_global_declaration_behavior_recorded(ascii_tmp):
    """不带 `全局` 声明的形态对比记录（只记录现状，不改语义）。

    - Python/源码腿：无声明赋值按局部影子处理，模块级 g 仍为空 → 前=空, 后=空（并有 L-166 警告）。
    - 原生腿：`_globals` 优先于 `_local_vars`，无声明赋值直接写模块级全局槽 → 前=空, 后=甲:x。
    带 `全局` 声明时两腿一致（见上一个测试）。本测试固化了这一差异作为对比记录。
    """
    src = _write_probe(ascii_tmp, "global_fn_nodecl.light", _PROBE_GLOBAL_NODECL)
    native = _native_run(src, ascii_tmp / "global_fn_nodecl.exe")
    source = _src_run(src)
    assert native == ["前=空", "后=甲:x"], native
    assert source == ["前=空", "后=空"], source


_PROBE_NONFN = '''设 非函数 为 空

段落 试调非函数():
  全局 非函数
  尝试:
    返回 非函数("x")
  捕获 错误:
    返回 "抛错"
  返回 "没抛"

段落 主:
  输出("非函=" 加上 试调非函数())
'''


def test_non_callable_global_call_throws_not_silent(ascii_tmp):
    """全局持有非函数值被调用必须响亮抛错（由 尝试/捕获 接住），不得静默当空返回。"""
    src = _write_probe(ascii_tmp, "nonfn.light", _PROBE_NONFN)
    native = _native_run(src, ascii_tmp / "nonfn.exe")
    source = _src_run(src)
    assert native == ["非函=抛错"], native
    assert source == ["非函=抛错"], source


# ---------------------------------------------------------------- 双轨编译入口
def _compile_via_dual_track(src: Path, exe: Path, lh: Path, timeout=300):
    """用 lightharness 的 dual_track.compile_native_light 真编译；
    缺 lightharness 时退回同引擎 compile_light_typed（不 skip 核心断言）。"""
    env = _env()
    env["LIGHT_MERGE"] = _ROOT
    if lh is not None:
        code = r'''
import os, sys
lh = %r
os.environ["LIGHT_MERGE"] = %r
os.chdir(lh)
sys.path.insert(0, os.path.join(lh, "native_stubs"))
import dual_track as dt
paths = dt.native_leg_paths(include_gate0=False) + [os.path.join(lh, "src"), os.path.join(lh, "stdlib")]
exe = dt.compile_native_light(%r, %r, search_paths=paths, optimize_level=0)
print("COMPILE_OK", os.path.getsize(exe))
''' % (str(lh), _ROOT, str(src), str(exe))
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              timeout=timeout, env=env, cwd=str(lh))
    else:
        code = (
            "import sys, os;"
            "sys.path.insert(0, %r);sys.path.insert(0, %r);"
            "from llvm.compiler import compile_light_typed;"
            "e = compile_light_typed(%r, %r, optimize_level=0);"
            "print('COMPILE_OK', os.path.getsize(e))"
            % (_ROOT, os.path.join(_ROOT, "src"), str(src), str(exe))
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              timeout=timeout, env=env, cwd=_ROOT)
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, "编译失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.returncode, out, err[-2500:])
    assert "COMPILE_OK" in out, out
    assert exe.is_file() and exe.stat().st_size > 0
    return out


def test_dual_track_compile_entry_lowlevel_and_global(ascii_tmp):
    lh = _find_lightharness()
    bin_path = (ascii_tmp / "dual.bin").as_posix()
    probe = '''设 处理器 为 空

段落 加倍(x):
  返回 x + x

段落 装处理器(值):
  全局 处理器
  设 处理器 为 值
  返回 真

段落 用处理器(x):
  全局 处理器
  如果 处理器 != 空:
    返回 处理器(x)
  返回 -1

段落 主:
  设 路径 为 "%s"
  设 fd 为 低级打开(路径, 只写() + _light_builtin.新建() + 截断() + 二进制(), 384)
  设 写数 为 低级写(fd, b"hi\\n!")
  低级关闭(fd)
  设 rfd 为 低级打开(路径, 只读() + 二进制(), 384)
  设 读回 为 低级读(rfd, 32)
  低级关闭(rfd)
  装处理器(加倍)
  输出("wrote=" 加上 转字符串(写数))
  输出("len=" 加上 转字符串(长度(读回)))
  输出("call=" 加上 转字符串(用处理器(21)))
''' % bin_path
    src = _write_probe(ascii_tmp, "dual_probe.light", probe)
    exe = ascii_tmp / "dual_probe.exe"
    out = _compile_via_dual_track(src, exe, lh)
    assert out.startswith("COMPILE_OK "), out
    r = subprocess.run([str(exe)], capture_output=True, timeout=60, env=_env())
    assert r.returncode == 0, (r.returncode, r.stderr.decode("utf-8", "replace")[-1500:])
    assert _lines(r.stdout) == ["wrote=4", "len=4", "call=42"], _lines(r.stdout)


# ---------------------------------------------------------------- lightharness 兄弟仓复测
def _compile_lh(lh: Path, rel: str, exe: Path, timeout=420):
    env = _env()
    env["LIGHT_MERGE"] = _ROOT
    code = r'''
import os, sys
lh = %r
os.environ["LIGHT_MERGE"] = %r
os.chdir(lh)
sys.path.insert(0, os.path.join(lh, "native_stubs"))
import dual_track as dt
paths = dt.native_leg_paths(include_gate0=False) + [os.path.join(lh, "src"), os.path.join(lh, "stdlib")]
try:
    exe = dt.compile_native_light(os.path.join(lh, %r), %r, search_paths=paths, optimize_level=0)
    print("COMPILE_OK", os.path.getsize(exe))
except Exception as ex:
    print("COMPILE_FAIL", type(ex).__name__, str(ex).replace("\n", " "))
''' % (str(lh), _ROOT, rel, str(exe))
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          timeout=timeout, env=env, cwd=str(lh))
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        return "CRASH", (out + "\n" + err)[-2500:]
    return ("OK" if out.startswith("COMPILE_OK") else "ERR"), out


def test_lightharness_files_no_longer_blocked_by_t1102_gaps(ascii_tmp):
    lh = _find_lightharness()
    if lh is None:
        pytest.skip("缺少 sibling lightharness 工作树（设置 LIGHTHARNESS 或放到同级目录）")
    # 路径护栏：低级打开族已补齐，首错前移到下一处（当前实测为 原子替换）；不得再报 低级*
    kind, text = _compile_lh(lh, "stdlib/路径护栏.light", ascii_tmp / "path_guard.exe")
    assert kind in ("OK", "ERR"), text[-1500:]
    for gone in ("未定义的段落：低级打开", "未定义的段落：低级读",
                 "未定义的段落：低级写", "未定义的段落：低级关闭"):
        assert gone not in text, text[-1500:]
    if kind == "ERR":
        assert "未定义的段落：原子替换" in text, text[-1500:]
    # 工具_bash：全局函数变量调用已支持，当前整文件原生编译通过
    kind2, text2 = _compile_lh(lh, "src/工具_bash.light", ascii_tmp / "tool_bash.exe")
    assert "会话沙箱读取器" not in text2, text2[-1500:]
    assert kind2 == "OK" and text2.startswith("COMPILE_OK "), text2[-1500:]