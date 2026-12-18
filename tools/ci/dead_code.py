#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CI 死代码门禁：flake8 的 F401/F841/F811 基线棘轮（只许减不许增）。

为什么需要它
------------
``.flake8`` 的 ``extend-ignore`` 里写着 ``F401, F841, F811``（导入未使用 / 局部变量
赋值未使用 / 重复定义），这三条正是 Python 侧最便宜的「死代码」信号。直接删掉这三个
ignore 会一次翻出上千条存量，CI 长期全红 = 门禁变噪音；所以这里做**基线棘轮**：

* 首次采集全量清单落 ``tools/ci/dead_code_baseline.json``（按 ``(文件, 码, 符号)`` 记账）；
* ``--check`` 只判「**新增**」：当前清单里出现基线没有的条目即 rc=1；
* 存量条目减少（真修掉了）不需要改基线，棘轮自动向下咬合；
* ``--write-baseline`` 是维护者手动工具（**必须**逐条看过再用，禁止无脑刷新）。

为什么不装 vulture
------------------
本仓纪律「不新增第三方依赖」（AGENTS.md）；flake8 已在 CI 安装（ci.yml 的
``python -m pip install flake8``），零新增成本。vulture 的「未使用函数/类」确实更宽，
但它的误报率在大量 ``do_*``/注册表式代码上很高，且本卡的目标是「死代码信号不再被
显式关掉」，不是「一次清零」，故不引入。

flake8 7.5 + CPython 3.14 的坑
------------------------------
``--format=json`` 需要额外的 formatter 插件（未装时 flake8 会把字面 ``json`` 每行
打印一遍，不是 JSON）。因此这里用 flake8 自带的模板格式
``%(path)s|%(row)d|%(col)d|%(code)s|%(text)s`` 采集，纯文本、无插件依赖。
``--isolated`` 是必须的：不加会把仓库 ``.flake8`` 的 ignore 一并应用，F401/F841/F811
又被吞掉，门禁永远绿。

用法
----
    python tools/ci/dead_code.py --check
    python tools/ci/dead_code.py --check --root /path/to/repo
    python tools/ci/dead_code.py --explain          # 打印存量条目 + 修法
    python tools/ci/dead_code.py --write-baseline   # 维护者手动刷新（逐条看过再用）

退出码：0 无新增 ｜ 1 有新增条目 ｜ 2 环境/输入错误（flake8 缺失、基线缺失）
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys

CODES = ('F401', 'F841', 'F811')
TARGETS = ('src', 'cli')
FMT = '%(path)s|%(row)d|%(col)d|%(code)s|%(text)s'
_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..'))
BASELINE_REL = os.path.join('tools', 'ci', 'dead_code_baseline.json')

_SYMBOL_RE = re.compile(r"'([^']+)'")


def _rel(path: str, root: str) -> str:
    try:
        rel = os.path.relpath(os.path.abspath(path), root)
    except ValueError:
        rel = path
    return rel.replace(os.sep, '/')


def collect(root: str) -> list:
    """跑 flake8 采集 F401/F841/F811 条目（稳定键 = 文件 + 码 + 符号）。"""
    cmd = [sys.executable, '-m', 'flake8', '--isolated',
           '--select=' + ','.join(CODES), '--format=' + FMT] + list(TARGETS)
    try:
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    except FileNotFoundError as exc:  # pragma: no cover - 环境缺 flake8
        raise SystemExit(f'[dead_code] 找不到 flake8：{exc}')
    # flake8 退出码：0 无违规、1 有违规、>1 自身错误（配置/路径/插件）
    if proc.returncode > 1:
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit(f'[dead_code] flake8 异常退出（rc={proc.returncode}），'
                         f'先修环境（python -m pip install flake8）')
    entries = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split('|', 4)
        if len(parts) != 5:
            raise SystemExit(f'[dead_code] 无法解析 flake8 输出：{line!r}')
        path, row, col, code, text = parts
        m = _SYMBOL_RE.search(text)
        symbol = m.group(1) if m else text.strip()
        entries.append({
            'file': _rel(path, root),
            'line': int(row),
            'col': int(col),
            'code': code,
            'symbol': symbol,
            'text': text,
        })
    entries.sort(key=lambda e: (e['file'], e['code'], e['symbol']))
    return entries


def key(entry: dict) -> tuple:
    return (entry['file'], entry['code'], entry['symbol'])


