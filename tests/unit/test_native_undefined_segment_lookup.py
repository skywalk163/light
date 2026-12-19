# -*- coding: utf-8 -*-
"""T-1093：原生腿「未定义的段落」误判根治（A 技能目录 / B 路径护栏 / C 工具_bash / D T-1084）。

## 四个案例的根因分类

- 案例 A（lightharness src/技能目录.light：未定义的段落：解析技能文件）
  编译器缺陷（T-1084 同源）。多模块编译时顶层段以 (module, raw) 注册；嵌套段
  reg_key 是裸字符串 ``__nested_N__名``，compiler 循环给它传 ``module_name=None``，
  生成嵌套段时 ``_current_module`` 丢成 None ⇒ 嵌套体内直呼本模块顶层段
  ``解析技能文件`` 被 ``_local_seg_key`` 查成 ``(None, 名)`` 而误拒。
  修法：``_collect_segment`` 记录嵌套段归属模块 ``_segment_module``，
  ``_seg_module_name`` 对裸 reg_key 回落查表，``_gen_typed_segment`` 在
  module_name=None 时继承；同时嵌套段 safe 名仍以裸 reg_key 为键（否则定义
  与引用拿到两个 fN，IR 验证报 ``use of undefined value``）。
- 案例 B（lightharness stdlib/路径护栏.light：未定义的段落：二进制）
  缺原生内建/常量。``二进制()/只读()/只写()/截断()/追加()/独占()/不跟随符号链接()``
  与 ``_light_builtin.新建()`` 在 Python 腿对应 ``os.O_*`` 常量；原生 codegen 无映射。
  修法：codegen 新增 ``_gen_open_flag_const``，8 个常量统一调 runtime
  ``dv_open_flag(which)``；C 侧用本平台 <fcntl.h> 宏（Windows ``_O_*``），取值与
  CPython ``os.O_*`` 逐值一致（Windows 实测 O_CREAT=256 / O_TRUNC=512 / O_APPEND=8 /
  O_EXCL=1024 / O_BINARY=32768 / O_NOFOLLOW=0）。``_light_builtin.新建()`` 在
  ``_light_builtin`` 属性访问分支先于内置分发拦截，避免被「新建=空列表构造」劫持。
  路径护栏 首错因此前移到 ``低级打开``（本卡不重写 路径护栏.light，也不扩面做
  低级文件 I/O）。
- 案例 C（lightharness src/工具_bash.light：未定义的段落：连接文本）
  消费方笔误，非编译器缺陷：调用点实际在导入展开的 lightharness
  ``src/工具执行.light:1665`` —— ``段落 具模式标量文本`` 里写了 ``连接文本(型参, "|")``，
  而同文件 :1572 定义的段落名是 ``具连接文本``（本文件内其它调用点都写 ``具连接文本``）。
  本仓只做最小复现：错误名必被准确拒识且列候选；改成 ``具连接文本`` 即编译通过并运行。
  不改 lightharness 文件，建议另发 lightharness 卡修正 :1665 的段名。
- 案例 D（T-1084：mcp客户端 嵌套段直呼 造资源请求）
  与 A 同源（嵌套段丢模块上下文），最小探针覆盖「顶层段 + 嵌套段作为一等函数值+
  嵌套段直呼顶层段」，修复后编译通过且运行输出正确。

## 测试覆盖
- 结构门禁：codegen 归属表/继承/8 常量分派/声明、runtime ``dv_open_flag`` 双平台分支、LF；
- 真编译 + 真运行（Windows LLVM clang O0）：A、B（8 常量对拍 Python os.O_*）、C（负/正）、D；
- 回归：lightharness 兄弟仓在位时编译 技能目录（通过）、路径护栏（首错不再是 二进制/
  只读/只写/截断/追加/独占/新建，前移到 低级打开）、工具_bash（准确报 连接文本）与
  mcp客户端（通过）。
"""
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


def _native_compile(src: Path, exe: Path, timeout=300):
    """只编译不运行：返回 (ok, stdout, stderr)；异常走 traceback 非零退出。"""
    code = (
        "import sys, os;"
        "sys.path.insert(0, %r);sys.path.insert(0, %r);"
        "from llvm.compiler import compile_light_typed;"
        "e = compile_light_typed(%r, %r, optimize_level=0);"
        "print('COMPILE_OK', os.path.getsize(e))" % (_ROOT, os.path.join(_ROOT, "src"), str(src), str(exe))
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          timeout=timeout, env=_env(), cwd=_ROOT)
    return proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")


def _find_lightharness():
    cands = []
    if os.environ.get("LIGHTHARNESS"):
        cands.append(Path(os.environ["LIGHTHARNESS"]))
    p = Path(_ROOT).resolve()
    for _ in range(6):
        cands.append(p / "lightharness")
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


