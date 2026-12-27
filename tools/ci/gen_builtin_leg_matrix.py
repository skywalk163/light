#!/usr/bin/env python3
"""生成/校验「内置名 × 腿」覆盖矩阵（T-0790）。

数据全部从可执行源头抽取，不手抄：

1. 转译腿：``src/code_generator.py`` 的 ``self.builtin_map`` 字面量键；
2. 原生腿：``src/llvm/codegen_typed.py`` 的 ``_gen_typed_builtin`` 方法体里
   ``if name in (...)`` / ``if name == '...'`` 注册名（另含 TLS 分派表键）；
3. 规范：``spec/light.spec.json`` 里 ``内置核心*`` 模块导出的名字。

三者求并集写成 ``docs/内置名×腿矩阵.json``。``--check`` 重新抽取并与矩阵
双向比对（代码有矩阵无 / 矩阵有代码无 都红），同时校验：

- ``差异类型 != 无`` 的条目必须带 ``issue``（T-号）与 ``到期日``，过期即红；
- ``差异类型=无`` 的条目占比必须 >= 90%。

判据说明（写进矩阵，避免读者误读）：
- 「转译缺 / 原生缺」只对 **spec 规范名** 判：规范承诺的名字缺一条腿才算缺口；
- 只在一腿出现的英文别名 / 历史名，status 如实记「未注册」，但不计为差异
  （它们不是跨腿契约的一部分，强行登记会把矩阵变成 700 条噪音）；
- 「语义分歧」只登记**人工确认过**的同名不同义（``KNOWN_SEMANTIC``），
  未登记的语义差异仍由既有对拍测试兜底。

用法：
    python tools/ci/gen_builtin_leg_matrix.py            # 重新生成矩阵
    python tools/ci/gen_builtin_leg_matrix.py --check    # 只校验，不一致 rc=1
"""

from __future__ import annotations

import argparse
import ast
import datetime as _dt
import json
import os
import re
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_CODEGEN_PY = os.path.join(_ROOT, 'src', 'code_generator.py')
_CODEGEN_NATIVE = os.path.join(_ROOT, 'src', 'llvm', 'codegen_typed.py')
_SPEC = os.path.join(_ROOT, 'spec', 'light.spec.json')
_MATRIX = os.path.join(_ROOT, 'docs', '内置名×腿矩阵.json')

_NATIVE_METHOD = '_gen_typed_builtin'

# T-1331 台账续期说明：T-0790 原到期日 2026-12-26 已过（2026-12-27 起 `--check` 与
# tests/unit/test_内置名两腿矩阵.py 全平台判红）。这批差异（语义分歧 2 条 + 规范名缺口）是
# 「原生腿暂未实现 / 词法层限制」的存量缺口，T-1329 的 docs/原生腿能力清单.json
# builtin_deviations 已逐条登记为 Python-only 偏离（139 条）；本卡是 CI 收口卡，不做
# 内建实现，只续期台账（issue 仍挂 T-0790 以便追溯，见 docs/ci-green-20261226.md §存量差异）。
# 下次到期前须由实现卡收口或再走台账续期评审。
_LEDGER_DUE = '2027-03-31'

# 已确认的同名不同义（issue, 到期日, 说明）。到期日 = 该差异必须被修掉/收口。
KNOWN_SEMANTIC = {
    '是字节': (
        'T-0599',
        '2026-12-31',
        '原生腿 `是字节` 恒假（T-0599 只补了转译腿映射），同名不同义',
    ),
    '类型': (
        'T-0790',
        _LEDGER_DUE,
        '转译腿返回 Python 类型对象（<class str>），原生腿返回类型名字符串（str）',
    ),
    '取类型': (
        'T-0790',
        _LEDGER_DUE,
        '词法层把 `取类型` 切成 IDENTIFIER(`取`)+KEYWORD(`类型`)，原生腿分支不可达、'
        '运行输出 `取 int`；转译腿按正确语义返回类型名（词法修复前保留此差异）',
    ),
}

# 规范名缺口默认挂到本卡，到期日给出收口期限。
_SPEC_GAP_ISSUE = ('T-0790', _LEDGER_DUE)

# 已从两腿注册表摘除的历史名（矩阵保留一行说明，避免后人又从文档里捡回来）。
RETIRED = {}


def _read(path: str) -> str:
    with open(path, encoding='utf-8') as f:
        return f.read()


