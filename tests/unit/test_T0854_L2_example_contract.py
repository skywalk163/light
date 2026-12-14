# -*- coding: utf-8 -*-
"""T-0854 · L2 示例可执行契约（替代「方言契约」的旧说法）。

背景（本卡实测的三条事实）
--------------------------
1. `# 文体: 文言` 是**惰性注释**：`src/` + `cli/` 没有任何代码解析 `# 文体:`；
   把文件头删掉 / 改成 `# 文体: 白话`，`主程序.light` 输出逐字节不变。
2. 所谓「L2 文言体」= **关键字别名 + 类型标注语法**，不存在两套运行时方言。
3. `examples/L2_wenyan/` 此前零测试覆盖（`grep -rln L2_wenyan tests/` 无匹配）——
   「看起来能跑、没人盯着」比「有分歧」更危险。

本文件把这三条固化成契约（三条红线：不只断言 rc、不手抄别名表、不改示例源码）：
* `test_示例真跑_输出含关键哨兵`：rc=0 + 逐行哨兵；
* `test_文体头是惰性的_三种头输出逐字节一致`：文言 / 白话 / 无头；
* `test_别名等价_同一语义两种写法输出相同`：别名表从 `spec/light.spec.json` **动态派生**，
  每对跑「主形式/别名」两次，逐字节对拍；模板按主字登记，spec 新增主字会立刻失败倒逼补模板；
* `test_自之与己_等价`：`自之姓名` 与 `己.姓名` 输出相同。

别名清单是**派生**的，不是手抄的：`_别名对()` 每次 import 都读 spec。反跑证明见
`test_别名表随spec变化_注入假别名会立刻进参数表`。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(os.path.dirname(_HERE))
_SPEC = os.path.join(_REPO, 'spec', 'light.spec.json')
_EXAMPLE_DIR = os.path.join(_REPO, 'examples', 'L2_wenyan')

_PY = sys.executable


# ─────────────────────────────────────────────────────────────────────────────
# 0. 动态派生：别名对（从 spec 的 keywords[].别名 读）
# ─────────────────────────────────────────────────────────────────────────────

def _别名对(spec_data=None) -> list:
    """从 spec 派生 (主字, 别名) 对；spec_data 可注入（反跑用）。"""
    if spec_data is None:
        with open(_SPEC, encoding='utf-8') as f:
            spec_data = json.load(f)
    pairs = []
    for entry in spec_data.get('keywords', []):
        main = str(entry.get('字') or '')
        for alias in entry.get('别名') or []:
            pairs.append((main, str(alias)))
    return pairs


#: 每对 (主字 → 模板)，`{k}` 由主字/别名替换。模板必须是**同一段语义**，
#: 且主形式跑通（否则先修模板）。新增主字进 spec 时这里没有模板 → 用例直接失败，
#: 逼人补模板，而不是静默漏测。
_模板 = {
    '印': '{k}(1)\n',
    '若': '{k} 真:\n    印(1)\n否:\n    印(0)\n',
    '否': '若 假:\n    印(1)\n{k}:\n    印(0)\n',
    '遍': '{k} [1, 2] 为 x:\n    印(x)\n',
    '匹': '{k} 真:\n    情况 真: 印(1)\n    其他: 印(0)\n',
    '例': '配 真:\n    {k} 真: 印(1)\n    其他: 印(0)\n',
    '试': '{k}:\n    印(1)\n捕 e:\n    印(0)\n',
    '捕': '试:\n    印(1)\n{k} e:\n    印(0)\n',
    '掷': '试:\n    {k} "错"\n捕 e:\n    印(0)\n',
    '引': '从 数学 {k} 平方根\n印(平方根(4))\n',
    '承': '类 甲:\n    属性 x\n类 乙 {k} 甲:\n    段 f():\n        印(1)\n新 乙().f()\n',
    '性': '类 甲：\n  {k} x\n设 对 为 新 甲()\n印(1)\n',
    '新': '类 甲：\n  构()：\n    印(1)\n设 对 为 {k} 甲()\n',
    '构': '类 甲：\n  {k}()：\n    印(1)\n设 对 为 新 甲()\n',
    '异': '{k} 段 f():\n    印(1)\nf()\n',
    '断': '遍 [1] 为 x:\n    {k}\n印(9)\n',
    '跃': '遍 [1] 为 x:\n    {k}\n印(9)\n',
    '出': '{k} 甲\n设 甲 为 1\n',
    '则': '若 真 {k}:\n    印(1)\n',
    '等': '异 段 g():\n    印(1)\n异 段 f():\n    {k} g()\nf()\n',
}

别名对们 = _别名对()


# ─────────────────────────────────────────────────────────────────────────────
# 1. 执行层：真跑一段光明源码（子进程，相对 cwd=仓库根，同 CLI 用法）
# ─────────────────────────────────────────────────────────────────────────────

def _跑文件(路径: str, cwd: str = None) -> tuple:
    proc = subprocess.run(
        [_PY, '-X', 'utf8', '-m', 'cli.light', 'run', os.path.abspath(路径)],
        capture_output=True, text=True, encoding='utf-8',
        cwd=cwd or _REPO, timeout=180,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _跑源码(源码: str) -> tuple:
    directory = tempfile.mkdtemp(prefix='t0854-')
    try:
        path = os.path.join(directory, '探针.light')
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(源码)
        return _跑文件(path)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# ─────────────────────────────────────────────────────────────────────────────
# 2. 示例真跑 + 哨兵（不只断言 rc）
# ─────────────────────────────────────────────────────────────────────────────

哨兵们 = [
    '========= 光明 L2 文言体 学生成绩管理系统 =========',
    '学生[2026001] 张三（22岁） 平均分=88.75',
    '等级分布',
    '✓ 捕获异常',
    '✓ 最终',
    '========= L2 Demo 结束 =========',
]


def test_示例真跑_输出含关键哨兵():
    rc, out, err = _跑文件(os.path.join(_EXAMPLE_DIR, '主程序.light'))
    assert rc == 0, err[-1200:]
    for 哨兵 in 哨兵们:
        assert 哨兵 in out, f'输出缺哨兵行：{哨兵!r}\n实际输出：\n{out[-1500:]}'
    # 学生模块的接口/继承/异常路径必须真走到（防「跑通但什么都没干」）
    assert out.count('学生[2026') == 3, '名册三人没全部打印'
    assert '平均分=73.66666666666667' in out, '李四的平均分算错（3 项成绩应为 73.667）'


# ─────────────────────────────────────────────────────────────────────────────
# 3. 文体头是惰性的：文言 / 白话 / 无头 三种输出逐字节一致
# ─────────────────────────────────────────────────────────────────────────────

def _复制示例并换头(头: str) -> str:
    directory = tempfile.mkdtemp(prefix='t0854-head-')
    for name in ('主程序.light', '学生模块.light'):
        shutil.copy(os.path.join(_EXAMPLE_DIR, name), directory)
    path = os.path.join(directory, '主程序.light')
    with open(path, encoding='utf-8') as f:
        原文 = f.read()
    正文 = 原文.split('\n', 1)[1] if 原文.split('\n', 1)[0].startswith('# 文体:') else 原文
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(头 + 正文)
    return path


@pytest.mark.parametrize('头, 标签', [
    ('# 文体: 文言\n', '文言'),
    ('# 文体: 白话\n', '白话'),
    ('', '无头'),
])
def test_文体头是惰性的_三种头输出逐字节一致(头, 标签):
    path = _复制示例并换头(头)
    rc, out, err = _跑文件(path)
    try:
        assert rc == 0, err[-800:]
        # 与基线（当前仓内示例，文件头=文言）比：逐字节
        rc0, out0, err0 = _跑文件(os.path.join(_EXAMPLE_DIR, '主程序.light'))
        assert rc0 == 0, err0[-800:]
        assert out == out0, f'{标签}头的输出与基线不一致：\n{out[-800:]}\n---\n{out0[-800:]}'
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


# ─────────────────────────────────────────────────────────────────────────────
# 4. 别名等价：spec 动态派生 × 模板对拍
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('主字, 别名', 别名对们,
                         ids=[f'{m}-{a}' for m, a in 别名对们])
def test_别名等价_同一语义两种写法输出相同(主字, 别名):
    assert 主字 in _模板, (
        f'spec 新增了主字「{主字}」（别名 {别名}）但没有对拍模板：'
        f'请在本文件 _模板 里补一段最小语义，别让它静默漏测')
    template = _模板[主字]
    rc1, out1, err1 = _跑源码(template.format(k=主字))
    rc2, out2, err2 = _跑源码(template.format(k=别名))
    assert rc1 == 0, f'主形式「{主字}」模板没跑通，先修模板：\n{err1[-800:]}'
    assert rc2 == 0, f'别名「{别名}」没跑通：\n{err2[-800:]}'
    assert out1 == out2, (f'别名「{别名}」与主字「{主字}」输出不一致：\n'
                          f'{out1!r}\nvs\n{out2!r}')


def test_别名表随spec变化_注入假别名会立刻进参数表():
    """反跑：spec 里给「印」临时加别名「印章」，派生列表必须自动包含它。"""
    with open(_SPEC, encoding='utf-8') as f:
        spec_data = json.load(f)
    for entry in spec_data['keywords']:
        if entry.get('字') == '印':
            entry.setdefault('别名', []).append('印章')
            break
    注入后 = _别名对(spec_data)
    assert ('印', '印章') in 注入后, '别名表不是从 spec 派生的：注入假别名后没进参数表'
    assert (('印', '印章') not in 别名对们), '真实 spec 里不应出现假别名（反跑污染了文件？）'


def test_全部别名都有对拍模板():
    """覆盖完整性：spec 里每个 (主字, 别名) 都必须有模板，不许静默跳过。"""
    缺模板 = sorted({m for m, _a in 别名对们 if m not in _模板})
    assert 缺模板 == [], f'以下主字缺对拍模板：{缺模板}'


# ─────────────────────────────────────────────────────────────────────────────
# 5. `自之` 与 `己.` 等价（L2 示例用自之，getting-started 用己.）
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('取, 标签', [('自之', '自之'), ('己.', '己.')])
def test_自之与己_等价(取, 标签):
    源码 = (
        '类 甲:\n'
        '    属性 姓名\n'
        '    构造():\n'
        f'        {取}姓名 = "张三"\n'
        '    段 打招呼():\n'
        f'        印({取}姓名)\n'
        '新 甲().打招呼()\n'
    )
    rc, out, err = _跑源码(源码)
    assert rc == 0, err[-800:]
    assert out.strip() == '张三', f'{标签} 取值输出不对：{out!r}'
