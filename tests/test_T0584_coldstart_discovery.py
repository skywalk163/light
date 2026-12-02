# -*- coding: utf-8 -*-
"""T-0584 验收：只校验 schema 与原始数据完整性，不重跑模型。

外部 API 不稳定（本轮 DeepSeek 返回 402 Insufficient Balance），所以 verify
绝不能依赖网络。这里检查三件事：

1. 原始 JSON / JSONL / Markdown 都在仓里且能解析；
2. 报告里的发现率分子/分母能从 JSON 复算；
3. 探针确实只有 ls/grep/read_file 三个只读工具，且没有任何 stub 冒充。
"""

import importlib.util
import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH = REPO_ROOT / 'docs' / 'bench'
DATA = BENCH / 'coldstart_discovery_20261201.json'
TRANSCRIPTS = BENCH / 'coldstart_discovery_20261201_transcripts.jsonl'
REPORT = BENCH / '冷启动发现率_20261201.md'
AI_REPORT = BENCH / 'AI友好度_20261126.md'
PROBE = REPO_ROOT / 'tools' / 'coldstart_discovery_probe.py'

REQUIRED_TASKS = {'hello', 'builtins', 'check'}
REQUIRED_SESSION_FIELDS = (
    'id', 'task', 'passed', 'pass@1', 'judge_attempts', 'retries',
    'model_calls', 'tool_calls', 'invalid', 'entry_reads',
    'builtins_called', 'ai_check_agent_called', 'tools',
)


def _load_data():
    assert DATA.is_file(), f'原始数据缺失: {DATA}'
    return json.loads(DATA.read_text(encoding='utf-8'))


