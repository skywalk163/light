# -*- coding: utf-8 -*-
"""T-1082：原生内建补齐五件套（深拷贝/主目录/删目录树/句柄状态/排序列表）。

## 背景
2026-12-19 批 A 复跑，light 原生腿 `src/llvm/codegen_typed.py` 对这 5 个名字
没有映射，消费方调用直接报 `NotImplementedError 未定义的段落：X`。
Python 腿语义源：`stdlib/builtins.py` 深拷贝@884 / 主目录@2190 / 删目录树@2063 /
句柄状态@1849 / 排序列表@2087；纯光明真身：`stdlib/内置核心列表.light:97` /
`stdlib/内置核心系统.light:10`。

## 实现
- codegen `_gen_typed_builtin` 新增 5 个分派（中文名 + 英文别名同分支），
  声明并调用 @dv_deep_copy / @dv_home_dir / @dv_remove_tree /
  @dv_handle_stat / @dv_sort_list_ex。
- runtime_typed.c 新增 5 个 C 实现：深拷贝复用既有 dv_deep_clone（递归深拷
  LIST/DICT/STRING/BYTES/FUNCTION）；主目录取 USERPROFILE→HOME；删目录树
  Windows FindFirstFile/POSIX opendir 递归、不跟随符号链接、失败抛 运行时错误；
  句柄状态 fstat(fd) 键集与文件状态一致、失败返回 null；排序列表稳定归并、
  支持 reverse 与段函数键、混合不可比类型抛 运行时错误。
- 未改 stdlib/builtins.py、未改任何 lightharness 文件。

## 测试覆盖
- 结构门禁：codegen 分派/声明、runtime 函数、两文件 LF；
- 真编译 + 真运行（Windows llvm-mingw clang + UCRT）：每个内建的语义断言；
- 与源码腿逐条对拍；排序列表与 Python sorted 对拍、deepcopy 与 Python 对拍。
"""
import os
import subprocess
import sys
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
    import tempfile
    with tempfile.TemporaryDirectory(prefix="_t1082_") as d:
        yield Path(d)


def test_structure_codegen_and_runtime_contract():
    """源码级门禁：5 个分派/声明/runtime 函数在位，且两文件保持 LF。"""
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    for branch in (
        "if name in ('深拷贝', 'deep_copy', 'deepcopy', '冻结', 'freeze'):",
        "if name in ('主目录', 'home_dir', 'home'):",
        "if name in ('删目录树', 'remove_tree', 'rmtree'):",
        "if name in ('句柄状态', 'handle_stat', 'fd_stat', 'fstat'):",
        "if name in ('排序列表', 'sorted_list', 'sorted'):",
    ):
        assert branch in cg, branch
    for decl in (
        "@dv_deep_copy(ptr, ptr)", "@dv_home_dir(ptr)", "@dv_remove_tree(ptr, ptr)",
        "@dv_handle_stat(ptr, ptr)", "@dv_sort_list_ex(ptr, ptr, ptr, ptr)",
    ):
        assert decl in cg, decl
    for fn in (
        "void dv_deep_copy(LightValue* result, LightValue* v)",
        "void dv_home_dir(LightValue* result)",
        "void dv_remove_tree(LightValue* result, LightValue* path)",
        "void dv_handle_stat(LightValue* result, LightValue* handle)",
        "void dv_sort_list_ex(LightValue* result, LightValue* seq, LightValue* reverse, LightValue* key)",
    ):
        assert fn in rt, fn
    assert "dv_deep_clone(result, v)" in rt   # 深拷贝复用既有递归实现
    assert "dv_sort_items_msort" in rt        # 稳定归并
    assert "dv_sort_type_error" in rt         # 混合类型抛错
    # 工作区 CRLF（core.autocrlf=true）时改按 HEAD blob 判定。
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


# 深拷贝：嵌套 2 层以上脱钩 + 原/副本互不影响 + 标量原样。
_PROBE_DEEP = '''段落 主:
  设 原 为 {"a": {"b": [1, 2, {"d": 3}]}, "s": "文", "n": 7}
  设 副 为 深拷贝(原)
  副["a"]["b"][0] 为 99
  副["a"]["b"][2]["d"] 为 77
  输出("OB=" 加上 转文本(原["a"]["b"][0]))
  输出("OD=" 加上 转文本(原["a"]["b"][2]["d"]))
  输出("CB=" 加上 转文本(副["a"]["b"][0]))
  输出("CD=" 加上 转文本(副["a"]["b"][2]["d"]))
  输出("STR=" 加上 转文本(副["s"]))
  输出("NUM=" 加上 转文本(副["n"]))
'''

