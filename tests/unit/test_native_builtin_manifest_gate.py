# -*- coding: utf-8 -*-
"""T-1329：内建清单门禁 —— Python 腿 / 原生腿 / 运行时符号三源静态对拍 + 偏离清单。

背景（本周连续回归 T-1128 / T-1129 / T-1279）：原生编译批量失败的两大根因是
「原生腿缺内建」与「编译器误判」。既有 ``test_native_leg_capability.py`` 只做
「能力清单 JSON ↔ codegen 注册表」的双向咬合（防 JSON 腐烂/吹牛），但**没有**
把「Python 腿可用的地板内建」拿来对拍原生腿，也没有一张显式的「Python 腿有、
原生腿暂不支持」偏离清单做门禁。本文件补上这块（纯静态、不依赖 clang）：

三源对拍（全部从源码现算，不读快照猜）：
  a. 原生腿内建派发表：``src/llvm/codegen_typed.py::_gen_typed_builtin`` 的
     ``if name in (...)`` 元组注册名 + TLS ``('中文','英文'): 'c_func'`` 别名元组；
     另算「实际分派面」（再并入 ``name == '...'`` 单名比较与带前缀条件的
     ``name in (...)``，如 ``if not args and name in (...)``），用于陈旧豁免判定。
  b. 运行时符号：codegen 的 ``'declare ... @sym('`` 声明 vs
     ``src/llvm/runtime_typed.c`` 的函数**定义**（先剥 C 注释与字符串字面量，
     且要求 ``)`` 后紧跟 ``{``，仅原型声明不算定义；C 库白名单除外）。
  c. Python 腿/地板：``src/code_generator.py::builtin_map`` ∪
     ``src/code_generator_unified.py::builtin_map`` ∪ ``stdlib/builtins.py::__all__``
     ∪ ``src/keywords.py::BUILTIN_TYPES``（由 ``tools/内置名清单.py::floor_builtin_names``
     统一提供；``stdlib/lightpub/__index__.py::functions`` 是模块门面，不在该口径内）。

门禁规则（均落到纯函数，便于反证）：
  1. Python 腿/地板内建必须有原生腿支持（实际分派面）**或**在 ``builtin_deviations``
     偏离清单 → 新增未同步且未登记 = 红；
  2. 原生腿派发表有而 ``docs/原生腿能力清单.json`` 未登记 → 红（反向也红）；
  3. codegen ``declare`` 的运行时符号在 runtime_typed.c 里无定义 → 红；
  4. 偏离清单条目若已被原生腿支持 → 红（防陈旧豁免）；
  5. 偏离清单条目结构：name/reason/fallback 非空、无通配符/整类豁免、无重名。

反证（本文件内置用例，`test_反证_*`）：加假内建 / 删一条豁免 / 登记已支持项 /
声明无定义符号 / 写通配符，都必须红。
"""

import importlib.util
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..'))
_CG = os.path.join(_ROOT, 'src', 'llvm', 'codegen_typed.py')
_RT = os.path.join(_ROOT, 'src', 'llvm', 'runtime_typed.c')
_MANIFEST = os.path.join(_ROOT, 'docs', '原生腿能力清单.json')
_TOOL = os.path.join(_ROOT, 'tools', '内置名清单.py')

# 运行时外部符号里属于 C 标准库/编译器内建的（不在 runtime_typed.c 定义，链接 libc/clang 提供）。
C_LIBRARY_SYMBOLS = frozenset({
    'setjmp', '_setjmp', '__intrinsic_setjmpex',
    'isspace', 'isalpha', 'toupper', 'tolower',
    'strlen', 'strcmp', 'malloc', 'free', 'memcpy',
})

_C_KEYWORDS = frozenset({
    'if', 'for', 'while', 'switch', 'return', 'sizeof', 'defined', 'else', 'do',
})


def _read(path: str) -> str:
    with open(path, encoding='utf-8') as f:
        return f.read()


def _method_body(src: str, name: str) -> str:
    i = src.find(f'def {name}(')
    assert i > 0, f'找不到方法 {name}'
    j = src.find('\n    def ', i + 10)
    return src[i:j if j > 0 else len(src)]


# ── a. 原生腿内建派发表 ────────────────────────────────────

