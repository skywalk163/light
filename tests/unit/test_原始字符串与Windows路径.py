# -*- coding: utf-8 -*-
"""T-0785 原始字符串 + Windows 路径字面量回归。

## 为什么单独一张表

光明原来只有一种字符串字面量，`\\t`/`\\n`/`\\a`/`\\U` 一律按转义翻译。任何 Windows
用户写 `读取文件("C:\\temp\\a.txt")` 都会被**静默**读成 `C:` + TAB + `emp...`：
不报错，只是路径不存在，于是 `目录大小()` 按 stdlib 的容错口径返回 0。

现在语言有原始字符串 `r"…"`（`_tokenize_string(raw=True)`），本文件钉住三件事：

1. **四种会被吃掉的组合都保留**：`\\t` `\\n` `\\a` `\\U`；
2. **两条腿都要保留**：转译腿（cli/light.py run）与原生腿（--backend llvm-typed）；
   原生腿另有 IR 层静态断言（常量池里反斜杠必须按 `\\5C` 转义）；
3. **真实目录上的病灶复现**：用名字里含真反斜杠的目录（POSIX 上 `\\` 是合法文件名字符），
   原始字符串能算出正确字节数，普通字面量算成 0 —— 与 Windows `TEMP=G:\\t` 同一条路。

原生腿需要 LLVM 15+（IR 用不透明指针 `ptr`）；本机 clang 低于 15 时相关用例 skip，
**不会**用 skip 冒充通过：skip 原因里写明版本。
"""
import os
import re
import subprocess
import sys
import tempfile

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ── 跑一条光明源码 ────────────────────────────────────────────────────
def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _跑(源码, 后端=None, timeout=300):
    """真起 CLI 进程，返回 (rc, stdout, stderr)。后端 None = 转译腿。"""
    with tempfile.TemporaryDirectory(prefix="_raw_str_") as d:
        src = os.path.join(d, "main.light")
        with open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write(源码)
        cmd = [sys.executable, os.path.join("cli", "light.py"), "run", src]
        if 后端:
            cmd += ["--backend", 后端, "--optimize", "O0"]
        got = subprocess.run(cmd, capture_output=True, timeout=timeout,
                             env=_env(), cwd=_ROOT)
    return (got.returncode,
            got.stdout.decode("utf-8", "replace").replace("\r\n", "\n"),
            got.stderr.decode("utf-8", "replace"))


def _clang_主版本():
    """本机 clang 的 LLVM 大版本；找不到 clang 返回 0。"""
    try:
        from llvm.compiler import find_clang
        clang = find_clang()
    except Exception:
        return 0
    if not clang:
        return 0
    try:
        out = subprocess.run([clang, "--version"], capture_output=True,
                             text=True, timeout=30).stdout
    except Exception:
        return 0
    m = re.search(r"version\s+(\d+)", out or "")
    return int(m.group(1)) if m else 0


_CLANG版本 = _clang_主版本()
_需要原生腿 = pytest.mark.skipif(
    _CLANG版本 < 15,
    reason=(f"本机 clang={_CLANG版本 or '无'}，原生腿 IR 用不透明指针 ptr，"
            "需要 LLVM 15+ 才能编译；本机无法真跑原生腿（不是用例失败）"),
)


# ── 探针：四种会被转义吃掉的组合 ──────────────────────────────────────
_四种探针 = (
    "段落 主():\n"
    '  输出(r"C:\\t\\x")\n'
    '  输出(r"C:\\n\\x")\n'
    '  输出(r"C:\\a\\x")\n'
    '  输出(r"C:\\U\\x")\n'
    "结束。\n"
)

_期望四种 = [
    r"C:\t\x",
    r"C:\n\x",
    r"C:\a\x",
    r"C:\U\x",
]


def test_原始字符串四种转义逐字保留_转译腿():
    rc, out, err = _跑(_四种探针)
    assert rc == 0, f"转译腿 rc={rc}\nstderr={err[:2000]}"
    assert out.splitlines() == _期望四种, (
        "原始字符串被转义翻译了（应当逐字保留反斜杠）\n"
        f"实际={out.splitlines()}\n期望={_期望四种}")