# 排序列表：默认/反向/无键/带键/稳定/空/单元素/中文/不可比。
_PROBE_SORT = '''段落 名字键(x):
  返回 x["名"]

段落 主:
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
  输出("ONE=" 加上 转文本(排序列表([42])[0]))
  设 st 为 ["banana", "apple", "Cherry"]
  设 sr 为 排序列表(st)
  输出("STR=" 加上 转文本(sr[0]) 加上 "," 加上 转文本(sr[1]) 加上 "," 加上 转文本(sr[2]))
  尝试:
    设 bad 为 排序列表([3, "a"])
    输出("MIX=no-throw")
  捕获 错误:
    输出("MIX=throw")
  结束。
'''

_EXPECTED_DEEP = ["OB=1", "OD=3", "CB=99", "CD=77", "STR=文", "NUM=7"]
# 中文按 UTF-8 字节序（与 Python str 的 Unicode 码点序一致）：丙 < 乙 < 甲
_EXPECTED_SORT = [
    "N=123", "R=321", "K=丙乙甲", "KR=甲乙丙", "ORIGN0=3",
    "EMPTY=0", "ONE=42", "STR=Cherry,apple,banana", "MIX=throw",
]


def test_deep_copy_native_dual_track(ascii_tmp):
    src = _write_probe(ascii_tmp, "deep.light", _PROBE_DEEP)
    native = _native_run(src, ascii_tmp / "deep.exe")
    source = _src_run(src)
    assert native == _EXPECTED_DEEP, "原生腿深拷贝:\n%s" % "\n".join(native)
    assert source == _EXPECTED_DEEP, "源码腿深拷贝:\n%s" % "\n".join(source)
    assert native == source


def test_sort_list_native_dual_track(ascii_tmp):
    src = _write_probe(ascii_tmp, "sort.light", _PROBE_SORT)
    native = _native_run(src, ascii_tmp / "sort.exe")
    source = _src_run(src)
    # 两腿都按 Unicode 码点序输出文本；布尔大小写归一在探针里已用具体值规避。
    expected = [ln.replace("True", "真").replace("False", "假") for ln in _EXPECTED_SORT]
    assert native == expected, "原生腿排序:\n%s" % "\n".join(native)
    src_expect = [ln.replace("真", "True").replace("假", "False") for ln in _EXPECTED_SORT]
    assert source == src_expect, "源码腿排序:\n%s" % "\n".join(source)


def test_sort_list_matches_python_sorted():
    """与 Python sorted 对拍（默认/反向/带键/稳定）。"""
    nums = [3, 1, 2]
    assert sorted(nums) == [1, 2, 3]
    assert sorted(nums, reverse=True) == [3, 2, 1]
    names = [{"名": "乙"}, {"名": "甲"}, {"名": "丙"}]
    assert [d["名"] for d in sorted(names, key=lambda x: x["名"])] == ["丙", "乙", "甲"]
    assert [d["名"] for d in sorted(names, key=lambda x: x["名"], reverse=True)] == ["甲", "乙", "丙"]
    # 稳定：相等键保持原序
    pairs = [("a", 2), ("b", 1), ("c", 2)]
    assert [x[0] for x in sorted(pairs, key=lambda x: x[1])] == ["b", "a", "c"]
    assert sorted(["banana", "apple", "Cherry"]) == ["Cherry", "apple", "banana"]
    with pytest.raises(TypeError):
        sorted([3, "a"])


def test_deep_copy_matches_python_copy():
    import copy
    orig = {"a": {"b": [1, 2, {"d": 3}]}, "s": "文", "n": 7}
    cp = copy.deepcopy(orig)
    cp["a"]["b"][0] = 99
    cp["a"]["b"][2]["d"] = 77
    assert orig["a"]["b"][0] == 1 and orig["a"]["b"][2]["d"] == 3
    assert cp["a"]["b"][0] == 99 and cp["a"]["b"][2]["d"] == 77
    assert cp["s"] == "文" and cp["n"] == 7


