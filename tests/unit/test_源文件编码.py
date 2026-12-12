# -*- coding: utf-8 -*-
"""T-0787 源码存盘编码：BOM 静默剥离，非 UTF-8 给可操作的 L1008。

三个样本就是中文 Windows 上真实存在的三种存盘方式（同一段 `打印("你好")`）：

| 文件 | 期望 |
|---|---|
| UTF-8 | rc=0、ok=true、D201 别名警告 |
| UTF-8 带 BOM（记事本默认） | **与无 BOM 逐条一致**，rc=0、ok=true |
| GBK/GB18030（另存/Excel 导出） | rc=1、ok=false、L1008，文案含「UTF-8」与「另存」 |

BOM 是合法文件前缀，不是用户写的字符：以前首列就是「未知字符: '\ufeff'」，
把编码问题伪装成语法错误，还落了一个未登记的兜底码。
"""
import json
import os
import subprocess
import sys
import tempfile

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_ROOT, 'src'))

_源码 = '打印("你好")\n'
_UTF8_BOM = b'\xef\xbb\xbf'


def _写临时(内容: bytes) -> str:
    fd, 路径 = tempfile.mkstemp(suffix='.light')
    try:
        os.write(fd, 内容)
    finally:
        os.close(fd)
    return 路径


def _跑(args, 路径):
    """跑一次 CLI，返回 (rc, payload)；payload 解析失败的用例直接失败。"""
    got = subprocess.run(
        [sys.executable, '-m', 'cli.light', *args, 路径],
        capture_output=True, text=True, encoding='utf-8', cwd=_ROOT)
    载荷 = None
    if got.stdout.strip():
        try:
            载荷 = json.loads(got.stdout)
        except json.JSONDecodeError:
            载荷 = None
    return got.returncode, 载荷, got


def _检查(路径):
    return _跑(['ai', 'check', '--agent', '--json'], 路径)


@pytest.mark.parametrize('后缀,内容', [
    ('UTF-8', _源码.encode('utf-8')),
    ('UTF-8 带 BOM', _UTF8_BOM + _源码.encode('utf-8')),
])
def test_utf8_与带bom都能过(后缀, 内容):
    """BOM 只是文件前缀：剥掉后诊断与无 BOM 版本逐条一致，rc=0。"""
    路径 = _写临时(内容)
    try:
        rc, 载荷, got = _检查(路径)
        assert rc == 0, f'{后缀} rc={rc}\nstdout={got.stdout}\nstderr={got.stderr}'
        assert 载荷 and 载荷['ok'] is True, (后缀, 载荷)
        assert [d['code'] for d in 载荷['diagnostics']] == ['D201'], (
            f'{后缀} 诊断集合变了：{载荷["diagnostics"]}')
    finally:
        os.unlink(路径)


def test_带bom与无bom诊断逐条一致():
    """逐条比对（码/级别/消息/位置），不只比 ok。"""
    无bom = _写临时(_源码.encode('utf-8'))
    有bom = _写临时(_UTF8_BOM + _源码.encode('utf-8'))
    try:
        _rc1, 甲, _ = _检查(无bom)
        _rc2, 乙, _ = _检查(有bom)
        assert 甲['diagnostics'] == 乙['diagnostics'], (
            f'带 BOM 的诊断与无 BOM 不一致\n无BOM={甲["diagnostics"]}\n带BOM={乙["diagnostics"]}')
    finally:
        os.unlink(无bom)
        os.unlink(有bom)


def test_gbk_给L1008且文案可操作():
    """GBK 存盘：rc=1（有 error），不是 2（用法错）；文案必须能照着做。"""
    路径 = _写临时(_源码.encode('gbk'))
    try:
        rc, 载荷, got = _检查(路径)
        assert rc == 1, f'rc={rc}，GBK 是「有 error」不是「用法错」\n{got.stdout}{got.stderr}'
        assert 载荷 and 载荷['ok'] is False, 载荷
        codes = [d['code'] for d in 载荷['diagnostics']]
        assert codes == ['L1008'], f'期望只报 L1008，实际 {codes}'
        诊断 = 载荷['diagnostics'][0]
        assert 'UTF-8' in 诊断['message'], 诊断['message']
        assert '另存' in 诊断['message'], 诊断['message']
        assert 诊断['severity'] == 'error'
        assert 诊断['stage'] == '词法'
    finally:
        os.unlink(路径)


def test_L1008_在注册表里():
    """新码必须真登记（不是又一个裸字面量）。"""
    from diagnostics import registry
    规格 = registry.diagnostic('L1008')  # 未注册会抛 KeyError
    assert 规格.anchor == 'cli'
    assert 'UTF-8' in 规格.hint


def test_兜底码L4003已登记():
    from diagnostics import registry
    assert registry.diagnostic('L4003').message


def test_无法识别编码也给L1008():
    """既不是 UTF-8 也解不出 GB18030：仍要报 L1008，文案说「无法按 UTF-8 解码」。"""
    路径 = _写临时(b'\xff\xff\xff\xff\x00\x01')
    try:
        rc, 载荷, _got = _检查(路径)
        assert rc == 1
        codes = [d['code'] for d in 载荷['diagnostics']]
        assert codes == ['L1008'], codes
        assert 'UTF-8' in 载荷['diagnostics'][0]['message']
    finally:
        os.unlink(路径)


def test_check命令也认BOM():
    """`light check` 走的是另一条读源码路径（_read_source），BOM 同样要剥。"""
    路径 = _写临时(_UTF8_BOM + _源码.encode('utf-8'))
    try:
        rc, 载荷, got = _跑(['check', '--json'], 路径)
        assert rc == 0, f'rc={rc}\n{got.stdout}\n{got.stderr}'
        assert 载荷 and 载荷['ok'] is True, 载荷
    finally:
        os.unlink(路径)
