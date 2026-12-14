# -*- coding: utf-8 -*-
"""T-0857 标杆包：SQLite 光明实现（增删改查 + 事务 + 错误路径）。

contrib/SQLite数据库.light 与同名 .py 并存时 CPython 导入优先 .py（hook 的
「.py 优先」规则），所以这里把 .light 复制到临时目录、以无 .py 的模块名载入，
测的是**光明实现本身**，不是 Python 旧类。
"""

from __future__ import annotations

import os
import shutil
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(_ROOT, 'src'), os.path.join(_ROOT, 'stdlib'), _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _light_import_hook  # noqa: E402

PKG = os.path.join(_ROOT, 'contrib', 'SQLite数据库.light')


@pytest.fixture(scope='module')
def 库(tmp_path_factory):
    目录 = tmp_path_factory.mktemp('sqlite_pkg')
    shutil.copy(PKG, os.path.join(目录, '数据库.light'))
    _light_import_hook.install([str(目录)])
    import 数据库 as 模块
    return 模块


def test_打开_执行_查询_关闭(tmp_path, 库):
    路径 = str(tmp_path / 'a.db')
    打开 = 库.打开(路径)
    assert 打开['成功'] is True and 打开['句柄'] == 路径
    建表 = 库.执行(路径, 'CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT)')
    assert 建表['成功'] is True
    assert 库.执行(路径, 'INSERT INTO t(name) VALUES (?)', ['张三'])['影响行数'] == 1
    assert 库.执行(路径, 'INSERT INTO t(name) VALUES (?)', ['李四'])['影响行数'] == 1
    查询 = 库.查询(路径, 'SELECT id, name FROM t ORDER BY id')
    assert 查询['行数'] == 2 and 查询['行'][0]['name'] == '张三'
    assert 库.查询一行(路径, 'SELECT name FROM t WHERE id=2')['行'] == {'name': '李四'}
    assert 库.查询一行(路径, 'SELECT name FROM t WHERE id=99')['行'] is None
    assert 库.关闭库(路径)['成功'] is True


def test_事务回滚_真的撤销(tmp_path, 库):
    路径 = str(tmp_path / 'b.db')
    库.打开(路径)
    库.执行(路径, 'CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT)')
    库.执行(路径, 'INSERT INTO t(name) VALUES (?)', ['保留'])
    assert 库.事务开始(路径)['成功'] is True
    库.执行(路径, 'INSERT INTO t(name) VALUES (?)', ['要回滚'])
    assert 库.事务回滚(路径)['成功'] is True
    assert 库.查询(路径, 'SELECT COUNT(*) AS n FROM t')['行'][0]['n'] == 1
    assert 库.事务开始(路径)['成功'] is True
    库.执行(路径, 'INSERT INTO t(name) VALUES (?)', ['要提交'])
    assert 库.事务提交(路径)['成功'] is True
    assert 库.查询(路径, 'SELECT COUNT(*) AS n FROM t')['行'][0]['n'] == 2
    库.关闭库(路径)


def test_错误路径_文件不可写(库):
    结果 = 库.打开('/')
    assert 结果['成功'] is False
    assert '错误' in 结果


def test_错误路径_SQL语法错(tmp_path, 库):
    路径 = str(tmp_path / 'c.db')
    库.打开(路径)
    结果 = 库.执行(路径, 'SELECT FROM WHERE')
    assert 结果['成功'] is False and 'SQL 执行失败' in 结果['错误']
    库.关闭库(路径)


def test_错误路径_未打开与空SQL(库):
    assert 库.执行('/tmp/从未打开.db', 'SELECT 1')['成功'] is False
    assert 库.查询('/tmp/从未打开.db', 'SELECT 1')['成功'] is False
    assert 库.执行('/tmp/从未打开.db', '')['错误'] == 'SQL 语句不能为空'
    assert 库.关闭库('/tmp/从未打开.db')['成功'] is False
