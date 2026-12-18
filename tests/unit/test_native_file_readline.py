# -*- coding: utf-8 -*-
"""T-1035：批A收口-原生01 —— 修复 open().readline() 原生返回空/循环挂起。

## 根因（最小复现）

`句柄.readline()` 在原生腿**没有任何内建映射**（codegen 只有 read/write/close/seek/tell），
方法调用落 `dv_call_method` 返回 null；打印成「空」，且 `当 行 != ""` 恒真，
于是 `lightharness/stdlib/JSONL.light` 原生冒烟读文件时死循环挂起（T-1002）。

## 修复

1. `src/llvm/runtime_typed.c` 新增 `dv_file_readline(result, handle)`：
   - 读一行（含行尾 `\\n`）；**EOF 返回空串 ""**（不是 null，`当 行 != ""` 才终止）；
   - `\\r\\n` / 单独 `\\r` 归一为 `\\n`（对齐 Python 文本模式 universal newlines，
     Windows CRT 文本模式已折 CRLF，POSIX 侧在此显式归一，两腿一致）；
   - 无效/已关闭句柄返回空串（沿用文件原语静默口径），字符串走 `dv_tmp_alloc`。
2. `src/llvm/codegen_typed.py` 声明 `@dv_file_readline` 并新增内建分派
   `readline` / `读取一行` -> `dv_file_readline`。

## 测试覆盖

- 原生腿首行读取；多行 `当 行 != ""` 循环正常到 EOF 终止（含超时护栏，挂起即红）；
- EOF 立即返回空串（含空文件）；CRLF 文件行尾归一为 `\\n`；
- JSONL 风格写后读回；两腿逐行一致；
- lightharness `stdlib/JSONL.light` 原生冒烟（写 `{"a": 1}` 再读回）；
- 源码级守：codegen 声明+分派、runtime 定义与关键实现点。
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


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        inc, lib = _find_msvc_env()
        if inc:
            env["INCLUDE"] = inc
        if lib:
            env["LIB"] = lib
    return env


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n")


def _lines(raw: bytes):
    # 原生 exe 走 Windows CRT 文本输出，行尾可能为 \r\r\n；逐行 rst(\r) 归一
    return [ln.rstrip("\r")
            for ln in _norm(raw.decode("utf-8", "replace")).strip().split("\n")]


def _posix(path) -> str:
    return str(path).replace("\\", "/")


@pytest.fixture
def ascii_tmp():
    """全 ASCII 临时目录（原生 runtime fopen 走 ACP，Windows 下中文路径会打不开）。"""
    with tempfile.TemporaryDirectory(prefix="_t1035_") as d:
        yield Path(d)


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _native_run(d: Path, name: str, text: str, timeout=240):
    src = _write_probe(d, name + ".light", text)
    exe = d / (name + ".exe")
    try:
        proc = subprocess.run(
            [sys.executable, _HELPER, str(src), str(exe)],
            capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
        )
    except subprocess.TimeoutExpired:
        raise AssertionError("原生腿运行超时（%ss）——readline 未在 EOF 终止/循环挂起" % timeout)
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    return _lines(proc.stdout)


def _src_run(d: Path, name: str, text: str, timeout=180):
    src = _write_probe(d, name + ".light", text)
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join("cli", "light.py"), "run", str(src)],
            capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
        )
    except subprocess.TimeoutExpired:
        raise AssertionError("src 腿运行超时（%ss）" % timeout)
    assert proc.returncode == 0, (
        "src 腿运行失败 rc=%d\nSTDERR:\n%s"
        % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:2500])
    )
    return _lines(proc.stdout)


# ── 探针 1：读取首行 ─────────────────────────────────────────────────────────

_FIRST_LINE = '''段落 主:
  设 路径 为 "__PATH__"
  设 写句柄 为 open(路径, "w", encoding="utf-8")
  写句柄.write("第一行\\n第二行\\n")
  写句柄.close()
  设 读句柄 为 open(路径, "r", encoding="utf-8")
  设 行 为 读句柄.readline()
  输出("LINE=[" 加上 行 加上 "]")
  读句柄.close()
'''


# ── 探针 2：多行循环 + EOF 终止 ───────────────────────────────────────────────

_LOOP = '''段落 主:
  设 路径 为 "__PATH__"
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
'''


# ── 探针 3：EOF 空串（读尽后连续调用 + 空文件） ─────────────────────────────

_EOF_EMPTY = '''段落 读空文件(路径):
  设 句柄 为 open(路径, "r", encoding="utf-8")
  设 首 为 句柄.readline()
  如果 首 == "":
    输出("EMPTY_FILE=yes")
  否则:
    输出("EMPTY_FILE=no")
  句柄.close()

段落 主:
  设 路径 为 "__PATH__"
  设 写句柄 为 open(路径, "w", encoding="utf-8")
  写句柄.write("only\\n")
  写句柄.close()
  设 读句柄 为 open(路径, "r", encoding="utf-8")
  设 一 为 读句柄.readline()
  设 二 为 读句柄.readline()
  设 三 为 读句柄.readline()
  如果 一 == "only\\n":
    输出("FIRST_OK=yes")
  否则:
    输出("FIRST_OK=no")
  如果 二 == "":
    输出("EOF_EMPTY=yes")
  否则:
    输出("EOF_EMPTY=no")
  如果 三 == "":
    输出("EOF_AGAIN_EMPTY=yes")
  否则:
    输出("EOF_AGAIN_EMPTY=no")
  读句柄.close()
  读空文件("__EMPTY__")
'''


# ── 探针 4：CRLF 行尾归一 + 行内容精确判断 ──────────────────────────────────

_CRLF = '''段落 主:
  设 路径 为 "__PATH__"
  设 读句柄 为 open(路径, "r", encoding="utf-8")
  设 一 为 读句柄.readline()
  如果 一 == "甲\\n":
    输出("CRLF_LINE1_EQ=yes")
  否则:
    输出("CRLF_LINE1_EQ=no")
  设 二 为 读句柄.readline()
  如果 二 == "乙\\n":
    输出("CRLF_LINE2_EQ=yes")
  否则:
    输出("CRLF_LINE2_EQ=no")
  设 三 为 读句柄.readline()
  输出("CRLF_LINE3=[" 加上 三.rstrip("\\r\\n") 加上 "]")
  设 四 为 读句柄.readline()
  如果 四 == "":
    输出("CRLF_EOF=yes")
  否则:
    输出("CRLF_EOF=no")
  读句柄.close()
'''


# ── 探针 5：JSONL 风格写后读回 ───────────────────────────────────────────────

_JSONL_STYLE = '''段落 主:
  设 路径 为 "__PATH__"
  设 写句柄 为 open(路径, "w", encoding="utf-8")
  写句柄.write("{\\"a\\": 1}\\n")
  写句柄.write("{\\"b\\": \\"中文\\"}\\n")
  写句柄.close()
  设 读句柄 为 open(路径, "r", encoding="utf-8")
  设 行 为 读句柄.readline()
  设 计数 为 0
  当 行 != "":
    设 内容 为 行.rstrip("\\r\\n")
    如果 内容 != "":
      输出("JL=" 加上 内容)
      设 计数 为 计数 + 1
    设 行 为 读句柄.readline()
  读句柄.close()
  输出("JL_COUNT=" 加上 转字符串(计数))
'''


# ── 一、原生腿行为 ───────────────────────────────────────────────────────────

class Test原生腿readline:
    def test_读取首行_两腿一致(self, ascii_tmp):
        p = _posix(ascii_tmp / "first.txt")
        text = _FIRST_LINE.replace("__PATH__", p)
        nat = _native_run(ascii_tmp, "p_first_nat", text)
        sr = _src_run(ascii_tmp, "p_first_src", text)
        assert nat == ["LINE=[第一行", "]"], "原生腿首行读取不符：%s" % nat
        assert sr == nat, "两腿首行输出不一致：native=%s src=%s" % (nat, sr)

    def test_多行循环EOF终止不挂起_两腿一致(self, ascii_tmp):
        p = _posix(ascii_tmp / "loop.txt")
        text = _LOOP.replace("__PATH__", p)
        nat = _native_run(ascii_tmp, "p_loop_nat", text)
        sr = _src_run(ascii_tmp, "p_loop_src", text)
        expected = ["ROW=一", "ROW=二", "ROW=三", "END_COUNT=3"]
        assert nat == expected, "原生腿多行循环结果不符：%s" % nat
        assert sr == expected, "src 腿多行循环结果不符：%s" % sr

    def test_EOF返回空串_空文件也返回空串(self, ascii_tmp):
        p = _posix(ascii_tmp / "eof.txt")
        empty = ascii_tmp / "empty.txt"
        empty.write_bytes(b"")
        text = _EOF_EMPTY.replace("__PATH__", p).replace("__EMPTY__", _posix(empty))
        nat = _native_run(ascii_tmp, "p_eof_nat", text)
        sr = _src_run(ascii_tmp, "p_eof_src", text)
        expected = [
            "FIRST_OK=yes", "EOF_EMPTY=yes", "EOF_AGAIN_EMPTY=yes", "EMPTY_FILE=yes",
        ]
        assert nat == expected, "原生腿 EOF 语义不符：%s" % nat
        assert sr == expected, "src 腿 EOF 语义不符：%s" % sr

    def test_CRLF行尾归一为LF_两腿一致(self, ascii_tmp):
        f = ascii_tmp / "crlf.txt"
        # 测试侧直接写 CRLF 字节（不经原生写句柄的文本模式），验证读取侧归一
        f.write_bytes("甲\r\n乙\r\n丙\r\n".encode("utf-8"))
        text = _CRLF.replace("__PATH__", _posix(f))
        nat = _native_run(ascii_tmp, "p_crlf_nat", text)
        sr = _src_run(ascii_tmp, "p_crlf_src", text)
        expected = [
            "CRLF_LINE1_EQ=yes", "CRLF_LINE2_EQ=yes", "CRLF_LINE3=[丙]", "CRLF_EOF=yes",
        ]
        assert nat == expected, "原生腿 CRLF 归一不符：%s" % nat
        assert sr == expected, "src 腿 CRLF 归一不符：%s" % sr

    def test_JSONL风格写后读回_两腿一致(self, ascii_tmp):
        p = _posix(ascii_tmp / "data.jsonl")
        text = _JSONL_STYLE.replace("__PATH__", p)
        nat = _native_run(ascii_tmp, "p_jsonl_nat", text)
        sr = _src_run(ascii_tmp, "p_jsonl_src", text)
        expected = ['JL={"a": 1}', 'JL={"b": "中文"}', "JL_COUNT=2"]
        assert nat == expected, "原生腿 JSONL 风格写后读回不符：%s" % nat
        assert sr == expected, "src 腿 JSONL 风格写后读回不符：%s" % sr


# ── 二、lightharness stdlib/JSONL.light 原生冒烟（不修改该文件） ──────────────

def _find_lightharness_stdlib():
    """向上找兄弟仓 lightharness/stdlib/JSONL.light（worktree 也能定位到主仓旁）。"""
    env_dir = os.environ.get("LIGHTHARNESS_DIR", "").strip()
    cands = []
    if env_dir:
        cands.append(os.path.join(env_dir, "stdlib"))
    cur = Path(_ROOT).resolve()
    for anc in [cur, *cur.parents]:
        cands.append(str(anc / "lightharness" / "stdlib"))
    for c in cands:
        if os.path.isfile(os.path.join(c, "JSONL.light")):
            return c
    return None


def test_lightharness_JSONL原生冒烟(ascii_tmp):
    lh_stdlib = _find_lightharness_stdlib()
    if not lh_stdlib:
        pytest.skip("未找到 lightharness/stdlib/JSONL.light（非本机兄弟仓布局）")
    out_exe = str(ascii_tmp / "lh_jsonl.exe")
    src = ascii_tmp / "lh_jsonl.light"
    data_path = _posix(ascii_tmp / "lh_data.jsonl")
    src_text = (
        '从 JSONL 导入 写JSONL文件, 读JSONL文件\n'
        '从 JSON 导入 序列化JSON\n\n'
        '段落 主:\n'
        '  设 路径 为 "%s"\n'
        '  设 数据 为 [["a": 1]]\n'
        '  设 写结果 为 写JSONL文件(路径, 数据)\n'
        '  输出("WROTE=" 加上 转字符串(写结果))\n'
        '  设 读回 为 读JSONL文件(路径)\n'
        '  输出("READ=" 加上 序列化JSON(读回))\n' % data_path
    ).replace("\r\n", "\n")
    src.write_text(src_text, encoding="utf-8", newline="\n")

    import llvm.compiler as C
    search_paths = [lh_stdlib, os.path.join(_ROOT, "stdlib")]
    try:
        exe = C.compile_light_typed(str(src), out_exe, optimize_level=0,
                                    search_paths=search_paths)
    except Exception as exc:  # noqa: BLE001
        raise AssertionError("lightharness JSONL.light 原生编译失败：%s: %s"
                             % (type(exc).__name__, str(exc)[:2000]))
    assert os.path.exists(exe)
    proc = subprocess.run([exe], capture_output=True, timeout=120, env=_env(), cwd=_ROOT)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[:2000]
    lines = _lines(proc.stdout)
    assert lines == ["WROTE=真", 'READ=[{"a": 1}]'], \
        "lightharness JSONL.light 原生冒烟输出不符：%s" % lines


# ── 三、源码级守 ─────────────────────────────────────────────────────────────

class Test源码级守:
    def _codegen(self):
        return open(os.path.join(_ROOT, "src", "llvm", "codegen_typed.py"),
                    encoding="utf-8").read()

    def _runtime(self):
        return open(os.path.join(_ROOT, "src", "llvm", "runtime_typed.c"),
                    encoding="utf-8").read()

    def test_codegen_声明并分派dv_file_readline(self):
        src = self._codegen()
        assert "declare void @dv_file_readline(ptr, ptr)" in src, \
            "codegen 缺 @dv_file_readline 声明"
        i = src.find("if name in ('readline', '读取一行'):")
        assert i > 0, "codegen 缺 readline/读取一行 内建分派"
        j = src.find("if name in ('seek', '定位'):", i)
        assert j > i
        body = src[i:j]
        assert "dv_file_readline" in body, "readline 分派未调用 dv_file_readline"

    def test_runtime_dv_file_readline定义与EOF空串口径(self):
        rt = self._runtime()
        i = rt.find("void dv_file_readline(LightValue* result, LightValue* handle)")
        assert i > 0, "runtime 缺 dv_file_readline 定义"
        j = rt.find("\n}\n", i)
        assert j > i
        body = rt[i:j]
        assert "dv_tmp_alloc" in body, "结果字符串应走 dv_tmp_alloc（同 dv_file_read）"
        assert "ch == '\\r'" in body, "缺 CRLF/CR 行尾归一"
        assert "result->type = 3" in body, "EOF 必须返回空串（type=3），不能返回 null"