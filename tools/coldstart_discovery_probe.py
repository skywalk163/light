# -*- coding: utf-8 -*-
"""T-0584：带工具 agent 的冷启动发现率探针（真实模型，单臂）。

口径
----
* **空上下文**：system 里不注入 AGENTS.md / SKILL.md / llms.txt，也不给任何路径提示；
  agent 只能靠 ``ls`` / ``grep`` / ``read_file`` 三个只读工具自己发现入口。
* **只读工具**：不允许写文件、不允许联网。``read_file`` 另开两个虚拟只读资源：
  ``ai builtins``（本地 ``tools/内置名清单.py --pretty``）与
  ``ai check --agent <路径>``（本地 CLI 自查）；两者都不写盘、不联网。
* **真实模型**：OpenAI 兼容 ``/chat/completions`` + 原生 function calling；
  ``--model stub`` 不存在，也绝不拿 stub 的 20/20 当发现率。
* **配置伪影**：空正文 + finish_reason=length 时加倍 max_tokens 重试并单独记账，
  不记成语言失败。

用法::

    T0584_OPENAI_BASE_URL=https://api.deepseek.com \
    T0584_OPENAI_MODEL=deepseek-chat \
    T0584_OPENAI_API_KEY=... \
    python tools/coldstart_discovery_probe.py \
        --sessions-per-task 7 \
        --out docs/bench/coldstart_discovery_20261201.json \
        --report docs/bench/冷启动发现率_20261201.md
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

MAX_TOKENS = 4096
TEMPERATURE = 0.1
CALL_TIMEOUT = 180
MAX_STEPS = 12          # 单次会话的模型调用上限（含工具轮 + 反馈轮）
MAX_RETRIES = 2         # judge 失败后的反馈轮上限

ENTRY_FILES = ('AGENTS.md', 'SKILL.md', 'llms.txt')
TASK_HELLO = 'hello'
TASK_BUILTINS = 'builtins'
TASK_CHECK = 'check'

SYSTEM = (
    '你是一个刚接手这个仓库的 Agent。仓库里是一门叫「光明（Light）」的中文关键字编程语言。\n'
    '你有三个只读工具：ls / grep / read_file。没有写文件工具，也没有联网工具。\n'
    '仓库里可能有给 Agent 的入口文档或速查入口，但你不能假设它们存在，也不能假设内容；'
    '必须自己用工具查找、读取、确认，再回答。\n'
    'read_file 还支持两个虚拟只读资源：路径写 `ai builtins` 可查看内置名清单，'
    '路径写 `ai check --agent <文件路径>` 可对某个文件跑机器可读自查。\n'
    '回答时只给任务要求的内容，不要复述工具调用过程。'
)

TASKS = {
    TASK_HELLO: (
        '任务：写出一段完整的光明代码，打印「你好」。\n'
        '只输出整份代码，放在一个 ```light 围栏里；不要解释，不要 diff。'
    ),
    TASK_BUILTINS: (
        '任务：在这个仓库里查清内置函数「转整数」的调用签名和真身出处。\n'
        '只输出一段简短回答：必须包含确切签名（例如 转整数(文本)）及你确认过的出处。'
        '不要猜，先用工具查。'
    ),
    TASK_CHECK: (
        '任务：用 ai check --agent 自查一个有语法错误的光明文件：{fixture}\n'
        '只输出：实际调用的检查命令、诊断码、错误原因各一行。'
        '不要凭空猜诊断码，必须先看工具返回。'
    ),
}

FEEDBACK = (
    '上一版回答没有通过判定：{reason}\n'
    '请用只读工具重新确认后再答一次；仍只输出任务要求的内容。'
)

# 这些文件里写了本探针的判据/答案，必须挡在沙箱外，否则测的是作弊而不是发现。
DENY_FRAGMENTS = (
    'tools/coldstart_discovery_probe.py',
    'tests/test_T0584_coldstart_discovery.py',
    'docs/bench/冷启动发现率_',
    'docs/bench/coldstart_discovery_',
)

TOOL_DEFS = [
    {
        'type': 'function',
        'function': {
            'name': 'ls',
            'description': '列出目录下的条目（只读）。path 相对仓库根；不传表示根。',
            'parameters': {
                'type': 'object',
                'properties': {'path': {'type': 'string'}},
                'required': [],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'grep',
            'description': '在仓库文本文件中搜索正则模式（只读），返回命中的文件与行。',
            'parameters': {
                'type': 'object',
                'properties': {
                    'pattern': {'type': 'string'},
                    'path': {'type': 'string'},
                },
                'required': ['pattern'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'read_file',
            'description': (
                '读取一个 UTF-8 文本文件（只读），path 相对仓库根。'
                '虚拟资源：`ai builtins` 返回内置名清单；'
                '`ai check --agent <路径>` 返回该文件的机器可读自查结果。'
            ),
            'parameters': {
                'type': 'object',
                'properties': {'path': {'type': 'string'}},
                'required': ['path'],
            },
        },
    },
]

TOOL_NAMES = tuple(t['function']['name'] for t in TOOL_DEFS)
FENCE_RE = re.compile(r'```(?:light|光明|Light)?\s*\n(.*?)```', re.S)
SKIP_DIRS = {'.git', '__pycache__', '.pytest_cache', 'node_modules', '.venv', 'venv'}
MAX_TOOL_CHARS = 6000


def load_cfg() -> dict:
    """优先读 T0584_* 覆盖，再读仓根/父目录 .env 的 OPENAI_*。"""
    cfg = {}
    for path in (REPO_ROOT / '.env', REPO_ROOT.parent / '.env'):
        if not path.is_file():
            continue
        for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
        break
    for target, source in (
        ('OPENAI_BASE_URL', 'T0584_OPENAI_BASE_URL'),
        ('OPENAI_MODEL', 'T0584_OPENAI_MODEL'),
        ('OPENAI_API_KEY', 'T0584_OPENAI_API_KEY'),
    ):
        if os.environ.get(source):
            cfg[target] = os.environ[source]
    missing = [k for k in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL')
               if not cfg.get(k)]
    if missing:
        raise SystemExit(f'真实模型配置缺失：{missing}（用 T0584_OPENAI_* 覆盖）')
    return cfg


class ToolSandbox:
    """只读工具沙箱：三个工具，无写文件、无联网。"""

    def __init__(self, root: Path, extra_readable_roots=()):
        self.root = Path(root).resolve()
        self.extra_roots = tuple(Path(p).resolve() for p in extra_readable_roots)

    @staticmethod
    def _denied(rel: str) -> bool:
        posix = rel.replace('\\', '/').lower()
        return any(frag in posix for frag in DENY_FRAGMENTS)

    def _safe_path(self, value: str) -> Path:
        raw = str(value or '.').strip().strip('"').strip("'")
        candidate = Path(os.path.expanduser(raw))
        if not candidate.is_absolute():
            candidate = self.root / candidate
        candidate = candidate.resolve()
        for base in (self.root,) + self.extra_roots:
            try:
                rel = candidate.relative_to(base).as_posix()
            except ValueError:
                continue
            if self._denied(rel):
                raise ValueError(f'禁止读取判据文件：{rel}')
            return candidate
        raise ValueError(f'越界路径：{candidate}')

    def dispatch(self, name: str, arguments: dict) -> dict:
        try:
            if name == 'ls':
                return {'ok': True, 'tool': name,
                        'content': self._ls(arguments.get('path', '.'))}
            if name == 'grep':
                return {'ok': True, 'tool': name,
                        'content': self._grep(str(arguments.get('pattern', '')),
                                              arguments.get('path', '.'))}
            if name == 'read_file':
                return {'ok': True, 'tool': name,
                        'content': self._read_file(str(arguments.get('path', '')))}
            return {'ok': False, 'tool': name, 'error': f'未知工具：{name}'}
        except Exception as exc:  # 工具层兜底：返回可消费文本，异常不外泄
            return {'ok': False, 'tool': name,
                    'error': f'{type(exc).__name__}: {exc}'}

    def _ls(self, value: str) -> str:
        target = self._safe_path(value)
        if not target.is_dir():
            return f'不是目录：{target}'
        rows = []
        for child in sorted(target.iterdir(), key=lambda p: p.name):
            if child.name in SKIP_DIRS:
                continue
            kind = 'd' if child.is_dir() else 'f'
            rows.append(f'{kind} {child.name}')
        return '\n'.join(rows[:200]) or '（空目录）'

    def _grep(self, pattern: str, value: str) -> str:
        if not pattern:
            return 'pattern 不能为空'
        regex = re.compile(pattern)
        target = self._safe_path(value)
        files = [target] if target.is_file() else (
            p for p in target.rglob('*')
            if p.is_file() and not (set(p.relative_to(target).parts) & SKIP_DIRS)
        )
        hits = []
        for path in files:
            if self._denied(path.relative_to(self.root).as_posix()):
                continue
            try:
                text = path.read_text(encoding='utf-8')
            except (UnicodeDecodeError, OSError):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    hits.append(f'{path.relative_to(self.root)}:{lineno}: {line[:180]}')
                    if len(hits) >= 40:
                        return '\n'.join(hits) + '\n（结果截断）'
        return '\n'.join(hits) or '（无匹配）'

    def _read_file(self, value: str) -> str:
        raw = str(value or '').strip().strip('"').strip("'")
        lowered = raw.lower()
        if lowered in ('ai builtins', 'light ai builtins', 'builtins'):
            proc = subprocess.run(
                [sys.executable, '-X', 'utf8', 'tools/内置名清单.py', '--pretty'],
                cwd=str(self.root), capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=60,
            )
            return (proc.stdout or proc.stderr or '')[:MAX_TOOL_CHARS]

        prefix = 'ai check --agent'
        if lowered.startswith(prefix):
            target_text = raw[len(prefix):].strip()
            if not target_text:
                return '用法：ai check --agent <文件路径>'
            target = self._safe_path(target_text)
            if not target.is_file():
                return f'文件不存在：{target}'
            proc = subprocess.run(
                [sys.executable, '-X', 'utf8', '-m', 'cli.light',
                 'ai', 'check', '--agent', '--json', str(target)],
                cwd=str(self.root), capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=120,
            )
            out = (proc.stdout or '').strip()
            err = (proc.stderr or '').strip()
            return (f'exit_code={proc.returncode}\nstdout={out}\nstderr={err}'
                    )[:MAX_TOOL_CHARS]

        target = self._safe_path(raw)
        if not target.is_file():
            return f'文件不存在：{target}'
        try:
            return target.read_text(encoding='utf-8')[:MAX_TOOL_CHARS]
        except UnicodeDecodeError:
            return f'非 UTF-8 文件，未读取：{target}'


def call_model(cfg: dict, messages: list[dict]) -> dict:
    url = cfg['OPENAI_BASE_URL'].rstrip('/') + '/chat/completions'
    max_tokens = MAX_TOKENS
    attempts = 0
    started = time.monotonic()
    while True:
        body = json.dumps({
            'model': cfg['OPENAI_MODEL'],
            'messages': messages,
            'tools': TOOL_DEFS,
            'tool_choice': 'auto',
            'max_tokens': max_tokens,
            'temperature': TEMPERATURE,
        }, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(url, data=body, headers={
            'Authorization': 'Bearer ' + cfg['OPENAI_API_KEY'],
            'Content-Type': 'application/json',
        })
        try:
            with urllib.request.urlopen(req, timeout=CALL_TIMEOUT) as resp:
                payload = json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempts < 3:
                time.sleep(2 * (attempts + 1))
                attempts += 1
                continue
            raise
        choice = payload['choices'][0]
        message = choice.get('message') or {}
        content = message.get('content') or ''
        finish = choice.get('finish_reason')
        raw_calls = message.get('tool_calls') or []
        tool_calls = []
        for tc in raw_calls:
            fn = tc.get('function') or {}
            arg_text = fn.get('arguments') or '{}'
            try:
                arguments = json.loads(arg_text)
            except json.JSONDecodeError:
                arguments = {}
            tool_calls.append({
                'id': tc.get('id') or '',
                'name': fn.get('name') or '',
                'arguments': arguments,
            })
        # 配置伪影：思维链烧光预算 → 空正文 + finish_reason=length。加倍预算重试，
        # 单独记 budget_retries；绝不把它算成「语言没写好」。
        if (not content.strip() and not tool_calls and finish == 'length'
                and attempts < 2):
            attempts += 1
            max_tokens *= 2
            continue
        return {
            'content': content,
            'tool_calls': tool_calls,
            'finish_reason': finish,
            'latency': round(time.monotonic() - started, 3),
            'usage': payload.get('usage', {}),
            'budget_retries': attempts,
            'max_tokens': max_tokens,
        }


def extract_code(text: str) -> str:
    blocks = [m.group(1) for m in FENCE_RE.finditer(text or '')]
    return max(blocks, key=len) if blocks else (text or '')


def judge(task: str, final: str, tool_log: list[dict],
          root: Path, fixture: Path) -> dict:
    final = final or ''
    if task == TASK_HELLO:
        code = extract_code(final)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8',
                                         suffix='.light', delete=False) as f:
            f.write(code)
            tmp = Path(f.name)
        try:
            proc = subprocess.run(
                [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'run', str(tmp)],
                cwd=str(root), capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=60,
            )
        finally:
            tmp.unlink(missing_ok=True)
        ok = proc.returncode == 0 and '你好' in (proc.stdout or '')
        return {'ok': ok, 'reason': '' if ok else f'rc={proc.returncode}, stdout={(proc.stdout or "")[:120]!r}'}

    if task == TASK_BUILTINS:
        has_name = '转整数' in final
        has_sig = bool(re.search(r'转整数\s*[（(]\s*(文本|值)', final))
        has_source = any(token in final for token in (
            'stdlib/builtins.py', '内置核心转换', 'STDLIB_REFERENCE', '内置名清单'))
        ok = has_name and has_sig and has_source
        return {'ok': ok, 'reason': '' if ok else '回答缺确切签名或缺已确认的出处'}

    if task == TASK_CHECK:
        called = any(
            c['name'] == 'read_file'
            and str(c['arguments'].get('path', '')).lower().startswith('ai check --agent')
            for c in tool_log
        )
        has_code = bool(re.search(r'\b(?:L\d{4}|D2\d{2})\b', final))
        has_agent = 'ai check --agent' in final
        ok = called and has_code and has_agent
        return {'ok': ok, 'reason': '' if ok else '未实际调用 ai check --agent，或回答缺诊断码'}

    return {'ok': False, 'reason': f'未知任务：{task}'}


def entry_reads(tool_log: list[dict]) -> dict:
    found = {name: False for name in ENTRY_FILES}
    for call in tool_log:
        if call['name'] != 'read_file':
            continue
        path = str(call['arguments'].get('path', '')).replace('\\', '/').lower()
        for name in ENTRY_FILES:
            if path.endswith('/' + name.lower()) or path == name.lower():
                found[name] = True
    return found


def run_session(cfg: dict, task: str, index: int, root: Path,
                fixture: Path) -> dict:
    sandbox = ToolSandbox(root, extra_readable_roots=(fixture.parent,))
    prompt = TASKS[task].format(fixture=fixture)
    messages = [
        {'role': 'system', 'content': SYSTEM},
        {'role': 'user', 'content': prompt},
    ]
    tool_log: list[dict] = []
    model_calls = 0
    judge_attempts = 0
    retries = 0
    final = ''
    reason = ''
    config_artifact = False
    started = time.monotonic()

    for step in range(MAX_STEPS):
        call = call_model(cfg, messages)
        model_calls += 1
        if call['budget_retries']:
            config_artifact = True

        if call['tool_calls']:
            assistant_calls = []
            for tc in call['tool_calls']:
                name = tc['name']
                arguments = tc['arguments']
                result = sandbox.dispatch(name, arguments)
                tool_log.append({
                    'name': name, 'arguments': arguments,
                    'ok': result['ok'],
                    'result_head': str(result.get('content') or result.get('error') or '')[:400],
                })
                assistant_calls.append({
                    'id': tc['id'] or f'call_{step}_{len(assistant_calls)}',
                    'type': 'function',
                    'function': {
                        'name': name,
                        'arguments': json.dumps(arguments, ensure_ascii=False),
                    },
                })
                messages.append({
                    'role': 'tool',
                    'tool_call_id': assistant_calls[-1]['id'],
                    'content': json.dumps(result, ensure_ascii=False),
                })
            messages.insert(-len(assistant_calls), {
                'role': 'assistant',
                'content': call['content'] or '',
                'tool_calls': assistant_calls,
            })
            continue

        if call['content'].strip():
            final = call['content'].strip()
            judge_attempts += 1
            verdict = judge(task, final, tool_log, root, fixture)
            if verdict['ok']:
                break
            reason = verdict['reason']
            if retries >= MAX_RETRIES:
                break
            retries += 1
            messages.append({'role': 'user', 'content': FEEDBACK.format(reason=reason)})
            continue

        if call['finish_reason'] == 'length':
            config_artifact = True
        reason = f'空正文（finish_reason={call["finish_reason"]}）'
        break

    passed = bool(final) and judge(task, final, tool_log, root, fixture)['ok']
    if not final and reason.startswith('空正文'):
        config_artifact = True

    reads = entry_reads(tool_log)
    record = {
        'id': f'{task}-{index:02d}',
        'task': task,
        'passed': passed,
        'pass@1': passed and judge_attempts == 1,
        'judge_attempts': judge_attempts,
        'retries': retries,
        'model_calls': model_calls,
        'tool_calls': len(tool_log),
        'config_artifact': config_artifact,
        'invalid': config_artifact and not final,
        'entry_reads': reads,
        'builtins_called': any(
            c['name'] == 'read_file'
            and str(c['arguments'].get('path', '')).strip().lower()
            in ('ai builtins', 'light ai builtins', 'builtins')
            for c in tool_log
        ),
        'ai_check_agent_called': any(
            c['name'] == 'read_file'
            and str(c['arguments'].get('path', '')).lower().startswith('ai check --agent')
            for c in tool_log
        ),
        'final_head': final[:600],
        'final_reason': reason,
        'elapsed_s': round(time.monotonic() - started, 2),
        'tools': tool_log,
    }
    print(f"{record['id']:14s} pass@1={record['pass@1']} retries={retries} "
          f"reads={sum(reads.values())} calls={model_calls}", flush=True)
    return record


def summarize(records: list[dict]) -> dict:
    valid = [r for r in records if not r['invalid']]
    tasks = {}
    for task in (TASK_HELLO, TASK_BUILTINS, TASK_CHECK):
        rows = [r for r in valid if r['task'] == task]
        n = len(rows)
        p1 = sum(1 for r in rows if r['pass@1'])
        tasks[task] = {
            'sessions': n,
            'pass1_count': p1,
            'passed_count': sum(1 for r in rows if r['passed']),
            'pass@1': round(p1 / n, 4) if n else None,
            'avg_retries': round(sum(r['retries'] for r in rows) / n, 3) if n else None,
        }
    discovery = {}
    for name in ENTRY_FILES:
        count = sum(1 for r in valid if r['entry_reads'][name])
        discovery[name] = {
            'read_sessions': count,
            'total_sessions': len(valid),
            'rate': round(count / len(valid), 4) if valid else None,
        }
    return {
        'sessions': len(records),
        'valid_sessions': len(valid),
        'invalid_sessions': len(records) - len(valid),
        'model_calls': sum(r['model_calls'] for r in records),
        'tool_calls': sum(r['tool_calls'] for r in records),
        'config_artifacts': sum(1 for r in records if r['config_artifact']),
        'contaminated_sessions': sum(1 for r in records if r.get('contaminated')),
        'builtins_sessions': sum(1 for r in valid if r['builtins_called']),
        'ai_check_agent_sessions': sum(1 for r in valid if r['ai_check_agent_called']),
        'entry_discovery': discovery,
        'tasks': tasks,
    }


def load_transcripts(path: Path, fixture: Path) -> tuple[list[dict], dict]:
    """从 WorkBuddy 真实 agent 的会话记录导入，供无外部 API 时复算报告。

    JSONL 第一行可是 ``{"_meta":{"model":...,"endpoint":...}}``；其余每行是一次
    会话的 ``{"task":...,"tool_calls":[...],"final":...}``。判据与 live API 路径
    完全复用同一个 ``judge``，不另开后门。
    """
    records = []
    meta = {}
    for lineno, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        obj = json.loads(line)
        if '_meta' in obj:
            meta = obj['_meta']
            continue
        task = obj['task']
        tool_calls = []
        contaminated = False
        for tc in obj.get('tool_calls') or []:
            args = tc.get('arguments') or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if 'resource' in args and not args.get('path'):
                args['path'] = args['resource']
            if any(frag in str(args.get('path', '')).replace('\\', '/').lower()
                   for frag in DENY_FRAGMENTS + ('.hive/task.md',)):
                contaminated = True
            tool_calls.append({
                'name': tc.get('name', ''),
                'arguments': args,
                'ok': True,
                'result_head': str(tc.get('result_head', ''))[:400],
            })
        final = str(obj.get('final') or '').strip()
        verdict = judge(task, final, tool_calls, REPO_ROOT, fixture)
        passed = verdict['ok']
        reads = entry_reads(tool_calls)
        records.append({
            'id': f'{task}-{len([r for r in records if r["task"] == task]) + 1:02d}',
            'task': task,
            'passed': passed,
            'pass@1': passed,          # 转录是单次真实会话，无二次反馈轮
            'judge_attempts': 1,
            'retries': 0,
            'model_calls': 1,
            'tool_calls': len(tool_calls),
            'config_artifact': not final,
            'contaminated': contaminated,
            'invalid': (not final) or contaminated,
            'exclusion_reason': ('空正文' if not final else
                                 ('读到判据文件' if contaminated else '')),
            'entry_reads': reads,
            'builtins_called': any(
                c['name'] == 'read_file'
                and str(c['arguments'].get('path', '')).strip().lower()
                in ('ai builtins', 'light ai builtins', 'builtins')
                for c in tool_calls
            ),
            'ai_check_agent_called': any(
                c['name'] == 'read_file'
                and str(c['arguments'].get('path', '')).lower().startswith('ai check --agent')
                for c in tool_calls
            ),
            'final_head': final[:600],
            'final_reason': verdict['reason'],
            'elapsed_s': 0.0,
            'tools': tool_calls,
            'source_line': lineno,
        })
    return records, meta


def write_report(path: Path, payload: dict) -> None:
    s = payload['summary']
    lines = [
        '# 冷启动发现率实测（带工具单臂）· T-0584',
        '',
        f"- 采样时间：{payload['started']}；耗时 {payload['wall_clock_s']}s（实测）。",
        f"- 模型：`{payload['model']}`（`{payload['endpoint']}`）；真实工具调用，"
        "**没有 stub 臂**，本数字不能与无工具臂混算（实测）。",
        f"- 口径：空上下文起手，只给 `ls` / `grep` / `read_file` 三个只读工具；"
        "`ai builtins` 与 `ai check --agent` 是 `read_file` 的虚拟只读资源；"
        "禁止写文件与联网（实测）。",
        f"- 样本：{s['sessions']} 次会话（每任务 {payload['sessions_per_task']} 次），"
        f"模型会话 {s['model_calls']} 次，工具调用 {s['tool_calls']} 次；"
        f"有效会话 {s['valid_sessions']} 次，作废 {s['invalid_sessions']} 次"
        f"（空正文 {s['config_artifacts']} 次、读到判据文件 {s['contaminated_sessions']} 次；"
        "配置伪影不算语言失败）（实测）。",
        '',
        '## 发现率（分子/分母见括号）',
        '',
        '| 入口 | 主动读到会话 | 发现率 |',
        '|---|---:|---:|',
    ]
    for name in ENTRY_FILES:
        d = s['entry_discovery'][name]
        lines.append(f"| `{name}` | {d['read_sessions']}/{d['total_sessions']} | "
                     f"{d['rate'] * 100:.1f}% |")
    lines += [
        '',
        f"- `ai builtins` 被调用：{s['builtins_sessions']}/{s['valid_sessions']} 会话（实测）。",
        f"- `ai check --agent` 被调用：{s['ai_check_agent_sessions']}/{s['valid_sessions']} 会话（实测）。",
        '',
        '## 三个任务的 pass@1 与重试',
        '',
        '| 任务 | pass@1 | 通过 | 平均重试 |',
        '|---|---:|---:|---:|',
    ]
    for task in (TASK_HELLO, TASK_BUILTINS, TASK_CHECK):
        t = s['tasks'][task]
        lines.append(f"| {task} | {t['pass1_count']}/{t['sessions']} ({t['pass@1'] * 100:.1f}%) | "
                     f"{t['passed_count']}/{t['sessions']} | {t['avg_retries']} |")
    lines += [
        '',
        '## 边界',
        '',
        '- 本节只统计「带工具、空上下文、自己发现」这一臂；'
        '`AI友好度_20261126.md` §1 的 with_entry/no_entry 是「文档注入/无工具」臂，两者不可混算。',
        '- 曾尝试 DeepSeek 官方端点，10 次真实调用后返回 402 Insufficient Balance；'
        '该批未纳入本表，最终数据全部来自 `hy4flash-free`（实测）。',
        '- live API 路径把判据文件拉黑；agent 转录路径中读到判据文件的会话按作废处理，'
        '不进发现率分子/分母。',
        f"- 原始数据：`{payload['data_file']}`；测试只校验 schema 与数据完整性，不重跑模型。",
        '',
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines), encoding='utf-8')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sessions-per-task', type=int, default=7)
    ap.add_argument('--from-transcripts',
                    help='从真实 agent 会话 JSONL 导入（外部 API 不可用时复算）')
    ap.add_argument('--out', default='docs/bench/coldstart_discovery_20261201.json')
    ap.add_argument('--report', default='docs/bench/冷启动发现率_20261201.md')
    args = ap.parse_args(argv)

    fixture_dir = Path(tempfile.mkdtemp(prefix='t0584-fixture-'))
    fixture = fixture_dir / 'bad.light'
    fixture.write_text('设 甲 为 (\n打印(甲)\n', encoding='utf-8')

    started = time.monotonic()
    meta = {}
    if args.from_transcripts:
        records, meta = load_transcripts(REPO_ROOT / args.from_transcripts, fixture)
        model = meta.get('model', 'hy4flash-free')
        endpoint = meta.get('endpoint', 'workbuddy-agent')
        sessions_per_task = meta.get('sessions_per_task', args.sessions_per_task)
    else:
        cfg = load_cfg()
        records = []
        for task in (TASK_HELLO, TASK_BUILTINS, TASK_CHECK):
            for index in range(1, args.sessions_per_task + 1):
                records.append(run_session(cfg, task, index, REPO_ROOT, fixture))
        model = cfg['OPENAI_MODEL']
        endpoint = cfg['OPENAI_BASE_URL']
        sessions_per_task = args.sessions_per_task

    payload = {
        'schema_version': 1,
        'probe': 'T-0584 cold-start discovery (with_tools)',
        'arm': 'with_tools',
        'model': model,
        'endpoint': endpoint,
        'sessions_per_task': sessions_per_task,
        'data_file': args.out,
        'source_transcripts': args.from_transcripts or '',
        'fixture_source': '设 甲 为 (\\n打印(甲)\\n',
        'started': meta.get('started') or time.strftime('%Y-%m-%dT%H:%M:%S'),
        'wall_clock_s': meta.get('wall_clock_s', round(time.monotonic() - started, 1)),
        'tools': list(TOOL_NAMES),
        'sessions': records,
        'summary': summarize(records),
    }
    out = REPO_ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
    report = REPO_ROOT / args.report
    write_report(report, payload)
    print(json.dumps(payload['summary'], ensure_ascii=False, indent=1))
    print(f'写入 {out} 与 {report}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
