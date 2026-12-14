#!/usr/bin/env python3
"""文档数字单一源（T-0792）。

所有对外宣称的数字都从真实数据算，文档只许引用本脚本的口径：

- stdlib 模块数：顶层 ``stdlib/*.light`` = 119；含子目录 = 124；
- 诊断码数：``spec/light.spec.json`` 的 ``diagnostics`` 长度（当前 46）；
- 原生腿能力：``docs/原生腿能力清单.json`` 的 ``tables.*.count``；
- 版本号：``pyproject.toml`` 的 ``project.version``（``src/version.py`` 同步）；
- 基线快照：``tests/ci_baseline_failures.txt`` 头部的 ``collected=/failures=``。

``--check`` 会同时扫 STATUS.md / README.md / AGENTS.md / llms.txt /
docs/STDLIB_REFERENCE.md，把「文档写的」和「实际算的」逐条比对；不一致或
数字没有口径就 rc=1，并打印该改哪一行。

用法：
    python tools/ci/doc_numbers.py            # 打印当前数字（JSON）
    python tools/ci/doc_numbers.py --check    # 门禁：文档 ↔ 真实数据
"""

from __future__ import annotations

import argparse
import datetime as _dt
import glob
import json
import os
import re
import subprocess
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))

STATUS = os.path.join(_ROOT, 'STATUS.md')
README = os.path.join(_ROOT, 'README.md')
AGENTS = os.path.join(_ROOT, 'AGENTS.md')
LLMS = os.path.join(_ROOT, 'llms.txt')
STDLIB_REF = os.path.join(_ROOT, 'docs', 'STDLIB_REFERENCE.md')
SPEC = os.path.join(_ROOT, 'spec', 'light.spec.json')
CAPABILITY = os.path.join(_ROOT, 'docs', '原生腿能力清单.json')
BADGE_JSON = os.path.join(_ROOT, 'docs', 'ci_badge.json')
BASELINE = os.path.join(_ROOT, 'tests', 'ci_baseline_failures.txt')
PYPROJECT = os.path.join(_ROOT, 'pyproject.toml')

#: T-0861：新增的三份「度量基线」真源 + 四篇要纳管的文档
NATIVE_RUN_BASELINE = os.path.join(_ROOT, 'tools', 'ci', 'native_run_readiness_baseline.json')
LLVM_READINESS_BASELINE = os.path.join(_ROOT, 'tools', 'ci', 'llvm_stdlib_readiness_baseline.json')
BOOTSTRAP_BASELINE = os.path.join(_ROOT, 'tools', 'ci', 'bootstrap_rate_baseline.json')

ROADMAP = os.path.join(_ROOT, 'docs', 'ROADMAP.md')
BOOTSTRAP_REPORT = os.path.join(_ROOT, 'docs', '自举率报告.md')
TRUNK_BRIDGE = os.path.join(_ROOT, 'docs', '工程纪律_TRUNK_BRIDGE_APP.md')
RUN_READINESS_DOC = os.path.join(_ROOT, 'docs', '原生腿就绪度指标.md')


def _read(path: str) -> str:
    with open(path, encoding='utf-8') as f:
        return f.read()


def _lines(path: str) -> list:
    return _read(path).splitlines()


