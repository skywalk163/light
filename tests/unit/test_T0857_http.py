# -*- coding: utf-8 -*-
"""T-0857 标杆包：HTTP 客户端光明实现（GET/POST/超时/状态码/响应头/JSON 便捷）。

不连外网：本文件自己起 http.server；包文件复制到临时目录按 .light 载入
（contrib 下同名 .py 会抢导入）。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(_ROOT, 'src'), os.path.join(_ROOT, 'stdlib'), _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _light_import_hook  # noqa: E402

PKG = os.path.join(_ROOT, 'contrib', 'HTTP客户端.light')


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静音
        pass

    def _回(self, 状态, 内容, 类型='application/json; charset=utf-8'):
        体 = 内容.encode('utf-8')
        self.send_response(状态)
        self.send_header('Content-Type', 类型)
        self.send_header('Content-Length', str(len(体)))
        self.end_headers()
        self.wfile.write(体)

    def do_GET(self):
        if self.path == '/ok':
            self._回(200, json.dumps({'ok': True, '值': '中文'}, ensure_ascii=False))
        elif self.path == '/err':
            self._回(500, json.dumps({'error': 'boom'}))
        elif self.path == '/slow':
            time.sleep(2.5)
            self._回(200, '{"慢": true}')
        elif self.path == '/text':
            self._回(200, '<h1>hi</h1>', 'text/html')
        else:
            self._回(404, '{"error": "not found"}')

    def do_POST(self):
        长度 = int(self.headers.get('Content-Length', 0))
        体 = self.rfile.read(长度)
        self._回(200, json.dumps({'收到': 体.decode('utf-8'), '类型': self.headers.get('Content-Type')},
                                 ensure_ascii=False))


@pytest.fixture(scope='module')
def 服务():
    服务器 = HTTPServer(('127.0.0.1', 0), _Handler)
    线程 = threading.Thread(target=服务器.serve_forever, daemon=True)
    线程.start()
    time.sleep(0.05)
    yield f'http://127.0.0.1:{服务器.server_address[1]}'
    服务器.shutdown()
    服务器.server_close()
    线程.join(timeout=2)


@pytest.fixture(scope='module')
def 客户端(tmp_path_factory):
    目录 = tmp_path_factory.mktemp('http_pkg')
    shutil.copy(PKG, os.path.join(目录, '客户端.light'))
    _light_import_hook.install([str(目录)])
    import 客户端 as 模块
    return 模块


def test_GET_状态码文本响应头(服务, 客户端):
    结果 = 客户端.GET(服务 + '/ok')
    assert 客户端.获取状态码(结果) == 200
    assert '中文' in 客户端.获取文本(结果)
    assert 客户端.获取响应头(结果, 'content-type').startswith('application/json')
    assert 客户端.获取错误(结果) is None


def test_GET_JSON便捷(服务, 客户端):
    结果 = 客户端.请求JSON('GET', 服务 + '/ok')
    assert 结果['成功'] is True
    assert 结果['JSON'] == {'ok': True, '值': '中文'}


def test_POST_字典自动JSON(服务, 客户端):
    结果 = 客户端.POST(服务 + '/echo', {'名': '张三', '数': 1})
    assert 结果['成功'] is True
    assert 客户端.获取状态码(结果) == 200
    体 = json.loads(客户端.获取文本(结果))
    assert json.loads(体['收到']) == {'名': '张三', '数': 1}
    assert 体['类型'].startswith('application/json')


def test_错误路径_非2xx(服务, 客户端):
    结果 = 客户端.GET(服务 + '/err')
    assert 结果['成功'] is False
    assert 客户端.获取状态码(结果) == 500
    assert json.loads(客户端.获取文本(结果))['error'] == 'boom'
    缺 = 客户端.GET(服务 + '/nope')
    assert 客户端.获取状态码(缺) == 404


def test_错误路径_连接失败(客户端):
    口 = socket.socket()
    口.bind(('127.0.0.1', 0))
    端口 = 口.getsockname()[1]
    口.close()
    结果 = 客户端.GET(f'http://127.0.0.1:{端口}/', None, 2)
    assert 结果['成功'] is False
    assert '错误' in 结果


def test_错误路径_超时(服务, 客户端):
    结果 = 客户端.GET(服务 + '/slow', None, 1)
    assert 结果['成功'] is False
    assert 结果['错误'] == '请求超时'


def test_错误路径_参数校验(客户端):
    assert 客户端.GET('')['错误'] == 'URL 不能为空'
    assert 客户端.GET('http://x/', None, 0)['错误'] == '超时必须大于 0'