FIX_HINTS = {
    'F401': '删掉这个 import；若确实要用（副作用导入/条件导入），改成 `import x  # noqa: F401` 并写明理由；'
            '若在 __init__.py 做 re-export，加 `__all__`。',
    'F841': '删掉未使用的赋值；若只是为了保留副作用，直接调用函数不赋值；'
            '若调试遗留，删除。',
    'F811': '前后两个定义留一个：合并逻辑或删掉旧的；若是有意覆盖（兼容旧签名），改名或加 noqa 说明。',
}


def load_baseline(path: str) -> dict:
    if not os.path.exists(path):
        raise SystemExit(f'[dead_code] 基线不存在：{path}（首次建基线用 --write-baseline）')
    with open(path, encoding='utf-8') as fh:
        data = json.load(fh)
    if not isinstance(data.get('entries'), list):
        raise SystemExit(f'[dead_code] 基线格式错误（缺 entries）：{path}')
    return data


def write_baseline(path: str, entries: list) -> None:
    payload = {
        'version': 1,
        'note': ('flake8 F401/F841/F811 存量基线（按 (文件, 码, 符号) 记账）。'
                 '门禁只许减不许增；新增即红。刷新必须逐条看过，禁止无脑 --write-baseline。'),
        'command': 'python -m flake8 --isolated --select=F401,F841,F811 --format=... src/ cli/',
        'generated_at': dt.datetime.now().strftime('%Y-%m-%dT%H:%M:%S'),
        'count': len(entries),
        'entries': [{k: e[k] for k in ('file', 'line', 'col', 'code', 'symbol', 'text')}
                    for e in entries],
    }
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
        fh.write('\n')
    print(f'[dead_code] 已写基线 {path}：{len(entries)} 条')


def cmd_check(root: str, baseline_path: str, verbose: bool = False) -> int:
    current = collect(root)
    base = load_baseline(baseline_path)
    baseline_keys = {key({**e, 'symbol': e.get('symbol', e.get('text', ''))})
                     for e in base['entries']}
    current_keys = {key(e) for e in current}
    added = [e for e in current if key(e) not in baseline_keys]
    gone = baseline_keys - current_keys
    print(f'[dead_code] 当前 {len(current)} 条 / 基线 {len(base["entries"])} 条'
          f'（较基线净 {len(current) - len(base["entries"]):+d}，已销账 {len(gone)} 条）')
    if verbose:
        for e in current:
            print(f'  {e["file"]}:{e["line"]} {e["code"]} {e["symbol"]}')
    if added:
        print('[dead_code] FAIL：有新增死代码信号（只许减不许增）')
        for e in added:
            print(f'  {e["file"]}:{e["line"]}:{e["col"]} {e["code"]} {e["text"]}')
            print(f'    修法：{FIX_HINTS.get(e["code"], "见 flake8 文档")}')
        print('[dead_code] 存量清单见 tools/ci/dead_code_baseline.json；'
              '真删代码后基线不用改，新增请改代码而不是刷基线。')
        return 1
    print('[dead_code] OK：无新增（存量棘轮只许下降）')
    return 0


def cmd_explain(baseline_path: str) -> int:
    base = load_baseline(baseline_path)
    by_code: dict = {}
    for e in base['entries']:
        by_code.setdefault(e['code'], []).append(e)
    print(f'[dead_code] 基线共 {len(base["entries"])} 条：'
          + '、'.join(f'{c} {len(v)}' for c, v in sorted(by_code.items())))
    for code, items in sorted(by_code.items()):
        print(f'\n== {code}（{len(items)} 条）== {FIX_HINTS.get(code, "")}')
        for e in items:
            print(f'  {e["file"]}:{e["line"]} {e["symbol"]}  ← {e["text"]}')
    print('\n[dead_code] 说明：本清单是存量欠账，不是许可。改到哪个文件顺手清掉其中的条目；'
          '新代码不许再加。')
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='flake8 F401/F841/F811 基线棘轮门禁')
    ap.add_argument('--root', default=_DEFAULT_ROOT, help='仓库根（默认脚本上两级）')
    ap.add_argument('--baseline', default=None, help='基线路径（默认 <root>/tools/ci/dead_code_baseline.json）')
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--check', action='store_true', help='只判新增（默认动作）')
    g.add_argument('--write-baseline', action='store_true', help='维护者手动刷新基线')
    g.add_argument('--explain', action='store_true', help='打印存量条目与修法')
    ap.add_argument('--verbose', action='store_true', help='--check 时打印当前全量清单')
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)
    baseline_path = args.baseline or os.path.join(root, BASELINE_REL)
    if args.write_baseline:
        write_baseline(baseline_path, collect(root))
        return 0
    if args.explain:
        return cmd_explain(baseline_path)
    return cmd_check(root, baseline_path, verbose=args.verbose)


if __name__ == '__main__':
    raise SystemExit(main())
