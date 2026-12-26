# -*- coding: utf-8 -*-
"""`python -m light` 模块入口门禁（0.4.6 新增）。

背景：0.4.5 的 wheel 只有控制台脚本 `light = cli.light:main`，没有顶层
`light` 包，安装后 `python -m light repl` 报 `No module named light` /
`No module named light.__main__`。本文件钉住三件事：

1. `light/__init__.py` 与 `light/__main__.py` 存在，且版本转发单一真源；
2. `pyproject.toml` 的 setuptools `packages.find.include` 收录 `light` 包，
   保证构建出的 wheel 带有模块入口；
3. 子进程实跑 `python -m light --version` 与 `python -m light repl`（`:exit`）
   均正常退出，版本号等于 `src/version.py`。
"""

import os
import re
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from version import VERSION  # noqa: E402


def _read(*parts):
    path = os.path.join(_ROOT, *parts)
    with open(path, encoding='utf-8') as f:
        return path, f.read()


def _run_module(*args, stdin_text=None, timeout=120):
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    # 避免外部已安装的 guangming 抢先：把仓库根目录放最前（-m 默认 cwd 在 sys.path[0]，
    # 这里仍显式 cwd=_ROOT，确保测的是本仓库源码）
    return subprocess.run(
        [sys.executable, '-m', 'light', *args],
        cwd=_ROOT,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
        env=env,
    )


def test_light包文件存在且初始化转发真源():
    init_path, init_text = _read('light', '__init__.py')
    main_path, main_text = _read('light', '__main__.py')
    assert os.path.isfile(init_path)
    assert os.path.isfile(main_path)
    assert 'from src.version import VERSION' in init_text, (
        'light/__init__.py 必须从 src.version 转发版本号，不得写死字面量'
    )
    assert 'from cli.light import main' in main_text, (
        'light/__main__.py 必须复用 cli.light:main，与 light 控制台脚本同一入口'
    )


def test_pyproject收录light包():
    path, text = _read('pyproject.toml')
    m = re.search(r'(?ms)^\[tool\.setuptools\.packages\.find\]\s*.*?^include\s*=\s*\[([^\]]*)\]', text)
    assert m, f'{path} 里找不到 [tool.setuptools.packages.find].include'
    includes = re.findall(r'["\']([^"\']+)["\']', m.group(1))
    assert 'light' in includes and 'light.*' in includes, (
        f'packages.find.include 未收录 light 包：{includes}'
    )


def test_python_m_light_version():
    r = _run_module('--version')
    assert r.returncode == 0, f'rc={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}'
    assert f'光明编译器 v{VERSION}' in r.stdout


def test_python_m_light_repl_可进入并退出():
    r = _run_module('repl', stdin_text=':exit\n')
    assert r.returncode == 0, f'rc={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}'
    assert f'版本: {VERSION}' in r.stdout, f'REPL banner 未显示 {VERSION}:\n{r.stdout}\n{r.stderr}'
    assert '再见' in r.stdout, f'REPL :exit 未正常告别:\n{r.stdout}\n{r.stderr}'