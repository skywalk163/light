#!/usr/bin/env python3
"""T-0790 门禁：内置名 × 腿矩阵与代码双向一致，差异条目带卡号 + 到期日。

矩阵本体由 ``tools/ci/gen_builtin_leg_matrix.py`` 从三处可执行源头生成；
本测试只做「有牙」校验，不复制抽取逻辑：

1. ``--check`` 必须 rc=0（代码注册名 ↔ 矩阵双向一致、无状态漂移）；
2. 差异条目必须带 ``T-号`` + 未过期到期日；
3. ``差异类型=无`` 占比 >= 90%；
4. 本卡点名的几条语义必须落在矩阵里（防矩阵被悄悄删条目变绿）。
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..'))
_SCRIPT = os.path.join(_ROOT, 'tools', 'ci', 'gen_builtin_leg_matrix.py')
_MATRIX = os.path.join(_ROOT, 'docs', '内置名×腿矩阵.json')

sys.path.insert(0, os.path.join(_ROOT, 'tools', 'ci'))
for _p in (_ROOT, os.path.join(_ROOT, 'src'), os.path.join(_ROOT, 'stdlib')):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _跑转译腿(src: str) -> str:
    """用 legacy 后端编译并执行，返回 stdout —— 验证映射真的落地，不只查表。"""
    from light_parser_v3 import LightParser
    from code_generator import PythonCodeGenerator

    module = LightParser().parse(src)
    py = PythonCodeGenerator(stdlib_dir=os.path.join(_ROOT, 'stdlib')).generate(
        module, is_main=True)
    buf = io.StringIO()
    g = {'__name__': '__main__', '__file__': os.path.join(_ROOT, 'tests', 't0790.light')}
    with contextlib.redirect_stdout(buf):
        exec(compile(py, '<t0790>', 'exec'), g, g)
    return buf.getvalue()


def _矩阵() -> dict:
    assert os.path.exists(_MATRIX), f'矩阵文件不见了: {_MATRIX}'
    with open(_MATRIX, encoding='utf-8') as f:
        return json.load(f)


def _条目(data: dict) -> dict:
    return {e['name']: e for e in data['条目']}


def test_check_子命令与代码双向一致():
    """代码里注册了矩阵没登记、或矩阵登记了代码没有，都必须红。"""
    env = dict(os.environ)
    env.setdefault('PYTHONUTF8', '1')
    proc = subprocess.run(
        [sys.executable, _SCRIPT, '--check'],
        cwd=_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, f'--check 失败:\n{proc.stdout}\n{proc.stderr}'


def test_差异条目必须带卡号和未过期到期日():
    data = _矩阵()
    today = dt.date.today()
    bad = []
    for entry in data['条目']:
        if entry['差异类型'] == '无':
            continue
        if not re.fullmatch(r'T-\d{3,5}', str(entry.get('issue') or '')):
            bad.append(f"{entry['name']}: issue 缺失/格式错 -> {entry.get('issue')!r}")
            continue
        try:
            due = dt.date.fromisoformat(entry['到期日'])
        except (TypeError, ValueError):
            bad.append(f"{entry['name']}: 到期日无效 -> {entry.get('到期日')!r}")
            continue
        if due < today:
            bad.append(f"{entry['name']}: 到期日已过 -> {due}")
    assert not bad, '差异条目台账不合格:\n  ' + '\n  '.join(bad)


def test_无差异占比不低于九成():
    data = _矩阵()
    total = len(data['条目'])
    clean = sum(1 for e in data['条目'] if e['差异类型'] == '无')
    assert total >= 100, f'矩阵条目太少（{total}），疑似抽取坏了'
    ratio = clean / total
    assert ratio >= 0.90, f'差异类型=无 占比 {ratio:.1%} < 90%（{clean}/{total}）'
    # 矩阵里记的统计数不能自说自话
    assert data['统计']['条目总数'] == total
    assert data['统计']['差异类型为无'] == clean


def test_类型名两腿都注册且语义不再是名称错误():
    entry = _条目(_矩阵())['类型名']
    assert entry['转译腿']['status'] == '已注册', '转译腿缺 `类型名`——本卡核心回归'
    assert entry['原生腿']['status'] == '已注册'
    assert entry['差异类型'] == '无'
    assert 'type(x).__name__' in entry['转译腿']['语义摘要']


def test_类型名在转译腿真跑出类型名():
    """不只查矩阵：编译执行 `类型名(...)`，必须输出 str/int/bool/list/NoneType。"""
    out = _跑转译腿(
        '段落 主:\n'
        '  打印 类型名("abc")\n'
        '  打印 类型名(123)\n'
        '  打印 类型名(真)\n'
        '  打印 类型名([1, 2])\n'
        '  打印 类型名(空)\n'
        '\n主()\n'
    )
    assert [ln.strip() for ln in out.strip().splitlines()] == [
        'str', 'int', 'bool', 'list', 'NoneType']


def test_取类型差异已登记不假绿():
    """转译腿补上正确语义；原生腿因子词法切分不可达，差异必须带卡号 + 到期日。"""
    entry = _条目(_矩阵())['取类型']
    assert entry['转译腿']['status'] == '已注册'
    assert entry['原生腿']['status'] == '已注册'
    assert entry['差异类型'] == '语义分歧'
    assert entry['issue'] == 'T-0790'
    assert entry['到期日']


def test_已知同名不同义已登记为语义分歧():
    entries = _条目(_矩阵())
    for name, issue in (('是字节', 'T-0599'), ('类型', 'T-0790')):
        assert entries[name]['差异类型'] == '语义分歧', f'{name} 应登记为语义分歧'
        assert entries[name]['issue'] == issue
        assert entries[name]['到期日'], f'{name} 缺到期日'
