# -*- coding: utf-8 -*-
"""T-0796 门禁：`tests/` 下测试模块 basename 必须唯一。

pytest 在无 `tests/__init__.py` 的目录里按 basename 建模块名；同名文件在同一
rootdir 下会互相覆盖 `sys.modules`，谁遮蔽谁取决于收集顺序/xdist 分片。
"""
from __future__ import annotations

import collections
import glob
import os


_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TESTS = os.path.join(_ROOT, 'tests')


def _全部测试模块():
    """tests/ 下所有 test_*.py（与 pytest 的 python_files 口径一致）。"""
    路径们 = []
    for 路径 in glob.glob(os.path.join(_TESTS, '**', 'test_*.py'), recursive=True):
        if os.path.isfile(路径):
            路径们.append(os.path.relpath(路径, _ROOT).replace('\\', '/'))
    return sorted(路径们)


def _找重名(路径们):
    计数 = collections.defaultdict(list)
    for 相对 in 路径们:
        计数[os.path.basename(相对)].append(相对)
    return {名: 路径们 for 名, 路径们 in 计数.items() if len(路径们) > 1}


def _重名组():
    return _找重名(_全部测试模块())


def test_测试模块名唯一():
    重名 = _重名组()
    assert not 重名, '测试模块重名会互相遮蔽 sys.modules：\n' + '\n'.join(
        '  %s: %s' % (名, ' / '.join(路径们))
        for 名, 路径们 in sorted(重名.items()))


def test_扫描面覆盖四组原重名():
    """反跑：扫描面必须包含 unit/integration 子目录，不是只看 tests/ 顶层。"""
    全部 = _全部测试模块()
    assert 'tests/unit/test_unit_parser.py' in 全部
    assert 'tests/integration/test_integration_module_system.py' in 全部
    assert 'tests/test_root_lexer.py' in 全部
    assert any(p.startswith('tests/unit/') for p in 全部)
    assert any(p.startswith('tests/integration/') for p in 全部)


def test_重名检测有牙():
    """反跑：人造重名必须被抓到，唯一名必须放行。"""
    假路径 = ['tests/a/test_x.py', 'tests/b/test_x.py', 'tests/c/test_y.py']
    assert _找重名(假路径) == {
        'test_x.py': ['tests/a/test_x.py', 'tests/b/test_x.py']}
    assert _找重名(['tests/a/test_x.py', 'tests/b/test_y.py']) == {}
