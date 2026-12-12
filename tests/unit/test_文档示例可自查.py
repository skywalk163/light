#!/usr/bin/env python3
"""T-0793 门禁：文档里的光明代码块必须能过自己的 strict linter。

抽取 AGENTS.md / llms.txt / docs/ai/*.md 的 ```光明 代码块，逐块跑
`python cli/light.py ai check --agent --json`，要求：
- `ok=true`，`diagnostics` 为空（D201/D202/D203 全部 0）；
- 显式带 `<!-- lint-ignore -->` 的块跳过（豁免必须写理由，不能整篇默认豁免）。

同时咬住裁决：主形式是 `印`（spec 登记），文档不许再教 `打印`。
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..'))
_CLI = os.path.join(_ROOT, 'cli', 'light.py')

_来源 = [
    os.path.join(_ROOT, 'AGENTS.md'),
    os.path.join(_ROOT, 'llms.txt'),
] + sorted(glob.glob(os.path.join(_ROOT, 'docs', 'ai', '*.md')))


def _抽取代码块(path: str) -> list:
    """返回 [(起始行号, 代码, 是否 lint-ignore)]。"""
    with open(path, encoding='utf-8') as f:
        lines = f.read().splitlines()
    blocks = []
    i = 0
    while i < len(lines):
        m = re.match(r'```(光明|light)\s*$', lines[i].strip())
        if not m:
            i += 1
            continue
        start = i + 1
        i += 1
        body = []
        while i < len(lines) and not lines[i].strip().startswith('```'):
            body.append(lines[i])
            i += 1
        # 前后 3 行内出现 lint-ignore 视为显式豁免
        lo = max(0, start - 4)
        hi = min(len(lines), i + 2)
        ignore = any('lint-ignore' in ln for ln in lines[lo:hi])
        blocks.append((start, '\n'.join(body).rstrip() + '\n', ignore))
        i += 1
    return blocks


def _strict_check(code: str) -> dict:
    with tempfile.TemporaryDirectory(prefix='_doc_lint_') as d:
        path = os.path.join(d, '示例.light')
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(code)
        proc = subprocess.run(
            [sys.executable, _CLI, 'ai', 'check', '--agent', '--json', path],
            cwd=_ROOT, capture_output=True, text=True, timeout=120,
            env={**os.environ, 'PYTHONUTF8': '1'},
        )
    payload = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith('{'):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
    assert isinstance(payload, dict), f'没有可解析的 JSON:\n{proc.stdout}\n{proc.stderr}'
    assert isinstance(payload.get('ok'), bool), payload
    assert 'diagnostics' in payload, payload
    return payload


def test_文档代码块逐块过_strict():
    failures = []
    checked = 0
    for path in _来源:
        if not os.path.exists(path):
            continue
        for lineno, code, ignore in _抽取代码块(path):
            if ignore:
                continue
            checked += 1
            payload = _strict_check(code)
            diags = payload.get('diagnostics') or []
            if not payload.get('ok') or diags:
                failures.append(
                    f"{os.path.relpath(path, _ROOT)}:{lineno} "
                    f"ok={payload.get('ok')} diagnostics={len(diags)} "
                    f"{[d.get('code') for d in diags][:6]}")
    assert checked, '一个光明代码块都没抽到——抽取器坏了'
    assert not failures, '文档示例过不了 strict:\n  ' + '\n  '.join(failures)


def test_AGENTS_教的是主形式():
    with open(os.path.join(_ROOT, 'AGENTS.md'), encoding='utf-8') as f:
        text = f.read()
    assert '印("你好，世界")' in text
    assert '`print` 一律写 `印`' in text
    assert '一律写 `打印`' not in text
    assert '`段`、`若`、`否`、`遍`' in text


def test_hello_示例零_D2xx():
    path = os.path.join(_ROOT, 'examples', 'hello.light')
    payload = _strict_check(open(path, encoding='utf-8').read())
    diags = payload.get('diagnostics') or []
    strict = [d for d in diags if str(d.get('code', '')).startswith('D2')]
    assert payload.get('ok'), f'hello.light ok=false: {diags[:3]}'
    assert not strict, f'hello.light 仍有 D2xx: {[d.get("code") for d in strict]}'
