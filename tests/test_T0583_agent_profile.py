# -*- coding: utf-8 -*-
"""T-0583：`light ai check --agent` 预设与延迟护栏验收。

全部用例走真实 CLI 子进程：外部 agent 消费的是 stdout / stderr / 退出码，
只有真进程才算数。这里不碰 `diagnostics[].code` 的码值与前 10 个字段顺序。

延迟护栏按任务卡要求「超阈值只告警不阻塞」：实测数字写入
``docs/bench/ai_check_agent_profile_20261201.md``，超阈值时用 warnings.warn
提示，绝不让 verify 因机器快慢变红。
"""

import json
import os
import subprocess
import sys
import time
import warnings
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

#: 任务卡建议阈值；只用于告警与报告，不作为 pytest 断言。
AGENT_P50_THRESHOLD_S = 1.2
#: 可用环境变量调小做本地快跑；默认 5 次足以报出 P50。
LATENCY_REPS = max(1, int(os.environ.get('T0583_LATENCY_REPS', '5')))
REPORT_PATH = REPO_ROOT / 'docs' / 'bench' / 'ai_check_agent_profile_20261201.md'

# 非规范写法：别名 + 中文标点 + 省略类型，fast 路径可解析，strict 必出 D2xx warning。
NONSTANDARD_SOURCE = (
    '设 甲 为 3。\n'
    '如果 甲 大于 1 则：\n'
    '  返回 甲。\n'
    '否则：\n'
    '  返回 0。\n'
    '遍历 乙 之 [1，2]：\n'
    '  打印（乙）。\n'
)
CLEAN_SOURCE = '设 甲 为 1\n打印(甲)\n'
SYNTAX_ERROR_SOURCE = '设 甲 为 (\n打印(甲)\n'
RUNTIME_ERROR_SOURCE = '设 甲 为 [1, 2]\n打印(甲[9])\n'

EXIT_OK = 0
EXIT_DIAGNOSTIC = 1
EXIT_USAGE = 2

# T-0318/T-0464 锁定的字段顺序；--agent 只在后面追加顶层 profile 与诊断的 strict 附加字段。
DIAGNOSTIC_FIELDS = (
    'code', 'severity', 'stage', 'line', 'column',
    'message', 'hint', 'fixes', 'candidates', 'provisional',
)
STRICT_CODES = {'D201', 'D202', 'D203'}


def _write(directory, name, source):
    path = Path(directory) / name
    path.write_text(source, encoding='utf-8')
    return str(path)


def _run(*argv, env=None, timeout=120):
    return subprocess.run(
        [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'ai', 'check', *argv],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        cwd=str(REPO_ROOT), env=env, timeout=timeout,
    )


def _payload(proc):
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict), f'stdout 顶层应为对象，实际 {type(payload).__name__}'
    return payload


def _strict_diags(payload):
    return [d for d in payload.get('diagnostics', [])
            if d.get('code') in STRICT_CODES]


@pytest.fixture(scope='module')
def nonstandard_file(tmp_path_factory):
    return _write(tmp_path_factory.mktemp('t0583'), 'nonstandard.light', NONSTANDARD_SOURCE)


@pytest.fixture(scope='module')
def clean_file(tmp_path_factory):
    return _write(tmp_path_factory.mktemp('t0583'), 'clean.light', CLEAN_SOURCE)


@pytest.fixture(scope='module')
def syntax_error_file(tmp_path_factory):
    return _write(tmp_path_factory.mktemp('t0583'), 'bad.light', SYNTAX_ERROR_SOURCE)


@pytest.fixture(scope='module')
def runtime_error_file(tmp_path_factory):
    return _write(tmp_path_factory.mktemp('t0583'), 'runtime.light', RUNTIME_ERROR_SOURCE)


