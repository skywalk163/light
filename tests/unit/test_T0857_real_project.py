# -*- coding: utf-8 -*-
"""T-0857 端到端小项目：JSON API → SQLite → 统计 → 报告（rc=0 + 输出可预期）。"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
主程序 = os.path.join(_ROOT, 'examples', 'real_project', '主程序.light')
PY = sys.executable
CLI = os.path.join(_ROOT, 'cli', 'light.py')

学生 = [
    {"姓名": "张三", "班级": "一班", "分数": 88.5},
    {"姓名": "李四", "班级": "一班", "分数": 92.0},
    {"姓名": "王五", "班级": "二班", "分数": 76.0},
]

# 离线首行里 <urlopen error ...> 的内容由操作系统决定（POSIX 是 `[Errno N]
# Connection refused`，N 随平台不同：Linux 111 / macOS·BSD 61；Windows 是
# `[WinError 10061] ...` 且系统错误文案随语言本地化）。这里只钉平台稳定的
# errno 码，报告正文仍逐字比对，不改业务输出逻辑。
_离线首行前缀 = "数据源：内置样例（HTTP 未就绪：URLError: <urlopen error "
_离线首行后缀 = ">）"
_EN_WINDOWS = 10061  # WSAECONNREFUSED

预期报告 = """=== 学生成绩报告 ===
总人数：3
  一班：人数 2，平均分 90.25
  二班：人数 1，平均分 76.0
最高分：李四 92.0
"""


def _断言离线首行(行: str):
    assert 行.startswith(_离线首行前缀) and 行.endswith(_离线首行后缀), 行
    详情 = 行[len(_离线首行前缀):-len(_离线首行后缀)]
    if os.name == 'nt':
        assert 详情.startswith(f'[WinError {_EN_WINDOWS}] '), 详情
    else:
        assert 详情.startswith(f'[Errno {errno.ECONNREFUSED}] '), 详情


def _run():
    env = dict(os.environ)
    env.setdefault('PYTHONUTF8', '1')
    return subprocess.run([PY, CLI, 'run', 主程序], cwd=_ROOT,
                          capture_output=True, text=True, timeout=60, env=env)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path in ('/学生', '/%E5%AD%A6%E7%94%9F'):
            体 = json.dumps({'学生': 学生}, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(体)))
            self.end_headers()
            self.wfile.write(体)
        else:
            self.send_response(404)
            self.end_headers()


@pytest.fixture()
def 服务():
    try:
        服务器 = HTTPServer(('127.0.0.1', 18791), _Handler)
    except OSError:
        pytest.skip('18791 被占用，跳过 HTTP 路径')
    线程 = threading.Thread(target=服务器.serve_forever, daemon=True)
    线程.start()
    time.sleep(0.1)
    yield
    服务器.shutdown()
    服务器.server_close()
    线程.join(timeout=2)


def test_离线路径_输出逐字一致():
    结果 = _run()
    assert 结果.returncode == 0, 结果.stderr
    首行, 余下 = 结果.stdout.split('\n', 1)
    _断言离线首行(首行)
    assert 余下 == 预期报告


def test_HTTP路径_输出与离线一致(服务):
    结果 = _run()
    assert 结果.returncode == 0, 结果.stderr
    assert 结果.stdout.startswith('数据源：HTTP')
    # 去掉数据源行后，报告部分必须与离线逐字一致
    assert 结果.stdout.split('\n', 1)[1] == 预期报告
