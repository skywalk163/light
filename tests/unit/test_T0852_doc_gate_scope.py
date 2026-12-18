# -*- coding: utf-8 -*-
"""T-0852 验收：文档示例 strict 门禁扩面到 README / 快速开始 / AI指南 / USER_MANUAL。

本文件只是验收入口，判据实现在 `tests/unit/test_文档示例可自查.py`：
- 六篇第一入口文档都在门禁来源里；
- README / getting-started 零 strict 诊断；
- AI编程指南 / USER_MANUAL 的存量诊断按 (文件, 哈希, 诊断码, 行) 进基线，不许新增；
- 基线外新诊断会被判红（反跑）；
- getting-started 每个 light 块 `light run` rc=0，run-ignore 必须写理由；
- 门禁文件头写清「第一步/第二步」与 run-ignore 扩展路径。
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import test_文档示例可自查 as _门禁  # noqa: E402

# 直接复用门禁判据：验收命令 `pytest -q tests/unit/test_T0852_doc_gate_scope.py`
# 就能覆盖整张卡的全部完成标准，而不是只验一个空壳。
test_来源覆盖六篇第一入口 = _门禁.test_来源覆盖六篇第一入口
test_README与快速开始零strict诊断 = _门禁.test_README与快速开始零strict诊断
test_基线只覆盖重文档且四元齐全 = _门禁.test_基线只覆盖重文档且四元齐全
test_基线条目都能对上真实代码块 = _门禁.test_基线条目都能对上真实代码块
test_不许新增strict诊断 = _门禁.test_不许新增strict诊断
test_基线外新增诊断会被门禁拦下 = _门禁.test_基线外新增诊断会被门禁拦下
test_快速开始每块可运行 = _门禁.test_快速开始每块可运行
test_AGENTS_教的是主形式 = _门禁.test_AGENTS_教的是主形式
test_hello_示例零_D2xx = _门禁.test_hello_示例零_D2xx


def test_门禁头写明两步走与run_ignore():
    doc = _门禁.__doc__ or ''
    for marker in ('第一步', '第二步', 'run-ignore', '--write-baseline'):
        assert marker in doc, f'门禁文件头缺「{marker}」，后续扩展路径不可追溯'