@_需要原生腿
def test_原始字符串四种转义逐字保留_原生腿():
    rc, out, err = _跑(_四种探针, 后端="llvm-typed")
    assert rc == 0, f"原生腿 rc={rc}\nstderr={err[:3000]}"
    assert out.splitlines() == _期望四种, (
        "原生腿把原始字符串的转义翻译了\n"
        f"实际={out.splitlines()}\n期望={_期望四种}")


def test_普通字符串仍按转义表翻译():
    """对照组：不加 r 前缀时 `\\t` 仍必须是 TAB —— 不许为了让 Windows 路径好写，
    把既有转义语义整体取消。"""
    源码 = ("段落 主():\n"
            '  输出("C:\\t\\x")\n'
            "结束。\n")
    rc, out, err = _跑(源码)
    assert rc == 0, f"rc={rc}\nstderr={err[:2000]}"
    # `\t`→TAB、`\x` 后面不是两位十六进制 → 只保留 x（既有口径，见 lexer 1911-1948）
    期望 = ["C:" + "\t" + "x"]
    assert out.splitlines() == 期望, (
        f"普通字面量的 \\t 应当仍是 TAB，实际={out.splitlines()!r} 期望={期望!r}")


def test_双反斜杠与原始字符串等价():
    """`"C:\\\\t\\\\x"`（双反斜杠）与 `r"C:\\t\\x"` 必须得同一个值。"""
    源码 = ("段落 主():\n"
            '  输出("C:\\\\t\\\\x")\n'
            '  输出(r"C:\\t\\x")\n'
            "结束。\n")
    rc, out, err = _跑(源码)
    assert rc == 0, f"rc={rc}\nstderr={err[:2000]}"
    行 = out.splitlines()
    assert 行 == [r"C:\t\x", r"C:\t\x"], f"两写法不等价：{行!r}"


def test_中文引号也支持原始前缀():
    """`r「…」` / `r『…』` 不能退化成「调用函数 r」。"""
    源码 = ("段落 主():\n"
            "  输出(r「C:\\t\\x」)\n"
            "  输出(r『C:\\n\\x』)\n"
            "结束。\n")
    rc, out, err = _跑(源码)
    assert rc == 0, f"rc={rc}\nstderr={err[:2000]}"
    assert out.splitlines() == [r"C:\t\x", r"C:\n\x"], out.splitlines()


# ── 真实目录：Windows 病灶在 POSIX 上等价复现 ─────────────────────────
def _造带反斜杠的目录():
    """建一个名字里含**真反斜杠**的目录（POSIX 上 `\\` 只是普通文件名字符）。

    目录名里放 `\\t` `\\U`：普通字面量会把 `\\t` 翻成 TAB、`\\U` 吃掉后续字符，
    路径当场失效；原始字符串则原样命中。这与 Windows `TEMP=G:\\t` 的失效方式同源。
    """
    base = tempfile.mkdtemp(prefix="_raw_dirsize_")
    目录 = os.path.join(base, "win\\t\\U_path")
    os.makedirs(目录)
    with open(os.path.join(目录, "a.txt"), "w") as f:
        f.write("12345")          # 5 字节
    with open(os.path.join(目录, "b.txt"), "w") as f:
        f.write("1234567890")     # 10 字节
    return base, 目录, 15


def test_目录大小_原始字符串命中_普通字面量归零_转译腿():
    base, 目录, 期望 = _造带反斜杠的目录()
    try:
        源码 = (
            "从 高级文件 导入 目录大小\n"
            "段落 主:\n"
            f'  输出(目录大小(r"{目录}"))\n'
            f'  输出(目录大小("{目录}"))\n'
        )
        rc, out, err = _跑(源码)
        assert rc == 0, f"rc={rc}\nstderr={err[:2000]}"
        行 = out.splitlines()
        assert 行[0] == str(期望), (
            f"原始字符串应算出 {期望} 字节，实际={行[0]!r}（路径被改写？）")
        assert 行[1] == "0", (
            f"普通字面量本应把路径改坏、返回 0（这正是 T-0785 的病灶），实际={行[1]!r}")
    finally:
        import shutil
        shutil.rmtree(base, ignore_errors=True)


