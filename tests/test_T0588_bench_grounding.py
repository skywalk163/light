# -*- coding: utf-8 -*-
"""T-0588：LightAgentBench 判据可溯源全量门禁 + 未复跑显式化。

测试不联网、不跑真实模型、不用 stub；只验证：
1. 123 题的每条 contains 都有可核验的 grounded_by；
2. 原 contains 契约一字未删（指纹锁定）；
3. 故意错标会被门禁判红；
4. 报告把真实模型复跑写「未跑 + 原因」，没有 stub 冒充。
"""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH = REPO_ROOT / 'benchmarks' / 'light_agent'
TASKS = BENCH / 'tasks.jsonl'
SUMMARY = REPO_ROOT / 'docs' / 'bench' / 'bench_grounding_20261201.json'
REPORT = REPO_ROOT / 'docs' / 'bench' / 'LightAgentBench判据溯源_20261201.md'
AUDIT_PATH = BENCH / 'grounding_audit.py'
RUNNER_PATH = BENCH / 'run_benchmarks_agent.py'


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope='module')
def audit():
    return _load_module('t0588_grounding_audit', AUDIT_PATH)


@pytest.fixture(scope='module')
def tasks():
    return [json.loads(line) for line in TASKS.read_text(encoding='utf-8').splitlines()
            if line.strip()]


@pytest.fixture(scope='module')
def summary():
    return json.loads(SUMMARY.read_text(encoding='utf-8'))


def test_all_123_tasks_have_truthful_grounding(audit, tasks, summary):
    assert len(tasks) == 123
    counters = audit.validate(tasks, audit.load_spec(), BENCH)
    distribution = {kind: counters.get(kind, 0) for kind in audit.GROUNDING_KINDS}
    assert distribution == summary['grounded_by_distribution']
    assert sum(distribution.values()) == summary['contains_total'] == 194
    assert all(count > 0 for count in distribution.values())


def test_contract_fingerprint_unchanged(audit, tasks, summary):
    assert audit.contains_fingerprint(tasks) == summary['contains_sha256']
    for task in tasks:
        for file_spec in task['expected']['files']:
            if 'contains' in file_spec:
                assert isinstance(file_spec['contains'], list)


def test_wrong_grounding_is_rejected(audit, tasks):
    broken = copy.deepcopy(tasks)
    changed = False
    for task in broken:
        for file_spec in task['expected']['files']:
            records = file_spec.get('contains_grounded_by', [])
            for record in records:
                if (record['grounded_by'] == 'spec_keyword'
                        and record['text'] not in task['prompt']):
                    record['grounded_by'] = 'prompt'
                    changed = True
                    break
            if changed:
                break
        if changed:
            break
    assert changed, '没找到可改错的 spec_keyword 样本'
    with pytest.raises(AssertionError):
        audit.validate(broken, audit.load_spec(), BENCH)


def test_missing_or_empty_grounding_is_rejected(audit, tasks):
    broken = copy.deepcopy(tasks)
    broken[0]['expected']['files'][0].pop('contains_grounded_by', None)
    with pytest.raises(AssertionError):
        audit.validate(broken, audit.load_spec(), BENCH)

    broken = copy.deepcopy(tasks)
    broken[0]['expected']['files'][0]['contains_grounded_by'][0]['grounded_by'] = ''
    with pytest.raises(AssertionError):
        audit.validate(broken, audit.load_spec(), BENCH)


def test_benchmark_runner_still_accepts_all_tasks(tasks):
    runner = _load_module('t0588_runner', RUNNER_PATH)
    for index, task in enumerate(tasks):
        runner.validate_task(task, index)


def test_explicit_contracts_carry_reason(audit, tasks):
    for task in tasks:
        for file_spec in task['expected']['files']:
            for record in file_spec.get('contains_grounded_by', []):
                if record['grounded_by'] == 'explicit_contract':
                    body = record.get('body') or ''
                    # 原断言 `len(body) >= 12 and '必须' in body`：凑够长度再塞个
                    # 「必须」，理由可以一个字没有。改走 audit 的同一套理由体检
                    # （必须 / 来源词 / 后果词 三个信号），单源真值，不在测试里抄一份。
                    why = audit.explicit_contract_reason_error(body)
                    assert why is None, (
                        f'{task["id"]} explicit_contract 理由不合格（{why}）：'
                        f'{record.get("text")!r} / body={body!r}')


def test_report_marks_real_model_rerun_as_not_run(summary):
    rerun = summary['real_model_rerun']
    assert rerun['status'] == '未跑'
    assert '402' in rerun['reason'] and 'stub' in rerun['reason']
    text = REPORT.read_text(encoding='utf-8')
    assert 'LightAgentBench 判据可溯源' in text
    assert '123' in text and '194' in text
    assert 'grounded_by' in text and '55' in text and '79' in text
    assert '未跑（原因' in text
    assert '65.0%' in text and '40.0%' in text
    assert 'bench_grounding_20261201.json' in text
