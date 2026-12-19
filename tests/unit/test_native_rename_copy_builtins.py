# -*- coding: utf-8 -*-
"""T-1122：原生内建补齐 `重命名(源, 目标)` 与 `复制文件(源, 目标)`。

## 背景
lightharness `src/文件.light` 在原生腿首错前移到 `未定义的段落：重命名`；
源码还调用 `复制文件`。两者在 `stdlib/builtins.py` 为全局内建
（`os.rename` / `shutil.copy2`），light `runtime_typed.c` 已有 `dv_rename_file`
与 `dv_copy_file` 且 codegen 已 declare，但 `_gen_typed_builtin` 无分派分支。

## 实现
`src/llvm/codegen_typed.py` 删除文件分支后新增 `重命名` / `复制文件` 分派，
复用既有 runtime 函数，返回 0 成功 / 非 0 失败（与 删除文件/创建目录 一致）。
不改 runtime、不改 lightharness。

## 测试覆盖
- 结构门禁：分派/声明/runtime 在位，既有 替换文件/原子替换 未受影响，LF；
- 原生真编译真跑：重命名移动文件、复制文件内容一致、返回码 0、源缺失返回非 0；
- Python 父进程核对磁盘终态。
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
    with tempfile.TemporaryDirectory(prefix="_t1122_") as d:
        yield Path(d)


def test_structure_codegen_runtime_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    assert "if name in ('重命名', 'rename', 'os_rename', '重命名文件'):" in cg
    assert "if name in ('复制文件', 'copy_file', 'copyfile'):" in cg
    i = cg.find("if name in ('重命名', 'rename', 'os_rename', '重命名文件'):")
    j = cg.find("if name in ('列出目录', 'list_dir', 'dir_list'):", i)
    assert j > i, "找不到 重命名/复制文件 分支的结束边界"
    body = cg[i:j]
    assert "call i32 @dv_rename_file" in body
    assert "call i32 @dv_copy_file" in body
    assert "declare i32 @dv_rename_file(ptr, ptr)" in cg
    assert "declare i32 @dv_copy_file(ptr, ptr)" in cg
    assert "int dv_rename_file(const char* old_path, const char* new_path)" in rt
    assert "int dv_copy_file(const char* src, const char* dst)" in rt
    # 既有替换语义分支不得被改写
    assert "if name in ('替换文件', 'replace_file', 'os_replace'):" in cg
    assert "if name in ('原子替换', 'atomic_replace'):" in cg
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


def test_rename_and_copy_native(ascii_tmp):
    src = (ascii_tmp / "src.txt").as_posix()
    moved = (ascii_tmp / "moved.txt").as_posix()
    copied = (ascii_tmp / "copied.txt").as_posix()
    missing = (ascii_tmp / "missing.txt").as_posix()
    missing_dst = (ascii_tmp / "missing_dst.txt").as_posix()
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
    src_file = _write_probe(ascii_tmp, "rename_copy.light", probe)
    out = _native_run(src_file, ascii_tmp / "rename_copy.exe")
    joined = "\n".join(out)
    assert "R1=0" in joined, joined
    assert "R2=0" in joined, joined
    assert "CONTENT=hello-rename-copy" in joined, joined
    assert "R3=0" not in joined, "源缺失时 重命名 应返回非 0:\n" + joined
    assert "R4=0" not in joined, "源缺失时 复制文件 应返回非 0:\n" + joined
    assert not os.path.exists(src), "重命名后源应消失"
    assert os.path.exists(moved), "重命名后目标应存在"
    assert os.path.exists(copied), "复制文件后副本应存在"
    with open(copied, encoding="utf-8") as f:
        assert f.read() == "hello-rename-copy"
    with open(moved, encoding="utf-8") as f:
        assert f.read() == "hello-rename-copy"
    assert not os.path.exists(missing_dst), "失败路径不得凭空生成目标"