def _compile_lightharness_file(lh: Path, rel: str, out_dir: Path, timeout=420):
    """用本仓编译器编译 lightharness 指定文件，返回 (kind, text)。

    kind: 'OK'（转通过）或 'ERR'（失败，text 为异常类型+消息）。
    """
    exe = out_dir / (Path(rel).stem + "_lh.exe")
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
    print("OK", os.path.getsize(exe))
except Exception as ex:
    print("ERR", type(ex).__name__, str(ex).replace("\n", " "))
''' % (str(lh), _ROOT, rel, str(exe))
    env = _env()
    env["LIGHT_MERGE"] = _ROOT
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          timeout=timeout, env=env, cwd=str(lh))
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        return "CRASH", (out + "\n" + err)[-2500:]
    last = out.splitlines()[-1] if out else ""
    if last.startswith("OK "):
        return "OK", out
    return "ERR", out


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1093_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 结构门禁
def test_structure_contract_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    # 嵌套段归属模块表 + 继承 + safe 名裸键一致性
    for s in (
        "self._segment_module = {}",
        "self._segment_module[reg_key] = module_name",
        "return getattr(self, '_segment_module', {}).get(reg_key)",
        "module_name = self._seg_module_name(reg_key)",
        "None if str(name).startswith('__nested_') else module_name",
    ):
        assert s in cg, s
    # 8 个打开标志常量分派/声明
    for s in (
        "def _gen_open_flag_const(self, name):",
        "'只读': 0, '只写': 1, '新建': 2, '截断': 3,",
        "'追加': 4, '独占': 5, '二进制': 6, '不跟随符号链接': 7,",
        "if not args and name in ('只读', '只写', '截断', '追加', '独占', '二进制', '不跟随符号链接'):",
        "_flag_res = self._gen_open_flag_const(method_name)",
        "declare i64 @dv_open_flag(i64)",
    ):
        assert s in cg, s
    # runtime 双平台分支（Windows _O_* / POSIX 宏）
    for s in (
        "int64_t dv_open_flag(int64_t which)",
        "case 0: return (int64_t)O_RDONLY;",
        "case 1: return (int64_t)O_WRONLY;",
        "case 2: return (int64_t)_O_CREAT;",
        "case 3: return (int64_t)_O_TRUNC;",
        "case 4: return (int64_t)_O_APPEND;",
        "case 5: return (int64_t)_O_EXCL;",
        "case 6: return (int64_t)_O_BINARY;",
        "case 2: return (int64_t)O_CREAT;",
        "case 3: return (int64_t)O_TRUNC;",
        "case 4: return (int64_t)O_APPEND;",
        "case 5: return (int64_t)O_EXCL;",
        "case 7: return (int64_t)O_NOFOLLOW;",
    ):
        assert s in rt, s
    # LF 行尾（工作区 CRLF 检出时以 git HEAD blob 为准；新文件直接查 raw）
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


# ---------------------------------------------------------------- 案例 A
_PROBE_A = '''段落 解析技能文件(文本):
  返回 "解析:" 加上 文本

段落 收集目录技能(名):
  段落 执行():
    返回 解析技能文件(名)
  返回 执行()

段落 主:
  输出(收集目录技能("条目"))
'''


def test_case_a_nested_calls_top_level_segment(ascii_tmp):
    src = _write_probe(ascii_tmp, "case_a.light", _PROBE_A)
    out = _native_run(src, ascii_tmp / "case_a.exe")
    assert out == ["解析:条目"], out


# ---------------------------------------------------------------- 案例 D
_PROBE_D = '''段落 造资源请求(名):
  返回 "req:" 加上 名

段落 绑定资源调用(名):
  设 造请求值 为 造资源请求
  段落 调用函数():
    返回 造请求值(名) 加上 "|" 加上 造资源请求("直呼")
  返回 调用函数

段落 主:
  设 f 为 绑定资源调用("r")
  输出(f())
'''


def test_case_d_nested_function_value_and_direct_call(ascii_tmp):
    src = _write_probe(ascii_tmp, "case_d.light", _PROBE_D)
    out = _native_run(src, ascii_tmp / "case_d.exe")
    assert out == ["req:r|req:直呼"], out


# ---------------------------------------------------------------- 案例 B
_PROBE_B = '''段落 主:
  输出("rd=" 加上 转字符串(只读()))
  输出("wr=" 加上 转字符串(只写()))
  输出("cr=" 加上 转字符串(_light_builtin.新建()))
  输出("tr=" 加上 转字符串(截断()))
  输出("ap=" 加上 转字符串(追加()))
  输出("ex=" 加上 转字符串(独占()))
  输出("bin=" 加上 转字符串(二进制()))
  输出("nf=" 加上 转字符串(不跟随符号链接()))
  输出("lhap=" 加上 转字符串(_light_builtin.追加()))
  设 表 为 []
  追加(表, 1)
  追加(表, 2)
  输出("append=" 加上 转字符串(长(表)))
  输出("sum=" 加上 转字符串(只写() + _light_builtin.新建() + 截断() + 二进制()))
