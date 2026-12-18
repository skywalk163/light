# -*- coding: utf-8 -*-
"""T-1072：原生内建补齐 `取可选(容器, 键[, 默认])`（解 mcp客户端/工具/搜索 等首错）。

## 根因

lightharness 侧 `src/mcp客户端.light`、`src/工具.light`、`src/工具_搜索文件.light`、
`src/技能目录.light` 等直接调用内置名 `取可选(容器, 键[, 默认])`；源码腿由
`stdlib/builtins.py:2179` 提供实现，原生 codegen 的 `_gen_typed_builtin` 缺少该
分支，编译期报 `NotImplementedError: 未定义的段落：取可选`。

## 修复

- `src/llvm/codegen_typed.py`：`_gen_typed_builtin` 新增 `取可选` / `get_optional` /
  `take_optional` 分支，声明并调用 `@dv_take_optional(ptr, ptr, ptr, ptr)`；
  2 参形态第 4 实参传 `ptr null`（缺省返回 `空`）。
- `src/llvm/runtime_typed.c`：新增 `dv_take_optional(result, container, key, def)`：
  - 容器为字典（type 7，先解 REF）：键按「类型 + 值」严格匹配（字符串键只匹配
    字符串键、整数键只匹配整数键，与 Python dict 语义一致），命中即按原类型返回值
    （`假`/`0`/`空` 不被默认值替换），缺键返回默认；
  - 容器为非字典对象（类实例）：仅字符串键走成员查找，命中返回成员值；字符串/
    列表/整数等无该成员或键非字符串时回落默认，不崩溃；
  - 默认值为 `空`/未传时返回 `空`；默认值原样返回（不转字符串）。
- 未改 `stdlib/builtins.py`，未改任何 `.light` 业务文件。

## 测试覆盖

- 结构门禁：codegen 分派分支 + 声明、runtime 函数、两文件 LF 行尾；
- 真编译 + 真运行（Windows：llvm-mingw clang + UCRT 头；原生 O0 可执行文件）：
  中文/英文键命中、值本身为 假/0/空、缺键 2 参返回 空、缺键 3 参返回默认、
  显式默认 假/0、2 参与 3 参、整数键与类型不符严格匹配、非字典容器（类实例成员
  命中/取不到、列表、字符串、整数、空容器）、嵌套链式调用；
- 与源码腿逐行对拍 + 与 `stdlib/builtins.py` 的 `取可选` 同批输入逐条对拍；
- 英文别名 `get_optional` / `take_optional` 原生腿冒烟。
"""
import glob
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
    """定位本机 llvm-mingw 根目录（LIGHT_CLANG 或常见安装路径）。"""
    cands = []
    lc = os.environ.get("LIGHT_CLANG", "")
    if lc:
        p = Path(lc)
        if p.name.lower() in ("clang.exe", "clang", "clang++.exe", "clang++"):
            cands.append(p.parent.parent)
    for base in (r"C:\traework\duan", r"C:\llvm-mingw", r"C:\tools"):
        cands.extend(Path(d) for d in glob.glob(os.path.join(base, "llvm-mingw*")))
    for root in cands:
        clang = root / "bin" / "clang.exe"
        inc = root / "include"
        if clang.is_file() and inc.is_dir():
            return root, clang, inc
    return None, None, None


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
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


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1072_opt_") as d:
        yield Path(d)


