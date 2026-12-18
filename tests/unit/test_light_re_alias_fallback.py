# -*- coding: utf-8 -*-
"""`_light_re` 别名兜底（与 lightharness 同步）单元测试。

当 LightFinder 的 search_paths 未包含本编译器 stdlib（例如宿主自包含 stdlib 场景）
时，`_light_<名>` 别名仍需按 LIGHT_MERGE / 已加载编译器模块路径 / 本钩子目录兜底，
且不得写回 search_paths 或影响普通模块/直接导入标准库。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOK_PATH = os.path.join(REPO_ROOT, 'stdlib', '_light_import_hook.py')


def _load_hook():
    name = '_light_light_import_hook_under_test'
    spec = importlib.util.spec_from_file_location(name, HOOK_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _isolate_this_dir(hook, tmp_path, monkeypatch):
    """隔离 _THIS_DIR，避免真实 light/stdlib/re.light 抢先命中，便于验证各兜底来源。"""
    empty = tmp_path / '_empty_this_dir'
    empty.mkdir(exist_ok=True)
    monkeypatch.setattr(hook, '_THIS_DIR', str(empty))


def _make_compiler(root, mod_name='re.light', content=None):
    stdlib = os.path.join(str(root), 'stdlib')
    os.makedirs(stdlib, exist_ok=True)
    if content is None:
        content = '# 纯光明实现 —— 假 re 门面（测试用）\n导出 re_搜索\n'
    with open(os.path.join(stdlib, mod_name), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(content)
    return stdlib


@pytest.mark.parametrize('repo_name', ['light', 'light-merge'])
def test_alias_fallback_via_env_both_dir_names(tmp_path, monkeypatch, repo_name):
    hook = _load_hook()
    _isolate_this_dir(hook, tmp_path, monkeypatch)
    root = tmp_path / repo_name
    stdlib = _make_compiler(root)
    monkeypatch.setenv('LIGHT_MERGE', str(root))
    host = tmp_path / 'host_stdlib'
    host.mkdir()
    finder = hook.LightFinder([str(host)])
    spec = finder.find_spec('_light_re')
    assert spec is not None and spec.loader is not None
    assert os.path.abspath(spec.loader.light_path) == os.path.abspath(
        os.path.join(stdlib, 're.light')
    )
    assert finder.search_paths == [os.path.abspath(str(host))]


@pytest.mark.parametrize('repo_name', ['light', 'light-merge', 'custom-compiler-name'])
def test_alias_fallback_via_loaded_compiler_module(tmp_path, monkeypatch, repo_name):
    hook = _load_hook()
    _isolate_this_dir(hook, tmp_path, monkeypatch)
    monkeypatch.delenv('LIGHT_MERGE', raising=False)
    for key in ('code_generator', 'light_parser_v3', 'cli.light'):
        monkeypatch.delitem(sys.modules, key, raising=False)
    repo = tmp_path / repo_name
    src = repo / 'src'
    src.mkdir(parents=True, exist_ok=True)
    cg_file = src / 'code_generator.py'
    cg_file.write_text('# fake\n', encoding='utf-8')
    mod = types.ModuleType('code_generator')
    mod.__file__ = str(cg_file)
    stdlib = _make_compiler(repo)
    monkeypatch.setitem(sys.modules, 'code_generator', mod)
    host = tmp_path / 'host_stdlib'
    host.mkdir()
    finder = hook.LightFinder([str(host)])
    spec = finder.find_spec('_light_re')
    assert spec is not None and spec.loader is not None
    assert os.path.abspath(spec.loader.light_path) == os.path.abspath(
        os.path.join(stdlib, 're.light')
    )


def test_alias_fallback_is_narrow_and_keeps_host_priority(tmp_path, monkeypatch):
    hook = _load_hook()
    _isolate_this_dir(hook, tmp_path, monkeypatch)
    root = tmp_path / 'light'
    _make_compiler(root)
    _make_compiler(root, '字符串工具.light')
    monkeypatch.setenv('LIGHT_MERGE', str(root))
    host = tmp_path / 'host_stdlib'
    host.mkdir()
    finder = hook.LightFinder([str(host)])
    assert finder.find_spec('字符串工具') is None
    assert finder.find_spec('re') is None
    assert finder.search_paths == [os.path.abspath(str(host))]
    (host / 're.light').write_text('# 纯光明实现 —— host re\n导出 re_搜索\n', encoding='utf-8')
    finder2 = hook.LightFinder([str(host)])
    spec2 = finder2.find_spec('_light_re')
    assert spec2 is not None
    assert os.path.abspath(spec2.loader.light_path) == os.path.abspath(
        os.path.join(str(host), 're.light')
    )


def test_alias_fallback_enforces_pure_light_magic(tmp_path, monkeypatch):
    hook = _load_hook()
    _isolate_this_dir(hook, tmp_path, monkeypatch)
    for key in ('code_generator', 'light_parser_v3', 'cli.light'):
        monkeypatch.delitem(sys.modules, key, raising=False)
    root = tmp_path / 'light'
    stdlib = _make_compiler(root, content='# 声明清单，由同名 .py 实现\n导出 re_搜索\n')
    with open(os.path.join(stdlib, 're.py'), 'w', encoding='utf-8') as fh:
        fh.write('re_搜索 = lambda p, t: "py"\n')
    monkeypatch.setenv('LIGHT_MERGE', str(root))
    host = tmp_path / 'host_stdlib'
    host.mkdir()
    finder = hook.LightFinder([str(host)])
    assert finder.find_spec('_light_re') is None


def test_this_dir_fallback_resolves_real_re_light(monkeypatch):
    """编译器仓自带 re.light 时，空 search_paths 下 _light_re 仍经 _THIS_DIR 兜底。"""
    # 隔离环境变量：LIGHT_MERGE 会先于 _THIS_DIR 命中（见 hook._alias_fallback_dirs），
    # worktree 下若继承指向主仓的 LIGHT_MERGE 会误判；同文件其它用例同口径隔离。
    monkeypatch.delenv('LIGHT_MERGE', raising=False)
    hook = _load_hook()
    finder = hook.LightFinder([])
    spec = finder.find_spec('_light_re')
    assert spec is not None and spec.loader is not None
    assert os.path.abspath(spec.loader.light_path) == os.path.abspath(
        os.path.join(REPO_ROOT, 'stdlib', 're.light')
    )
