#!/usr/bin/env python3
"""T-0792 门禁：文档数字必须来自单一源，且带口径。

``tools/ci/doc_numbers.py`` 从真实数据算 stdlib 模块数 / 诊断码数 / 原生腿能力
条目 / 版本 / 基线快照；本测试确保：

1. ``doc_numbers.py --check`` rc=0；
2. ``check_docs()`` 无错误（文档里 109 / 60+ 这类旧数字会被点名）；
3. STATUS 的 262 failed **没有被改成 0**，且链的基线文件写明「零失败快照」；
4. stdlib 顶层/含子目录两个口径都真实可算；
5. 原生腿能力快照不超过 HEAD 提交日后 30 天。
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..'))
sys.path.insert(0, os.path.join(_ROOT, 'tools', 'ci'))

import doc_numbers  # noqa: E402


def test_check_子命令为绿():
    env = dict(os.environ)
    env.setdefault('PYTHONUTF8', '1')
    proc = subprocess.run(
        [sys.executable, os.path.join(_ROOT, 'tools', 'ci', 'doc_numbers.py'), '--check'],
        cwd=_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, f'--check 失败:\n{proc.stdout}\n{proc.stderr}'


def test_文档比对无错误():
    errors = doc_numbers.check_docs()
    assert not errors, '文档数字不一致:\n  ' + '\n  '.join(
        f"{e['file']}:{e['line']} 文档={e['found']!r} 实际={e['expected']!r}"
        for e in errors)


def test_模块数双口径真实可算():
    nums = doc_numbers.collect()
    top = nums['stdlib']['顶层']
    all_ = nums['stdlib']['含子目录']
    assert top >= 100, f'顶层模块数异常: {top}'
    assert all_ >= top, f'含子目录({all_}) < 顶层({top})'
    assert 'glob stdlib/*.light' in nums['stdlib']['口径']


def test_诊断码与版本可算():
    nums = doc_numbers.collect()
    assert nums['diagnostics']['数量'] > 0
    assert nums['version']['值'] != '?'


def test_STATUS_保留真实红数并注明基线口径():
    with open(os.path.join(_ROOT, 'STATUS.md'), encoding='utf-8') as f:
        text = f.read()
    assert '262 failed' in text, 'STATUS 不许把 262 改成 0（那是藏红）'
    assert 'tests/unit' in text and '2026-12-01' in text
    assert '零失败快照' in text, '链接的 2026-10-26 基线文件必须写明是零失败快照'
    assert 'Windows' in text and 'python -m pytest' in text


def test_README_不再写_60_加():
    with open(os.path.join(_ROOT, 'README.md'), encoding='utf-8') as f:
        text = f.read()
    assert '60+个模块' not in text
    assert '121 个模块' in text


def test_原生腿能力快照不超过_30_天():
    nums = doc_numbers.collect()
    snap = dt.date.fromisoformat(nums['native_capability']['snapshot_date'])
    head = dt.date.fromisoformat(nums['head_commit_date'])
    assert (head - snap).days <= 30, f'能力清单快照 {snap} 落后 HEAD {head} 超过 30 天'


def test_生成脚本自己写快照日期与_commit():
    """脚本里不许再有硬编码的 2026-10-19 / ebe6668e5a43。"""
    with open(os.path.join(_ROOT, 'scripts', 'gen_native_capability_json.py'),
              encoding='utf-8') as f:
        text = f.read()
    assert '2026-10-19' not in text
    assert 'ebe6668e5a43' not in text
    assert '_snapshot_meta()' in text
