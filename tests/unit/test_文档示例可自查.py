#!/usr/bin/env python3
"""文档示例 strict 门禁（T-0793 起，T-0852 扩面）。

## 两步走的分界

T-0793 只扫 `AGENTS.md` / `llms.txt` / `docs/ai/*.md`，要求**零 strict 诊断**。
T-0852 把外部第一入口也纳进来后，直接要求零诊断会变成 600+ 条拦路虎，所以分两步：

- **第一步（扩面 + 基线）**：`docs/AI编程指南.md` / `docs/USER_MANUAL.md` 存量诊断
  按 `(文件, 代码块内容哈希, 诊断码, 行)` 四元信息冻进
  `tests/unit/doc_strict_baseline.json`；门禁判据是**不许新增**，基线外的新诊断即红。
- **第二步（第一入口清零）**：`README.md` / `docs/getting-started.md` 必须零诊断，
  基线里**不允许**出现这两篇的任何条目。它们是「第一次接触」，不能带病上线。

后续扩展路径：先把新文档加进 `_来源`，跑一次本文件看新增诊断；能一次清零的进
`_零诊断来源`，量大的进 `_基线来源`，然后 `python tests/unit/test_文档示例可自查.py
--write-baseline` 重生成基线。基线只许降不许升——修好文档后忘了重生成，
`test_不许新增strict诊断` 也会因「基线虚高」报红（stale 检查）。

## run-ignore：只豁免执行，不豁免 strict

`getting-started.md` 里需要外部依赖的块用 `<!-- run-ignore: needs sympy -->`
标注（必须紧贴围栏、中间不隔空行），门禁跳过它的 `light run`；但 strict 诊断照查。
标注必须带理由（`run-ignore:` 后为空即判红），不允许整篇默认豁免。装了依赖后请删掉
标注，让它回到真跑集合。

## 身份与诊断码

代码块身份沿用 `tests/unit/doc_block_scan.py` 的口径（sha1 前 12 位，内容哈希而非
行号）。strict 诊断码来自 `cli/light.py::_STRICT_CODE_BY_KIND`：
D201 别名 / D202 中文标点 / D203 省略类型；无法分词的块记 LEX，留给人工判断。

## 基线怎么重生成

    python tests/unit/test_文档示例可自查.py --write-baseline

只写 `_基线来源`；若 `_零诊断来源` 里出现任何诊断，脚本拒绝写入并返回非零
——防止把第一入口的病灶一起冻进基线。
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..'))
_CLI = os.path.join(_ROOT, 'cli', 'light.py')
_BASELINE = os.path.join(_HERE, 'doc_strict_baseline.json')

for _path in (_HERE, os.path.join(_ROOT, 'src')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import ai_strict  # noqa: E402
from doc_block_scan import iter_blocks  # noqa: E402

# 扩面后的完整来源（T-0852 卡面指定）。第一入口四篇 + 原有三处。
_来源 = [
    os.path.join(_ROOT, 'AGENTS.md'),
    os.path.join(_ROOT, 'llms.txt'),
    os.path.join(_ROOT, 'README.md'),
    os.path.join(_ROOT, 'docs', 'getting-started.md'),
    os.path.join(_ROOT, 'docs', 'AI编程指南.md'),
    os.path.join(_ROOT, 'docs', 'USER_MANUAL.md'),
] + sorted(glob.glob(os.path.join(_ROOT, 'docs', 'ai', '*.md')))

# 第二步：第一次接触的文档必须零诊断。
_零诊断来源 = [
    os.path.join(_ROOT, 'AGENTS.md'),
    os.path.join(_ROOT, 'llms.txt'),
    os.path.join(_ROOT, 'README.md'),
    os.path.join(_ROOT, 'docs', 'getting-started.md'),
] + sorted(glob.glob(os.path.join(_ROOT, 'docs', 'ai', '*.md')))

# 第一步：存量量大、本卡允许留在基线里的两篇。
_基线来源 = [
    os.path.join(_ROOT, 'docs', 'AI编程指南.md'),
    os.path.join(_ROOT, 'docs', 'USER_MANUAL.md'),
]

_STRICT_CODE_BY_KIND = {'ALIAS': 'D201', 'PUNCT': 'D202', 'TYPE': 'D203'}

_RUN_IGNORE = re.compile(r'run-ignore\s*[:：]\s*(.*?)\s*(?:-->)?\s*$')
_依赖首行 = re.compile(r'^#\s*依赖\s*[:：]\s*(\S+)\s*$')


def _相对路径(path: str) -> str:
    return os.path.relpath(path, _ROOT).replace(os.sep, '/')


def _内容哈希(code: str) -> str:
    """与 doc_block_scan 一致：sha1 前 12 位，只认代码内容。"""
    return hashlib.sha1(code.encode('utf-8')).hexdigest()[:12]


def _首行(code: str) -> str:
    for line in code.splitlines():
        if line.strip():
            return line.strip()
    return ''


def _周边备注(lines: list, first: int, span: int) -> list:
    """紧贴围栏的备注行；遇到相邻围栏或空行即停。

    标注必须紧贴围栏（中间不能隔空行），否则无法判断它属于上一块还是下一块。
    `first` 是首个代码行的下标，开围栏在 `first - 1`，闭围栏在 `first + span`。
    """
    context = []
    index = first - 2
    while index >= 0 and len(context) < 3:
        line = lines[index]
        if line.strip().startswith(('```', '~~~')) or not line.strip():
            break
        context.append(line)
        index -= 1
    index = first + span + 1
    while index < len(lines) and len(context) < 6:
        line = lines[index]
        if line.strip().startswith(('```', '~~~')) or not line.strip():
            break
        context.append(line)
        index += 1
    return context


def _抽取代码块(path: str) -> list:
    """返回每个 light 块的 (起始行, 代码, lint-ignore, run-ignore 理由)。

    `run_ignore` 为 None 表示没有标注，空串表示标了但没写理由（判红）。
    代码与哈希口径复用 doc_block_scan.iter_blocks（它的 start 比首个代码行多 1，
    这里校正回来），避免两套提取器错位。
    """
    with open(path, encoding='utf-8') as f:
        text = f.read()
    lines = text.splitlines()
    blocks = []
    for _lang, start, code in iter_blocks(text):
        if not code.strip():
            continue
        first = start - 1
        span = len(code.splitlines())
        context = _周边备注(lines, first, span)
        lint_ignore = any('lint-ignore' in line for line in context)
        run_ignore = None
        for line in context:
            if 'run-ignore' in line:
                matched = _RUN_IGNORE.search(line)
                run_ignore = matched.group(1).strip() if matched else ''
        blocks.append({
            'line': first + 1,
            'code': code,
            'hash': _内容哈希(code),
            'lint_ignore': lint_ignore,
            'run_ignore': run_ignore,
        })
    return blocks


def _诊断块(code: str) -> list:
    """返回 [(诊断码, 块内行号, kind, actual, expected)]；分词失败记 LEX。"""
    try:
        findings = ai_strict.check(code)
    except ai_strict.StrictError as exc:
        return [('LEX', 1, 'LEX', '', str(exc)[:120])]
    return [
        (_STRICT_CODE_BY_KIND.get(f.kind, 'D200'), f.line, f.kind,
         f.actual, f.expected)
        for f in findings
    ]


def _收集诊断(来源: list) -> list:
    """逐个代码块收集 strict 诊断；lint-ignore 的块跳过（豁免须写理由）。"""
    rows = []
    for path in 来源:
        if not os.path.exists(path):
            continue
        rel = _相对路径(path)
        for block in _抽取代码块(path):
            if block['lint_ignore']:
                continue
            for code, line, kind, actual, expected in _诊断块(block['code']):
                rows.append({
                    'file': rel,
                    'hash': block['hash'],
                    'code': code,
                    'line': line,
                    'kind': kind,
                    'actual': actual,
                    'expected': expected,
                    'block_line': block['line'],
                    'first_line': _首行(block['code'])[:64],
                })
    return rows


def _基线键(条目: dict) -> tuple:
    return (条目['file'], 条目['hash'], 条目['code'], 条目['line'])


def _载入基线() -> dict:
    with open(_BASELINE, encoding='utf-8') as f:
        return json.load(f)


def _基线违规(当前: list, 条目: list) -> tuple:
    """返回 (基线外新增, 基线里已失效)。多重集比对，同块同码多条也算数。"""
    current = Counter(_基线键(row) for row in 当前)
    base = Counter(_基线键(entry) for entry in 条目)
    return sorted(current - base), sorted(base - current)


def _运行代码块(code: str, timeout: int = 300):
    """把块写到临时文件后 `light run`，返回 (rc, stdout, stderr)。"""
    import tempfile
    with tempfile.TemporaryDirectory(prefix='_doc_run_') as tmp:
        path = os.path.join(tmp, '示例.light')
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(code.rstrip('\n') + '\n')
        proc = subprocess.run(
            [sys.executable, _CLI, 'run', path],
            cwd=_ROOT, capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL,
            env={**os.environ, 'PYTHONUTF8': '1'},
        )
    return proc.returncode, proc.stdout, proc.stderr


# --------------------------------------------------------------------------- #
# 门禁判据
# --------------------------------------------------------------------------- #


def test_来源覆盖六篇第一入口():
    """扩面不能静默回退：六篇指定文档必须全在 _来源 里。"""
    expected = {
        'AGENTS.md', 'llms.txt', 'README.md', 'docs/getting-started.md',
        'docs/AI编程指南.md', 'docs/USER_MANUAL.md',
    }
    actual = {_相对路径(path) for path in _来源}
    missing = sorted(expected - actual)
    assert not missing, f'门禁来源缺了第一入口文档: {missing}'


def test_README与快速开始零strict诊断():
    """第二步：README / getting-started 必须零 strict 诊断。"""
    rows = _收集诊断(_零诊断来源)
    detail = [
        f"{row['file']} 块@L{row['block_line']} 行{row['line']} "
        f"{row['code']}({row['kind']}): {row['actual']!r} -> {row['expected']!r}"
        for row in rows
    ]
    assert not detail, (
        '第一入口文档仍有 strict 诊断（前 20 条）：\n  ' + '\n  '.join(detail[:20])
    )


def test_基线只覆盖重文档且四元齐全():
    """基线只许出现 AI编程指南 / USER_MANUAL，且每条带 (文件, 哈希, 诊断码, 行)。"""
    baseline = _载入基线()
    entries = baseline['entries']
    files = {entry['file'] for entry in entries}
    assert files == {'docs/AI编程指南.md', 'docs/USER_MANUAL.md'}, (
        f'基线文件集合不符：{sorted(files)}；README/快速开始不允许进基线'
    )
    for entry in entries:
        for field in ('file', 'hash', 'code', 'line'):
            assert field in entry, f'基线条目缺字段 {field}: {entry}'
        assert entry['code'] in ('D201', 'D202', 'D203', 'LEX'), entry
        assert isinstance(entry['line'], int) and entry['line'] >= 1, entry
        assert re.fullmatch(r'[0-9a-f]{12}', entry['hash']), entry
    # 按文件统计：两篇都必须有条目，且条数与明细一致。
    per_file = Counter(entry['file'] for entry in entries)
    assert per_file['docs/AI编程指南.md'] > 0, 'AI编程指南基线为空，统计口径失效'
    assert per_file['docs/USER_MANUAL.md'] > 0, 'USER_MANUAL 基线为空，统计口径失效'
    assert sum(per_file.values()) == len(entries), '按文件统计与条目总数不一致'


def test_基线条目都能对上真实代码块():
    """哈希必须指向仍在文档里的块；删块/改块后忘了重生成基线会在这里红。"""
    known = set()
    for path in _基线来源:
        rel = _相对路径(path)
        for block in _抽取代码块(path):
            known.add((rel, block['hash']))
    dangling = [
        entry for entry in _载入基线()['entries']
        if (entry['file'], entry['hash']) not in known
    ]
    assert not dangling, (
        '基线里存在对不上任何现存代码块的条目（基线虚高或文档已改）：\n  '
        + '\n  '.join(f"{e['file']} hash={e['hash']}" for e in dangling[:10])
    )


def test_不许新增strict诊断():
    """第一步核心判据：基线外的新诊断即红；基线虚高（已修好没下线）也红。"""
    current = _收集诊断(_基线来源)
    entries = _载入基线()['entries']
    new_rows, stale = _基线违规(current, entries)
    assert not new_rows, (
        '文档新增了 strict 诊断（前 10 条）：\n  '
        + '\n  '.join(f'{f} hash={h} {c} 行{ln}' for f, h, c, ln in new_rows[:10])
        + '\n修掉它，或确属存量再重生成基线。'
    )
    assert not stale, (
        '基线里有已失效条目（已修好请重生成基线，让基线只降不升）：\n  '
        + '\n  '.join(f'{f} hash={h} {c} 行{ln}' for f, h, c, ln in stale[:10])
    )


def test_基线外新增诊断会被门禁拦下():
    """反跑：模拟把 README 的块改坏（无类型 + 别名），判据必须判红。"""
    broken = '设 计数 为 0\n打印 计数\n'
    codes = {row[0] for row in _诊断块(broken)}
    assert codes == {'D203', 'D201'}, f'改坏后应同时命中省略类型与别名，实际 {codes}'
    fake = [{
        'file': 'README.md', 'hash': _内容哈希(broken),
        'code': code, 'line': 1,
    } for code in sorted(codes)]
    new_rows, _stale = _基线违规(fake, _载入基线()['entries'])
    assert len(new_rows) == 2, f'README 基线为空，任何诊断都该判新增，实际 {new_rows}'


def _快速开始块() -> list:
    return _抽取代码块(os.path.join(_ROOT, 'docs', 'getting-started.md'))


@pytest.mark.timeout(360)
@pytest.mark.parametrize('块', _快速开始块(),
                         ids=lambda block: f"L{block['line']}")
def test_快速开始每块可运行(块):
    """第三步：getting-started 每个 light 块 `light run` rc=0；run-ignore 必须写理由。

    逐块参数化：一次 `light run` 一个用例，避免整篇串跑逼近 pytest-timeout；
    机器负载高时每条也能各自重试/定位。
    """
    reason = 块['run_ignore']
    if reason is not None:
        assert reason, f"L{块['line']} run-ignore 没写理由"
        dep = None
        for line in 块['code'].splitlines():
            matched = _依赖首行.match(line.strip())
            if matched:
                dep = matched.group(1)
                break
        if dep:
            assert dep in reason, (
                f"L{块['line']} 标注了「依赖: {dep}」，"
                f"run-ignore 理由却是「{reason}」")
        return
    rc, out, err = _运行代码块(块['code'])
    assert rc == 0, (
        f"L{块['line']} rc={rc}\n"
        f"stdout={out.strip()[:200]!r}\n"
        f"stderr={err.strip()[:400]!r}\n"
        f"代码:\n{块['code'][:400]}"
    )


def test_AGENTS_教的是主形式():
    with open(os.path.join(_ROOT, 'AGENTS.md'), encoding='utf-8') as f:
        text = f.read()
    assert '印("你好，世界")' in text
    assert '`print` 一律写 `印`' in text
    assert '一律写 `打印`' not in text
    assert '`段`、`若`、`否`、`遍`' in text


def test_hello_示例零_D2xx():
    path = os.path.join(_ROOT, 'examples', 'hello.light')
    with open(path, encoding='utf-8') as f:
        diagnostics = _诊断块(f.read())
    strict = [row for row in diagnostics if row[0].startswith('D2')]
    assert not strict, f'hello.light 仍有 D2xx: {[row[0] for row in strict]}'
    assert not diagnostics, f'hello.light 诊断未清零: {diagnostics[:3]}'


def _生成基线() -> None:
    zero = _收集诊断(_零诊断来源)
    if zero:
        raise SystemExit(
            '拒绝写基线：第一入口文档仍有 strict 诊断（先清零再谈基线）:\n  '
            + '\n  '.join(
                f"{row['file']} 块@L{row['block_line']} 行{row['line']} {row['code']}"
                for row in zero[:20]
            )
        )
    rows = _收集诊断(_基线来源)
    rows.sort(key=lambda row: (row['file'], row['hash'], row['code'], row['line']))
    entries = [{
        'file': row['file'],
        'hash': row['hash'],
        'code': row['code'],
        'line': row['line'],
        'kind': row['kind'],
        'first_line': row['first_line'],
    } for row in rows]
    payload = {
        'note': 'T-0852 文档 strict 门禁基线；只收 AI编程指南/USER_MANUAL 的存量诊断，'
                '由 tests/unit/test_文档示例可自查.py --write-baseline 生成',
        'entries': entries,
    }
    with open(_BASELINE, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
        f.write('\n')
    print(f'written {_相对路径(_BASELINE)}: {len(entries)} 条')


if __name__ == '__main__':
    if '--write-baseline' not in sys.argv:
        raise SystemExit('用法：python tests/unit/test_文档示例可自查.py --write-baseline')
    _生成基线()