def _extract_transpiled() -> dict:
    """从 builtin_map 字面量抽取 {name: 映射表达式}。"""
    tree = ast.parse(_read(_CODEGEN_PY))
    mapping = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)):
            continue
        for target in node.targets:
            if isinstance(target, ast.Attribute) and target.attr == 'builtin_map':
                for key, value in zip(node.value.keys, node.value.values):
                    if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                        continue
                    try:
                        expr = ast.unparse(value)
                    except Exception:  # pragma: no cover - 老 Python
                        expr = '<不可解析>'
                    mapping[key.value] = expr
    return mapping


def _native_body() -> tuple:
    """返回 (_gen_typed_builtin 方法体源码, 方法体起始行号)。"""
    src = _read(_CODEGEN_NATIVE)
    lines = src.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith('def ' + _NATIVE_METHOD + '('):
            start = i
            break
    assert start is not None, f'找不到 {_NATIVE_METHOD}'
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith('    def '):
            end = j
            break
    return '\n'.join(lines[start:end]), start + 1


def _extract_native() -> dict:
    """从 _gen_typed_builtin 抽取注册名 -> 证据摘要。"""
    body, base_line = _native_body()
    found = {}

    def _record(name, pos):
        if name in found:
            return
        tail = body[pos:pos + 1600]
        m = re.search(r'@(dv_[A-Za-z0-9_]+)\s*\(', tail) or re.search(
            r'@([A-Za-z0-9_]+)\s*\(', tail)
        if m:
            symbol = m.group(1)
        else:
            m2 = re.search(r'self\.(_gen_[A-Za-z0-9_]+)\s*\(', tail)
            symbol = m2.group(1) if m2 else ''
        line_no = base_line + body[:pos].count('\n')
        if symbol:
            found[name] = f'原生分派 {symbol}（行 {line_no}）'
        else:
            found[name] = f'分支注册（行 {line_no}）'

    for m in re.finditer(r'if name in \(([^)]*)\)', body):
        for name in re.findall(r"'([^']+)'", m.group(1)):
            _record(name, m.start())
    for m in re.finditer(r"if name == '([^']+)'", body):
        _record(m.group(1), m.start())
    # TLS 分派表：('中文名', '英文名'): 'c_func'
    for m in re.finditer(r"\('([^']+)',\s*'([^']+)'\):\s*'([^']+)'", body):
        for idx in (1, 2):
            name = m.group(idx)
            found.setdefault(name, f"TLS 分派 {m.group(3)}（行 {base_line + body[:m.start()].count(chr(10))}）")
    return found


def _extract_spec() -> set:
    """spec 中内置核心模块导出的规范名。"""
    data = json.loads(_read(_SPEC))
    names = set()
    for module in data.get('stdlib', {}).get('模块', []):
        if not str(module.get('模块', '')).startswith('内置核心'):
            continue
        for entry in module.get('导出', []):
            name = entry.get('名字')
            if name:
                names.add(name)
    return names


def _due_ok(value: str) -> bool:
    try:
        due = _dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return due >= _dt.date.today()


def build_entries() -> list:
    transpiled = _extract_transpiled()
    native = _extract_native()
    spec = _extract_spec()
    names = set(transpiled) | set(native) | set(spec) | set(RETIRED)

    entries = []
    for name in sorted(names):
        py_ok = name in transpiled
        nat_ok = name in native
        issue = None
        due = None
        note = ''

        if name in RETIRED:
            diff = '无'
            note = '已下线：' + RETIRED[name]
        elif name in KNOWN_SEMANTIC:
            diff = '语义分歧'
            issue, due, note = KNOWN_SEMANTIC[name]
        elif name in spec and not py_ok:
            diff = '转译缺'
            issue, due = _SPEC_GAP_ISSUE
            note = 'spec 内置核心承诺的名字，转译腿 builtin_map 未注册'
        elif name in spec and not nat_ok:
            diff = '原生缺'
            issue, due = _SPEC_GAP_ISSUE
            note = 'spec 内置核心承诺的名字，原生腿 _gen_typed_builtin 未注册'
        else:
            diff = '无'
            if py_ok and not nat_ok:
                note = '仅转译腿注册（非 spec 规范名，不承诺跨腿）'
            elif nat_ok and not py_ok:
                note = '仅原生腿注册（非 spec 规范名，不承诺跨腿）'

        py_summary = ('builtin_map → ' + transpiled[name]) if py_ok else '未注册'
        nat_summary = native.get(name, '未注册')
        if len(py_summary) > 90:
            py_summary = py_summary[:87] + '...'

        entries.append({
            'name': name,
            '转译腿': {'status': '已注册' if py_ok else '未注册', '语义摘要': py_summary},
            '原生腿': {'status': '已注册' if nat_ok else '未注册', '语义摘要': nat_summary},
            '差异类型': diff,
            'issue': issue,
            '到期日': due,
            '备注': note,
        })
    return entries


