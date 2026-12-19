# -*- coding: utf-8 -*-
"""T-1121：native runtime 创建目录修复（Windows 盘符绝对路径 + UTF-8 目录名）。

背景：
  lightharness T-1120 的 创建临时目录 调 `创建目录(完整路径)`，真跑目录未落盘。
  最小探针显示 Windows 下 `创建目录("G:/t/x")` / `创建目录("G:\\t\\x")` 返回 -1
  且 `目录存在("G:")=假`：dv_makedirs 从盘符后开始扫描，首个分隔符截出 "G:"，
  `_wstat("G:")` 失败直接 rc=-1；此外 dv_mkdir/_mkdir 走 ANSI，中文目录名会失败。

修复：
  1) dv_makedirs 识别盘符 "X:" 后紧跟分隔符时 start=3，跳过盘符根；
  2) Windows 下 dv_mkdir / dv_mkdir_one 改用 dv_path_to_wide + _wmkdir。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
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


def _assert_lf(path):
    raw = Path(path).read_bytes()
    if b"\r\n" in raw:
        rel = Path(path).resolve().relative_to(Path(_ROOT).resolve()).as_posix()
        blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                              capture_output=True).stdout
        assert blob and b"\r\n" not in blob, "仓库 blob 应保持 LF: " + rel
        return
    assert b"\r\n" not in raw, "文件应保持 LF: " + str(path)


def test_structure_runtime_and_lf():
    src = Path(_RUNTIME).read_text(encoding="utf-8")
    # dv_mkdir / dv_mkdir_one 在 Windows 走宽字符 _wmkdir
    assert src.count("_wmkdir(w)") >= 2
    assert "dv_path_to_wide(path)" in src
    # dv_makedirs 跳过盘符根分隔符
    assert "if (copy[2] == '/' || copy[2] == '\\\\') start = 3;" in src
    _assert_lf(_RUNTIME)
    _assert_lf(__file__)


def test_native_makedirs_absolute_nested_and_utf8(tmp_path):
    base = str(tmp_path).replace("\\", "/")
    target = base + "/a/b/中文作业"
    probe = tmp_path / "probe_makedirs.light"
    probe.write_text(
        '段落 主:\n'
        '  打印("R1=" + 转字符串(创建目录("%s")))\n'
        '  打印("E1=" + 转字符串(目录存在("%s")))\n'
        '  打印("R2=" + 转字符串(创建目录("%s")))\n'
        '  打印("E2=" + 转字符串(目录存在("%s")))\n'
        % (target, target, target, target),
        encoding="utf-8", newline="\n",
    )
    exe = tmp_path / "probe_makedirs.exe"
    try:
        proc = subprocess.run(
            [sys.executable, _HELPER, str(probe), str(exe)],
            capture_output=True, timeout=360, env=_env(), cwd=_ROOT,
        )
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        assert proc.returncode == 0, "rc=%d OUT=%s ERR=%s" % (proc.returncode, out[-1500:], err[-3000:])
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        assert lines == ["R1=0", "E1=真", "R2=0", "E2=真"], lines
        assert os.path.isdir(target), "目录未真实落盘: " + target
    finally:
        shutil.rmtree(str(tmp_path), ignore_errors=True)