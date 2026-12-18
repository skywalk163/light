# -*- coding: utf-8 -*-
"""T-0858 LSP rename/references 作用域护栏。

旧实现 `_handle_rename` 遍历所有已打开文档做裸词替换：改 a.light 的局部变量
会连带改坏 b.light 里同名的独立局部变量（实测 20 个文件同时开时波及全部）。
本文件把「作用域感知」的六条判据钉死，并保证跨文件导入符号仍能正确重命名。
"""
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_LSP = _REPO / 'lsp'
_SRC = _REPO / 'src'
for _p in (str(_LSP), str(_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from light_lsp import LightLanguageServer  # noqa: E402


def _server(*docs):
    s = LightLanguageServer()
    for uri, text in docs:
        s.doc_manager.open_document(uri, text)
    return s


def _rename(server, uri, line, character, new_name):
    return server._handle_rename({
        'textDocument': {'uri': uri},
        'position': {'line': line, 'character': character},
        'newName': new_name,
    })


def _file_uri(name):
    return f'file:///{name}.light'


# ── 场景 1：两个文件各有独立局部 甲，重命名 a 的 甲 → b.light 不被改 ──

def test_跨文件同名的独立局部变量不被误改():
    a = _file_uri('a')
    b = _file_uri('b')
    server = _server(
        (a, '设 甲 为 1\n印 甲\n'),
        (b, '段 其他:\n    设 甲 为 2\n    印 甲\n'),
    )

    result = _rename(server, a, 0, 3, '乙')

    assert 'changes' in result, result
    assert set(result['changes']) == {a}, 'b.light 里无关的同名局部变量被一起改了'
    assert len(result['changes'][a]) == 2


def test_两个文件同名局部变量_反向也不误改():
    a = _file_uri('a')
    b = _file_uri('b')
    server = _server(
        (a, '设 甲 为 1\n印 甲\n'),
        (b, '段 其他:\n    设 甲 为 2\n    印 甲\n'),
    )

    result = _rename(server, b, 2, 6, '乙')

    assert set(result['changes']) == {b}


# ── 场景 2：同文件内层 设 甲 影子外层 设 甲，重命名内层 → 外层不被改 ──

_SHADOW = '设 甲 为 1\n段 内层:\n    设 甲 为 9\n    印 甲\n印 甲\n'


def test_影子变量_重命名内层不动外层():
    uri = _file_uri('c')
    server = _server((uri, _SHADOW))

    result = _rename(server, uri, 2, 6, '丙')

    edits = result['changes'][uri]
    assert len(edits) == 2, f'只该改内层两处（声明+使用），实际 {edits}'
    assert all(e['range']['start']['line'] >= 2 for e in edits), '外层 甲 被误改'


def test_影子变量_重命名外层不动内层():
    uri = _file_uri('c')
    server = _server((uri, _SHADOW))

    result = _rename(server, uri, 0, 3, '丙')

    edits = result['changes'][uri]
    lines = {e['range']['start']['line'] for e in edits}
    assert lines == {0, 4}, f'外层两处在 0/4 行，内层不该动：{lines}'


# ── 场景 3：跨文件导入的符号重命名 → 两处都改（正确行为）────────────────

_IMPORT_EXPORT = '段 求值 接收 甲:\n    返回 甲*2\n导出 求值。\n'
_IMPORT_CONSUMER = '从 模块a 导入 求值。\n印 求值(3)\n'


def test_导入符号_从导出方重命名两文件都改():
    src = _file_uri('模块a')
    dst = _file_uri('模块b')
    server = _server((src, _IMPORT_EXPORT), (dst, _IMPORT_CONSUMER))

    result = _rename(server, src, 0, 2, '计算')

    assert set(result['changes']) == {src, dst}, '被导入的符号必须跨文件改'
    assert len(result['changes'][dst]) == 2  # 导入行 + 调用处


def test_导入符号_从导入方重命名两文件都改():
    src = _file_uri('模块a')
    dst = _file_uri('模块b')
    server = _server((src, _IMPORT_EXPORT), (dst, _IMPORT_CONSUMER))

    result = _rename(server, dst, 0, 9, '计算')

    assert set(result['changes']) == {src, dst}


# ── 场景 4/5：冲突与非法标识符仍然报错 ──────────────────────────────

def test_重命名成已有名字返回错误():
    uri = _file_uri('d')
    server = _server((uri, '设 甲 为 1。\n设 乙 为 2。\n印 甲。\n'))

    result = _rename(server, uri, 0, 3, '乙')

    assert 'error' in result, result
    assert '冲突' in result['error']['message']


def test_重命名成非法标识符返回错误():
    uri = _file_uri('e')
    server = _server((uri, '设 甲 为 1。\n印 甲。\n'))

    result = _rename(server, uri, 0, 3, '1非法')

    assert 'error' in result
    assert '合法标识符' in result['error']['message']


# ── 场景 6：光标在字符串/注释里 → 不产生编辑 ───────────────────────

def test_光标在字符串里不产生编辑():
    uri = _file_uri('f')
    server = _server((uri, '设 甲 为 1。\n印 "甲 在里面"。\n'))

    # 第 1 行 "甲" 在字符串内（character 3 是 甲）
    result = _rename(server, uri, 1, 3, '乙')

    assert result is None, f'字符串内的词被当成可重命名目标：{result}'


def test_光标在注释里不产生编辑():
    uri = _file_uri('g')
    server = _server((uri, '设 甲 为 1。\n印 1。 # 甲 在注释里\n'))

    result = _rename(server, uri, 1, 8, '乙')

    assert result is None


# ── prepareRename ────────────────────────────────────────────────

def test_capabilities_含prepareRenameProvider():
    server = LightLanguageServer()
    caps = server._handle_initialize({})['capabilities']

    assert caps.get('prepareRenameProvider') is True
    assert caps.get('renameProvider') is True


def test_prepareRename_返回范围与占位符():
    uri = _file_uri('h')
    server = _server((uri, '设 甲 为 1。\n印 甲。\n'))

    resp = server.handle_request('textDocument/prepareRename', {
        'textDocument': {'uri': uri},
        'position': {'line': 0, 'character': 3},
    }, 7)

    assert resp['id'] == 7
    result = resp['result']
    assert result['placeholder'] == '甲'
    assert result['range']['start'] == {'line': 0, 'character': 2}
    assert result['range']['end'] == {'line': 0, 'character': 3}


def test_prepareRename_字符串内拒绝():
    uri = _file_uri('i')
    server = _server((uri, '印 "甲"。\n'))

    resp = server.handle_request('textDocument/prepareRename', {
        'textDocument': {'uri': uri},
        'position': {'line': 0, 'character': 4},
    }, 8)

    assert 'error' in resp['result']


# ── references 同类修复 ─────────────────────────────────────────

def test_references_不返回无关文件的同名变量():
    a = _file_uri('a')
    b = _file_uri('b')
    server = _server(
        (a, '设 甲 为 1\n印 甲\n'),
        (b, '段 其他:\n    设 甲 为 2\n    印 甲\n'),
    )

    refs = server._handle_references({
        'textDocument': {'uri': a},
        'position': {'line': 0, 'character': 3},
    })

    assert [r['uri'] for r in refs] == [a, a], 'references 把 b.light 的同名变量算进来了'


def test_references_导入符号跨文件返回():
    src = _file_uri('模块a')
    dst = _file_uri('模块b')
    server = _server((src, _IMPORT_EXPORT), (dst, _IMPORT_CONSUMER))

    refs = server._handle_references({
        'textDocument': {'uri': src},
        'position': {'line': 0, 'character': 2},
    })

    assert {r['uri'] for r in refs} == {src, dst}
    assert len(refs) == 4  # 声明/导出 + 导入/调用


def test_references_未声明名字只扫当前文件():
    a = _file_uri('a')
    b = _file_uri('b')
    server = _server((a, '印 长("abc")\n'), (b, '设 长 为 1\n印 长\n'))

    refs = server._handle_references({
        'textDocument': {'uri': a},
        'position': {'line': 0, 'character': 4},
    })

    assert [r['uri'] for r in refs] == [a]
