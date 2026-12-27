# -*- coding: utf-8 -*-
"""T-1331 守卫：light 四平台 CI 收口报告 docs/ci-green-20261226.md 的字段完整性与诚实性。

守卫点（任一不满足即红）：
1. 报告存在，含「机器可读摘要」JSON 块（<!-- ci-green-data:start --> … <!-- ci-green-data:end -->）；
2. 必填字段（报告日期/仓库/基线提交/平台清单/未观察项/总判定）非空；平台清单每项必有
   平台、run、提交、结论、修复前失败、修复后未修失败、用时，且 run/提交/结论/用时非空；
3. 诚实性：写「全绿」的判定下不得同时列未修失败（总判定含「全绿」→ 所有 未修失败 必为空；
   单平台结论含「全绿」同理）；列了未修失败的平台，其结论不得写「全绿」；
4. 报告不得含凭据/令牌字样（ghp_/github_pat_/私钥块/SSH_PASS_ 等）；
5. 命令证据在文（tools/remote_ci.py 与 pytest 命令至少出现一次）。
"""
from __future__ import annotations

import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..'))
_DOC = os.path.join(_ROOT, 'docs', 'ci-green-20261226.md')

_START = '<!-- ci-green-data:start -->'
_END = '<!-- ci-green-data:end -->'

_SECRET_RE = re.compile(
    r'(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}'
    r'|-----BEGIN [A-Z ]*PRIVATE KEY-----|SSH_PASS_[A-Z_]*\s*=\s*\S+'
    r'|Authorization:\s*Bearer\s+\S+)'
)


def _doc_text() -> str:
    assert os.path.isfile(_DOC), f'缺少 CI 收口报告: {_DOC}'
    with open(_DOC, encoding='utf-8') as f:
        return f.read()


def _payload() -> dict:
    text = _doc_text()
    assert _START in text and _END in text, '报告缺少机器可读摘要标记'
    m = re.search(re.escape(_START) + r'\s*```json\s*(.*?)\s*```\s*' + re.escape(_END), text, re.S)
    assert m, '机器可读摘要块不是 ```json 围栏'
    return json.loads(m.group(1))


def test_报告存在且摘要可解析():
    data = _payload()
    assert isinstance(data, dict)
    for key in ('报告日期', '仓库', '基线提交', '平台清单', '未观察项', '总判定'):
        assert key in data, f'摘要缺字段 {key}'
    assert data['仓库'] == 'light'
    assert re.fullmatch(r'[0-9a-f]{7,40}', str(data['基线提交'])), data['基线提交']
    assert isinstance(data['平台清单'], list) and data['平台清单'], '平台清单为空'
    assert isinstance(data['未观察项'], list), '未观察项必须是列表'
    assert str(data['总判定']).strip(), '总判定为空'
    assert re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(data['报告日期'])), data['报告日期']


def test_平台条目字段非空():
    data = _payload()
    for p in data['平台清单']:
        for key in ('平台', 'run', '提交', '结论', '修复前失败', '修复后未修失败', '用时'):
            assert key in p, f'平台条目缺 {key}: {p}'
        assert str(p['平台']).strip()
        assert str(p['run']).strip()
        assert str(p['提交']).strip()
        assert str(p['结论']).strip()
        assert str(p['用时']).strip()
        assert isinstance(p['修复前失败'], list), '修复前失败必须是列表'
        assert isinstance(p['修复后未修失败'], list), '修复后未修失败必须是列表'
        for item in p['修复前失败'] + p['修复后未修失败']:
            assert str(item).strip(), f'失败清单有空项: {p["平台"]}'


def test_写全绿不得同时列未修失败():
    data = _payload()
    all_unfixed = [
        (p['平台'], item)
        for p in data['平台清单']
        for item in p['修复后未修失败']
    ]
    if '全绿' in str(data['总判定']):
        assert not all_unfixed, (
            '总判定写「全绿」但仍有未修失败:\n  '
            + '\n  '.join(f'{pl}: {it}' for pl, it in all_unfixed)
        )
    for p in data['平台清单']:
        if '全绿' in str(p['结论']):
            assert not p['修复后未修失败'], f"{p['平台']} 结论写全绿但列了未修失败"


def test_报告不含凭据或令牌字样():
    text = _doc_text()
    m = _SECRET_RE.search(text)
    assert not m, f'报告疑似含凭据: {m.group(0)[:24]}...'


def test_报告带命令证据且列出未观察项():
    text = _doc_text()
    assert 'tools/remote_ci.py' in text, '报告缺 0.88 远端命令证据'
    assert 'pytest' in text, '报告缺 pytest 命令证据'
    data = _payload()
    for item in data['未观察项']:
        assert str(item).strip(), '未观察项有空项'
    # 报告里必须有一节明确写未观察项（哪怕「无」也要落字，防静默省略）
    assert '未观察项' in text


def test_失败清单修复前后分列且修复有落点():
    data = _payload()
    text = _doc_text()
    # 有修复前失败的平台必须同时给出非空的「修复后」说明（结论/修复说明不能只写修复前）
    for p in data['平台清单']:
        if p['修复前失败']:
            assert '修复' in text, f'{p["平台"]} 列了修复前失败但正文无修复说明'
            assert str(p.get('修复说明', '')).strip(), f'{p["平台"]} 缺 修复说明 字段'


def test_报告提到四平台():
    data = _payload()
    joined = ' '.join(str(p['平台']) for p in data['平台清单'])
    for kw in ('Linux', 'Windows', 'macOS'):
        assert kw in joined, f'平台清单缺 {kw}'
    assert ('FreeBSD' in joined) or ('0.88' in joined), '平台清单缺 0.88/FreeBSD 远端'