def extract_native_dispatch_names(cg_src: str) -> set:
    """原生腿「派发表」（与能力清单 JSON builtin_functions 同口径）：
    ``_gen_typed_builtin`` 方法体里的 ``if name in (...)`` 元组注册名
    + TLS 中英文别名元组 ``('中文名', '英文名'): 'c_func'``。"""
    body = _method_body(cg_src, '_gen_typed_builtin')
    names = set()
    for m in re.finditer(r"if name in \(([^)]+)\)", body):
        names.update(re.findall(r"'([^']+)'", m.group(1)))
    for m in re.finditer(r"\('([^']+)',\s*'([^']+)'\):\s*'([^']+)'", body):
        names.add(m.group(1))
        names.add(m.group(2))
    return names


def extract_native_supported_names(cg_src: str) -> set:
    """原生腿「实际分派面」= 派发表 ∪ 额外形态（``name == '...'`` 单名比较、
    带前缀条件的 ``name in (...)``，如 ``if not args and name in (...)``）。
    偏离清单的陈旧豁免判据以该集合为准。"""
    body = _method_body(cg_src, '_gen_typed_builtin')
    names = set(extract_native_dispatch_names(cg_src))
    for m in re.finditer(r"\bname\s+in\s*\(([^)]+)\)", body):
        names.update(re.findall(r"'([^']+)'", m.group(1)))
    for m in re.finditer(r"\bname\s*==\s*'([^']+)'", body):
        names.add(m.group(1))
    return names


# ── b. 运行时符号（declare vs runtime_typed.c 定义） ────────

def extract_runtime_declares(cg_src: str) -> set:
    """codegen_typed.py 里 ``'declare <ret> @<sym>('`` 声明的外部符号名。"""
    return set(re.findall(r"'declare\s+\S+\s+@(\w+)\s*\(", cg_src))


def strip_c_comments_and_strings(text: str) -> str:
    """把 C 源码里的 // 注释、/* */ 注释、字符串/字符字面量替换成空格（保留换行）。

    目的：``runtime_typed.c`` 的注释/字符串里可能写着 ``void dv_xxx(...)``，
    直接按行正则会被误当成函数定义（旧能力清单生成器就把调用点 ``return strcmp(...``
    误判成 strcmp 的定义）。先剥掉再扫，才能只认真正的顶层定义。
    """
    out = []
    i, n = 0, len(text)
    state = 'code'
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ''
        if state == 'code':
            if c == '/' and nxt == '/':
                state = 'line'
                out.append('  ')
                i += 2
                continue
            if c == '/' and nxt == '*':
                state = 'block'
                out.append('  ')
                i += 2
                continue
            if c == '"':
                state = 'str'
                out.append(' ')
                i += 1
                continue
            if c == "'":
                state = 'chr'
                out.append(' ')
                i += 1
                continue
            out.append(c)
            i += 1
            continue
        if state == 'line':
            if c == '\n':
                state = 'code'
                out.append('\n')
            else:
                out.append(' ')
            i += 1
            continue
        if state == 'block':
            if c == '*' and nxt == '/':
                state = 'code'
                out.append('  ')
                i += 2
                continue
            out.append('\n' if c == '\n' else ' ')
            i += 1
            continue
        # str / chr 字面量
        quote = '"' if state == 'str' else "'"
        if c == '\\':
            out.append('  ')
            i += 2
            continue
        if c == quote:
            state = 'code'
        out.append('\n' if c == '\n' else ' ')
        i += 1
    return ''.join(out)


def extract_c_function_definitions(rt_src: str) -> set:
    """扫 runtime_typed.c 的真函数定义名：先剥注释/字符串，再要求
    「行首类型前缀 + 名字 + (...参数...) + 紧跟 {」；``)`` 后是 ``;`` 的原型不算。"""
    stripped = strip_c_comments_and_strings(rt_src)
    defs = set()
    line_head = re.compile(
        r'(?m)^[ \t]*(?:[A-Za-z_][\w \t\*]*?[ \t\*])?([A-Za-z_]\w*)[ \t]*\(')
    for m in line_head.finditer(stripped):
        name = m.group(1)
        if name in _C_KEYWORDS:
            continue
        open_at = stripped.find('(', m.end() - 1)
        depth = 0
        k = open_at
        n = len(stripped)
        while k < n:
            ch = stripped[k]
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                if depth == 0:
                    break
            k += 1
        rest = stripped[k + 1:k + 400].lstrip()
        if rest.startswith('{'):
            defs.add(name)
    return defs


# ── c. Python 腿/地板内置名（tools/内置名清单.py 口径） ──────

