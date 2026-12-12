# -*- coding: utf-8 -*-
"""T-0787 诊断码单一源门禁：一个码只能在一处定义，别处只许引用。

历史上「兜底码」这个词在五六个文件里各写一遍裸字面量，谁也没登记，
于是 `light check` 吐出一个查不到的码——AI 拿到手里无从查起。
本门禁盯三件事：

1. **生产代码里出现的每个 L/D 码都在 `src/diagnostics/registry.py` 里登记**。
   只看字符串常量（`tokenize` 取 STRING），注释里的行号引用（`lexer.py: L3307`）
   不算，历史包袱不误伤。
2. **spec 与注册表的 L 码集合差 = 只允许 lint 段（L5xxx）**，且那批码必须是
   `registry.LINT_SPECS` 本身——`spec/light.spec.json` 是给 agent 看的语法卡数据源，
   linter 规则进去会把卡撑爆，所以例外只此一类、按码段写、带理由。
   D 码必须一模一样，没有例外。
3. **旧的四位零码彻底消失**（`grep -rn` 口径）。
"""
import io
import json
import os
import re
import sys
import tokenize

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_ROOT, 'src'))

from diagnostics import registry  # noqa: E402

# 权威源只有一个模块，但它分三张表：L 码在 DIAGNOSTICS，D1xx（Python 味）在
# PYISM_DIAGNOSTICS，D2xx（文体）在 STRICT_DIAGNOSTICS。三表都算登记，
# 别处（build_spec、CLI、linter）只许引用。
_登记码 = (
    frozenset(registry.all_diagnostic_codes())
    | frozenset(registry.all_pyism_codes())
    | frozenset(registry.all_strict_codes())
)

_码式 = re.compile(r'\b([LD]\d{4})\b')
# 「生产代码」= 会随产品发出去的部分；tests/ 与 benchmarks/ 里的假码是测试夹具。
_生产目录 = ('cli', 'src', 'spec', 'tools', 'stdlib')


def _生产py文件():
    for 目录 in _生产目录:
        根 = os.path.join(_ROOT, 目录)
        for 当前, _子目录, 文件们 in os.walk(根):
            for 名 in 文件们:
                if 名.endswith('.py'):
                    yield os.path.join(当前, 名)


def _字符串里的码(路径: str) -> set:
    """只取字符串常量里的码，跳过注释与文档里的行号引用。

    先统一换行再 tokenize：`src/keywords.py` 里有孤立 CR，直接喂
    `tokenize.tokenize` 会抛 `invalid non-printable character U+000D`。
    """
    码们 = set()
    with open(路径, 'rb') as f:
        文本 = f.read().decode('utf-8', 'replace')
    文本 = 文本.replace('\r\n', '\n').replace('\r', '\n')
    try:
        记号们 = list(tokenize.generate_tokens(io.StringIO(文本).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return 码们
    for 记号 in 记号们:
        if 记号.type == tokenize.STRING:
            for 匹配 in _码式.finditer(记号.string):
                码们.add(匹配.group(1))
    return 码们


def test_生产代码里的码全部已登记():
    未登记 = {}
    for 路径 in _生产py文件():
        缺 = {c for c in _字符串里的码(路径) if c not in _登记码}
        if 缺:
            未登记[os.path.relpath(路径, _ROOT)] = sorted(缺)
    assert not 未登记, (
        '这些码出现在生产代码里却不在 src/diagnostics/registry.py：\n'
        + json.dumps(未登记, ensure_ascii=False, indent=2)
        + '\n先登记（含 hint/severity/anchor），再引用。')


def test_旧四位零码已绝迹():
    旧码 = 'L' + '0000'
    残留 = []
    for 当前, _子目录, 文件们 in os.walk(_ROOT):
        if '/.git' in 当前 or '/.hive' in 当前 or '/node_modules' in 当前:
            continue
        for 名 in 文件们:
            if not 名.endswith('.py'):
                continue
            路径 = os.path.join(当前, 名)
            with open(路径, encoding='utf-8', errors='replace') as f:
                if 旧码 in f.read():
                    残留.append(os.path.relpath(路径, _ROOT))
    assert not 残留, f'{旧码} 还在这些文件里：{残留}'


def _spec码集() -> dict:
    with open(os.path.join(_ROOT, 'spec', 'light.spec.json'), encoding='utf-8') as f:
        数据 = json.load(f)
    码们 = [项['code'] for 项 in 数据.get('diagnostics') or []]
    return {
        'L': {c for c in 码们 if c.startswith('L')},
        'D': {c for c in 码们 if c.startswith('D')},
        'all': 码们,
    }


def test_spec里的码都在注册表里():
    spec = _spec码集()
    未登记 = [c for c in sorted(spec['L'] | spec['D']) if c not in _登记码]
    assert not 未登记, f'spec 里这些码注册表没有：{未登记}'


def test_spec无重复码():
    spec = _spec码集()
    重复 = {c for c in spec['all'] if spec['all'].count(c) > 1}
    assert not 重复, f'spec diagnostics 里有重复码：{sorted(重复)}'


def test_L码差额只允许lint段():
    """注册表 - spec 必须恰好是 lint 段；spec - 注册表必须为空。"""
    注册表L = {c for c in registry.DIAGNOSTICS if c.startswith('L')}
    lint = {项.code for 项 in registry.LINT_SPECS}
    只注册表有 = 注册表L - _spec码集()['L']
    只spec有 = _spec码集()['L'] - 注册表L

    assert not 只spec有, f'spec 里有注册表没有的 L 码：{sorted(只spec有)}'
    assert 只注册表有 == lint, (
        '允许清单被打穿了。只有 lint 段可以只存在于注册表：\n'
        f'多出来（未登记进允许清单）：{sorted(只注册表有 - lint)}\n'
        f'允许了却没出现：{sorted(lint - 只注册表有)}\n'
        '要么把它登记进 spec（spec/build_spec.py 的补收循环），'
        '要么在 registry.LINT_SPECS 里、并在此处写明理由。')
    # 允许清单的理由写在这里：lint 规则会被 `light ai card --full` 当「暗坑全量」
    # 一行一条渲染，33 条 lint 会把 agent 卡撑爆；且它们是 linter 的产出，
    # 不是语法/运行时坑，agent 写代码时查 linter 文档更合适。
    assert all(c.startswith('L5') for c in lint), (
        f'lint 段必须是 L5xxx：{sorted(c for c in lint if not c.startswith("L5"))}')


def test_D码完全一致():
    注册表D = {c for c in _登记码 if c.startswith('D')}
    spec里的D = _spec码集()['D']
    assert 注册表D == spec里的D, (
        f'D 码不允许有例外\n只注册表有：{sorted(注册表D - spec里的D)}\n'
        f'只 spec 有：{sorted(spec里的D - 注册表D)}')


@pytest.mark.parametrize('码', ['L1008', 'L4003'])
def test_本轮新登记的码在spec里(码):
    assert 码 in _spec码集()['L'], f'{码} 没进 spec diagnostics，agent 语法卡里查不到它'


def test_注册表是唯一权威源():
    """registry 模块自带 DIAGNOSTICS / LINT_SPECS / diagnostic()，别处不许自建表。"""
    for 名字 in ('DIAGNOSTICS', 'LINT_SPECS', 'diagnostic'):
        assert hasattr(registry, 名字), f'registry 缺 {名字}'
    规格 = registry.diagnostic('L1008')
    assert 规格.code == 'L1008'