def _load_probe_module():
    spec = importlib.util.spec_from_file_location('t0584_probe', PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_raw_artifacts_exist_and_json_parses():
    assert REPORT.is_file(), f'报告缺失: {REPORT}'
    assert TRANSCRIPTS.is_file(), f'会话转录缺失: {TRANSCRIPTS}'
    payload = _load_data()
    assert payload['schema_version'] == 1
    assert payload['probe'] == 'T-0584 cold-start discovery (with_tools)'
    assert payload['arm'] == 'with_tools'
    assert payload['tools'] == ['ls', 'grep', 'read_file']
    assert payload['model'] != 'stub'
    assert 'stub' not in payload['probe']
    assert payload['source_transcripts'].endswith('.jsonl')


def test_transcript_jsonl_is_complete():
    lines = [ln for ln in TRANSCRIPTS.read_text(encoding='utf-8').splitlines() if ln.strip()]
    rows = [json.loads(ln) for ln in lines]
    # 原断言 `len(lines) >= 21`：多写几行、少几条 session 都算过（少 3 条也 ≥21 吗?
    # 不能——但它容不下「转录与 JSON 脱节」：只要超 21 行就绿）。
    # 改成与 JSON 侧逐行对账：_meta 1 行 + 每条 session 1 行，且每任务正好
    # sessions_per_task 次，样本量由 sessions_per_task × 任务数 精确给出。
    payload = _load_data()
    assert len(lines) == len(payload['sessions']) + 1, (
        f'转录 {len(lines)} 行 ≠ 1 行 _meta + {len(payload["sessions"])} 条 session')
    assert len(rows) - 1 == payload['sessions_per_task'] * len(REQUIRED_TASKS), (
        f'会话数 {len(rows) - 1} ≠ sessions_per_task {payload["sessions_per_task"]}'
        f' × 任务数 {len(REQUIRED_TASKS)}')
    assert '_meta' in rows[0]
    assert rows[0]['_meta']['model']
    assert {r['task'] for r in rows[1:]} == REQUIRED_TASKS
    assert all('tool_calls' in r and 'final' in r for r in rows[1:])


def test_session_schema_and_sample_size():
    payload = _load_data()
    sessions = payload['sessions']
    # 原断言 `len(sessions) >= 20`：只要过 20 就算样本够，跟每条任务各几次无关。
    # 改成按设计矩阵对账：任务数 × 每任务次数，且与 summary 自报的条数一致。
    assert len(sessions) == payload['sessions_per_task'] * len(REQUIRED_TASKS), (
        f'session 数 {len(sessions)} ≠ sessions_per_task '
        f'{payload["sessions_per_task"]} × 任务数 {len(REQUIRED_TASKS)}')
    assert len(sessions) == payload['summary']['sessions'], (
        f'session 数 {len(sessions)} ≠ summary 自报 {payload["summary"]["sessions"]}')
    assert {s['task'] for s in sessions} == REQUIRED_TASKS
    for session in sessions:
        for key in REQUIRED_SESSION_FIELDS:
            assert key in session, f"{session.get('id')} 缺字段 {key}"
        assert isinstance(session['tools'], list)
        assert set(session['entry_reads']) == {'AGENTS.md', 'SKILL.md', 'llms.txt'}
        assert session['model_calls'] >= 1
        assert session['judge_attempts'] >= 1
        assert session['retries'] in (0, 1, 2)
    assert payload['summary']['model_calls'] >= 20


def test_summary_is_recomputable_from_sessions():
    payload = _load_data()
    sessions = payload['sessions']
    summary = payload['summary']
    valid = [s for s in sessions if not s['invalid']]

    assert summary['sessions'] == len(sessions)
    assert summary['valid_sessions'] == len(valid)
    assert summary['invalid_sessions'] == len(sessions) - len(valid)
    assert summary['model_calls'] == sum(s['model_calls'] for s in sessions)
    assert summary['tool_calls'] == sum(s['tool_calls'] for s in sessions)
    # 作废只来自配置伪影或读到判据，不能把语言失败伪装成「无效样本」。
    assert summary['invalid_sessions'] == (
        summary['config_artifacts'] + summary['contaminated_sessions'])

    assert summary['builtins_sessions'] == sum(1 for s in valid if s['builtins_called'])
    assert summary['ai_check_agent_sessions'] == sum(
        1 for s in valid if s['ai_check_agent_called'])
    for name in ('AGENTS.md', 'SKILL.md', 'llms.txt'):
        expected = sum(1 for s in valid if s['entry_reads'][name])
        got = summary['entry_discovery'][name]
        assert got['read_sessions'] == expected
        assert got['total_sessions'] == len(valid)
        assert got['rate'] == round(expected / len(valid), 4)

    for task in REQUIRED_TASKS:
        rows = [s for s in valid if s['task'] == task]
        got = summary['tasks'][task]
        assert got['sessions'] == len(rows)
        assert got['pass1_count'] == sum(1 for s in rows if s['pass@1'])
        assert got['passed_count'] == sum(1 for s in rows if s['passed'])


def test_report_numbers_match_raw_json():
    payload = _load_data()
    s = payload['summary']
    text = REPORT.read_text(encoding='utf-8')
    assert '带工具单臂' in text
    assert '不可混算' in text
    assert f"模型会话 {s['model_calls']} 次" in text
    assert f"工具调用 {s['tool_calls']} 次" in text
    for name in ('AGENTS.md', 'SKILL.md', 'llms.txt'):
        d = s['entry_discovery'][name]
        assert f"`{name}` | {d['read_sessions']}/{d['total_sessions']}" in text
        assert f"{d['rate'] * 100:.1f}%" in text
    assert f"`ai builtins` 被调用：{s['builtins_sessions']}/{s['valid_sessions']}" in text
    assert f"`ai check --agent` 被调用：{s['ai_check_agent_sessions']}/{s['valid_sessions']}" in text
    for task in REQUIRED_TASKS:
        t = s['tasks'][task]
        assert f"{t['pass1_count']}/{t['sessions']} ({t['pass@1'] * 100:.1f}%)" in text
    assert payload['data_file'] in text


def test_ai_report_discovery_line_has_numbers_and_source():
    text = AI_REPORT.read_text(encoding='utf-8')
    assert '冷启动发现率：未跑' not in text
    assert '冷启动发现率：带工具单臂' in text
    assert 'AGENTS.md' in text and 'SKILL.md' in text and 'llms.txt' in text
    assert 'coldstart_discovery_20261201.json' in text
    assert '冷启动发现率_20261201.md' in text
    assert '不可混算' in text
    # T-0465 仍要求至少一处「未跑（原因）」；R222/FreeBSD 两条保留。
    assert '未跑（原因' in text


def test_probe_has_only_three_readonly_tools():
    module = _load_probe_module()
    assert tuple(module.TOOL_NAMES) == ('ls', 'grep', 'read_file')
    names = {tool['function']['name'] for tool in module.TOOL_DEFS}
    assert names == {'ls', 'grep', 'read_file'}
    assert not ({'write_file', 'edit_file', 'run_command', 'network'} & names)
    for frag in ('tools/coldstart_discovery_probe.py',
                 'tests/test_T0584_coldstart_discovery.py'):
        assert frag in module.DENY_FRAGMENTS


def test_raw_json_is_not_ignored_by_git():
    proc = subprocess.run(
        ['git', 'check-ignore', '-q', '--', 'docs/bench/coldstart_discovery_20261201.json'],
        cwd=str(REPO_ROOT), capture_output=True, text=True,
        encoding='utf-8', errors='replace',
    )
    assert proc.returncode == 1, f'原始 JSON 被 .gitignore 吃掉: {proc.stdout}'
