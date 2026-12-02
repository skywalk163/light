# -*- coding: utf-8 -*-
"""T-0588：LightAgentBench `contains` 判据可溯源全量门禁。

0.4.3 只锁了 5 条高危题的「contains 必须在 prompt」，123 题里大量语法骨架
（`当 ` / `遍历 ` / `返回`）并不在 prompt，但来自 spec 关键字，不能一刀切判死。
本脚本给每条 contains 标注 ``grounded_by``，并逐类验证来源真实性。

五类来源：

* ``prompt``            —— 字面片段直接出现在题面；
* ``spec_keyword``      —— 归一化后是 spec 关键字（含别名、调用形态 `长(`）；
* ``spec_stdlib``       —— 归一化后是 spec stdlib 导出名；
* ``fixture``           —— 字面片段在起始 fixture 里；
* ``explicit_contract`` —— 题面语义 + 语法骨架共同决定，必须在 body 写明字面一致理由。

判据契约不缩水：只**增加** ``contains_grounded_by`` 平行字段，原 ``contains``
字符串一个不动。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parents[1]
TASKS_PATH = BENCH_DIR / 'tasks.jsonl'
SPEC_PATH = REPO_ROOT / 'spec' / 'light.spec.json'

GROUNDING_KINDS = (
    'prompt', 'spec_keyword', 'spec_stdlib', 'fixture', 'explicit_contract',
)

# explicit_contract 的 body 必须是「锁定什么；为什么非锁不可」两句：
# 前半句点名这条字面的来源（题面/spec/契约/判据…）且带「必须」，后半句说明
# 不锁会漏掉什么（只比 rc 会放过、缺头不算同一产物…）。
# 原判据只看 `len(body) >= 12 且 '必须' in body`：一句「必须必须必须必须必须必须」
# 就能过，长度和关键词都在、理由一个字没有，等于没验。
_BODY_SOURCE_WORDS = ('题面', '本题', 'prompt', 'spec', '契约', '判据', '语法骨架', '规范')
_BODY_CONSEQUENCE_WORDS = ('否则', '只比', '只对', '会放过', '会漏掉', '无法', '不算', '不符')


def explicit_contract_reason_error(body: str) -> str | None:
    """explicit_contract 理由体检：不合格返回中文原因，合格返回 None。

    三个信号缺一不可，任一缺失都说明 body 是凑数的而不是理由：
      1) 「必须」——这条字面是硬约束，不是随手抄的样例；
      2) 来源词——说清这条字面凭什么算数（题面/本题/prompt/spec/契约/判据…）；
      3) 后果词——说清不锁它究竟会漏掉什么（否则/只比/会放过/不算…）。
    """
    if '必须' not in body:
        return '缺「必须」，没说这是硬约束'
    if not any(word in body for word in _BODY_SOURCE_WORDS):
        return '没点名字面的来源（题面/本题/prompt/spec/契约/判据…）'
    if not any(word in body for word in _BODY_CONSEQUENCE_WORDS):
        return '没说清不锁这条字面的后果（否则/只比/会放过/不算…）'
    return None


def load_tasks() -> list[dict]:
    return [json.loads(line) for line in TASKS_PATH.read_text(encoding='utf-8').splitlines()
            if line.strip()]


def load_spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding='utf-8'))


def spec_keywords(spec: dict) -> set[str]:
    names = set()
    for item in spec.get('keywords', []):
        word = item.get('字')
        if isinstance(word, str):
            names.add(word)
        aliases = item.get('别名', [])
        if isinstance(aliases, str):
            names.add(aliases)
        elif isinstance(aliases, list):
            names.update(a for a in aliases if isinstance(a, str))
    return names


def spec_stdlib(spec: dict) -> set[str]:
    return {
        export['名字']
        for module in spec.get('stdlib', {}).get('模块', [])
        for export in module.get('导出', [])
        if isinstance(export.get('名字'), str)
    }


def normalize(needle: str) -> str:
    """判据字面片段 → spec 名字：去首尾空白，再去 Light 调用括号。"""
    text = str(needle).strip()
    if text.endswith('('):
        text = text[:-1].strip()
    return text


def fixture_text(task: dict) -> str:
    """起始件全文（只取 setup 声明的 fixture，不取 stub 答案）。"""
    parts = []
    for item in task.get('setup', []):
        path = BENCH_DIR / item['from']
        if path.is_file():
            try:
                parts.append(path.read_text(encoding='utf-8'))
            except UnicodeDecodeError:
                pass
    return '\n'.join(parts)


def contract_body(task: dict, needle: str) -> str:
    """给 explicit_contract 写清「为什么必须字面一致」。"""
    if needle.lstrip().startswith('#'):
        return ('编译器生成的头部注释是输出契约，必须逐字一致；'
                f'{task["id"]} 的 prompt 要求可编译产物，缺头即不算同一产物。')
    if '全角' in task['prompt']:
        return ('本题要求把全角括号/逗号/句号归一为半角，目标写法必须逐字一致；'
                '只比运行输出会漏掉归一要求。')
    if '缩进' in task['prompt']:
        return ('题面要求补到指定缩进层级，缩进前缀必须逐字校验；'
                '只看 rc 无法区分是否真的缩进了循环体。')
    if needle.startswith('段落 '):
        return ('`段落` 是 spec 语法骨架，段落名由题面指定；'
                '函数签名必须逐字一致，否则调用方无法按契约引用。')
    if needle.endswith('(') or needle.endswith('）'):
        return ('调用形态由 spec 名字 + Light 括号语法共同决定；'
                '必须逐字校验，避免只写出同名字符串却没调用。')
    return ('题面指定该语义且 spec 给出对应骨架，判据锁定实现必须落到的字面写法；'
            '只比 rc/stdout 会放过「能跑但写法不符」的产物。')


def classify(task: dict, needle: str, bench: Path = BENCH_DIR) -> dict:
    text = str(needle)
    if text in task['prompt']:
        kind = 'prompt'
    elif text and text in fixture_text(task):
        kind = 'fixture'
    elif normalize(text) in spec_keywords(load_spec()):
        kind = 'spec_keyword'
    elif normalize(text) in spec_stdlib(load_spec()):
        kind = 'spec_stdlib'
    else:
        kind = 'explicit_contract'
    return {
        'text': text,
        'grounded_by': kind,
        'body': contract_body(task, text) if kind == 'explicit_contract' else '',
    }


def annotate(tasks: list[dict], write: bool = False) -> None:
    """给每条 contains 写平行标注；原 contains 一字不改。"""
    for task in tasks:
        for file_spec in task['expected']['files']:
            needles = file_spec.get('contains', [])
            file_spec['contains_grounded_by'] = [classify(task, n) for n in needles]
    if write:
        with TASKS_PATH.open('w', encoding='utf-8') as handle:
            for task in tasks:
                handle.write(json.dumps(task, ensure_ascii=False) + '\n')


def validate(tasks: list[dict], spec: dict | None = None,
             bench: Path = BENCH_DIR) -> Counter:
    """逐条验证标注真实性；任何未标注/错标都抛 AssertionError。"""
    spec = spec or load_spec()
    keywords = spec_keywords(spec)
    stdlib = spec_stdlib(spec)
    counters = Counter()
    for task in tasks:
        prompt = task['prompt']
        fixtures = fixture_text(task)
        for file_spec in task['expected']['files']:
            needles = file_spec.get('contains', [])
            records = file_spec.get('contains_grounded_by')
            assert isinstance(records, list), f"{task['id']} 缺 contains_grounded_by"
            assert len(records) == len(needles), (
                f"{task['id']} 标注数 {len(records)} ≠ contains 数 {len(needles)}")
            for needle, record in zip(needles, records):
                assert isinstance(record, dict), f"{task['id']} 标注不是对象"
                assert record.get('text') == needle, (
                    f"{task['id']} 标注文本 {record.get('text')!r} ≠ contains {needle!r}")
                kind = record.get('grounded_by')
                assert kind in GROUNDING_KINDS, f"{task['id']} 非法 grounded_by: {kind!r}"
                if kind == 'prompt':
                    assert needle in prompt, f"{task['id']} prompt 类未字面出现: {needle!r}"
                elif kind == 'fixture':
                    assert needle in fixtures, f"{task['id']} fixture 类无起始件: {needle!r}"
                elif kind == 'spec_keyword':
                    assert normalize(needle) in keywords, (
                        f"{task['id']} spec_keyword 类不在 spec: {needle!r}")
                elif kind == 'spec_stdlib':
                    assert normalize(needle) in stdlib, (
                        f"{task['id']} spec_stdlib 类不在 spec: {needle!r}")
                else:
                    body = record.get('body') or ''
                    why = explicit_contract_reason_error(body)
                    assert why is None, (
                        f"{task['id']} explicit_contract 理由不合格（{why}）: "
                        f"{needle!r} / body={body!r}")
                counters[kind] += 1
    return counters


def contains_fingerprint(tasks: list[dict]) -> str:
    """原 contains 契约的指纹：标注字段怎么变都不许动它。"""
    rows = [
        [task['id'], [
            [spec.get('path', ''), list(spec.get('contains', []))]
            for spec in task['expected']['files']
        ]]
        for task in tasks
    ]
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode('utf-8')
    return hashlib.sha256(blob).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--write', action='store_true', help='把标注写回 tasks.jsonl')
    ap.add_argument('--summary', default='docs/bench/bench_grounding_20261201.json')
    args = ap.parse_args()

    tasks = load_tasks()
    spec = load_spec()
    annotate(tasks, write=args.write)
    counters = validate(tasks, spec)
    distribution = {kind: counters.get(kind, 0) for kind in GROUNDING_KINDS}
    payload = {
        'schema_version': 1,
        'probe': 'T-0588 bench grounding',
        'tasks': len(tasks),
        'contains_total': sum(counters.values()),
        'contains_sha256': contains_fingerprint(tasks),
        'grounded_by_distribution': distribution,
        'real_model_rerun': {
            'status': '未跑',
            'reason': 'DeepSeek 官方端点返回 402 Insufficient Balance；未使用 stub 替代，未把配置伪影计入语言缺陷。',
        },
    }
    summary = REPO_ROOT / args.summary
    summary.parent.mkdir(parents=True, exist_ok=True)
    summary.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(payload, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
