#!/usr/bin/env python3
"""xfail 欠账门禁（T-0860）：每个声明式 xfail 必须带 `(issue, 到期日)`，过期即红。

为什么要有这道门
----------------
参考建议 ⑦：xfail 不许「永久绿」。R157-B（`tests/unit/test_R157_顶层xfail门禁.py`）
已经给 **tests/ 顶层** 建了完整的欠账契约，但它自己明文写着「不覆盖 tests/unit/」，
于是 `tests/unit/` 的 2 处 strict=True marker 一直靠轮次代号 `R13C` 挂着——既追不到
issue，也没有到期日，没人催。本工具把那半张网补上，并给出「到期自动转 strict」的手。

范围（明确边界）
----------------
* **扫**：`tests/**.py` 里的声明式 `@pytest.mark.xfail(...)`（AST，不手抄清单）。
* **不扫**：命令式 `pytest.xfail()`。那一档是「运行时条件跳出」，理由里已带
  L-227 / L-228 / L-229b 编号（见 `test_R160_E5协程库.py` / `test_R161_*`），
  属 R157-B 的「静态吞点」档，且改动它们会动协程库的跳过语义 —— 本工具只统计数量、
  不判红（`--verbose` 会列出来供人看）。
* **不跑** 任何用例：`--check` 纯静态（毫秒级），这是能进 CI 的前提。

元数据契约
----------
`reason` 里必须能解析出两样东西：
  * issue：`T-\\d{4}` / `L-\\d{3}` / `LH-\\d{2}`（本仓既有编号体系；`R13C` 这种轮次代号不算）
  * 到期日：ISO `YYYY-MM-DD`，且不得是 2099 这类「事实上的永不到期」
缺任一项 / 日期非法 / 已过期 → rc=1。

`--apply`
---------
把**已过期**且 `strict=False` 的 marker 改成 `strict=True`（让用例真的失败，逼人处理）。
它是给维护者手动用的工具，**CI 里只跑 `--check`**，绝不在 CI 改源码。

用法：
    python tools/ci/xfail_debt.py --check            # CI 门禁（rc=0/1）
    python tools/ci/xfail_debt.py --check --verbose  # 连同命令式 xfail 一起列
    python tools/ci/xfail_debt.py --apply            # 过期条目 strict=False → True
    python tools/ci/xfail_debt.py --check --root /tmp/probe   # 反跑用
"""
from __future__ import annotations

import argparse
import ast
import datetime as _dt
import os
import re
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))

#: issue 编号体系（R13C / T5C 这类轮次代号不算）
_ISSUE_RE = re.compile(r'(?<![A-Za-z0-9-])(T-\d{4}|L-\d{3}|LH-\d{2})(?![0-9])')
_DATE_RE = re.compile(r'\b(\d{4}-\d{2}-\d{2})\b')

#: 事实上的「永不到期」，按卡面红线直接判红
_FOREVER_DATES = {'2099-12-31', '2999-12-31', '9999-12-31'}


def _is_xfail_marker(node: ast.AST) -> bool:
    """`@pytest.mark.xfail(...)` / `@pytest.mark.xfail` 判定。"""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    # pytest.mark.xfail(...) → Attribute(value=Attribute(pytest, mark), attr=xfail)
    return (isinstance(func, ast.Attribute) and func.attr == 'xfail'
            and isinstance(func.value, ast.Attribute) and func.value.attr == 'mark')


def _decorator_call(node: ast.AST):
    if _is_xfail_marker(node):
        return node
    return None


def _reason_of(call: ast.Call):
    """取 marker 的 reason（支持位置参数与关键字参数两种写法）。"""
    if call.args:
        first = call.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    for kw in call.keywords:
        if kw.arg == 'reason' and isinstance(kw.value, ast.Constant) \
                and isinstance(kw.value.value, str):
            return kw.value.value
    return None


def _strict_of(call: ast.Call):
    for kw in call.keywords:
        if kw.arg == 'strict' and isinstance(kw.value, ast.Constant):
            return bool(kw.value.value)
    return False


def _node_name(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    return type(node).__name__


def scan(root: str) -> tuple:
    """扫 `root` 下 tests/**.py 的声明式 xfail；返回 (markers, command_style)。"""
    markers = []
    command_style = []
    tests_dir = os.path.join(root, 'tests')
    if not os.path.isdir(tests_dir):
        return markers, command_style
    for dirpath, _dirnames, filenames in os.walk(tests_dir):
        for filename in sorted(filenames):
            if not filename.endswith('.py'):
                continue
            path = os.path.join(dirpath, filename)
            try:
                with open(path, encoding='utf-8') as fh:
                    tree = ast.parse(fh.read(), filename=path)
            except (OSError, SyntaxError):
                continue
            rel = os.path.relpath(path, root)
            for node in ast.walk(tree):
                for deco in getattr(node, 'decorator_list', []):
                    call = _decorator_call(deco)
                    if call is None:
                        continue
                    markers.append({
                        'file': rel.replace(os.sep, '/'),
                        'line': deco.lineno,
                        'conditional': bool(call.args),
                        'node': _node_name(node),
                        'reason': _reason_of(call) or '',
                        'strict': _strict_of(call),
                    })
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == 'xfail'
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == 'pytest'):
                    text = ''
                    if node.args and isinstance(node.args[0], ast.Constant):
                        text = str(node.args[0].value)
                    command_style.append({
                        'file': rel.replace(os.sep, '/'), 'line': node.lineno,
                        'reason': text,
                    })
    return markers, command_style


