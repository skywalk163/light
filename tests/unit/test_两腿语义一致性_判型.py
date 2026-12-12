# -*- coding: utf-8 -*-
"""T-0788 跨腿一致性门禁：判型族（是字节/是字符串/…/是空）两腿必须同答。

契约（卡面原文）：「两腿同答，或明确拒绝」。本文件是这条契约的执行判据：

- 同一份 `.light` 源码，分别走转译腿（`--backend src`）与原生腿
  （`compile_light_typed`，O0），对 8 个判型 × 17 个输入逐条比对输出；
- 任一条不同答即红。允许的差异必须逐条登记在 `docs/原生腿能力边界.md`，
  并在本文件 `_白名单` 里显式列出 + 带到日日期；白名单为空时不容忍任何差异；
- 另设一条「卡面最小复现」：`编码hex转字节("616263")` 后 `是字节` / `是字符串`
  两腿都必须给 `真` / `假`（T-0599 曾把这里变成原生腿恒假）。

背景：T-0599 给原生腿补了 `是字节`，但当时原生腿没有一等 bytes，判型恒假；
T-0609 补了一等 bytes（LV_TYPE_BYTES=27），恒假解除。本条门禁把「解除」钉死，
防止再退回「能编译、永远走 else」的静默错答。
"""
import os
import subprocess
import sys
import tempfile
from datetime import date

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ── 判型族与被测输入矩阵 ────────────────────────────────────────────────
# 每个输入同时给出「光明表达式」和「Python 等价物」，后者用于独立 oracle。
_判型 = ['是字节', '是字符串', '是列表', '是字典', '是整数', '是浮点', '是布尔', '是空']

_输入表 = [
    ('bhi', 'b"hi"', b'hi'),
    ('bempty', 'b""', b''),
    ('strempty', '""', ''),
    ('strhi', '"hi"', 'hi'),
    ('space', '" "', ' '),
    ('listempty', '[]', []),
    ('list12', '[1, 2]', [1, 2]),
    ('dictempty', '{}', {}),
    ('dicta1', '{"a": 1}', {'a': 1}),
    ('int0', '0', 0),
    ('int1', '1', 1),
    ('intneg', '0 - 1', -1),
    ('float0', '0.0', 0.0),
    ('float15', '1.5', 1.5),
    ('booltrue', '真', True),
    ('boolfalse', '假', False),
    ('null', '空', None),
]


def _oracle(判型: str, 值) -> bool:
    """第三方口径：逐字对齐 stdlib/builtins.py 的判型语义。"""
    if 判型 == '是字节':
        return isinstance(值, bytes)
    if 判型 == '是字符串':
        return isinstance(值, str)
    if 判型 == '是列表':
        return isinstance(值, list)
    if 判型 == '是字典':
        return isinstance(值, dict)
    if 判型 == '是整数':
        # Python 里 True 是 int 的子类；内置 是整数 明确排除 bool。
        return isinstance(值, int) and not isinstance(值, bool)
    if 判型 == '是浮点':
        return isinstance(值, float)
    if 判型 == '是布尔':
        return isinstance(值, bool)
    if 判型 == '是空':
        # R153 业主裁定：null 或 ""；空白串、空容器、b"" 都不算空。
        return 值 is None or (isinstance(值, str) and 值 == '')
    raise AssertionError(f'未知判型: {判型}')


def _期望表() -> dict:
    return {
        f'{键}_{判型}': '真' if _oracle(判型, 值) else '假'
        for 键, _表达式, 值 in _输入表
        for 判型 in _判型
    }


def _生成源码() -> str:
    lines = ['导出 主。', '段落 主:']
    for 键, 表达式, _值 in _输入表:
        for 判型 in _判型:
            lines.append(
                f'  输出("{键}_{判型}=" 加上 转字符串({判型}({表达式})))')
    return '\n'.join(lines) + '\n'


# 允许的跨腿差异：key 为 `<输入键>_<判型>`，value 必须含 `理由` 与 `到期日`。
# 空字典 = 零容忍。要加条目，必须同时在 docs/原生腿能力边界.md 登记。
_白名单: dict = {}


# ── 两条腿的执行器 ──────────────────────────────────────────────────────
def _解析(raw: str) -> dict:
    out = {}
    for ln in raw.replace('\r', '').splitlines():
        k, sep, v = ln.strip().partition('=')
        if sep:
            out[k.strip()] = v.strip()
    return out


def _跑转译腿(源码: str, timeout: int = 180) -> dict:
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    with tempfile.TemporaryDirectory(prefix='_t0788_src_') as d:
        src = os.path.join(d, '主.light')
        with open(src, 'w', encoding='utf-8', newline='\n') as f:
            f.write(源码)
        proc = subprocess.run(
            [sys.executable, os.path.join('cli', 'light.py'), 'run', src,
             '--backend', 'src'],
            capture_output=True, timeout=timeout, env=env, cwd=_ROOT,
        )
    if proc.returncode != 0:
        raise AssertionError(
            '转译腿运行失败 rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s'
            % (proc.returncode,
               proc.stdout.decode('utf-8', 'replace'),
               proc.stderr.decode('utf-8', 'replace')[:3000]))
    return _解析(proc.stdout.decode('utf-8', 'replace'))