class TestAgentPresetContract:
    """`--agent` 的可观察契约：profile、warning、ok、退出码、单 JSON。"""

    def test_help_declares_agent_preset(self):
        proc = _run('--help')
        assert proc.returncode == 0, proc.stderr
        assert '--agent' in proc.stdout
        assert 'profile' in proc.stdout

    def test_agent_profile_d2xx_warning_ok_and_exit_zero(self, nonstandard_file):
        proc = _run(nonstandard_file, '--json', '--agent')
        payload = _payload(proc)

        assert proc.returncode == EXIT_OK, proc.stderr
        assert payload['profile'] == 'agent'
        assert payload['ok'] is True
        assert STRICT_CODES.issubset({d['code'] for d in payload['diagnostics']})
        strict = _strict_diags(payload)
        assert strict
        assert all(d['severity'] == 'warning' for d in strict)
        assert all(d['severity'] != 'error' for d in payload['diagnostics'])

        # stdout 必须是单个 JSON，前后无杂字。
        assert len([line for line in proc.stdout.splitlines() if line.strip()]) == 1
        for diag in payload['diagnostics']:
            assert tuple(diag.keys())[:len(DIAGNOSTIC_FIELDS)] == DIAGNOSTIC_FIELDS

    def test_agent_equals_strict_plus_fast(self, nonstandard_file):
        agent = _payload(_run(nonstandard_file, '--json', '--agent'))
        baseline = _payload(_run(nonstandard_file, '--json', '--strict', '--fast'))
        assert agent['diagnostics'] == baseline['diagnostics']
        assert agent['ok'] == baseline['ok']
        assert 'profile' not in baseline

    def test_default_strict_fast_stay_off(self, nonstandard_file):
        payload = _payload(_run(nonstandard_file, '--json'))
        assert 'profile' not in payload
        assert not _strict_diags(payload)
        assert payload['ok'] is True

    def test_run_is_skipped_with_stderr_notice(self, runtime_error_file):
        proc = _run(runtime_error_file, '--json', '--agent', '--run')
        payload = _payload(proc)

        assert proc.returncode == EXIT_OK, proc.stderr
        assert payload['profile'] == 'agent'
        assert payload['ok'] is True
        assert all(d['severity'] != 'error' for d in payload['diagnostics'])
        for token in ('--agent', '--run', '跳过', '--fast'):
            assert token in proc.stderr, f'stderr 缺少提示 {token}: {proc.stderr}'

    def test_fast_run_notice_remains_unchanged(self, runtime_error_file):
        proc = _run(runtime_error_file, '--json', '--fast', '--run')
        assert proc.returncode == EXIT_OK, proc.stderr
        assert '--fast 与 --run 互斥：已跳过运行检查' in proc.stderr
        assert '--agent' not in proc.stderr
        assert 'profile' not in _payload(proc)

    @pytest.mark.parametrize('fixture_name,expected', [
        ('clean_file', EXIT_OK),
        ('syntax_error_file', EXIT_DIAGNOSTIC),
    ])
    def test_exit_codes_zero_and_one(self, request, fixture_name, expected):
        target = request.getfixturevalue(fixture_name)
        proc = _run(target, '--json', '--agent')
        payload = _payload(proc)
        assert proc.returncode == expected, proc.stderr
        assert payload['profile'] == 'agent'
        assert payload['ok'] is (expected == EXIT_OK)

    def test_exit_code_two_for_missing_file(self, tmp_path):
        proc = _run(str(tmp_path / 'missing.light'), '--json', '--agent')
        payload = _payload(proc)
        assert proc.returncode == EXIT_USAGE, proc.stderr
        assert payload['profile'] == 'agent'
        assert payload['ok'] is False