def _check_one(entry: dict, today: _dt.date) -> list:
    """返回该条目的问题清单（空 = 合规）。"""
    problems = []
    reason = entry['reason']
    if not _ISSUE_RE.search(reason):
        problems.append('缺 issue 编号（要 T-\\d{4} / L-\\d{3} / LH-\\d{2}，轮次代号不算）')
    dates = _DATE_RE.findall(reason)
    if not dates:
        problems.append('缺到期日（ISO YYYY-MM-DD）')
    else:
        due = dates[0]
        entry['due'] = due
        if due in _FOREVER_DATES:
            problems.append(f'到期日是 {due}（事实上的永不到期，按红线判红）')
        else:
            try:
                parsed = _dt.date.fromisoformat(due)
            except ValueError:
                problems.append(f'到期日不是合法日期：{due!r}')
            else:
                entry['expired'] = parsed < today
                if parsed < today:
                    problems.append(f'已过期（{due} 早于今天 {today.isoformat()}）')
    entry['issue'] = (_ISSUE_RE.search(reason).group(1)
                      if _ISSUE_RE.search(reason) else '')
    return problems


def run_check(root: str, verbose: bool = False) -> int:
    markers, command_style = scan(root)
    today = _dt.date.today()
    bad = []
    debt = [m for m in markers if not m['conditional']]
    for entry in debt:
        problems = _check_one(entry, today)
        if problems:
            bad.append((entry, problems))
    conditional = len(markers) - len(debt)
    print(f'[xfail_debt] 扫描 {root}/tests 声明式 xfail：{len(markers)} 处'
          f'（无条件欠账 {len(debt)} / 条件式环境分叉 {conditional}）；'
          f'命令式 pytest.xfail()：{len(command_style)} 处（只统计，不判红）')
    for entry in debt:
        status = '✓' if entry['issue'] and entry.get('due') and not entry.get('expired') \
            and entry['due'] not in _FOREVER_DATES else '✗'
        print(f"  {status} {entry['file']}:{entry['line']} {entry['node']} "
              f"[{entry.get('issue') or '无编号'} / {entry.get('due') or '无到期日'}]"
              f"{'' if entry['strict'] else '（strict=False）'}")
    if verbose:
        for entry in markers:
            if entry['conditional']:
                print(f"  · 条件式 {entry['file']}:{entry['line']} {entry['node']}"
                      '（环境分叉，R157 口径，不属永久欠账）')
    if verbose:
        for entry in command_style:
            print(f"  · 命令式 {entry['file']}:{entry['line']} {entry['reason'][:60]}")
    if bad:
        print(f'[xfail_debt] FAIL：{len(bad)} 处不合规')
        for entry, problems in bad:
            print(f"  ✗ {entry['file']}:{entry['line']} {entry['node']}")
            for problem in problems:
                print(f'    - {problem}')
            print('    修法：在 reason 里补 `<issue> … 到期 <YYYY-MM-DD>`；'
                  '缺陷仍活着就挂真实期限，已修就删 marker 让用例真跑。')
        return 1
    print('[xfail_debt] OK：全部声明式 xfail 的 (issue, 到期日) 完整率 100%')
    return 0


def run_apply(root: str) -> int:
    """已过期 + strict=False 的 marker → strict=True（改源码，只在本地手动跑）。"""
    markers, _ = scan(root)
    today = _dt.date.today()
    changed = 0
    for entry in markers:
        _check_one(entry, today)
        if entry['conditional'] or not entry.get('expired') or entry['strict']:
            continue
        path = os.path.join(root, entry['file'])
        with open(path, encoding='utf-8') as fh:
            lines = fh.readlines()
        index = entry['line'] - 1
        line = lines[index]
        if 'strict=False' not in line:
            print(f"  ! {entry['file']}:{entry['line']} 已过期但这一行没写 strict=False，"
                  '多行 decorator 请手动改')
            continue
        lines[index] = line.replace('strict=False', 'strict=True')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.writelines(lines)
        changed += 1
        print(f"  ✓ {entry['file']}:{entry['line']} strict=False → strict=True")
    print(f'[xfail_debt] --apply：改了 {changed} 处（改完后请跑受影响用例并补销账/重订期）')
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='xfail 欠账门禁（issue + 到期日）')
    ap.add_argument('--check', action='store_true', help='校验完整性/过期（rc=1 判红）')
    ap.add_argument('--apply', action='store_true', help='过期且 strict=False → strict=True')
    ap.add_argument('--root', default=_ROOT, help='仓库根（反跑用，默认本仓）')
    ap.add_argument('--verbose', action='store_true', help='连同命令式 xfail 一起列出')
    args = ap.parse_args(argv)
    if not args.check and not args.apply:
        ap.print_help()
        return 2
    rc = 0
    if args.check:
        rc = run_check(args.root, args.verbose)
    if args.apply:
        rc = run_apply(args.root) or rc
    return rc


if __name__ == '__main__':
    sys.exit(main())