@_需要原生腿
def test_目录大小_原始字符串命中_普通字面量归零_原生腿():
    base, 目录, 期望 = _造带反斜杠的目录()
    try:
        源码 = (
            "从 高级文件 导入 目录大小\n"
            "段落 主:\n"
            f'  输出(目录大小(r"{目录}"))\n'
            f'  输出(目录大小("{目录}"))\n'
        )
        rc, out, err = _跑(源码, 后端="llvm-typed")
        assert rc == 0, f"原生腿 rc={rc}\nstderr={err[:3000]}"
        行 = out.splitlines()
        assert 行[0] == str(期望), f"原生腿原始字符串应算出 {期望}，实际={行[0]!r}"
        assert 行[1] == "0", f"原生腿普通字面量应返回 0，实际={行[1]!r}"
    finally:
        import shutil
        shutil.rmtree(base, ignore_errors=True)


# ── 原生腿 IR 层：反斜杠必须按 \5C 写进常量池 ──────────────────────────
def test_原生腿IR把反斜杠转义成5C():
    """不依赖 clang 的静态证据：原始字符串进 IR 常量池时 `\\` 必须是 `\\5C`，
    否则 LLVM 会把 `\\t` 当它自己的转义序列，值又会被改一次。"""
    with tempfile.TemporaryDirectory(prefix="_raw_ir_") as d:
        src = os.path.join(d, "main.light")
        out_ll = os.path.join(d, "main.ll")
        with open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write('段落 主():\n  输出(r"C:\\t\\Users")\n结束。\n')
        got = subprocess.run(
            [sys.executable, "-m", "cli.light_unified", "compile", src,
             "--target", "llvm", "-o", out_ll],
            capture_output=True, timeout=300, env=_env(), cwd=_ROOT)
        assert got.returncode == 0, got.stderr.decode("utf-8", "replace")[-2000:]
        with open(out_ll, encoding="utf-8") as f:
            ir = f.read()
    assert r"C:\5Ct\5CUsers\00" in ir, (
        "IR 常量池里反斜杠没有按 \\5C 转义，原生腿的原始字符串会被 LLVM 再转义一次")


# ── 口径钉：中文引号本来就是字面量；大写转义不识别 ─────────────────────
def test_中文引号是字面量_不翻译转义():
    """`「…」` / `『…』` 走的是字面量路径：`\\t` 不会变成 TAB。

    这是既有口径（不是本卡引入的）。`r「…」` 与 `「…」` 等价，加 `r` 只是让解析器
    走前缀分派；把它写成「带 r 才保留反斜杠」会让用中文引号写正则的既有代码被误解。
    """
    源码 = ("段落 主():\n"
            '  输出(「C:\\t\\x」)\n'
            '  输出(r「C:\\t\\x」)\n'
            '  输出("C:\\t\\x")\n'
            "结束。\n")
    rc, out, err = _跑(源码)
    assert rc == 0, f"rc={rc}\nstderr={err[:2000]}"
    行 = out.splitlines()
    assert 行[0] == r"C:\t\x", f"中文引号不该翻译转义，实际={行[0]!r}"
    assert 行[1] == r"C:\t\x", f"r「…」应与「…」同值，实际={行[1]!r}"
    # 对照组：ASCII 双引号仍按转义表走（`\x` 不足两位 → 丢反斜杠留 x）
    assert 行[2] == "C:" + "\t" + "x", f"普通字符串仍须翻译 \\t，实际={行[2]!r}"


def test_大写转义不识别_默认Windows临时目录因此不坏():
    """`\\T` `\\U` `\\A` 都不是转义 —— 这解释了 L-263 的证据边界。

    卡面一度判断「CI 默认临时目录 `C:\\Users\\…\\AppData\\Local\\Temp` 含 `\\U`/`\\A`，
    属同类破坏」，实测是错的：大写不在转义表里，只有末尾 `\\x`（不足两位十六进制）
    会丢反斜杠。把这些钉住，避免下次再把「大写」当病灶、把 CI 绿当成修复。
    """
    源码 = ("段落 主():\n"
            '  输出("C:\\Users\\x")\n'
            '  输出("A\\Temp\\B")\n'
            '  输出("C:\\U\\x")\n'
            "结束。\n")
    rc, out, err = _跑(源码)
    assert rc == 0, f"rc={rc}\nstderr={err[:2000]}"
    assert out.splitlines() == [r"C:\Usersx", r"A\Temp\B", r"C:\Ux"], (
        f"大写转义不该被翻译；实际={out.splitlines()!r}")