'''


def test_case_b_open_flag_constants_match_python_os(ascii_tmp):
    src = _write_probe(ascii_tmp, "case_b.light", _PROBE_B)
    out = _native_run(src, ascii_tmp / "case_b.exe")
    expect = {
        "rd": os.O_RDONLY,
        "wr": os.O_WRONLY,
        "cr": os.O_CREAT,
        "tr": os.O_TRUNC,
        "ap": os.O_APPEND,
        "ex": os.O_EXCL,
        "bin": getattr(os, "O_BINARY", 0),
        "nf": getattr(os, "O_NOFOLLOW", 0),
        "lhap": os.O_APPEND,
        "append": 2,
    }
    expect["sum"] = expect["wr"] + expect["cr"] + expect["tr"] + expect["bin"]
    for k, v in expect.items():
        assert ("%s=%d" % (k, v)) in out, (k, v, out)


# ---------------------------------------------------------------- 案例 C
_PROBE_C_BAD = '''段落 具连接文本(表, 分隔):
  设 文 为 ""
  设 序 为 0
  遍历 项 之 表:
    如果 序 > 0:
      设 文 为 文 + 分隔
    设 文 为 文 + 转字符串(项)
    设 序 为 序 + 1
  返回 文

段落 具模式标量文本(型参):
  返回 "<" + 连接文本(型参, "|") + ">"

段落 主:
  输出(具模式标量文本(["甲", "乙"]))
'''

_PROBE_C_GOOD = _PROBE_C_BAD.replace("连接文本(型参, \"|\")", "具连接文本(型参, \"|\")")


def test_case_c_consumer_typo_diagnosis_and_corrected_variant(ascii_tmp):
    # 负例：错误名必须被准确拒识（不得静默/不得误报成候选段）
    bad = _write_probe(ascii_tmp, "case_c_bad.light", _PROBE_C_BAD)
    rc, out, err = _native_compile(bad, ascii_tmp / "case_c_bad.exe")
    assert rc != 0, "错误段名不应编译通过: %s" % out
    assert "未定义的段落：连接文本" in err, err[-1500:]
    assert "具连接文本" in err, err[-1500:]
    # 正例：与 lightharness 工具执行.light:1665 修正后的同一形状 → 编译通过并真跑
    good = _write_probe(ascii_tmp, "case_c_good.light", _PROBE_C_GOOD)
    outl = _native_run(good, ascii_tmp / "case_c_good.exe")
    assert outl == ["<甲|乙>"], outl


# ---------------------------------------------------------------- lightharness 兄弟仓集成
@pytest.mark.parametrize("rel,expect", [
    ("src/技能目录.light", "OK"),
    ("stdlib/路径护栏.light", "ERR"),
    ("src/工具_bash.light", "OK"),
    ("src/mcp客户端.light", "OK"),
])
def test_lightharness_case_files(ascii_tmp, rel, expect):
    lh = _find_lightharness()
    if lh is None:
        pytest.skip("缺少 sibling lightharness 工作树（设置 LIGHTHARNESS 或放到同级目录）")
    kind, text = _compile_lightharness_file(lh, rel, ascii_tmp)
    assert kind == expect, "%s 期望 %s，实际 %s：\n%s" % (rel, expect, kind, text[-1500:])
    if rel == "stdlib/路径护栏.light":
        # T-1102 补齐 低级打开族内建后首错前移：8 常量 + 低级打开 均不再误报，下一处缺口是 原子替换
        for gone in ("未定义的段落：二进制", "未定义的段落：只读", "未定义的段落：只写",
                     "未定义的段落：截断", "未定义的段落：追加", "未定义的段落：独占", "未定义的段落：新建",
                     "未定义的段落：低级打开"):
            assert gone not in text, text[-1200:]
        assert "未定义的段落：原子替换" in text, text[-1200:]
    if rel == "src/工具_bash.light":
        # 案例 C 消费方笔误已修 + T-1102 支持全局函数变量调用后整文件编译通过
        assert "未定义的段落：连接文本" not in text, text[-1200:]
        assert "未定义的段落：会话沙箱读取器" not in text, text[-1200:]


def test_lightharness_case_c_source_evidence():
    """案例 C 证据：lightharness 工具执行.light 的 连接文本 笔误已在主线改正为 具连接文本。"""
    lh = _find_lightharness()
    if lh is None:
        pytest.skip("缺少 sibling lightharness 工作树（设置 LIGHTHARNESS 或放到同级目录）")
    src = (lh / "src" / "工具执行.light").read_text(encoding="utf-8")
    assert "段落 具连接文本(表, 分隔):" in src
    assert '返回 "<" + 具连接文本(型参, "|") + ">"' in src
    assert '返回 "<" + 连接文本(型参, "|") + ">"' not in src