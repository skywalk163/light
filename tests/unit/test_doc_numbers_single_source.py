#!/usr/bin/env python3
"""T-0861：``test_文档数字单一源.py`` 的英文名兼容入口。

背景：T-0792 建的用例文件名是中文（``tests/unit/test_文档数字单一源.py``），
而 T-0861 卡面的 verify 命令写的是
``python -m pytest -q tests/unit/test_doc_numbers_single_source.py``。
pytest 对不存在的路径直接 rc=4（不是用例红，是「文件没找到」），卡面判据会假红。

这里不复制用例（复制会立刻分叉），只按路径动态载入中文模块，把其中的
``test_*`` 函数原样挂到本模块命名空间；两者永远指向同一份实现。
"""

from __future__ import annotations

import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_TARGET = os.path.join(_HERE, 'test_文档数字单一源.py')

_spec = importlib.util.spec_from_file_location('t0861_doc_numbers_single_source_target', _TARGET)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

# 同一实现、同一对象：夹具/常量/helper 都随模块一起拿过来，只暴露 pytest 会收集的用例。
globals().update({name: obj for name, obj in vars(_mod).items() if name.startswith('test_')})
