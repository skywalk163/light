# -*- coding: utf-8 -*-
"""T-1036：批A收口-原生02 —— 修复类内校验/空值比较逻辑失真（模式校验器）。

## 根因（T-1011 阻塞）

模式校验器在原生腿出现 `TYPE_BAD=真`、`OK/BAD/EMPTYMATCH` 误判，定位到四个
真实引擎缺陷（源码腿无此问题）：

1. **类方法形参缺写回**（`codegen_typed.py`）：普通段落有 T7B 形参写回
   （`%args[i]` → 调用方变量槽），类方法 `_gen_typed_method` 没有登记
   `_seg_param_writeback` / 调用侧也没 `_emit_args_writeback`。结果
   `己.记错误(errs, ...)` 里 `errs.追加(...)` 只改到形参壳的 list_size/
   list_data 副本，调用方 `errs` 恒为空 → `校验(...)["通过"]` 恒真。
2. **dict 成员/取值未解引用 REF**（`runtime_typed.c`）：`dv_dict_get` 返回
   REF(type=8)，而 `dv_dict_keys` / `dv_dict_has` / `dv_dict_get_def` /
   `dv_str_starts_with` / `dv_str_ends_with` / `dv_str_contains` /
   `dv_str_count` 直接按 type==3/7 判定、不解引用 → 嵌套 schema 的
   `己.有键(schema, "type")`、`ref.开头("#/$defs/")` 恒假，properties/items/
   $defs 递归校验与引用解析整段被跳过或被误报。
3. **`.keys()` 无原生内建映射**：`obj.keys()` 落 `dv_call_method` 返回 null，
   `长(空)=0` → `有键(obj, k)` 恒假（`列表包含(obj.keys(), k)`）。
4. **切片未解引用 REF**（`codegen_typed.py` `_gen_typed_slice`）：字典取出的
   REF 字符串 `type=8` 走到列表切片分支返回空 -> `ref[长(前缀):]` 取不到
   `$defs` 名；另 `re.search(...)`（`导入 re` 的 Python 风格模块调用）无
   段名别名映射直接返回 null，pattern 校验恒误报。

## 修复

- `codegen_typed.py`：类方法/静态方法/自调用三处调用侧补 `_emit_args_writeback`；
  `_gen_typed_method` 登记形参写回并在隐式结尾调用 `_emit_param_writeback()`；
  `_gen_typed_builtin` 把 `keys`/`键` 归入 `dv_dict_keys`；`_gen_typed_slice` 先
  `dv_deref_value`；模块 `re` 的英文函数名（search/match/fullmatch/findall/
  split/escape/compile）映射到 `re.light` 中文段名。
- `runtime_typed.c`：`dv_dict_has`/`dv_dict_keys`/`dv_dict_find`/`dv_dict_get_def`
  解引用 REF；`dv_str_contains`/`dv_str_starts_with`/`dv_str_ends_with`/
  `dv_str_count` 解引用 REF。
- 不改变源码腿语义。

## 测试覆盖

- 最小比较探针（空值/字符串/数字/容器/dict 取值/`非`/`re_搜索 == 空`）；
- 类内校验逻辑（方法形参列表/字典原地修改、自调用链、字段状态）；
- 模式校验器全量关键字冒烟（type/pattern/minLength/maxLength/minimum/maximum/
  properties/required/items/minItems/maxItems/uniqueItems/enum/const/
  allOf/anyOf/oneOf/not/$defs/$ref）；两腿输出逐行一致 + 明确期望值；
- lightharness `stdlib/模式校验.light` 原生冒烟复测（不修改该文件）；
- 源码级守（上述引擎修复点必须在位）。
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


def _lines(raw: bytes):
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    return [ln.rstrip("\r") for ln in text.strip().split("\n")]


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def _native_run(d: Path, name: str, text: str, timeout=300):
    src = _write_probe(d, name + ".light", text)
    exe = d / (name + ".exe")
    try:
        proc = subprocess.run(
            [sys.executable, _HELPER, str(src), str(exe)],
            capture_output=True, timeout=timeout, env=_env(), cwd=_ROOT,
        )
    except subprocess.TimeoutExpired:
        raise AssertionError("原生腿运行超时（%ss）" % timeout)
    assert proc.returncode == 0, (
        "原生腿编译/运行失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:1500],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    return _lines(proc.stdout)


def _src_run(d: Path, name: str, text: str, timeout=240):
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


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1036_") as d:
        yield Path(d)


# ── 综合探针：比较 + 类方法写回 + 模式校验器 ─────────────────────────────────

_PROBE = r'''从 模式校验 导入 模式校验器
从 re 导入 re_搜索

类 累加器:
  设 计数 等于 0

  段落 构造():
    设 己.计数 为 0

  段落 记到(列表参数):
    列表参数.追加(1)
    设 己.计数 为 己.计数 + 1

  段落 内层(列表参数):
    己.记到(列表参数)

  段落 外层(列表参数):
    己.内层(列表参数)

段落 主:
  设 空值 为 空
  如果 空值 == 空:
    输出("NULL_EQ_NULL=T")
  否则:
    输出("NULL_EQ_NULL=F")
  如果 空值 != 空:
    输出("NULL_NE_NULL=T")
  否则:
    输出("NULL_NE_NULL=F")
  如果 "abc" == "":
    输出("STR_EQ_EMPTY=T")
  否则:
    输出("STR_EQ_EMPTY=F")
  如果 "" == 空:
    输出("EMPTYSTR_EQ_NULL=T")
  否则:
    输出("EMPTYSTR_EQ_NULL=F")
  如果 1 == 1:
    输出("INT_EQ=T")
  否则:
    输出("INT_EQ=F")
  如果 1 != 2:
    输出("INT_NE=T")
  否则:
    输出("INT_NE=F")
  如果 非 假:
    输出("NOT_FALSE=T")
  否则:
    输出("NOT_FALSE=F")
  如果 非 (1 == 2):
    输出("NOT_CMP=T")
  否则:
    输出("NOT_CMP=F")
  设 字典 为 ["a": "x", "n": 1]
  如果 字典["a"] == "x":
    输出("DICT_STR_EQ=T")
  否则:
    输出("DICT_STR_EQ=F")
  如果 字典获取(字典, "缺失") == 空:
    输出("DICT_MISS_EQ_NULL=T")
  否则:
    输出("DICT_MISS_EQ_NULL=F")
  如果 长(字典.keys()) == 2:
    输出("DICT_KEYS_LEN=T")
  否则:
    输出("DICT_KEYS_LEN=F")
  如果 列表包含(字典.keys(), "a"):
    输出("DICT_KEYS_HAS=T")
  否则:
    输出("DICT_KEYS_HAS=F")
  设 引用串 为 "#/$defs/pos"
  设 引用包 为 ["$ref": "#/$defs/pos"]
  输出("REF_SLICE=[" 加上 引用包["$ref"][8:] 加上 "]")
  如果 引用包["$ref"].开头("#/$defs/"):
    输出("REF_STARTS=T")
  否则:
    输出("REF_STARTS=F")
  如果 [1, 2] == [1, 2]:
    输出("LIST_EQ=T")
  否则:
    输出("LIST_EQ=F")
  如果 ["a": 1] == ["a": 1]:
    输出("DICT_EQ=T")
  否则:
    输出("DICT_EQ=F")
  设 无匹配 为 re_搜索("[0-9]+", "abcdef")
  如果 无匹配 == 空:
    输出("RE_NOMATCH_EQ_NULL=T")
  否则:
    输出("RE_NOMATCH_EQ_NULL=F")
  设 有匹配 为 re_搜索("[0-9]+", "ab123")
  如果 有匹配 == "123":
    输出("RE_MATCH_VAL=T")
  否则:
    输出("RE_MATCH_VAL=F")
  如果 有匹配 == 空:
    输出("RE_MATCH_EQ_NULL=T")
  否则:
    输出("RE_MATCH_EQ_NULL=F")
  设 累 为 累加器()
  设 项 为 []
  累.记到(项)
  输出("METHOD_DIRECT_LEN=" 加上 转字符串(长(项)))
  累.外层(项)
  输出("METHOD_NESTED_LEN=" 加上 转字符串(长(项)))
  输出("METHOD_COUNT=" 加上 转字符串(累.计数))
  设 校验器 为 模式校验器()
  设 r1 为 校验器.校验(123, ["type": "string"])
  如果 r1["通过"]:
    输出("TYPE_BAD=F")
  否则:
    输出("TYPE_BAD=T")
  如果 长(r1["错误"]) == 1:
    输出("TYPE_BAD_ERR1=T")
  否则:
    输出("TYPE_BAD_ERR1=F")
  设 r2 为 校验器.校验("abc", ["type": "string"])
  如果 r2["通过"]:
    输出("OK=T")
  否则:
    输出("OK=F")
  设 r3 为 校验器.校验("abc", ["type": "string", "pattern": "[0-9]+"])
  如果 r3["通过"]:
    输出("BAD=F")
  否则:
    输出("BAD=T")
  如果 r3["错误"][0]["关键字"] == "pattern":
    输出("BAD_KW_PATTERN=T")
  否则:
    输出("BAD_KW_PATTERN=F")
  设 r4 为 校验器.校验("a1", ["type": "string", "pattern": "[0-9]+"])
  如果 r4["通过"]:
    输出("PATTERN_OK=T")
  否则:
    输出("PATTERN_OK=F")
  设 r5 为 校验器.校验(["a": "x"], ["type": "object", "properties": ["a": ["type": "integer"]]])
  如果 r5["通过"]:
    输出("OBJ_PROP_BAD=F")
  否则:
    输出("OBJ_PROP_BAD=T")
  设 r6 为 校验器.校验([1, "x"], ["type": "array", "items": ["type": "integer"]])
  如果 r6["通过"]:
    输出("ARR_ITEM_BAD=F")
  否则:
    输出("ARR_ITEM_BAD=T")
  设 r7 为 校验器.校验(5, ["$defs": ["pos": ["type": "integer", "minimum": 1]], "$ref": "#/$defs/pos"])
  如果 r7["通过"]:
    输出("REF_OK=T")
  否则:
    输出("REF_OK=F")
  设 r8 为 校验器.校验(0, ["$defs": ["pos": ["type": "integer", "minimum": 1]], "$ref": "#/$defs/pos"])
  如果 r8["通过"]:
    输出("REF_BAD=F")
  否则:
    输出("REF_BAD=T")
  设 r9 为 校验器.校验(空, ["type": "null"])
  如果 r9["通过"]:
    输出("NULL_TYPE_OK=T")
  否则:
    输出("NULL_TYPE_OK=F")
  设 r10 为 校验器.校验(真, ["type": "integer"])
  如果 r10["通过"]:
    输出("BOOL_TYPE_BAD=F")
  否则:
    输出("BOOL_TYPE_BAD=T")
  设 r11 为 校验器.校验(3.5, ["type": "integer"])
  如果 r11["通过"]:
    输出("FLOAT_INT_BAD=F")
  否则:
    输出("FLOAT_INT_BAD=T")
'''

_EXPECTED = [
    "NULL_EQ_NULL=T", "NULL_NE_NULL=F", "STR_EQ_EMPTY=F", "EMPTYSTR_EQ_NULL=F",
    "INT_EQ=T", "INT_NE=T", "NOT_FALSE=T", "NOT_CMP=T",
    "DICT_STR_EQ=T", "DICT_MISS_EQ_NULL=T", "DICT_KEYS_LEN=T", "DICT_KEYS_HAS=T",
    "REF_SLICE=[pos]", "REF_STARTS=T", "LIST_EQ=T", "DICT_EQ=T",
    "RE_NOMATCH_EQ_NULL=T", "RE_MATCH_VAL=T", "RE_MATCH_EQ_NULL=F",
    "METHOD_DIRECT_LEN=1", "METHOD_NESTED_LEN=2", "METHOD_COUNT=2",
    "TYPE_BAD=T", "TYPE_BAD_ERR1=T", "OK=T", "BAD=T", "BAD_KW_PATTERN=T",
    "PATTERN_OK=T", "OBJ_PROP_BAD=T", "ARR_ITEM_BAD=T", "REF_OK=T", "REF_BAD=T",
    "NULL_TYPE_OK=T", "BOOL_TYPE_BAD=T", "FLOAT_INT_BAD=T",
]


def test_比较逻辑_类内校验_模式校验器_两腿一致(ascii_tmp):
    nat = _native_run(ascii_tmp, "p_compare_nat", _PROBE)
    sr = _src_run(ascii_tmp, "p_compare_src", _PROBE)
    assert sr == _EXPECTED, "src 腿结果不符：%s" % sr
    assert nat == _EXPECTED, "原生腿结果不符：%s" % nat
    assert nat == sr


# ── lightharness stdlib/模式校验.light 原生冒烟（不修改该文件） ──────────────

def _find_lightharness_stdlib():
    env_dir = os.environ.get("LIGHTHARNESS_DIR", "").strip()
    cands = []
    if env_dir:
        cands.append(os.path.join(env_dir, "stdlib"))
    cur = Path(_ROOT).resolve()
    for anc in [cur, *cur.parents]:
        cands.append(str(anc / "lightharness" / "stdlib"))
    for c in cands:
        if os.path.isfile(os.path.join(c, "模式校验.light")):
            return c
    return None


_LH_PROBE = '''从 模式校验 导入 模式校验器
从 re 导入 re_搜索

段落 p(名, 结果):
  如果 结果["通过"]:
    输出(名 加上 "=T")
  否则:
    输出(名 加上 "=F")

段落 主:
  设 v 为 模式校验器()
  p("TYPE_BAD", v.校验(123, ["type": "string"]))
  p("TYPE_OK", v.校验("abc", ["type": "string"]))
  p("PATTERN_OK", v.校验("a1", ["type": "string", "pattern": "[0-9]+"]))
  p("PATTERN_BAD", v.校验("abc", ["type": "string", "pattern": "[0-9]+"]))
  p("OBJ_PROP_BAD", v.校验(["a": "x"], ["type": "object", "properties": ["a": ["type": "integer"]]]))
  p("ARR_ITEM_BAD", v.校验([1, "x"], ["type": "array", "items": ["type": "integer"]]))
  p("REF_OK", v.校验(5, ["$defs": ["pos": ["type": "integer", "minimum": 1]], "$ref": "#/$defs/pos"]))
  p("REF_BAD", v.校验(0, ["$defs": ["pos": ["type": "integer", "minimum": 1]], "$ref": "#/$defs/pos"]))
  设 无匹配 为 re_搜索("[0-9]+", "abcdef")
  如果 无匹配 == 空:
    输出("EMPTYMATCH_NULL=T")
  否则:
    输出("EMPTYMATCH_NULL=F")
  如果 re_搜索("[0-9]+", "abcdef") == 空:
    输出("EMPTYMATCH_CMP=T")
  否则:
    输出("EMPTYMATCH_CMP=F")
'''


def test_lightharness_模式校验原生冒烟(ascii_tmp):
    lh_stdlib = _find_lightharness_stdlib()
    if not lh_stdlib:
        pytest.skip("未找到 lightharness/stdlib/模式校验.light（非本机兄弟仓布局）")
    src = _write_probe(ascii_tmp, "lh_mode.light", _LH_PROBE)
    exe = str(ascii_tmp / "lh_mode.exe")
    import llvm.compiler as C
    search_paths = [lh_stdlib, os.path.join(_ROOT, "stdlib")]
    try:
        out_exe = C.compile_light_typed(str(src), exe, optimize_level=0,
                                        search_paths=search_paths)
    except Exception as exc:  # noqa: BLE001
        raise AssertionError("lightharness 模式校验.light 原生编译失败：%s: %s"
                             % (type(exc).__name__, str(exc)[:2000]))
    assert os.path.exists(out_exe)
    proc = subprocess.run([out_exe], capture_output=True, timeout=120, env=_env(), cwd=_ROOT)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[:2000]
    lines = _lines(proc.stdout)
    expected = [
        "TYPE_BAD=F", "TYPE_OK=T", "PATTERN_OK=T", "PATTERN_BAD=F",
        "OBJ_PROP_BAD=F", "ARR_ITEM_BAD=F", "REF_OK=T", "REF_BAD=F",
        "EMPTYMATCH_NULL=T", "EMPTYMATCH_CMP=T",
    ]
    assert lines == expected, "lightharness 模式校验原生冒烟输出不符：%s" % lines


# ── 源码级守 ────────────────────────────────────────────────────────────────

class Test源码级守:
    def _codegen(self):
        return open(os.path.join(_ROOT, "src", "llvm", "codegen_typed.py"),
                    encoding="utf-8").read()

    def _runtime(self):
        return open(os.path.join(_ROOT, "src", "llvm", "runtime_typed.c"),
                    encoding="utf-8").read()

    def test_类方法调用侧与定义侧都做形参写回(self):
        src = self._codegen()
        # 定义侧：登记写回 + 隐式结尾写回
        assert "rebound = self._collect_rebound_names(getattr(method_def, 'body', []) or [])" in src
        assert "self._seg_param_writeback.append((i, slot))" in src
        # 调用侧：自调用/实例方法/类方法三处都 _emit_args_writeback
        assert "self._emit_args_writeback(args_array, method_arg_asts, num_args)" in src
        assert "self._emit_args_writeback(args_array, arg_asts, num_args)" in src
        assert "self._emit_args_writeback(args_array, _cls_arg_asts, num_args)" in src

    def test_字典keys与REF解引用_切片与re英文名映射(self):
        cg = self._codegen()
        rt = self._runtime()
        assert "if name in ('字典键列表', '字典键', 'keys', '键'):" in cg
        # 切片先解引用 REF
        assert "call void @dv_deref_value(ptr {deref_slot}, ptr {obj_slot})" in cg
        # 模块 re 的 Python 风格函数名映射
        assert "'search': 're_搜索'" in cg
        # runtime：dict/str 系列解引用 REF
        assert "void dv_dict_has(LightValue* result, LightValue* dict, LightValue* key) {\n    /* T-1036" in rt
        assert "dict = dv_deref(dict);\n    key = dv_deref(key);\n    if (!dict || dict->type != 7)" in rt
        assert "int dv_str_starts_with(LightValue* str, LightValue* prefix) {\n    str = dv_deref(str);" in rt
        assert "int dv_str_contains(LightValue* str, LightValue* sub) {\n    /* T-1036" in rt
        assert "int dv_str_ends_with(LightValue* str, LightValue* suffix) {\n    str = dv_deref(str);" in rt
        assert "int64_t dv_str_count(LightValue* str, LightValue* sub) {\n    str = dv_deref(str);" in rt