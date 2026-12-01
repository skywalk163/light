# -*- coding: utf-8 -*-
"""T-0588 补跑：真实模型模式只负责「让模型写文件」，判定必须与 stub 同源。"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER = REPO_ROOT / "benchmarks" / "light_agent" / "run_benchmarks_agent.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("la_runner", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_load_model_config_reads_env_from_workspace_root(tmp_path, monkeypatch):
    """凭据在工作区根 .env（light 上一级）时也能读到；--model 覆盖配置模型。"""
    repo = tmp_path / "light"
    repo.mkdir()
    (tmp_path / ".env").write_text(
        'OPENAI_BASE_URL="http://127.0.0.1:1/v1"\n'
        'OPENAI_API_KEY="sk-test"\n'
        'OPENAI_MODEL="buddy/default"\n', encoding="utf-8")
    for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    runner = _load_runner()
    cfg = runner.load_model_config(repo, "buddy/override")
    assert cfg["OPENAI_MODEL"] == "buddy/override"
    assert cfg["OPENAI_BASE_URL"] == "http://127.0.0.1:1/v1"
    assert cfg["OPENAI_API_KEY"] == "sk-test"


def test_extract_code_prefers_longest_fence():
    runner = _load_runner()
    text = '解释\n```光明\n打印(1)\n```\n```\n打印(2)\n打印(3)\n```\n'
    assert runner.extract_code(text).strip() == "打印(2)\n打印(3)"


def test_model_help_mentions_openai_compatible():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), str(REPO_ROOT / "src")])
    proc = subprocess.run([sys.executable, str(RUNNER), "--help"], cwd=str(REPO_ROOT),
                          env=env, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0
    assert "OpenAI 兼容模型名" in proc.stdout
    assert "--rounds" in proc.stdout and "--arms" in proc.stdout


def test_stub_path_remains_default_and_offline():
    """真实模型模式不得污染 stub 契约：默认仍离线、无 arms_summary。"""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), str(REPO_ROOT / "src")])
    proc = subprocess.run(
        [sys.executable, str(RUNNER), "--model", "stub", "--json", "--task", "LA-001"],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, encoding="utf-8",
        timeout=180)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["model"] == "stub"
    assert "arms_summary" not in payload
    assert payload["summary"]["passed"] == 1
