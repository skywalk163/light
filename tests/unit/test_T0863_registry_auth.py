# -*- coding: utf-8 -*-
"""T-0863：注册表写操作鉴权提到 unit 级（硬判通道）。

背景：``RegistryHandler._require_admin`` 只有 ``tests/e2e/test_registry_e2e.py``
覆盖，而 e2e 在 CI 里是软判（``pytest tests/e2e/ ... || true``）；``tests/unit/``
里 ``grep admin_token`` 零命中。安全断言不该只躺在软判通道里。

这里按卡面 5 条判据重建（不复制 e2e 的整类，只锁鉴权分支）：
无 token 401 / 错 token 401 / 对 token 200 / 未配 token 时回环放行 /
未配 token 时非回环 403。

非回环那条不靠真绑外部网卡（CI 上没有稳定非回环地址），而是把
``RegistryHandler._client_is_loopback`` 临时改成 ``False``——测的是
``_require_admin`` 的分支决策，而不是 socket 地址本身。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from http.server import HTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(_ROOT, 'src'), _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from registry_server import PackageStorage, RegistryHandler  # noqa: E402

TOKEN = 'test-admin-token-T0863'
PUBLISH = '/api/packages/publish'


@contextmanager
def _registry(admin_token, storage_dir):
    """起一个本地注册表；``admin_token`` 为空串即「未配 token」分支。"""
    prev = RegistryHandler.admin_token
    prev_storage = RegistryHandler.storage
    RegistryHandler.admin_token = admin_token
    RegistryHandler.storage = PackageStorage(storage_dir=str(storage_dir))
    server = HTTPServer(('127.0.0.1', 0), RegistryHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.05)
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        RegistryHandler.admin_token = prev
        RegistryHandler.storage = prev_storage


def _publish(base, name, token=None, version='1.0.0'):
    url = f'{base}{PUBLISH}'
    body = json.dumps({'name': name, 'version': version}).encode('utf-8')
    req = Request(url, data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    if token is not None:
        req.add_header('Authorization', token)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode('utf-8'))


@pytest.fixture()
def storage(tmp_path):
    return tmp_path


def test_publish_without_token_rejected(storage):
    with _registry(TOKEN, storage) as base:
        status, data = _publish(base, '无令牌包')
    assert status == 401, f'无 token 的写操作必须 401，实际 {status}'
    assert 'error' in data


def test_publish_with_wrong_token_rejected(storage):
    with _registry(TOKEN, storage) as base:
        status, _ = _publish(base, '错令牌包', token='Bearer wrong-token')
    assert status == 401


def test_publish_with_valid_token_succeeds(storage):
    with _registry(TOKEN, storage) as base:
        status, data = _publish(base, '有令牌包', token=f'Bearer {TOKEN}')
    assert status == 201
    assert data['status'] == 'published'


def test_unset_token_loopback_allowed(storage):
    with _registry('', storage) as base:
        status, data = _publish(base, '回环包')
    assert status == 201, '未配 token 时必须放行本机回环写操作'


def test_unset_token_non_loopback_forbidden(storage, monkeypatch):
    monkeypatch.setattr(RegistryHandler, '_client_is_loopback', lambda self: False)
    with _registry('', storage) as base:
        status, data = _publish(base, '远程包')
    assert status == 403, '未配 token 时非回环写操作必须 403'
    assert 'error' in data