class TestEntrypointDocs:
    """入口文档必须把 agent 预设放在推荐位，同时保留单 JSON 契约。"""

    def test_skill_and_agents_recommend_agent_profile(self):
        skill = (REPO_ROOT / 'skills' / 'light' / 'SKILL.md').read_text(encoding='utf-8')
        agents = (REPO_ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        for name, text in (('SKILL.md', skill), ('AGENTS.md', agents)):
            assert 'ai check --agent --json' in text, name
            assert '--strict --fast' in text or 'strict+fast' in text, name
            assert 'JSON' in text, name
        assert 'stdout 只有一个 JSON' in skill
        assert 'stdout 单个 JSON' in agents


# --------------------------------------------------------------------------- #
# 延迟护栏：实测 + 报告；超阈值只 warnings.warn，不阻塞。
# --------------------------------------------------------------------------- #

def _pct(values, q):
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[idx]


def _time_once(target, env):
    started = time.monotonic()
    proc = _run(target, '--json', '--agent', env=env, timeout=120)
    elapsed = time.monotonic() - started
    payload = _payload(proc)
    assert proc.returncode == EXIT_OK, proc.stderr
    assert payload['profile'] == 'agent'
    return round(elapsed, 4)


def test_agent_latency_guard_reports_p50(nonstandard_file, tmp_path):
    # 冷：每个样本独立的 PYTHONPYCACHEPREFIX（不复用 .pyc）；
    # 热：先预热一次，再复用同一个前缀。两者都含解释器启动，口径与 agent 调用一致。
    cold_samples = []
    for index in range(LATENCY_REPS):
        env = os.environ.copy()
        env['PYTHONPYCACHEPREFIX'] = str(tmp_path / 'cold' / str(index))
        cold_samples.append(_time_once(nonstandard_file, env))

    hot_env = os.environ.copy()
    hot_env['PYTHONPYCACHEPREFIX'] = str(tmp_path / 'hot')
    _time_once(nonstandard_file, hot_env)  # 预热不计入样本
    hot_samples = [_time_once(nonstandard_file, hot_env) for _ in range(LATENCY_REPS)]

    cold_p50 = round(_pct(cold_samples, 0.5), 3)
    hot_p50 = round(_pct(hot_samples, 0.5), 3)
    cold_p90 = round(_pct(cold_samples, 0.9), 3)
    hot_p90 = round(_pct(hot_samples, 0.9), 3)

    over = []
    if cold_p50 > AGENT_P50_THRESHOLD_S:
        over.append(f'冷 P50 {cold_p50}s')
    if hot_p50 > AGENT_P50_THRESHOLD_S:
        over.append(f'热 P50 {hot_p50}s')
    if over:
        warnings.warn(
            'T-0583 --agent 延迟护栏告警（只告警不阻塞）：' + '、'.join(over)
            + f' > {AGENT_P50_THRESHOLD_S}s；本报告不阻断 verify',
            UserWarning, stacklevel=2,
        )

    lines = [
        '# T-0583 `light ai check --agent` 延迟护栏报告',
        '',
        f'- 采样时间：{time.strftime("%Y-%m-%d %H:%M:%S")}',
        '- 命令：`python -X utf8 -m cli.light ai check <临时非规范样本> --json --agent`',
        '- 口径：冷调用 = 每个样本独立 `PYTHONPYCACHEPREFIX`（不复用 .pyc）；'
        '热调用 = 预热一次后复用同一 `PYTHONPYCACHEPREFIX`。'
        '两者都含 Python 解释器启动、CLI 导入与检查全过程。',
        f'- 阈值：P50 ≤ {AGENT_P50_THRESHOLD_S}s（超阈值只告警不阻塞）。',
        '',
        '| 口径 | 样本数 | P50 (s) | P90 (s) | 最小 (s) | 最大 (s) |',
        '|---|---:|---:|---:|---:|---:|',
        f'| 冷 | {len(cold_samples)} | {cold_p50} | {cold_p90} | '
        f'{min(cold_samples)} | {max(cold_samples)} |',
        f'| 热 | {len(hot_samples)} | {hot_p50} | {hot_p90} | '
        f'{min(hot_samples)} | {max(hot_samples)} |',
        '',
        f'- 冷样本原始值：{cold_samples}',
        f'- 热样本原始值：{hot_samples}',
        '- 判定：' + (
            '、'.join(over) + ' 超阈值，已告警；未阻断 verify。' if over
            else f'冷/热 P50 均未超过 {AGENT_P50_THRESHOLD_S}s。'
        ),
        '',
    ]
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text('\n'.join(lines), encoding='utf-8')

    report = REPORT_PATH.read_text(encoding='utf-8')
    assert f'| 冷 | {len(cold_samples)} | {cold_p50} |' in report
    assert f'| 热 | {len(hot_samples)} | {hot_p50} |' in report
    assert str(AGENT_P50_THRESHOLD_S) in report
