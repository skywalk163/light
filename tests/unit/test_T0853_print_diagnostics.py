# -*- coding: utf-8 -*-
"""T-0853 · `印` 主形式的 `ai check` 硬诊断（L4004–L4006）验收。

背景（任务书 + T-0850 的关系）：
  * T-0850 把 `印` 登记成 print 的 L0 规范主形式（VERB_ARITY['印'] = -1），
    `印 长(...)` / `印 值[0]` / `印 -1` / `印 转整数("5")+1` 四类形态从此**都能跑**。
  * 本卡要补的是「`--fast` / `ai check` 全绿、`light run` 必炸」那一批：
    `印 [1, 2]`（被解析成 `印[下标]`，NameError）、`印(1)[0]`（印 返回 None，
    NoneType 不可下标）、裸 `印`（NameError）。
  * 判据只读 token 流（`src.ai_strict.check_print_forms`），不做语法分析。

红线：合法形态（尤其 T-0850 验收的 15 个形态）零诊断；全仓 *.light 零误报。
"""
import json
import os
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (_ROOT, os.path.join(_ROOT, 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ai_strict  # noqa: E402
from diagnostics import registry  # noqa: E402

_PY = sys.executable


def _codes(src: str) -> list:
    return [(f.code, f.line, f.column) for f in ai_strict.check_print_forms(src)]


# --------------------------------------------------------------------------- #
# 一、卡面点名的四种形态：T-0850 之后**已经能跑**，因此不得报任何诊断
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize('src, expect_stdout', [
    ('印 长("abc")\n', '3'),
    ('设 值 为 [1, 2, 3]\n印 值[0]\n', '1'),
    ('印 -1\n', '-1'),
    ('印 转整数("5") + 1\n', '6'),
])
def test_卡面四形态已合法_零诊断(src, expect_stdout, tmp_path):
    assert _codes(src) == [], f'{src!r} 不该有诊断（T-0850 起是合法主形式）'
    path = tmp_path / 'ok.light'
    path.write_text(src, encoding='utf-8')
    proc = subprocess.run([_PY, '-X', 'utf8', '-m', 'cli.light', 'run', str(path)],
                          capture_output=True, text=True, encoding='utf-8',
                          cwd=_ROOT, timeout=120)
    assert proc.returncode == 0, proc.stderr[-800:]
    assert proc.stdout.strip().splitlines()[-1] == expect_stdout


# --------------------------------------------------------------------------- #
# 二、三种「静态可判、运行期必炸」的写法：各产出对应 error 码
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize('src, code', [
    ('印 [1, 2]\n', 'L4004'),
    ('印 ["键"]\n', 'L4004'),
    ('印(1)[0]\n', 'L4005'),
    ('印 ([1, 2])[0]\n', 'L4005'),
    ('印\n', 'L4006'),
    ('印\n\n', 'L4006'),
])
def test_错形态各产出真码(src, code):
    found = ai_strict.check_print_forms(src)
    assert [f.code for f in found] == [code], [(f.code, f.message) for f in found]
    assert found[0].line == 1 and found[0].column == 1
    assert found[0].message and found[0].hint


@pytest.mark.parametrize('src, code', [
    ('打印 [1, 2]\n', 'L4004'),
    ('打印(1)[0]\n', 'L4005'),
    ('打印\n', 'L4006'),
])
def test_别名打印同样报(src, code):
    assert [f.code for f in ai_strict.check_print_forms(src)] == [code]


def test_码已登记且与spec同步():
    for code in ('L4004', 'L4005', 'L4006'):
        spec = registry.diagnostic(code)          # 未注册会 KeyError
        assert spec.severity == 'error', code
        assert spec.anchor == 'cli', code
    spec_json = json.loads(
        open(os.path.join(_ROOT, 'spec', 'light.spec.json'), encoding='utf-8').read())
    codes = {d['code'] for d in spec_json['diagnostics']}
    assert {'L4004', 'L4005', 'L4006'} <= codes, sorted(codes)[-6:]
    titles = {d['code']: d for d in spec_json['diagnostics']}
    for code in ('L4004', 'L4005', 'L4006'):
        assert titles[code]['severity'] == 'error'
        assert titles[code]['title'] == registry.diagnostic(code).message


# --------------------------------------------------------------------------- #
# 三、合法形态零误报（含 T-0850 的 15 个形态里其余写法）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize('src', [
    '印(1)\n',
    '印([1, 2])\n',
    '印("文本")\n',
    '印 打印 列表 显示([1, 2])[0]\n',   # 下标在别的调用里，不是印 的返回值
    '打印("身份证[" + "x]")\n',          # 中括号在字符串里
    '设 表格 为 {"键": [1]}\n印 表格["键"][0]\n',
])
def test_合法形态零误报(src):
    assert _codes(src) == [], src


def test_全仓light文件零误报():
    """examples / stdlib / contrib / docs 下的 .light 一个都不许报。"""
    files = []
    for sub in ('examples', 'stdlib', 'contrib', 'docs'):
        base = os.path.join(_ROOT, sub)
        for dirpath, _dirnames, filenames in os.walk(base):
            files.extend(os.path.join(dirpath, f) for f in filenames if f.endswith('.light'))
    assert files, '语料目录应当非空'
    hits = []
    for path in files:
        with open(path, encoding='utf-8', errors='replace') as fh:
            source = fh.read()
        found = ai_strict.check_print_forms(source)
        if found:
            hits.append((path, [f.code for f in found]))
    assert hits == [], hits


# --------------------------------------------------------------------------- #
# 四、`ai check` 真链路：error 级 → ok=false；合法源码仍全绿
# --------------------------------------------------------------------------- #
def _ai_check(path: str) -> dict:
    proc = subprocess.run([_PY, '-X', 'utf8', '-m', 'cli.light', 'ai', 'check',
                           path, '--fast', '--json'],
                          capture_output=True, text=True, encoding='utf-8',
                          cwd=_ROOT, timeout=180)
    assert proc.returncode in (0, 1), proc.stderr[-800:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize('src, code', [
    ('印 [1, 2]\n', 'L4004'),
    ('印(1)[0]\n', 'L4005'),
    ('印\n', 'L4006'),
])
def test_ai_check_把错形态判成error(src, code, tmp_path):
    path = tmp_path / 'bad.light'
    path.write_text(src, encoding='utf-8')
    payload = _ai_check(str(path))
    assert payload['ok'] is False
    diags = [d for d in payload['diagnostics'] if d['code'] == code]
    assert diags, payload['diagnostics']
    assert diags[0]['severity'] == 'error'
    assert diags[0]['line'] == 1 and diags[0]['column'] == 1
    assert diags[0]['provisional'] is False


def test_ai_check_合法形态仍全绿(tmp_path):
    src = '印 长("abc")\n印 -1\n设 值 为 [1, 2, 3]\n印 值[0]\n'
    path = tmp_path / 'good.light'
    path.write_text(src, encoding='utf-8')
    payload = _ai_check(str(path))
    assert payload['ok'] is True, payload['diagnostics']
    assert [d for d in payload['diagnostics']
            if d['code'] in ('L4004', 'L4005', 'L4006')] == []