def collect() -> dict:
    """从真实数据算出口径化数字。"""
    stdlib_top = len(glob.glob(os.path.join(_ROOT, 'stdlib', '*.light')))
    stdlib_all = len(glob.glob(os.path.join(_ROOT, 'stdlib', '**', '*.light'),
                                recursive=True))

    spec = json.loads(_read(SPEC))
    diagnostics = len(spec.get('diagnostics', []))

    cap = json.loads(_read(CAPABILITY))
    native = {name: table.get('count')
              for name, table in cap.get('tables', {}).items()}

    version = '?'
    m = re.search(r'^\s*version\s*=\s*"([^"]+)"', _read(PYPROJECT), re.M)
    if m:
        version = m.group(1)

    baseline = {'collected': None, 'failures': None, 'skipped': None,
                'date': None, 'machine': None}
    for line in _lines(BASELINE)[:12]:
        m = re.search(r'collected=(\d+)\s+failures=(\d+)\s+errors=\d+\s+skipped=(\d+)',
                      line)
        if m:
            baseline['collected'] = int(m.group(1))
            baseline['failures'] = int(m.group(2))
            baseline['skipped'] = int(m.group(3))
        m = re.search(r'快照日期[：:]\s*(\d{4}-\d{2}-\d{2})', line)
        if m:
            baseline['date'] = m.group(1)
        m = re.search(r'生成机[：:]\s*(\S+)', line)
        if m:
            baseline['machine'] = m.group(1)

    try:
        head_date = subprocess.check_output(
            ['git', '-C', _ROOT, 'show', '-s', '--format=%cs', 'HEAD'],
            text=True, encoding='utf-8').strip()
    except Exception:  # noqa: BLE001 - 无 git 时退回今天
        head_date = _dt.date.today().isoformat()

    native_run = json.loads(_read(NATIVE_RUN_BASELINE))
    llvm_ready = json.loads(_read(LLVM_READINESS_BASELINE))
    bootstrap = json.loads(_read(BOOTSTRAP_BASELINE))

    return {
        'stdlib': {
            '顶层': stdlib_top,
            '含子目录': stdlib_all,
            '口径': 'glob stdlib/*.light（顶层）；glob stdlib/**/*.light（含子目录）',
        },
        'diagnostics': {'数量': diagnostics, '口径': 'spec/light.spec.json:diagnostics'},
        'native_capability': {
            'tables': native,
            'snapshot_date': cap.get('snapshot_date'),
            'baseline_commit': cap.get('baseline_commit'),
            '口径': 'docs/原生腿能力清单.json:tables.*.count',
        },
        'version': {'值': version, '口径': 'pyproject.toml:project.version'},
        'baseline_snapshot': baseline,
        'head_commit_date': head_date,
        # T-0861：三份度量基线的「当前真值」。文档只许引用这些数，
        # 口径见各自 JSON 的 note；本工具不重算（重算要跑几十分钟的编译/执行批次）。
        'native_run': {
            '可跑': native_run.get('runnable'),
            '判定': native_run.get('judged'),
            '可跑率': native_run.get('run_rate'),
            '口径': 'tools/ci/native_run_readiness_baseline.json:runnable/judged',
        },
        'native_ready': {
            '可编': llvm_ready.get('ready'),
            '总数': llvm_ready.get('total'),
            '可编率': llvm_ready.get('rate'),
            '口径': 'tools/ci/llvm_stdlib_readiness_baseline.json:ready/total',
        },
        'bootstrap': {
            '文件维度': bootstrap.get('file_dim_rate'),
            '影子数': bootstrap.get('shadow_count'),
            '模块总数': bootstrap.get('stdlib_light_total'),
            '口径': 'tools/ci/bootstrap_rate_baseline.json:file_dim_rate/shadow_count',
        },
    }


def _error(path: str, lineno: int, found, expected, msg: str) -> dict:
    return {'file': os.path.relpath(path, _ROOT), 'line': lineno,
            'found': found, 'expected': expected, 'msg': msg}