# 探针：不显式导入任何模块，直接调用内置名 取可选。
# 描述() 把 空/布尔/字典/列表 归一成两腿都一致的文本（源码腿 str(False)="False"，
# 原生腿 转文本(假)="假"，故用 是空/是布尔 判断后统一输出 空/真/假）。
_PROBE = '''类 盒子:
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
  设 空容器 为 空
  设 整数表 为 {0: "零键", 7: "七"}
  设 空表 为 {}
  输出("01=" 加上 描述(取可选(配置, "a")))
  输出("02=" 加上 描述(取可选(配置, "中文键")))
  输出("03=" 加上 描述(取可选(配置, "缺失")))
  输出("04=" 加上 描述(取可选(配置, "缺失", "默认")))
  输出("05=" 加上 描述(取可选(配置, "假值", "默认")))
  输出("06=" 加上 描述(取可选(配置, "零", 9)))
  输出("07=" 加上 描述(取可选(配置, "空值", "默认")))
  输出("08=" 加上 描述(取可选(配置, "列表", "默认")))
  输出("09=" 加上 描述(取可选(取可选(配置, "a"), "b", "x")))
  输出("10=" 加上 描述(取可选(取可选(配置, "嵌套"), "b", "x")))
  输出("11=" 加上 描述(取可选(取可选(配置, "缺失"), "b", "x")))
  输出("12=" 加上 描述(取可选(整数表, 0)))
  输出("13=" 加上 描述(取可选(整数表, 7)))
  输出("14=" 加上 描述(取可选(整数表, 5, "无")))
  输出("15=" 加上 描述(取可选(配置, 0, "类型不符")))
  输出("16=" 加上 描述(取可选({"0": "字符串零"}, 0, "类型不符")))
  输出("17=" 加上 描述(取可选(整数表, "0", "类型不符")))
  输出("18=" 加上 描述(取可选(盒, "名", "默认")))
  输出("19=" 加上 描述(取可选(盒, "数", 9)))
  输出("20=" 加上 描述(取可选(盒, "旗", "默认")))
  输出("21=" 加上 描述(取可选(盒, "没有", "默认")))
  输出("22=" 加上 描述(取可选(盒, 0, "默认")))
  输出("23=" 加上 描述(取可选([1, 2], 0, "默认")))
  输出("24=" 加上 描述(取可选([1, 2], "0", "默认")))
  输出("25=" 加上 描述(取可选("abc", "长度", "默认")))
  输出("26=" 加上 描述(取可选(42, "a", "默认")))
  输出("27=" 加上 描述(取可选(空容器, "a", "默认")))
  输出("28=" 加上 描述(取可选(配置, "空值", "默认")))
  输出("29=" 加上 描述(取可选(空表, "x", 假)))
  输出("30=" 加上 描述(取可选(空表, "x", 0)))
  输出("31=" 加上 描述(取可选(配置, "零")))
  输出("32=" 加上 描述(取可选(盒, "旗")))
'''

_EXPECTED = [
    "01=1", "02=值", "03=空", "04=默认", "05=假", "06=0", "07=空", "08=列表:2",
    "09=x", "10=深层", "11=x", "12=零键", "13=七", "14=无", "15=类型不符",
    "16=类型不符", "17=类型不符", "18=甲", "19=0", "20=假", "21=默认", "22=默认",
    "23=默认", "24=默认", "25=默认", "26=默认", "27=默认", "28=空", "29=假",
    "30=0", "31=0", "32=假",
]