def _clang可用() -> bool:
    try:
        from llvm.compiler import find_clang
        return bool(find_clang())
    except Exception:
        return False


def _跑原生腿(源码: str, timeout: int = 240) -> dict:
    from llvm.compiler import compile_light_typed
    env = dict(os.environ)
    if os.name == 'nt' and not env.get('INCLUDE'):
        # Windows：clang 链接需要 MSVC/Windows SDK 头，沿用既有原生腿用例的探测。
        try:
            from tests.unit.test_T6B_时间系统内建_原生腿 import _find_msvc_env
            inc, lib = _find_msvc_env()
            if inc:
                env['INCLUDE'] = inc
            if lib:
                env['LIB'] = lib
        except Exception:
            pass
    with tempfile.TemporaryDirectory(prefix='_t0788_native_') as d:
        src = os.path.join(d, '主.light')
        with open(src, 'w', encoding='utf-8', newline='\n') as f:
            f.write(源码)
        exe = compile_light_typed(src, os.path.join(d, '产物'), optimize_level=0)
        proc = subprocess.run([exe], capture_output=True, timeout=timeout, env=env)
    if proc.returncode != 0:
        raise AssertionError(
            '原生腿运行失败 rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s'
            % (proc.returncode,
               proc.stdout.decode('utf-8', 'replace'),
               proc.stderr.decode('utf-8', 'replace')[:3000]))
    return _解析(proc.stdout.decode('utf-8', 'replace'))


# ── 门禁 ────────────────────────────────────────────────────────────────
def test_转译腿与判型口径oracle一致():
    """规范源必须与 stdlib/builtins.py 口径逐条一致（防止两腿一起错）。"""
    实际 = _跑转译腿(_生成源码())
    期望 = _期望表()
    assert set(实际) == set(期望), (
        '转译腿输出键集合不完整：缺少 %s，多出 %s'
        % (sorted(set(期望) - set(实际)), sorted(set(实际) - set(期望))))
    差异 = {k: (实际[k], v) for k, v in 期望.items() if 实际[k] != v}
    assert not 差异, '转译腿与 oracle 不一致：\n' + '\n'.join(
        f'  {k}: 实际={a} 期望={e}' for k, (a, e) in 差异.items())


def test_白名单条目必须带未过期的到期日():
    today = date.today()
    for key, meta in _白名单.items():
        assert '理由' in meta and meta['理由'].strip(), f'{key}: 白名单缺理由'
        到期 = meta.get('到期日')
        assert 到期, f'{key}: 白名单缺到期日（不允许永久豁免）'
        assert date.fromisoformat(到期) >= today, (
            f'{key}: 白名单已过期（{到期}），请修复或续期并同步文档')


@pytest.mark.skipif(not _clang可用(), reason='本机没有 clang，无法跑原生腿')
def test_两腿判型同答():
    """同一输入，转译腿与原生腿对 8 个判型必须逐条同答。"""
    源码 = _生成源码()
    转译 = _跑转译腿(源码)
    原生 = _跑原生腿(源码)

    keys = set(转译) | set(原生)
    assert keys, '两条腿都没有输出，探针未生效'
    缺失_转译 = sorted(set(原生) - set(转译))
    缺失_原生 = sorted(set(转译) - set(原生))
    assert not 缺失_转译 and not 缺失_原生, (
        '两腿输出键集合不一致：转译腿缺 %s，原生腿缺 %s'
        % (缺失_转译, 缺失_原生))

    差异 = []
    for k in sorted(keys):
        if 转译[k] == 原生[k]:
            continue
        if k in _白名单:
            continue
        差异.append(f'  {k}: 转译腿={转译[k]} 原生腿={原生[k]}')
    assert not 差异, (
        '跨腿判型不同答（契约：同答或明确拒绝）：\n' + '\n'.join(差异) +
        '\n如属已登记边界，必须同时写入 _白名单 与 docs/原生腿能力边界.md（带到期日）。')


@pytest.mark.skipif(not _clang可用(), reason='本机没有 clang，无法跑原生腿')
def test_卡面最小复现_编码hex转字节_两腿同答():
    """卡面原程序：T-0599 曾在原生腿把 是字节 变成恒假，这里钉死真值。"""
    源码 = (
        '从 编码解码 导入 编码hex转字节\n'
        '段落 主:\n'
        '  设 x 为 编码hex转字节("616263")\n'
        '  输出("是字节=" 加上 转字符串(是字节(x)))\n'
        '  输出("是字符串=" 加上 转字符串(是字符串(x)))\n'
    )
    期望 = {'是字节': '真', '是字符串': '假'}

    转译 = _跑转译腿(源码)
    原生 = _跑原生腿(源码)
    assert 转译 == 期望, f'转译腿与 CPython 口径不一致：{转译!r}'
    assert 原生 == 期望, (
        '原生腿回到 T-0599 的静默恒假：%r（期望 %r）' % (原生, 期望))