def check_docs() -> list:
    """逐条比对文档数字；返回错误列表（空 = 绿）。"""
    nums = collect()
    top = nums['stdlib']['顶层']
    all_ = nums['stdlib']['含子目录']
    errors = []

    # README：模块数必须用「顶层 / 含子目录」两个口径，不许 60+。
    for i, line in enumerate(_lines(README), 1):
        for m in re.finditer(r'\*\*(\d+)\+?\s*个\s*\.light\s*模块\*\*', line):
            if int(m.group(1)) != top:
                errors.append(_error(README, i, m.group(0), f'{top} 个 .light 模块',
                                     'README 的 .light 模块数应为顶层口径'))
        for m in re.finditer(r'\*\*(\d+)\+?\s*个模块\*\*', line):
            if int(m.group(1)) != top:
                errors.append(_error(README, i, m.group(0), f'{top} 个模块（顶层 .light，含子目录 {all_}）',
                                     'README 的模块数应为顶层口径，且不许用 60+ 这类模糊值'))
        if 'ci_badge.svg' in line and '静态快照' not in line and '非实时' not in line:
            errors.append(_error(README, i, line.strip(), '静态快照/非实时说明',
                                 'CI 徽章必须标注「静态快照，非实时」'))

    # AGENTS：docs/STDLIB_REFERENCE.md 的模块数
    for i, line in enumerate(_lines(AGENTS), 1):
        if 'STDLIB_REFERENCE' not in line:
            continue
        for m in re.finditer(r'（(\d+)\s*个模块）', line):
            if int(m.group(1)) != top:
                errors.append(_error(AGENTS, i, m.group(0), f'（{top} 个模块）',
                                     'AGENTS 的标准库模块数应为顶层口径'))

    # llms.txt：标准库速查模块数
    for i, line in enumerate(_lines(LLMS), 1):
        if 'STDLIB_REFERENCE' not in line:
            continue
        for m in re.finditer(r'(\d+)\s*个模块', line):
            if int(m.group(1)) != top:
                errors.append(_error(LLMS, i, m.group(0), f'{top} 个模块',
                                     'llms.txt 的标准库模块数应为顶层口径'))

    # STDLIB_REFERENCE：若写模块数，必须与顶层一致并带口径
    for i, line in enumerate(_lines(STDLIB_REF), 1):
        for m in re.finditer(r'(\d+)\s*个模块', line):
            if int(m.group(1)) != top:
                errors.append(_error(STDLIB_REF, i, m.group(0), f'{top} 个模块',
                                     'STDLIB_REFERENCE 的模块数应为顶层口径'))

    # STATUS：262 failed 必须保留，且口径/日期/机器齐全 + 基线文件说明
    status_lines = _lines(STATUS)
    status_text = '\n'.join(status_lines)
    if '262 failed' not in status_text:
        errors.append(_error(STATUS, 1, '262 failed 缺失', '262 failed',
                             'STATUS 不许把历史真实红数改成 0；可补口径但不能删数'))
    for i, line in enumerate(status_lines, 1):
        if '顶层模块' in line:
            for m in re.finditer(r'\*\*(\d+)\s*个\*\*', line):
                if int(m.group(1)) != top:
                    errors.append(_error(STATUS, i, m.group(0), f'**{top} 个**',
                                         'STATUS 顶层模块数应为顶层口径'))
            if '顶层' not in line or '子目录' not in line:
                errors.append(_error(STATUS, i, line.strip(), '顶层 / 子目录两个口径',
                                     'STATUS 的模块数必须写清顶层与含子目录口径'))
        if '262 failed' in line:
            for token in ('tests/unit', '2026-12-01', 'Windows', 'python -m pytest'):
                if token not in line and token not in status_text:
                    errors.append(_error(STATUS, i, line.strip(), token,
                                         'STATUS 的失败快照必须注明口径/日期/机器/命令'))
        if 'ci_baseline_failures.txt' in line and '零失败' not in line:
            errors.append(_error(STATUS, i, line.strip(), '零失败快照说明',
                                 'STATUS 链接的基线文件是 2026-10-26 全量零失败快照，必须写明，避免读者误判'))

    # 徽章 JSON：必须是静态快照，且说明非实时
    try:
        badge = json.loads(_read(BADGE_JSON))
    except Exception as e:  # noqa: BLE001
        errors.append(_error(BADGE_JSON, 1, str(e), '可解析 JSON', '徽章元数据坏了'))
    else:
        if badge.get('kind') != 'static-snapshot':
            errors.append(_error(BADGE_JSON, 1, badge.get('kind'), 'static-snapshot',
                                 '徽章只允许作为静态快照'))
        if '静态快照' not in str(badge.get('note', '')):
            errors.append(_error(BADGE_JSON, 1, badge.get('note'), '静态快照说明',
                                 '徽章 note 必须写明静态快照'))

    # 原生腿能力清单：snapshot_date 不许落后 HEAD 提交日 30 天以上
    cap = nums['native_capability']
    snap, head = cap.get('snapshot_date'), nums['head_commit_date']
    if not snap:
        errors.append(_error(CAPABILITY, 1, None, 'snapshot_date',
                             '能力清单必须写 snapshot_date'))
    else:
        try:
            age = (_dt.date.fromisoformat(head) - _dt.date.fromisoformat(snap)).days
        except ValueError:
            errors.append(_error(CAPABILITY, 1, snap, 'YYYY-MM-DD', 'snapshot_date 格式错'))
        else:
            if age > 30:
                errors.append(_error(CAPABILITY, 1, snap, f'>= {head} - 30 天',
                                     f'能力清单快照落后 HEAD 提交日 {age} 天（>30）'))

    # ── T-0861：把四篇「度量口径」文档也纳入扫描 ─────────────────────────
    # 只匹配**当前值**的写法，不碰轮次流水/历史对照（那属于留痕，改写即造史）：
    #   * ROADMAP 的 `| **L1** |` 表格行（当前覆盖率口径）
    #   * 工程纪律的「L1 = BRIDGE」行
    #   * 自举率报告 §9.3 的 `| L2 原生腿可跑 |` 行（基线格必须跟基线走）
    #   * 原生腿就绪度指标开头新增的「当前基线口径」行（T-0861 建）
    run = nums['native_run']
    ready = nums['native_ready']
    if None in (run['可跑'], run['判定'], ready['可编'], ready['总数']):
        errors.append(_error(NATIVE_RUN_BASELINE, 1, None, 'runnable/judged、ready/total',
                             '度量基线 JSON 缺字段，无法校验文档'))
    else:
        跑率 = f'{run["可跑率"] * 100:.2f}%' if run['可跑率'] is not None else '?'
        编率 = f'{ready["可编率"] * 100:.2f}%' if ready['可编率'] is not None else '?'

        def _pair(path, lineno, text, pattern, expect, why):
            for m in re.finditer(pattern, text):
                if (int(m.group(1)), int(m.group(2)), m.group(3)) != expect:
                    errors.append(_error(path, lineno, m.group(0),
                                         f'{expect[0]}/{expect[1]} = {expect[2]}%', why))

        for i, line in enumerate(_lines(ROADMAP), 1):
            if not line.lstrip().startswith('| **L1**'):
                continue
            _pair(ROADMAP, i, line, r'可编 (\d+)/(\d+) = (\d+\.\d+)%',
                  (ready['可编'], ready['总数'], 编率.rstrip('%')),
                  '可编口径以 llvm_stdlib_readiness_baseline.json 为准')
            m = re.search(r'\*\*可跑 (\d+) 个\*\*', line)
            if m and int(m.group(1)) != run['可跑']:
                errors.append(_error(ROADMAP, i, m.group(0), f'**可跑 {run["可跑"]} 个**',
                                     f'可跑数以 {run["口径"]} 为准'))
            m = re.search(r'可跑率 (\d+\.\d+)%', line)
            if m and m.group(1) != 跑率.rstrip('%'):
                errors.append(_error(ROADMAP, i, m.group(0), f'可跑率 {跑率}',
                                     '可跑率 = runnable/judged，不许引用旧值'))

        for i, line in enumerate(_lines(TRUNK_BRIDGE), 1):
            if 'BRIDGE' not in line or '可跑' not in line:
                continue
            _pair(TRUNK_BRIDGE, i, line, r'可跑 (\d+)/(\d+) = (\d+\.\d+)%',
                  (run['可跑'], run['判定'], 跑率.rstrip('%')),
                  '可跑口径以 native_run_readiness_baseline.json 为准')
            _pair(TRUNK_BRIDGE, i, line, r'可编 (\d+)/(\d+) = (\d+\.\d+)%',
                  (ready['可编'], ready['总数'], 编率.rstrip('%')),
                  '可编口径以 llvm_stdlib_readiness_baseline.json 为准')

        for i, line in enumerate(_lines(BOOTSTRAP_REPORT), 1):
            if not line.startswith('| L2 原生腿可跑 |'):
                continue
            _pair(BOOTSTRAP_REPORT, i, line, r'\| (\d+)/(\d+) = (\d+\.\d+)%',
                  (run['可跑'], run['判定'], 跑率.rstrip('%')),
                  '基线格写旧数会让读者把 67/68 当现状')

        for i, line in enumerate(_lines(RUN_READINESS_DOC), 1):
            if '当前基线口径' not in line:
                continue
            _pair(RUN_READINESS_DOC, i, line, r'可编 (\d+)/(\d+) = (\d+\.\d+)%',
                  (ready['可编'], ready['总数'], 编率.rstrip('%')),
                  '可编口径以 llvm_stdlib_readiness_baseline.json 为准')
            _pair(RUN_READINESS_DOC, i, line, r'可跑 (\d+)/(\d+) = (\d+\.\d+)%',
                  (run['可跑'], run['判定'], 跑率.rstrip('%')),
                  '可跑口径以 native_run_readiness_baseline.json 为准')

    return errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='校验文档数字')
    parser.add_argument('--json', action='store_true', help='打印 JSON')
    args = parser.parse_args(argv)
    nums = collect()
    if args.check:
        errors = check_docs()
        if errors:
            print('[doc_numbers] FAIL')
            for e in errors:
                print(f" - {e['file']}:{e['line']} 文档={e['found']!r} "
                      f"实际={e['expected']!r} —— {e['msg']}")
            return 1
        print(f"[doc_numbers] OK stdlib 顶层={nums['stdlib']['顶层']} "
              f"含子目录={nums['stdlib']['含子目录']} 诊断码={nums['diagnostics']['数量']} "
              f"版本={nums['version']['值']}")
        return 0
    if args.json:
        print(json.dumps(nums, ensure_ascii=False, indent=2))
        return 0
    print(f"stdlib 顶层={nums['stdlib']['顶层']} 含子目录={nums['stdlib']['含子目录']}")
    print(f"诊断码={nums['diagnostics']['数量']} 版本={nums['version']['值']}")
    print(f"原生腿能力={nums['native_capability']['tables']}")
    print(f"基线快照={nums['baseline_snapshot']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())