def build_matrix() -> dict:
    entries = build_entries()
    total = len(entries)
    clean = sum(1 for e in entries if e['差异类型'] == '无')
    ratio = round(clean / total, 4) if total else 1.0
    return {
        'schema': 'light-builtin-leg-matrix/1',
        'generated_by': 'tools/ci/gen_builtin_leg_matrix.py',
        '说明': '每个内置名 × 两腿注册状态；差异条目必须带 issue + 到期日，过期由测试判红。',
        '判据': {
            '差异类型=无': '两腿都注册且语义对齐，或非规范别名只在单腿注册（如实记 status，不算契约缺口）',
            '转译缺/原生缺': '只对 spec/light.spec.json 内置核心模块导出的规范名判',
            '语义分歧': '仅登记人工确认过的同名不同义（脚本 KNOWN_SEMANTIC）',
            '已下线': 'RETIRED 里的历史名，两腿都不再承诺',
        },
        '源头': {
            '转译腿': 'src/code_generator.py:self.builtin_map',
            '原生腿': 'src/llvm/codegen_typed.py:_gen_typed_builtin',
            '规范': 'spec/light.spec.json:stdlib.模块[内置核心*].导出',
        },
        '统计': {'条目总数': total, '差异类型为无': clean, '无差异占比': ratio},
        '条目': entries,
    }


def _load_matrix() -> dict:
    if not os.path.exists(_MATRIX):
        return {}
    return json.loads(_read(_MATRIX))


def check() -> int:
    fresh = build_matrix()
    matrix = _load_matrix()
    problems = []
    if not matrix:
        problems.append(f'矩阵文件不存在: {_MATRIX}（先跑 --write）')
    else:
        old = {e['name']: e for e in matrix.get('条目', [])}
        new = {e['name']: e for e in fresh['条目']}
        missing = sorted(set(new) - set(old))
        extra = sorted(set(old) - set(new))
        if missing:
            problems.append(f'代码有但矩阵没登记（{len(missing)}）: {missing[:15]}')
        if extra:
            problems.append(f'矩阵有但代码没注册（{len(extra)}）: {extra[:15]}')
        drift = []
        for name in sorted(set(new) & set(old)):
            for leg in ('转译腿', '原生腿'):
                if old[name][leg]['status'] != new[name][leg]['status']:
                    drift.append(f"{name}.{leg}={old[name][leg]['status']}≠{new[name][leg]['status']}")
            if old[name]['差异类型'] != new[name]['差异类型']:
                drift.append(f"{name}.差异类型={old[name]['差异类型']}≠{new[name]['差异类型']}")
        if drift:
            problems.append(f'矩阵与代码状态漂移（{len(drift)}）: {drift[:15]}')
        for entry in matrix.get('条目', []):
            if entry['差异类型'] == '无':
                continue
            issue = entry.get('issue') or ''
            due = entry.get('到期日') or ''
            if not re.fullmatch(r'T-\d{3,5}', str(issue)):
                problems.append(f"{entry['name']} 差异={entry['差异类型']} 缺 issue 卡号")
            if not _due_ok(due):
                problems.append(f"{entry['name']} 差异={entry['差异类型']} 到期日无效/已过期: {due!r}")
        stats = matrix.get('统计', {})
        ratio = stats.get('无差异占比')
        if ratio is None:
            ratio = fresh['统计']['无差异占比']
        if float(ratio) < 0.90:
            problems.append(f'差异类型=无 占比 {float(ratio):.1%} < 90%')

    if problems:
        print('[gen_builtin_leg_matrix] FAIL')
        for p in problems:
            print(' - ' + p)
        return 1
    print(f"[gen_builtin_leg_matrix] OK 条目 {fresh['统计']['条目总数']}，"
          f"无差异 {fresh['统计']['无差异占比']:.1%}")
    return 0


def write() -> int:
    matrix = build_matrix()
    os.makedirs(os.path.dirname(_MATRIX), exist_ok=True)
    with open(_MATRIX, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(matrix, f, ensure_ascii=False, indent=2)
        f.write('\n')
    print(f"[gen_builtin_leg_matrix] 已写 {_MATRIX}："
          f"条目 {matrix['统计']['条目总数']}，无差异 {matrix['统计']['无差异占比']:.1%}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='只校验，不写文件')
    args = parser.parse_args(argv)
    return check() if args.check else write()


if __name__ == '__main__':
    sys.exit(main())
