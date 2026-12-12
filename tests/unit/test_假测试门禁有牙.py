# -*- coding: utf-8 -*-
"""T-0794：假测试门禁必须有牙——新增一条 not-none 必须被扫出并判红。

卡面验收路径是 `tests/unit/test_假测试门禁有牙.py`；仓库里已有的
`test_CI门禁有牙.py` 管的是 CI 台账，不是这一形态，故单独落文件。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPT = os.path.join(_ROOT, 'tools', 'ci', 'assert_quality.py')


def _run(root, baseline):
    return subprocess.run(
        [sys.executable, _SCRIPT, '--root', root, '--baseline', baseline],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, 'PYTHONUTF8': '1'},
    )


def test_新增_not_none_判红(tmp_path):
    (tmp_path / 'test_样本.py').write_text(
        'def test_x():\n    x = object()\n    assert x is not None\n',
        encoding='utf-8',
    )
    baseline = tmp_path / 'baseline.json'
    baseline.write_text(json.dumps({'version': 2, 'violations': []}),
                        encoding='utf-8')
    proc = _run(str(tmp_path), str(baseline))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert '新增违规 1 条' in proc.stdout
    assert 'not-none' in proc.stdout or '非空断言式' in proc.stdout


def test_基线内_not_none_不判红(tmp_path):
    (tmp_path / 'test_样本.py').write_text(
        'def test_x():\n    x = object()\n    assert x is not None\n',
        encoding='utf-8',
    )
    baseline = tmp_path / 'baseline.json'
    baseline.write_text(json.dumps({'version': 2, 'violations': [{
        'file': 'test_样本.py', 'line': 3, 'cat': 'not-none',
        'text': 'assert x is not None',
    }]}), encoding='utf-8')
    proc = _run(str(tmp_path), str(baseline))
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_list_cat_not_none_按文件聚合(tmp_path):
    (tmp_path / 'test_样本.py').write_text(
        'def test_x():\n    x = object()\n    assert x is not None\n'
        'def test_y():\n    y = object()\n    assert y is not None\n',
        encoding='utf-8',
    )
    proc = subprocess.run(
        [sys.executable, _SCRIPT, '--root', str(tmp_path),
         '--list', '--cat', 'not-none', '--format', 'csv'],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, 'PYTHONUTF8': '1'},
    )
    assert proc.returncode == 0, proc.stderr
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    assert lines[0] == 'file,file_count,line,cat,text'
    assert len(lines) == 3
    assert all('test_样本.py,2,' in l for l in lines[1:])