def _load_builtins():
    path = os.path.join(_ROOT, "stdlib", "builtins.py")
    spec = importlib.util.spec_from_file_location("_light_builtins_t1072", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fmt(v):
    if v is None:
        return "空"
    if isinstance(v, bool):
        return "真" if v else "假"
    if isinstance(v, dict):
        return "字典"
    if isinstance(v, list):
        return "列表:%d" % len(v)
    return str(v)


def _python_builtins_expected():
    """用 stdlib/builtins.py 的 取可选 对同一批输入逐条求期望输出。"""
    mod = _load_builtins()
    f = mod.取可选

    class 盒:
        pass

    box = 盒()
    box.名 = "甲"
    box.数 = 0
    box.旗 = False

    cfg = {"a": 1, "中文键": "值", "假值": False, "零": 0, "空值": None,
           "列表": [1, 2], "嵌套": {"b": "深层"}}
    ints = {0: "零键", 7: "七"}
    empty = {}
    vals = [
        f(cfg, "a"),
        f(cfg, "中文键"),
        f(cfg, "缺失"),
        f(cfg, "缺失", "默认"),
        f(cfg, "假值", "默认"),
        f(cfg, "零", 9),
        f(cfg, "空值", "默认"),
        f(cfg, "列表", "默认"),
        f(f(cfg, "a"), "b", "x"),
        f(f(cfg, "嵌套"), "b", "x"),
        f(f(cfg, "缺失"), "b", "x"),
        f(ints, 0),
        f(ints, 7),
        f(ints, 5, "无"),
        f(cfg, 0, "类型不符"),
        f({"0": "字符串零"}, 0, "类型不符"),
        f(ints, "0", "类型不符"),
        f(box, "名", "默认"),
        f(box, "数", 9),
        f(box, "旗", "默认"),
        f(box, "没有", "默认"),
        f(box, 0, "默认"),
        f([1, 2], 0, "默认"),
        f([1, 2], "0", "默认"),
        f("abc", "长度", "默认"),
        f(42, "a", "默认"),
        f(None, "a", "默认"),
        f(cfg, "空值", "默认"),
        f(empty, "x", False),
        f(empty, "x", 0),
        f(cfg, "零"),
        f(box, "旗"),
    ]
    return ["%02d=%s" % (i + 1, _fmt(v)) for i, v in enumerate(vals)]


def test_structure_codegen_and_runtime_contract():
    """源码级门禁：分派分支/声明/runtime 函数在位，且两文件保持 LF。"""
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    assert "if name in ('取可选', 'get_optional', 'take_optional'):" in cg
    assert "@dv_take_optional(ptr, ptr, ptr, ptr)" in cg
    assert "'取可选', 'get_optional', 'take_optional'" in cg
    assert "dv_take_optional" in cg.split("declare void @dv_getattr_default", 1)[1][:500]
    # runtime：函数定义、字典按类型严格匹配（字符串/整数）、非字典对象成员分支
    assert "void dv_take_optional(LightValue* result, LightValue* container, LightValue* key, LightValue* def)" in rt
    fn = rt.split("void dv_take_optional(LightValue* result, LightValue* container, LightValue* key, LightValue* def) {", 1)[1].split("\n}\n", 1)[0]
    assert "container->type == 7" in fn
    assert "dv_r117_obj_has_member" in fn and "dv_class_get_member" in fn
    assert "dv_clone(result, defv)" in fn and "dv_null(result)" in fn
    assert "abort" not in fn
    finder = rt.split("static int64_t dv_take_optional_dict_find", 1)[1].split("\n}\n", 1)[0]
    assert "sk->type != 3" in finder and "sk->type == 1 && sk->i64 == key->i64" in finder
    # 新增测试文件在仓库内保持 LF。仓库 core.autocrlf=true 会把已跟踪 .py/.c
    # 在 Windows 工作区检出成 CRLF（git 索引 blob 仍为 LF），故工作区带 CRLF 时
    # 改按 HEAD blob 判定，避免把平台检出行为判红。
    raw = Path(__file__).read_bytes()
    if b"\r\n" in raw:
        import subprocess
        root = Path(__file__).resolve().parents[2]
        rel = Path(__file__).resolve().relative_to(root).as_posix()
        blob = subprocess.run(["git", "-C", str(root), "show", "HEAD:" + rel],
                              capture_output=True).stdout
        assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF 行尾"
    else:
        assert b"\r\n" not in raw


def test_take_optional_native_dual_track_and_python_builtins(ascii_tmp):
    """真编译+真运行：原生腿 == 源码腿 == stdlib/builtins.py 取可选 逐条对拍。"""
    src = _write_probe(ascii_tmp, "take_optional_probe.light", _PROBE)
    native = _native_run(src, ascii_tmp / "take_optional_probe.exe")
    source = _src_run(src)
    expected = _python_builtins_expected()

    assert expected == _EXPECTED
    assert source == expected, "源码腿与 Python builtins 口径不一致:\n%s" % "\n".join(source)
    assert native == expected, "原生腿输出与期望不一致:\n%s" % "\n".join(native)
    assert native == source


def test_take_optional_english_aliases_native(ascii_tmp):
    """英文别名 get_optional / take_optional 原生腿可用（不参与源码腿对拍）。"""
    probe = '''段落 主:
  设 配置 为 {"a": 1, "中文键": "值", "假值": 假}
  输出("A=" 加上 转文本(get_optional(配置, "a")))
  输出("B=" 加上 转文本(take_optional(配置, "中文键", "默认")))
  输出("C=" 加上 转文本(get_optional(配置, "缺失", "默认")))
  输出("D=" 加上 转文本(take_optional(配置, "假值", "默认")))
  输出("E=" 加上 转文本(take_optional(配置, "缺失")))
'''
    src = _write_probe(ascii_tmp, "take_optional_alias.light", probe)
    native = _native_run(src, ascii_tmp / "take_optional_alias.exe")
    assert native == ["A=1", "B=值", "C=默认", "D=假", "E=空"]
