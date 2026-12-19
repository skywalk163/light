# -*- coding: utf-8 -*-
"""T-1115 门禁：原生内建 `读取行()`（stdin 读一行、去尾 \\r\\n、EOF 返回空串）。

## 语义源
`light-merge/stdlib/builtins.py` / `lightharness/stdlib/builtins.py`：
`def 读取行() -> str: return sys.stdin.readline().rstrip('\\r\\n')`
即读一行并去掉行尾 \\r/\\n；EOF/空行返回 ""；无换行末行返回该行内容。

## 实现
`src/llvm/codegen_typed.py` 的 `输入/input` 分支扩为
`('输入', 'input', '读取行', 'read_line')`，复用 runtime `dv_input`
（fgets 读 stdin 一行、剥尾部 \\n 与 \\r，EOF 返回 ""）。不触碰
`readline/读取一行` 文件句柄方法分支。

## 覆盖
- 结构门禁：codegen 分派含 读取行 且走 dv_input；文件 LF；
- 原生真编译 + 真跑（subprocess 喂 stdin）：LF / CRLF / 空行 / 无换行末行 /
  立即 EOF / 中文 UTF-8 / 保留行内空格；与源码腿逐行一致；
- 输入() 回归（原生腿与源码腿一致）；
- 长行（>4095 字节）行为如实记录：fgets 4096 缓冲按 4095 字节分块；
- 消费方复测：lightharness/src/web服务器.light 不再报 `未定义的段落：读取行`。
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

_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("LIGHT_MERGE", _ROOT)
    if os.name == "nt":
        tmp = r"G:\t"
        if os.path.isdir(tmp):
            env.setdefault("TMP", tmp)
            env.setdefault("TEMP", tmp)
        if not env.get("INCLUDE"):
            lc = env.get("LIGHT_CLANG", "")
            root = None
            if lc:
                p = Path(lc)
                if p.name.lower() in ("clang.exe", "clang", "clang++.exe", "clang++"):
                    root = p.parent.parent
            if root is not None and (root / "include").is_dir():
                env["INCLUDE"] = str(root / "include")
    return env


def _lines(text: str):
    return [ln.rstrip("\r") for ln in text.replace("\r\n", "\n").strip().split("\n")]


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


_COMPILE_SNIPPET = (
    "import os, sys\n"
    "ROOT, SRC, EXE = sys.argv[1], sys.argv[2], sys.argv[3]\n"
    "for p in (ROOT, os.path.join(ROOT, 'src')):\n"
    "    if p not in sys.path:\n"
    "        sys.path.insert(0, p)\n"
    "from llvm.compiler import compile_light_typed\n"
    "out = compile_light_typed(SRC, EXE, optimize_level=0)\n"
    "assert out and os.path.isfile(out), out\n"
    "print('COMPILE_OK')\n"
)


def _compile_native(src: Path, exe: Path, timeout=360):
    proc = subprocess.run(
        [sys.executable, "-c", _COMPILE_SNIPPET, _ROOT, str(src), str(exe)],
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0 and "COMPILE_OK" in out, (
        "原生腿编译失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, out[-1500:], err[-3000:])
    )
    assert exe.is_file(), "未产出可执行文件: %s" % exe
    return exe


def _native_run_input(exe: Path, stdin_text: str, timeout=120):
    # 关键：stdin 必须走字节（text=True 在 Windows 会把 \n 再翻成 \r\n，CRLF 变 \r\r\n）
    proc = subprocess.run(
        [str(exe)], input=stdin_text.encode("utf-8"),
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, (
        "原生运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, out[:1500], err[:1500])
    )
    return _lines(out)


def _src_run_input(src: Path, stdin_text: str, timeout=180):
    proc = subprocess.run(
        [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
        input=stdin_text.encode("utf-8"),
        capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, (
        "源码腿运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, out[-1500:], err[-2500:])
    )
    return _lines(out)


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1115_") as d:
        yield Path(d)


# ---------------------------------------------------------------- 结构门禁
def test_structure_dispatch_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    assert "if name in ('输入', 'input', '读取行', 'read_line'):" in cg, (
        "codegen_typed.py 缺少 读取行 内建分派"
    )
    i = cg.find("if name in ('输入', 'input', '读取行', 'read_line'):")
    body = cg[i:i + 400]
    assert "call void @dv_input" in body, "读取行 应复用 dv_input 路径"
    # 文件句柄 readline/读取一行 分支不得被改坏
    assert "if name in ('readline', '读取一行'):" in cg
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    assert "void dv_input(LightValue* result)" in rt
    for path in (Path(_CODEGEN), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            # 本机 core.autocrlf=true 时工作树可能是 CRLF；以 git 入库 blob 为准须为 LF
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


# ---------------------------------------------------------------- 原生真编译 + 真跑
_PROBE = '''段落 主:
  设 行一 为 读取行()
  打印("R1=[" + 行一 + "]")
  设 行二 为 读取行()
  打印("R2=[" + 行二 + "]")
  设 行三 为 读取行()
  打印("R3=[" + 行三 + "]")
  设 行四 为 读取行()
  打印("R4=[" + 行四 + "]")
'''


def _expected(vals):
    return ["R%d=[%s]" % (i + 1, v) for i, v in enumerate(vals)]


_CASES = [
    ("lf", "abc\ndef\n", ["abc", "def", "", ""]),
    ("crlf", "abc\r\ndef\r\n", ["abc", "def", "", ""]),
    ("empty_lines", "\n\r\n", ["", "", "", ""]),
    ("no_trailing_newline", "xyz", ["xyz", "", "", ""]),
    ("immediate_eof", "", ["", "", "", ""]),
    ("chinese_utf8", "中文行一\n第二行\r\n末尾", ["中文行一", "第二行", "末尾", ""]),
    ("keep_inner_spaces", " a b \n", [" a b ", "", "", ""]),
    ("mixed_order", "甲\n\n\r\n乙\r\n", ["甲", "", "", "乙"]),
]


def test_readline_native_and_source_match(ascii_tmp):
    src = _write_probe(ascii_tmp, "readline_probe.light", _PROBE)
    exe = _compile_native(src, ascii_tmp / "readline_probe.exe")
    for name, stdin_text, vals in _CASES:
        exp = _expected(vals)
        native = _native_run_input(exe, stdin_text)
        assert native == exp, "%s 原生腿:\n%s" % (name, "\n".join(native))
        source = _src_run_input(src, stdin_text)
        assert source == exp, "%s 源码腿:\n%s" % (name, "\n".join(source))
        assert native == source


# ---------------------------------------------------------------- 输入() 回归
_INPUT_PROBE = '''段落 主:
  设 甲 为 输入()
  打印("I1=[" + 甲 + "]")
  设 乙 为 输入()
  打印("I2=[" + 乙 + "]")
'''


def test_input_builtin_not_regressed(ascii_tmp):
    src = _write_probe(ascii_tmp, "input_probe.light", _INPUT_PROBE)
    exe = _compile_native(src, ascii_tmp / "input_probe.exe")
    exp = ["I1=[han]", "I2=[zi]"]
    native = _native_run_input(exe, "han\nzi\r\n")
    assert native == exp, "原生腿 输入():\n%s" % "\n".join(native)
    source = _src_run_input(src, "han\nzi\r\n")
    assert source == exp, "源码腿 输入():\n%s" % "\n".join(source)


# ------------------------------------------------- 长行（>4095 字节）行为如实记录
def test_long_line_chunked_at_4095_bytes(ascii_tmp):
    """dv_input 用 char buf[4096] + fgets：超过 4095 字节的行会按 4095 字节分块，
    第二块被下一次 读取行() 读走（与 Python readline 整行返回不同，如实钉住）。"""
    src = _write_probe(ascii_tmp, "long_probe.light", _PROBE)
    exe = _compile_native(src, ascii_tmp / "long_probe.exe")
    native = _native_run_input(exe, "a" * 5000 + "\n")
    assert len(native) == 4, native
    v1 = native[0][len("R1=["):-1]
    v2 = native[1][len("R2=["):-1]
    assert v1 == "a" * 4095, "首块应为 4095 字节，实际 %d" % len(v1)
    assert v2 == "a" * 905, "次块应为剩余 905 字节，实际 %d" % len(v2)
    assert native[2] == "R3=[]" and native[3] == "R4=[]"


# ---------------------------------------------------------------- 消费方复测
def _find_lightharness_root():
    env_dir = os.environ.get("LIGHTHARNESS_DIR", "").strip()
    cands = []
    if env_dir:
        cands.append(env_dir)
    here = Path(_ROOT).resolve()
    for anc in [here] + list(here.parents):
        cands.append(str(anc / "lightharness"))
        cands.append(str(anc / "duan-light-merge" / "lightharness"))
    cands.append(r"G:\dswork\duan-light-merge\lightharness")
    for c in cands:
        if c and os.path.isfile(os.path.join(c, "src", "web服务器.light")):
            return os.path.normpath(c)
    return None


def test_lightharness_web_server_no_longer_reports_readline(ascii_tmp):
    lh = _find_lightharness_root()
    if lh is None:
        pytest.skip("未找到 lightharness 兄弟仓（非本机布局），消费方复测由主线执行")
    out_exe = str(ascii_tmp / "web_server.exe")
    script = (
        "import os, sys\n"
        "LH, OUT = sys.argv[1], sys.argv[2]\n"
        "sys.path.insert(0, os.path.join(LH, 'native_stubs'))\n"
        "import dual_track as dt\n"
        "paths = dt.native_leg_paths(include_gate0=False) + [\n"
        "    os.path.join(LH, 'src'), os.path.join(LH, 'stdlib')]\n"
        "try:\n"
        "    p = dt.compile_native_light(\n"
        "        os.path.join(LH, 'src', 'web服务器.light'), OUT,\n"
        "        search_paths=paths, optimize_level=0)\n"
        "except Exception as e:\n"
        "    print('COMPILE_FAIL')\n"
        "    print(type(e).__name__ + ': ' + str(e)[-1500:])\n"
        "else:\n"
        "    print('COMPILE_OK')\n"
        "    print('BYTES=' + str(os.path.getsize(p)))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, lh, out_exe],
        capture_output=True, timeout=900, env=_env(), cwd=_ROOT,
    )
    out = proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")
    assert "未定义的段落：读取行" not in out, "web服务器 仍报 未定义的段落：读取行:\n" + out[-1500:]
    assert ("COMPILE_OK" in out) or ("COMPILE_FAIL" in out), out[-1500:]
    if "COMPILE_OK" in out:
        assert os.path.isfile(out_exe) and os.path.getsize(out_exe) > 0