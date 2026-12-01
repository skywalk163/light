# -*- coding: utf-8 -*-
"""
Light Agent Benchmark —— 面向 AI 编程能力的可离线判定集。

一张卡回答一个问题：给同一个 Agent 同一句 prompt，它一次能不能写对？
本脚本只提供**判定骨架**，不接任何真实模型：

  * ``--model stub``（默认）用 ``stub_answers/`` 里记录好的补丁文件重放，
    在临时工作区跑 ``light check`` / ``light run`` / ``light compile``，
    只用「进程返回码 + 文件内容断言」判对错，不调模型、不联网、不用 LLM 打分。
  * ``--model <OpenAI 兼容模型名>``（T-0588 补跑）走标准库 ``urllib`` 调
    ``OPENAI_BASE_URL`` / ``OPENAI_API_KEY``，让真实模型按同一套判据答题；
    仍**不用 LLM 打分**，判定完全复用 stub 路径的 ``judge_output``。

用法::

    python benchmarks/light_agent/run_benchmarks_agent.py --model stub
    python benchmarks/light_agent/run_benchmarks_agent.py --model stub --json
    python benchmarks/light_agent/run_benchmarks_agent.py --model stub --task LA-006

判据口径见 ``docs/LightAgentBench说明.md``。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_BENCH_DIR = HERE
DEFAULT_REPO_ROOT = HERE.parents[1]
DEFAULT_TIMEOUT = 30.0

CATEGORIES = ("新建", "修改", "修复", "重构")
DIFFICULTIES = ("L1", "L2", "L3")
KINDS = ("可运行", "可编译", "可检查")
# error_class 回答的是「Agent 到底为什么会错」，与 category（题目形态）正交：
#   新建   —— 从零写一个能跑的程序，题面不给骨架
#   pyism  —— 题面用 Python 词汇诱导（函数/for/range/len/sum/str/%//…），落到光明要换写法
#   alias  —— 同一语义的别名/双字体诱惑（遍历 … 从 … 到、输出、若…则、重复 N 次、全角符号）
#   stdlib —— 必须用对 stdlib 函数名（读取文件/写入文件/转整数/解析JSON/排序列表…）
ERROR_CLASSES = ("新建", "pyism", "alias", "stdlib")
REQUIRED_TASK_KEYS = ("id", "prompt", "entry", "paths", "expected", "difficulty",
                      "category", "error_class")
REQUIRED_EXPECTED_KEYS = ("kind", "cmd", "files")

# 语言侧诊断码（T-0318 起的 `light ai check --json` 契约）：L0000 为占位码，
# L1xxx–L5xxx 由诊断码注册表（B 线）后续补齐。这里只认形状，不认具体值。
DIAG_CODE_RE = re.compile(r"\bL\d{4}\b")

# 判定失败时给「骨架自己」的错误码，便于把 benchmark 故障和语言报错分开看。
E_FIXTURE = "LA_E_FIXTURE"
E_MISSING_FILE = "LA_E_MISSING_FILE"
E_RC = "LA_E_RC"                 # 命令返回码不符合预期
E_STDOUT = "LA_E_STDOUT"         # 标准输出断言不成立
E_FILE_CONTAINS = "LA_E_FILE_CONTAINS"
E_FILE_NOT_CONTAINS = "LA_E_FILE_NOT_CONTAINS"
E_FILE_EQUALS = "LA_E_FILE_EQUALS"
E_TIMEOUT = "LA_E_TIMEOUT"
E_CMD = "LA_E_CMD"               # 命令起不来（解释器/路径问题）


class TaskError(Exception):
    """判定过程中可以确定归因的失败（不吞 traceback）。"""

    def __init__(self, stage: str, code: str, detail: str):
        super().__init__(detail)
        self.stage = stage
        self.code = code
        self.detail = detail


# ── 读任务 ────────────────────────────────────────────────────────────────


def load_tasks(bench_dir: Path) -> list[dict]:
    """读 tasks.jsonl：逐行 json.loads，坏行直接报行号，不跳过。"""
    path = bench_dir / "tasks.jsonl"
    tasks: list[dict] = []
    with path.open("r", encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                task = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"tasks.jsonl 第 {lineno} 行不是合法 JSON: {exc}") from exc
            tasks.append(task)
    return tasks


def validate_task(task: dict, index: int) -> None:
    """字段齐全性自检：缺字段就直接失败，不让骨架带着半张卡跑。"""
    where = f"第 {index + 1} 条任务（{task.get('id') or '无 id'}）"
    for key in REQUIRED_TASK_KEYS:
        if key not in task:
            raise ValueError(f"{where} 缺字段 {key}")
    expected = task["expected"]
    for key in REQUIRED_EXPECTED_KEYS:
        if key not in expected:
            raise ValueError(f"{where} 的 expected 缺字段 {key}")
    if task["category"] not in CATEGORIES:
        raise ValueError(f"{where} category 非法: {task['category']}")
    if task["error_class"] not in ERROR_CLASSES:
        raise ValueError(f"{where} error_class 非法: {task['error_class']}")
    if task["difficulty"] not in DIFFICULTIES:
        raise ValueError(f"{where} difficulty 非法: {task['difficulty']}")
    if expected["kind"] not in KINDS:
        raise ValueError(f"{where} expected.kind 非法: {expected['kind']}")
    if task["entry"] not in task["paths"]:
        raise ValueError(f"{where} 的 entry 不在 paths 里")


# ── 工作区 ────────────────────────────────────────────────────────────────


def prepare_workspace(task: dict, bench_dir: Path, root: Path) -> tuple[Path, Path]:
    """按任务建一个干净工作区：铺 setup 里声明的 fixture。"""
    root.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix=f"{task['id']}-", dir=str(root)))
    for item in task.get("setup", []):
        src = bench_dir / item["from"]
        dst = workspace / item["to"]
        if not src.is_file():
            raise TaskError("setup", E_FIXTURE, f"fixture 不存在: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    return workspace, workspace


def apply_attempt(task: dict, attempt: dict, bench_dir: Path, workspace: Path) -> None:
    """把记录好的补丁文件铺进工作区（整文件快照，等价于 Agent 的产物）。"""
    files = attempt.get("files") or {}
    if not files:
        raise TaskError("setup", E_FIXTURE, "attempt 里没有任何 files")
    for rel_target, rel_source in files.items():
        src = bench_dir / rel_source
        if not src.is_file():
            raise TaskError("setup", E_FIXTURE, f"记录的补丁文件不存在: {src}")
        dst = workspace / rel_target
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)


# ── 跑命令 ────────────────────────────────────────────────────────────────


def build_env(repo_root: Path) -> dict:
    env = os.environ.copy()
    pythonpath = [str(repo_root), str(repo_root / "src")]
    existing = env.get("PYTHONPATH")
    if existing:
        pythonpath.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(pythonpath)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def build_argv(template: str, entry: str, workspace: Path, repo_root: Path) -> list[str]:
    """把任务卡里的可读命令翻成 argv。

    ``light``  → ``python -m cli.light``；``python`` → 当前解释器。
    ``{entry}`` / ``{stdlib}`` / ``{out}`` / ``{workspace}`` 都按**整 token**替换，
    所以路径里有空格也不会被拆开。
    """
    out_path = workspace / (Path(entry).stem + ".py")
    ctx = {
        "entry": entry,
        "stdlib": str(repo_root / "stdlib"),
        "out": str(out_path),
        "workspace": str(workspace),
    }
    argv = [token.format(**ctx) for token in template.split()]
    if not argv:
        raise TaskError("setup", E_CMD, "expected.cmd 为空")
    if argv[0] == "light":
        argv = [sys.executable, "-m", "cli.light"] + argv[1:]
    elif argv[0] == "python":
        argv[0] = sys.executable
    return argv


def run_command(
    template: str,
    entry: str,
    workspace: Path,
    repo_root: Path,
    timeout: float,
) -> subprocess.CompletedProcess:
    argv = build_argv(template, entry, workspace, repo_root)
    try:
        return subprocess.run(
            argv,
            cwd=str(workspace),
            env=build_env(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise TaskError("command", E_TIMEOUT, f"命令超时（{timeout:g}s）: {template}") from exc
    except OSError as exc:
        raise TaskError("command", E_CMD, f"命令起不来: {exc}") from exc


# ── 断言 ──────────────────────────────────────────────────────────────────


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def count_occurrences(haystack: str, needle: str) -> int:
    return haystack.count(needle)


def judge_output(task: dict, proc: subprocess.CompletedProcess, workspace: Path,
                 assert_stdout: str | None = None) -> dict:
    """返回 {stage, code, detail}：空字典表示通过。

    ``assert_stdout`` 用于「先 check/compile 再 run」的任务：check 自己会往 stdout
    打统计和类型检查噪音，行为断言只认后置命令的输出。
    """
    expected = task["expected"]
    want_rc = int(expected.get("rc", 0))

    stdout = (proc.stdout or "").replace("\r\n", "\n") if assert_stdout is None \
        else assert_stdout.replace("\r\n", "\n")
    stderr = (proc.stderr or "").replace("\r\n", "\n")

    if proc.returncode != want_rc:
        detail = (stderr or stdout).strip()
        return {
            "stage": "command",
            "code": "",  # 由 harvest_error_code 用语言自己的码补上
            "detail": f"返回码 {proc.returncode}，期望 {want_rc}: {detail[:400]}",
        }

    for spec in expected.get("files", []):
        path = workspace / spec["path"]
        if not path.is_file():
            return {
                "stage": "assert",
                "code": E_MISSING_FILE,
                "detail": f"期望产出的文件不存在: {spec['path']}",
            }
        text = read_text(path)
        if "equals" in spec:
            if text.strip() != spec["equals"].strip():
                return {
                    "stage": "assert",
                    "code": E_FILE_EQUALS,
                    "detail": f"{spec['path']} 内容与期望快照不一致",
                }
        for needle in spec.get("contains", []):
            if needle not in text:
                return {
                    "stage": "assert",
                    "code": E_FILE_CONTAINS,
                    "detail": f"{spec['path']} 缺少片段: {needle}",
                }
        for needle in spec.get("not_contains", []):
            if needle in text:
                return {
                    "stage": "assert",
                    "code": E_FILE_NOT_CONTAINS,
                    "detail": f"{spec['path']} 不应出现片段: {needle}",
                }

    for needle in expected.get("stdout_contains", []):
        if needle not in stdout:
            return {
                "stage": "assert",
                "code": E_STDOUT,
                "detail": f"标准输出缺少: {needle}",
            }
    for needle in expected.get("stdout_not_contains", []):
        if needle in stdout:
            return {
                "stage": "assert",
                "code": E_STDOUT,
                "detail": f"标准输出不应出现: {needle}",
            }
    for needle, wanted in (expected.get("stdout_count") or {}).items():
        actual = count_occurrences(stdout, needle)
        if actual != wanted:
            return {
                "stage": "assert",
                "code": E_STDOUT,
                "detail": f"标准输出「{needle}」出现 {actual} 次，期望 {wanted} 次",
            }
    if "stdout_equals" in expected:
        if stdout.strip() != expected["stdout_equals"].strip():
            return {
                "stage": "assert",
                "code": E_STDOUT,
                "detail": f"标准输出与期望不一致: {stdout.strip()[:200]!r}",
            }
    return {}


# ── 错误码 ────────────────────────────────────────────────────────────────


def harvest_error_code(task: dict, proc: subprocess.CompletedProcess, workspace: Path,
                       repo_root: Path, timeout: float) -> str:
    """失败时补一个**确定性**错误码：优先语言自己的诊断码，其次骨架码。

    走 ``light ai check --json`` 拿结构化诊断（rc=0/1/2，单条 JSON）；
    拿不到就退化成 ``LA_E_RC_<rc>``。不猜、不用 LLM、不做模糊匹配。
    """
    detail_codes = DIAG_CODE_RE.findall(f"{proc.stdout or ''}\n{proc.stderr or ''}")
    if detail_codes:
        return detail_codes[0]

    if Path(task["entry"]).suffix == ".light":
        try:
            ai = run_command(
                "light ai check {entry} --run --json",
                task["entry"], workspace, repo_root, timeout,
            )
            payload = json.loads(ai.stdout) if ai.stdout.strip().startswith("{") else {}
            codes = [d.get("code") for d in payload.get("diagnostics", []) if d.get("code")]
            if codes:
                return codes[0]
        except Exception:
            pass  # 诊断路径拿不到就落骨架码，不影响主判定结论

    return f"{E_RC}_{proc.returncode}"


# ── 单卡判定 ──────────────────────────────────────────────────────────────


def run_task(task: dict, bench_dir: Path, repo_root: Path, work_root: Path,
             timeout: float, keep: bool) -> dict:
    started = time.monotonic()
    attempts = task.get("stub", {}).get("attempts") or []
    record: dict = {
        "id": task["id"],
        "ok": False,
        "stage": "setup",
        "error_code": "",
        "error_class": task.get("error_class", ""),
        "retries": 0,
        "elapsed": 0.0,
        "attempts": [],
    }

    if not attempts:
        record.update(stage="setup", error_code=E_FIXTURE,
                      elapsed=round(time.monotonic() - started, 3))
        record["detail"] = "任务没有记录 stub 补丁（--model stub 无从重放）"
        return record

    last_failure: dict = {}
    workspace: Path | None = None
    for index, attempt in enumerate(attempts):
        if workspace is not None and not keep:
            shutil.rmtree(workspace, ignore_errors=True)
        failure: dict = {}
        proc = None
        try:
            workspace, _ = prepare_workspace(task, bench_dir, work_root)
            apply_attempt(task, attempt, bench_dir, workspace)
            proc = run_command(task["expected"]["cmd"], task["entry"], workspace,
                               repo_root, timeout)
            assert_stdout = None
            if "post_cmd" in task["expected"]:
                post_stdout = ""
                for post in task["expected"]["post_cmd"]:
                    post_proc = run_command(post, task["entry"], workspace, repo_root, timeout)
                    if post_proc.returncode != 0:
                        failure = {
                            "stage": "command",
                            "code": f"{E_RC}_{post_proc.returncode}",
                            "detail": f"后置命令失败: {post}",
                        }
                        break
                    post_stdout += post_proc.stdout or ""
                    proc.stderr = (proc.stderr or "") + (post_proc.stderr or "")
                assert_stdout = post_stdout
            if not failure:
                failure = judge_output(task, proc, workspace, assert_stdout)
        except TaskError as exc:
            failure = {"stage": exc.stage, "code": exc.code, "detail": exc.detail}
        last_failure = failure

        attempt_record = {"n": index + 1, "ok": not failure,
                          "stage": "ok" if not failure else failure["stage"],
                          "error_code": failure.get("code", "")}
        if failure and proc is not None and not failure.get("code") and workspace is not None:
            code = harvest_error_code(task, proc, workspace, repo_root, timeout)
            failure["code"] = code
            attempt_record["error_code"] = code
        if failure:
            attempt_record["detail"] = failure.get("detail", "")
        record["attempts"].append(attempt_record)

        if not failure:
            record.update(ok=True, stage="ok", error_code="", retries=index)
            break
        record.update(stage=failure["stage"], error_code=failure["code"], retries=index + 1)

    if record["ok"]:
        # 一次通过时 error_code 留空；有重试时保留「最后一次失败」的码，
        # 它才是这次 retry 的成因，汇总里的错误码分布就靠它。
        if record["retries"]:
            record["error_code"] = record["attempts"][-2]["error_code"]

    if workspace is not None and not keep:
        shutil.rmtree(workspace, ignore_errors=True)
    record["elapsed"] = round(time.monotonic() - started, 3)
    return record


# ── 汇总 ──────────────────────────────────────────────────────────────────


def summarize(records: list[dict]) -> dict:
    total = len(records)
    passed = sum(1 for item in records if item["ok"])
    codes: dict[str, int] = {}
    # 分布按「尝试」统计：重试前的失败也算一次真实报错。
    for item in records:
        for attempt in item["attempts"]:
            if attempt["error_code"]:
                codes[attempt["error_code"]] = codes.get(attempt["error_code"], 0) + 1
    retries = sum(item["retries"] for item in records)

    # 按 error_class 分组的通过率：修「读取」到底有没有用，看这一组自己的数字。
    groups: dict[str, dict] = {}
    for item in records:
        cls = item.get("error_class") or "未分类"
        bucket = groups.setdefault(cls, {"total": 0, "passed": 0})
        bucket["total"] += 1
        if item["ok"]:
            bucket["passed"] += 1
    order = list(ERROR_CLASSES) + sorted(k for k in groups if k not in ERROR_CLASSES)
    by_class = {
        cls: {
            "total": groups[cls]["total"],
            "passed": groups[cls]["passed"],
            "failed": groups[cls]["total"] - groups[cls]["passed"],
            "pass_rate": round(groups[cls]["passed"] / groups[cls]["total"], 4),
        }
        for cls in order if cls in groups
    }

    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "retries_total": retries,
        "avg_retries": round(retries / total, 4) if total else 0.0,
        "error_codes": dict(sorted(codes.items())),
        "by_error_class": by_class,
    }


def format_human(records: list[dict], summary: dict, model: str) -> str:
    lines = [f"Light Agent Benchmark（model={model}，{summary['total']} 条）"]
    for item in records:
        mark = "✓" if item["ok"] else "✗"
        code = f"  [{item['error_code']}]" if item["error_code"] else ""
        lines.append(
            f"  {item['id']}  {mark}  stage={item['stage']:<8} "
            f"retries={item['retries']}  {item['elapsed']:>6.2f}s{code}"
        )
        if not item["ok"]:
            last = (item.get("attempts") or [{}])[-1]
            if last.get("detail"):
                lines.append(f"      └ {last['detail'][:160]}")
    lines.append(
        f"通过 {summary['passed']}/{summary['total']} = {summary['pass_rate'] * 100:.1f}%"
        f"｜平均 retry {summary['avg_retries']:.2f}"
        f"｜错误码 {summary['error_codes'] or '无'}"
    )
    by_class = summary.get("by_error_class") or {}
    if by_class:
        parts = [
            f"{cls} {item['passed']}/{item['total']}={item['pass_rate'] * 100:.1f}%"
            for cls, item in by_class.items()
        ]
        lines.append("按 error_class：" + "｜".join(parts))
    return "\n".join(lines)


# ── 真实模型模式（OpenAI 兼容端点，T-0588 补跑）─────────────────────────
# 判定仍复用上面的 judge_output / harvest_error_code；这里只负责「让模型写文件」，
# 绝不引入 LLM 打分。模型侧的空正文 / 限流 / 402 归类为 LA_E_MODEL，不算语言缺陷。

FENCE_RE = re.compile(r"```(?:光明|light|Light)?\s*\n(.*?)```", re.S)
MODEL_MAX_TOKENS = 4096
MODEL_TEMPERATURE = 0.1
MODEL_CALL_TIMEOUT = 120


def load_model_config(repo_root: Path, model_arg: str) -> dict | None:
    """环境变量优先，其次是仓库根 ``.env``；``--model env`` 用配置里的模型名。"""
    cfg: dict[str, str] = {}
    # 凭据通常放在工作区根（light 的上一级），仓内 .env 优先。
    env_path = repo_root / ".env"
    if not env_path.is_file():
        env_path = repo_root.parent / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            cfg[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL"):
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    if model_arg and model_arg != "env":
        cfg["OPENAI_MODEL"] = model_arg
    missing = [key for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")
               if not cfg.get(key)]
    if missing:
        print("真实模型模式缺配置: " + "、".join(missing)
              + "（可放在仓库根 .env 或环境变量）", file=sys.stderr)
        return None
    return cfg


def call_model(cfg: dict, messages: list[dict]) -> dict:
    """标准库 urllib 调 chat/completions；空正文且 finish_reason=length 时加倍预算重试。"""
    url = cfg["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions"
    max_tokens = MODEL_MAX_TOKENS
    budget_retries = 0
    started = time.monotonic()
    while True:
        body = json.dumps({
            "model": cfg["OPENAI_MODEL"],
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": MODEL_TEMPERATURE,
        }).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={
            "Authorization": "Bearer " + cfg["OPENAI_API_KEY"],
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=MODEL_CALL_TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise TaskError("model", "LA_E_MODEL",
                            f"HTTP {exc.code}: {detail}") from exc
        except Exception as exc:
            raise TaskError("model", "LA_E_MODEL",
                            f"{type(exc).__name__}: {exc}") from exc
        choice = payload["choices"][0]
        content = choice["message"].get("content") or ""
        finish = choice.get("finish_reason")
        if content.strip() or finish != "length" or budget_retries >= 2:
            break
        budget_retries += 1
        max_tokens *= 2
    return {
        "content": content,
        "finish_reason": finish,
        "latency": round(time.monotonic() - started, 3),
        "budget_retries": budget_retries,
        "max_tokens": max_tokens,
        "usage": payload.get("usage", {}),
    }


def extract_code(text: str) -> str:
    """模型只交目标文件：优先最长围栏代码，否则整段回复。"""
    blocks = [match.group(1) for match in FENCE_RE.finditer(text)]
    return max(blocks, key=len) if blocks else text


def workspace_snapshot(workspace: Path) -> str:
    parts = []
    for path in sorted(workspace.rglob("*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        parts.append(f"### 文件 {path.relative_to(workspace)}\n{text}")
    return "\n\n".join(parts)


def system_prompt(arm: str, repo_root: Path) -> str:
    base = (
        "你是一个刚接手这个仓库的编程 Agent。仓库里是一门叫「光明（Light）」的中文关键字编程语言。\n"
        "规则：只输出目标文件的**完整内容**（整文件，不是 diff），放在一个 ```光明 围栏里；"
        "不要解释，不要输出其它文件，不要新增依赖。\n"
    )
    if arm != "with_entry":
        return base
    agents = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
    skill = (repo_root / "skills" / "light" / "SKILL.md").read_text(encoding="utf-8")
    return (base + "\n以下是这个仓库给 Agent 的入口文档，按它说的写。\n\n"
            + "<AGENTS.md>\n" + agents + "\n</AGENTS.md>\n\n"
            + "<skills/light/SKILL.md>\n" + skill + "\n</skills/light/SKILL.md>\n")


def user_prompt(task: dict, workspace: Path, failure: dict | None = None) -> str:
    if failure is None:
        return (
            "任务：" + task["prompt"] + "\n\n"
            + "允许触碰的文件：" + "、".join(task["paths"]) + "\n"
            + "要交付的文件：" + task["entry"] + "\n\n"
            + "当前工作区内容：\n" + workspace_snapshot(workspace) + "\n"
        )
    return (
        "上一版产物跑判定命令 `" + task["expected"]["cmd"] + "` 时失败。\n"
        + "返回码：" + str(failure.get("rc", "")) + "\n"
        + "stdout（截断）：\n" + (failure.get("stdout") or "")[:600] + "\n"
        + "stderr（截断）：\n" + (failure.get("stderr") or "")[:600] + "\n"
        + "语言诊断码：" + (failure.get("code") or "（无）") + "\n\n"
        + "请据此改对，仍然只输出「" + task["entry"] + "」的完整内容。"
    )


def run_model_task(task: dict, bench_dir: Path, repo_root: Path, work_root: Path,
                   cfg: dict, arm: str, rounds: int, timeout: float, keep: bool) -> dict:
    """真实模型单卡：最多 rounds 轮，判定与 stub 路径完全同源。"""
    started = time.monotonic()
    workspace, _ = prepare_workspace(task, bench_dir, work_root)
    conversation = [{"role": "system", "content": system_prompt(arm, repo_root)}]
    record: dict = {
        "id": task["id"], "arm": arm, "ok": False, "stage": "setup",
        "error_code": "", "error_class": task.get("error_class", ""),
        "retries": 0, "elapsed": 0.0, "attempts": [], "pass_at_1": False,
    }
    last_failure: dict = {}
    for index in range(1, max(1, rounds) + 1):
        conversation.append({"role": "user",
                             "content": user_prompt(task, workspace,
                                                    None if index == 1 else last_failure)})
        try:
            call = call_model(cfg, conversation)
        except TaskError as exc:
            record.update(stage=exc.stage, error_code=exc.code, elapsed=round(time.monotonic() - started, 3))
            record["attempts"].append({"n": index, "ok": False, "stage": exc.stage,
                                       "error_code": exc.code, "detail": exc.detail[:240]})
            break
        code = extract_code(call["content"])
        try:
            (workspace / task["entry"]).write_text(code, encoding="utf-8")
        except OSError as exc:
            record.update(stage="setup", error_code=E_MISSING_FILE,
                          elapsed=round(time.monotonic() - started, 3))
            break
        conversation.append({"role": "assistant", "content": call["content"]})

        failure: dict = {}
        proc = None
        try:
            proc = run_command(task["expected"]["cmd"], task["entry"], workspace,
                               repo_root, timeout)
            assert_stdout = None
            if "post_cmd" in task["expected"]:
                post_stdout = ""
                for post in task["expected"]["post_cmd"]:
                    post_proc = run_command(post, task["entry"], workspace, repo_root, timeout)
                    if post_proc.returncode != 0:
                        failure = {"stage": "command", "code": f"{E_RC}_{post_proc.returncode}",
                                   "detail": f"后置命令失败: {post}"}
                        break
                    post_stdout += post_proc.stdout or ""
                assert_stdout = post_stdout
            if not failure:
                failure = judge_output(task, proc, workspace, assert_stdout)
        except TaskError as exc:
            failure = {"stage": exc.stage, "code": exc.code, "detail": exc.detail}
        if failure and proc is not None and not failure.get("code"):
            failure["code"] = harvest_error_code(task, proc, workspace, repo_root, timeout)
        if failure and proc is not None:
            last_failure = {"rc": proc.returncode, "stdout": proc.stdout or "",
                            "stderr": proc.stderr or "", "code": failure.get("code") or ""}

        step = {"n": index, "ok": not failure,
                "stage": "ok" if not failure else failure.get("stage", ""),
                "error_code": "" if not failure else (failure.get("code") or ""),
                "latency": call["latency"], "chars": len(code),
                "finish_reason": call["finish_reason"],
                "budget_retries": call["budget_retries"]}
        if failure:
            step["detail"] = (failure.get("detail") or "")[:240]
        record["attempts"].append(step)
        if not failure:
            record.update(ok=True, stage="ok", error_code="", retries=index - 1)
            if index == 1:
                record["pass_at_1"] = True
            break
        record.update(stage=failure.get("stage", ""),
                      error_code=failure.get("code") or "", retries=index)

    if not keep:
        shutil.rmtree(workspace, ignore_errors=True)
    record["elapsed"] = round(time.monotonic() - started, 3)
    return record


def summarize_model(records: list[dict], rounds: int) -> dict:
    """按臂给 pass@1 / pass@N / 自愈率；错误码按尝试统计，与 stub 口径一致。"""
    out: dict[str, dict] = {}
    for arm in sorted({item.get("arm", "") for item in records}):
        rows = [item for item in records if item.get("arm", "") == arm]
        total = len(rows)
        pass1 = sum(1 for item in rows if item.get("pass_at_1"))
        passed = sum(1 for item in rows if item.get("ok"))
        first_fail = total - pass1
        healed = sum(1 for item in rows if item.get("ok") and not item.get("pass_at_1"))
        codes: dict[str, int] = {}
        for item in rows:
            for attempt in item.get("attempts", []):
                code = attempt.get("error_code")
                if code:
                    codes[code] = codes.get(code, 0) + 1
        out[arm] = {
            "total": total,
            "pass_at_1": round(pass1 / total, 4) if total else None,
            f"pass_at_{rounds}": round(passed / total, 4) if total else None,
            "pass1_count": pass1, "passed_count": passed,
            "self_heal_rate": round(healed / first_fail, 4) if first_fail else None,
            "first_fail_count": first_fail,
            "rounds_total": sum(len(item.get("attempts", [])) for item in rows),
            "error_codes": dict(sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))),
        }
    return out


# ── 入口 ──────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Light Agent Benchmark：可离线判定的 AI 编程能力任务集")
    parser.add_argument("--model", default="stub",
                        help="stub=用记录好的补丁离线判定（默认）；其它值=OpenAI 兼容模型名"
                             "（env 表示用 OPENAI_MODEL）")
    parser.add_argument("--rounds", type=int, default=1,
                        help="真实模型模式的最大轮数（默认 1；旧报告口径为 3）")
    parser.add_argument("--arms", default="with_entry",
                        help="真实模型模式的文档臂，逗号分隔：with_entry,no_entry")
    parser.add_argument("--task", action="append", default=[],
                        help="只跑指定任务 id（可重复）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 结果")
    parser.add_argument("--list", action="store_true", help="列出任务，不跑")
    parser.add_argument("--bench-dir", default=str(DEFAULT_BENCH_DIR),
                        help="benchmark 目录（默认本文件所在目录）")
    parser.add_argument("--repo", default=str(DEFAULT_REPO_ROOT),
                        help="light 仓根目录（默认按本文件位置推断）")
    parser.add_argument("--workspace", default=None,
                        help="临时工作区根目录（默认系统临时目录）")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"单条命令超时秒数（默认 {DEFAULT_TIMEOUT:g}）")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1),
                        help="并行判定条数（默认 min(4, CPU 数)；任务之间无共享状态）")
    parser.add_argument("--keep", action="store_true", help="保留临时工作区便于排查")
    args = parser.parse_args(argv)

    bench_dir = Path(args.bench_dir).resolve()
    repo_root = Path(args.repo).resolve()

    model_cfg = None
    if args.model != "stub":
        model_cfg = load_model_config(repo_root, args.model)
        if model_cfg is None:
            return 2

    if not (bench_dir / "tasks.jsonl").is_file():
        print(f"找不到任务集: {bench_dir / 'tasks.jsonl'}", file=sys.stderr)
        return 2
    if not (repo_root / "cli" / "light.py").is_file():
        print(f"--repo 不像 light 仓根目录（缺 cli/light.py）: {repo_root}", file=sys.stderr)
        return 2

    tasks = load_tasks(bench_dir)
    for index, task in enumerate(tasks):
        validate_task(task, index)
    if args.task:
        wanted = set(args.task)
        tasks = [task for task in tasks if task["id"] in wanted]
        missing = wanted - {task["id"] for task in tasks}
        if missing:
            print(f"任务集里没有: {', '.join(sorted(missing))}", file=sys.stderr)
            return 2

    if args.list:
        for task in tasks:
            print(f"{task['id']}  {task['difficulty']}  {task['category']}  "
                  f"{task['expected']['kind']}  {task['entry']}  {task['prompt']}")
        return 0

    work_root = Path(args.workspace) if args.workspace else \
        Path(tempfile.mkdtemp(prefix="light-agent-bench-"))
    jobs = max(1, args.jobs)

    if model_cfg is not None:
        arms = [item.strip() for item in args.arms.split(",") if item.strip()]
        invalid = [arm for arm in arms if arm not in ("with_entry", "no_entry")]
        if invalid:
            print("未知文档臂: " + "、".join(invalid), file=sys.stderr)
            return 2
        rounds = max(1, args.rounds)
        pairs = [(arm, task) for arm in arms for task in tasks]
        if not args.json:
            print(f"跑 {len(tasks)} 条 × {len(arms)} 臂（jobs={jobs}, rounds={rounds}）…",
                  file=sys.stderr)
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            records = list(pool.map(
                lambda pair: run_model_task(pair[1], bench_dir, repo_root, work_root,
                                            model_cfg, pair[0], rounds,
                                            args.timeout, args.keep),
                pairs,
            ))
        summary = summarize(records)
        payload = {
            "bench": "light_agent",
            "model": model_cfg["OPENAI_MODEL"],
            "arms": arms,
            "rounds": rounds,
            "repo": str(repo_root),
            "tasks": records,
            "summary": summary,
            "arms_summary": summarize_model(records, rounds),
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(format_human(records, summary, model_cfg["OPENAI_MODEL"]))
            print("按臂：" + json.dumps(payload["arms_summary"], ensure_ascii=False))
    else:
        if not args.json:
            print(f"跑 {len(tasks)} 条任务（jobs={jobs}）…", file=sys.stderr)
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            # map 保序：records 与 tasks 一一对应，结果可复现。
            records = list(pool.map(
                lambda task: run_task(task, bench_dir, repo_root, work_root,
                                      args.timeout, args.keep),
                tasks,
            ))
        summary = summarize(records)
        payload = {
            "bench": "light_agent",
            "model": args.model,
            "repo": str(repo_root),
            "tasks": records,
            "summary": summary,
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(format_human(records, summary, args.model))

    if not args.keep and args.workspace is None:
        shutil.rmtree(work_root, ignore_errors=True)
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