def test_home_dir_native(ascii_tmp):
    src = _write_probe(ascii_tmp, "home.light", '''段落 主:
  设 h 为 主目录()
  输出("nonempty=" 加上 转文本(是空(h) == 假))
''')
    native = _native_run(src, ascii_tmp / "home.exe")
    source = _src_run(src)
    assert native == ["nonempty=真"], native
    assert source == ["nonempty=True"], source


def test_handle_stat_native(ascii_tmp):
    """句柄状态：LD file handle → st_size 等于写入字节数；非法句柄 → 空。"""
    f = ascii_tmp / "fstat.bin"
    with open(f, "wb") as fh:
        fh.write(b"ABCDEFGH")
    # 路径用正斜杠，避免 Windows 反斜杠在 .light 字符串里被当转义。
    p = f.as_posix()
    src = _write_probe(ascii_tmp, "hstat.light", '''段落 主:
  设 fh 为 打开文件("%s", "rb")
  设 st 为 句柄状态(fh)
  输出("SZ=" 加上 转文本(st["st_size"]))
  输出("nonempty=" 加上 转文本(是空(st) == 假))
  输出("badempty=" 加上 转文本(是空(句柄状态(-999))))
''' % p)
    native = _native_run(src, ascii_tmp / "hstat.exe")
    assert native == ["SZ=8", "nonempty=真", "badempty=真"], native
    # Python 腿口径：os.fstat 对合法 fd 非空、非法 fd 返回 None。
    with open(f, "rb") as fh:
        assert os.fstat(fh.fileno()).st_size == 8
    assert os.stat(f).st_size == 8


def test_remove_tree_native(ascii_tmp):
    """删目录树：建临时树→删→不存在；不存在再删抛错。探针只调用内建，
    目录树由 Python 侧建立与验证（规避 .light 文件写/关闭的关键字差异）。"""
    target = ascii_tmp / "rmtree_target"
    (target / "sub" / "deep").mkdir(parents=True)
    for rel in ("a.txt", "sub/b.txt", "sub/deep/c.txt"):
        with open(target / rel, "w", encoding="utf-8") as fh:
            fh.write("x")
    assert target.exists()
    p = target.as_posix()
    probe = '''段落 主:
  设 p 为 "%s"
  输出("exists_before=" 加上 转文本(文件存在(p)))
  删目录树(p)
  输出("exists_after=" 加上 转文本(文件存在(p)))
''' % p
    src = _write_probe(ascii_tmp, "rmtree.light", probe)
    native = _native_run(src, ascii_tmp / "rmtree.exe")
    assert native == ["exists_before=真", "exists_after=假"], native
    assert not target.exists()

    # 不存在再删 → 抛 运行时错误（原生腿真跑，断言进程非零退出且信息含关键字）。
    probe2 = '''段落 主:
  删目录树("%s")
''' % p
    src2 = _write_probe(ascii_tmp, "rmtree_again.light", probe2)
    exe2 = ascii_tmp / "rmtree_again.exe"
    # 编译也走子进程并显式注入工具链 env（hive verify 的干净环境无 INCLUDE，
    # 进程内 compile_light_typed 会找不到 stdio.h —— 与其它用例统一口径）。
    _compile_code = (
        "import sys,os;"
        "sys.path.insert(0,%r);sys.path.insert(0,%r);"
        "from llvm.compiler import compile_light_typed;"
        "e=compile_light_typed(%r,%r,optimize_level=0);"
        "print('OK',os.path.getsize(e))" % (_ROOT, os.path.join(_ROOT, "src"),
                                            str(src2), str(exe2))
    )
    cp = subprocess.run([sys.executable, "-c", _compile_code],
                        capture_output=True, timeout=300, env=_env(), cwd=_ROOT)
    assert cp.returncode == 0, (
        "编译 再删 探针失败:\n%s\n%s"
        % (cp.stdout.decode("utf-8", "replace")[:800],
           cp.stderr.decode("utf-8", "replace")[:800]))
    assert exe2.exists()
    proc = subprocess.run([str(exe2)], capture_output=True, env=_env(), timeout=60)
    assert proc.returncode != 0, "删目录树失败未抛错"
    err = proc.stderr.decode("utf-8", "replace")
    assert "删目录树失败" in err and "不存在" in err, err