def load_floor_names() -> set:
    """经 tools/内置名清单.py 的 floor_builtin_names() 取 Python 腿/地板内置名。"""
    assert os.path.exists(_TOOL), f'工具不在: {_TOOL}'
    spec = importlib.util.spec_from_file_location('_light_builtin_list_tool', _TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    names = set(mod.floor_builtin_names())
    assert names, 'floor_builtin_names() 返回空集（工具回归？）'
    return names


# ── 门禁纯函数（可反证） ────────────────────────────────────

def gate_python_leg_uncovered(floor_names, native_supported, deviation_names):
    """规则1：Python 腿/地板内建必须原生支持或在偏离清单；返回缺口名单（空 = 绿）。"""
    return sorted(set(floor_names) - set(native_supported) - set(deviation_names))


def gate_stale_deviations(deviation_names, native_supported):
    """规则4：偏离清单里若已有原生支持的条目 → 陈旧豁免（空 = 绿）。"""
    return sorted(set(deviation_names) & set(native_supported))


def gate_native_dispatch_manifest_diff(native_dispatch, manifest_builtin_names):
    """规则2：原生腿派发表与能力清单 JSON 逐名双向对拍。"""
    native_dispatch = set(native_dispatch)
    manifest_builtin_names = set(manifest_builtin_names)
    return {
        'not_in_manifest': sorted(native_dispatch - manifest_builtin_names),
        'not_in_code': sorted(manifest_builtin_names - native_dispatch),
    }


def gate_runtime_declare_undefined(declares, definitions,
                                   c_library=C_LIBRARY_SYMBOLS):
    """规则3：codegen 声明的运行时符号在 runtime_typed.c 里没有函数定义（C 库除外）。"""
    return sorted(set(declares) - set(definitions) - set(c_library))


def gate_deviation_entry_errors(entries):
    """规则5：偏离清单条目结构校验（字段非空 / 无通配符 / 无重名 / 无整类豁免）。"""
    errs = []
    if not isinstance(entries, list) or not entries:
        return ['builtin_deviations.entries 必须是非空列表']
    seen = set()
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            errs.append(f'entries[{i}]: 不是对象')
            continue
        name = e.get('name')
        if not isinstance(name, str) or not name.strip():
            errs.append(f'entries[{i}]: name 为空')
            continue
        if ('*' in name or '?' in name or '＊' in name or '？' in name
                or 're:' in name.lower() or name.lower() in ('all', 'any', 'todo', '其余')):
            errs.append(f'{name}: 禁止通配符/整类豁免')
        for fld in ('reason', 'fallback'):
            v = e.get(fld)
            if not isinstance(v, str) or not v.strip():
                errs.append(f'{name}: {fld} 为空')
        if name in seen:
            errs.append(f'{name}: 重复条目')
        seen.add(name)
    return errs


# ── 真实仓库三源（模块级缓存，多个用例共用） ─────────────────

_CG_SRC = _read(_CG)
_RT_SRC = _read(_RT)
_MANIFEST_DATA = json.loads(_read(_MANIFEST))

_NATIVE_DISPATCH = extract_native_dispatch_names(_CG_SRC)
_NATIVE_SUPPORTED = extract_native_supported_names(_CG_SRC)
_RUNTIME_DECLARES = extract_runtime_declares(_CG_SRC)
_RUNTIME_DEFS = extract_c_function_definitions(_RT_SRC)
_FLOOR_NAMES = load_floor_names()

_MANIFEST_BUILTINS = {e['name'] for e in
                      _MANIFEST_DATA['tables']['builtin_functions']['entries']}
_MANIFEST_RUNTIME = {e['name'] for e in
                     _MANIFEST_DATA['tables']['runtime_symbols']['entries']}
_DEVIATION_ENTRIES = _MANIFEST_DATA.get('builtin_deviations', {}).get('entries', [])
_DEVIATION_NAMES = {e.get('name') for e in _DEVIATION_ENTRIES
                    if isinstance(e, dict) and isinstance(e.get('name'), str)}


# ── 用例：三源对拍 ──────────────────────────────────────────

def test_原生腿派发表非空且与能力清单JSON一致():
    """a + 规则2：派发表 ↔ docs/原生腿能力清单.json builtin_functions 双向一致。"""
    assert len(_NATIVE_DISPATCH) >= 500, \
        f'原生腿派发表提取退化了（{len(_NATIVE_DISPATCH)} 条）——提取器或方法名变了？'
    diff = gate_native_dispatch_manifest_diff(_NATIVE_DISPATCH, _MANIFEST_BUILTINS)
    assert not diff['not_in_manifest'] and not diff['not_in_code'], (
        '原生腿派发表与能力清单 JSON 不一致:\n'
        f"  代码有但 JSON 没登记（改 codegen 后跑 gen_native_capability_json.py）: {diff['not_in_manifest'][:20]}\n"
        f"  JSON 有但代码没有（防吹牛）: {diff['not_in_code'][:20]}"
    )


def test_运行时declare符号都有runtime定义():
    """b + 规则3：codegen declare 的运行时符号必须在 runtime_typed.c 有真函数定义。"""
    assert len(_RUNTIME_DECLARES) >= 300, \
        f'declare 提取退化了（{len(_RUNTIME_DECLARES)} 条）'
    assert len(_RUNTIME_DEFS) >= 300, \
        f'runtime_typed.c 定义扫描退化了（{len(_RUNTIME_DEFS)} 条）'
    missing = gate_runtime_declare_undefined(_RUNTIME_DECLARES, _RUNTIME_DEFS)
    assert not missing, (
        f'codegen 声明了但 runtime_typed.c 里找不到定义的运行时符号: {missing}')
    # 非 dv_ 前缀的外部符号必须全部落在 C 库白名单里（防白名单外的"裸 declare"漏网）
    bare = sorted(s for s in _RUNTIME_DECLARES if not s.startswith('dv_'))
    assert set(bare) <= C_LIBRARY_SYMBOLS, f'非 dv_ 前缀且不在 C 库白名单的符号: {bare}'


def test_运行时符号清单与codegen一致():
    """b：能力清单 runtime_symbols 表与 codegen declare 双向一致。"""
    assert _RUNTIME_DECLARES == _MANIFEST_RUNTIME, (
        'runtime_symbols 清单与 codegen 不一致:\n'
        f'  代码有但 JSON 没有: {sorted(_RUNTIME_DECLARES - _MANIFEST_RUNTIME)[:20]}\n'
        f'  JSON 有但代码没有: {sorted(_MANIFEST_RUNTIME - _RUNTIME_DECLARES)[:20]}'
    )


def test_运行时定义扫描不把注释和字符串误当定义():
    """b 的扫描器质量：注释/字符串里的假定义不算，原型声明不算，真定义才算。"""
    fake = '''
/* void dv_in_block_comment(void) { */
// void dv_in_line_comment(void) { }
const char *s = "void dv_in_string(void) {";
char c = '{';
void dv_forward_only(int a);
static int dv_real_def(int a) {
    return a;
}
'''
    defs = extract_c_function_definitions(fake)
    assert 'dv_real_def' in defs
    assert 'dv_forward_only' not in defs
    assert 'dv_in_block_comment' not in defs
    assert 'dv_in_line_comment' not in defs
    assert 'dv_in_string' not in defs


def test_Python腿地板内建均已原生支持或在偏离清单():
    """c + 规则1：Python 腿/地板内建 ⊆ 原生实际分派面 ∪ 偏离清单。"""
    assert len(_FLOOR_NAMES) >= 300, \
        f'地板口径内置名提取退化了（{len(_FLOOR_NAMES)} 条）'
    uncovered = gate_python_leg_uncovered(
        _FLOOR_NAMES, _NATIVE_SUPPORTED, _DEVIATION_NAMES)
    assert not uncovered, (
        '以下 Python 腿/地板内建既未被原生腿支持、也未登记在偏离清单'
        f'（docs/原生腿能力清单.json::builtin_deviations）: {uncovered[:30]}'
        f'{f" …共 {len(uncovered)} 个" if len(uncovered) > 30 else ""}')


def test_偏离清单结构完备且无通配符():
    """规则5：偏离清单每条有 name/reason/fallback，无通配符/整类豁免。"""
    assert isinstance(_MANIFEST_DATA.get('builtin_deviations'), dict), \
        '能力清单 JSON 缺 builtin_deviations 字段'
    dev = _MANIFEST_DATA['builtin_deviations']
    assert dev.get('count') == len(_DEVIATION_ENTRIES), \
        f"builtin_deviations.count={dev.get('count')} 与 entries={len(_DEVIATION_ENTRIES)} 不符"
    assert _DEVIATION_ENTRIES, '偏离清单不能为空'
    errs = gate_deviation_entry_errors(_DEVIATION_ENTRIES)
    assert not errs, '偏离清单条目问题:\n  - ' + '\n  - '.join(errs)


def test_偏离清单无陈旧豁免():
    """规则4：偏离清单条目若已原生支持 → 红（防陈旧豁免）。"""
    stale = gate_stale_deviations(_DEVIATION_NAMES, _NATIVE_SUPPORTED)
    assert not stale, (
        f'偏离清单里有已原生支持的陈旧条目（应删除豁免）: {stale}')


def test_偏离清单条目都在Python腿地板口径内():
    """偏离清单只能登记「Python 腿/地板有」的内建名（防混入别名垃圾）。"""
    extra = sorted(_DEVIATION_NAMES - _FLOOR_NAMES)
    assert not extra, f'偏离清单里有不在 Python 腿/地板口径内的名字: {extra}'


# ── 反证：门禁必须红（不能是假绿） ─────────────────────────

def test_反证_新增Python腿内建未同步且未登记必须红():
    """Python 腿新增内建 → 未同步原生腿又不在偏离清单 → 缺口非空（红）。"""
    fake = '伪新增内建T1329'
    assert fake not in _NATIVE_SUPPORTED and fake not in _FLOOR_NAMES
    missing = gate_python_leg_uncovered(
        _FLOOR_NAMES | {fake}, _NATIVE_SUPPORTED, _DEVIATION_NAMES)
    assert fake in missing, '新增未登记内建居然没被判红——规则1失效'
    # 登记进偏离清单后放行
    assert fake not in gate_python_leg_uncovered(
        _FLOOR_NAMES | {fake}, _NATIVE_SUPPORTED, _DEVIATION_NAMES | {fake})


def test_反证_删一条豁免必须红():
    """删掉偏离清单里任意一条豁免 → 对应名字立刻变成未覆盖缺口（红）。"""
    assert _DEVIATION_NAMES, '需要至少一条豁免做反证'
    one = sorted(_DEVIATION_NAMES)[0]
    missing = gate_python_leg_uncovered(
        _FLOOR_NAMES, _NATIVE_SUPPORTED, _DEVIATION_NAMES - {one})
    assert one in missing, f'删掉豁免 {one} 后没判红——规则1失效'


def test_反证_原生腿新增未登记内建必须红():
    """原生腿派发表多出一个 JSON 未登记的名字 → 红。"""
    fake = '伪原生内建T1329'
    assert fake not in _MANIFEST_BUILTINS
    diff = gate_native_dispatch_manifest_diff(
        _NATIVE_DISPATCH | {fake}, _MANIFEST_BUILTINS)
    assert diff['not_in_manifest'] == [fake], '原生腿新增未登记内建没判红——规则2失效'


def test_反证_偏离清单登记已原生支持项必须红():
    """偏离清单里混入一个已原生支持的名字 → 陈旧豁免（红）。"""
    supported = sorted(_NATIVE_SUPPORTED)[0]
    stale = gate_stale_deviations(_DEVIATION_NAMES | {supported}, _NATIVE_SUPPORTED)
    assert stale == [supported], '已原生支持项进偏离清单没判红——规则4失效'


def test_反证_runtime声明无定义必须红():
    """codegen declare 一个 runtime_typed.c 没有定义的符号 → 红（C 库白名单除外）。"""
    assert gate_runtime_declare_undefined({'dv_ghost_T1329'}, _RUNTIME_DEFS) == \
        ['dv_ghost_T1329']
    # C 库白名单是显式豁免：strcmp 无 runtime 定义也应放行
    assert gate_runtime_declare_undefined({'strcmp'}, _RUNTIME_DEFS) == []
    # 非白名单的裸符号不放行
    assert gate_runtime_declare_undefined({'pthread_create'}, _RUNTIME_DEFS) == \
        ['pthread_create']


def test_反证_通配符或空字段偏离条目必须红():
    """偏离清单写通配符/整类豁免/空字段 → 结构校验必须报错。"""
    errs = gate_deviation_entry_errors([
        {'name': '*', 'reason': '偷懒', 'fallback': '无'},
        {'name': '某名T1329', 'reason': '', 'fallback': '无'},
        {'name': '另一名T1329', 'reason': '因', 'fallback': ' '},
        {'name': '重复名T1329', 'reason': '因', 'fallback': '用'},
        {'name': '重复名T1329', 'reason': '因', 'fallback': '用'},
    ])
    assert any('通配符' in e for e in errs), '通配符条目没被判错'
    assert any('reason 为空' in e for e in errs), '空 reason 没被判错'
    assert any('fallback 为空' in e for e in errs), '空 fallback 没被判错'
    assert any('重复条目' in e for e in errs), '重复条目没被判错'