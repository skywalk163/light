# -*- coding: utf-8 -*-
"""T-1123：原生内建补齐② `文本`/`冻结`/`复制目录`/`查找目录列表`。

## 背景
- `文本` 是 light `str()` 类型转换内建别名，原生 codegen 转文本分支缺 `文本`，
  导致 lightharness 多模块首错 `未定义的段落：文本`；
- `冻结` 对齐 `stdlib/builtins.py:875`（copy.deepcopy）；
- `复制目录` 对齐 builtins.py:2060（shutil.copytree 最小集合）；
- `查找目录列表(路径, 样式=None, 递归=False)` 对齐 builtins.py:2135：
  样式缺省 -> os.listdir 条目名；样式非空 -> fnmatch 匹配文件名返回完整路径，
  递归=真遍历子目录只收文件。

## 实现
- `codegen_typed.py`：转文本别名加入 `文本`；深拷贝别名加入 `冻结/freeze`；
  新增 `复制目录` 分派（dv_copy_dir）与 `查找目录列表` 分派（dv_find_dir_list）。
- `runtime_typed.c`：新增 `dv_copy_dir`（递归复制目录树）与 `dv_find_dir_list`
  （复用现有 `dv_glob_match_impl`、`dv_list_dir` 语义）。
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

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        lc = env.get("LIGHT_CLANG", "")
        root = None
        if lc:
            p = Path(lc)
            if p.name.lower() in ("clang.exe", "clang", "clang++.exe", "clang++"):
                root = p.parent.parent
        if root is not None and (root / "include").is_dir():
            env.setdefault("LIGHT_CLANG", str(root / "bin" / "clang.exe"))
            env["INCLUDE"] = str(root / "include")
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


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1123_") as d:
        yield Path(d)


def test_structure_codegen_runtime_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    assert "'文本'" in cg and "if name in ('转文本', 'to_string', '转字符串', '转串', 'str', '文本'):" in cg
    assert "if name in ('深拷贝', 'deep_copy', 'deepcopy', '冻结', 'freeze'):" in cg
    assert "if name in ('复制目录', 'copy_dir', 'copytree'):" in cg
    assert "if name in ('查找目录列表', 'find_dir_list', 'list_dir_match'):" in cg
    assert "declare i32 @dv_copy_dir(ptr, ptr)" in cg
    assert "declare void @dv_find_dir_list(ptr, ptr, ptr, i64)" in cg
    assert "int dv_copy_dir(const char* src, const char* dst)" in rt
    assert "void dv_find_dir_list(LightValue* result, const char* path, LightValue* pattern, int64_t recursive)" in rt
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


def test_text_and_freeze_native(ascii_tmp):
    probe = '''段落 主:
  输出("T1=" 加上 文本(123))
  输出("T2=" 加上 文本(真))
  输出("T3=" 加上 文本("abc"))
  设 原 为 ["甲": ["乙": 1]]
  设 副 为 冻结(原)
  副["甲"]["乙"] = 2
  输出("FZ=" 加上 文本(原["甲"]["乙"]))
''' % {}
    src_file = _write_probe(ascii_tmp, "text_freeze.light", probe)
    out = _native_run(src_file, ascii_tmp / "text_freeze.exe")
    joined = "\n".join(out)
    assert "T1=123" in joined, joined
    assert "T2=真" in joined or "T2=True" in joined, joined
    assert "T3=abc" in joined, joined
    assert "FZ=1" in joined, joined


def test_copy_dir_and_find_dir_list_native(ascii_tmp):
    root_dir = ascii_tmp / "srcroot"
    sub = root_dir / "sub"
    sub.mkdir(parents=True)
    (root_dir / "a.txt").write_text("A", encoding="utf-8", newline="\n")
    (root_dir / "b.log").write_text("B", encoding="utf-8", newline="\n")
    (sub / "c.txt").write_text("C", encoding="utf-8", newline="\n")
    dst_dir = ascii_tmp / "dstroot"
    src_posix = root_dir.as_posix()
    dst_posix = dst_dir.as_posix()
    probe = '''段落 主:
  设 r 为 复制目录("%(src)s", "%(dst)s")
  输出("COPY=" 加上 转字符串(r))
  输出("DST_A=" 加上 转字符串(读取文件("%(dst)s/a.txt")))
  输出("DST_SUB_C=" 加上 转字符串(读取文件("%(dst)s/sub/c.txt")))
  设 顶层 为 查找目录列表("%(src)s", "*.txt", 假)
  输出("TOP_LEN=" 加上 转字符串(列表长度(顶层)))
  输出("TOP_HAS_A=" 加上 转字符串(字符串包含(顶层[0], "a.txt")))
  设 递归 为 查找目录列表("%(src)s", "*.txt", 真)
  输出("REC_LEN=" 加上 转字符串(列表长度(递归)))
  设 全部 为 查找目录列表("%(src)s")
  输出("ALL_LEN=" 加上 转字符串(列表长度(全部)))
''' % {"src": src_posix, "dst": dst_posix}
    src_file = _write_probe(ascii_tmp, "dir_ops.light", probe)
    out = _native_run(src_file, ascii_tmp / "dir_ops.exe")
    joined = "\n".join(out)
    assert "COPY=0" in joined, joined
    assert "DST_A=A" in joined, joined
    assert "DST_SUB_C=C" in joined, joined
    assert "TOP_LEN=1" in joined, joined
    assert "TOP_HAS_A=真" in joined or "TOP_HAS_A=True" in joined, joined
    assert "REC_LEN=2" in joined, joined
    assert "ALL_LEN=3" in joined, joined
    assert (dst_dir / "a.txt").read_text(encoding="utf-8") == "A"
    assert (dst_dir / "sub" / "c.txt").read_text(encoding="utf-8") == "C"
    assert not (dst_dir / "b.log").exists() or (dst_dir / "b.log").read_text(encoding="utf-8") == "B"