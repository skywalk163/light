# -*- coding: utf-8 -*-
"""T-0855 包安装安全：包名穿越 / 校验和硬判 / 安装目录移出源码树。

四条实测事实的回归护栏：
  1. `light install --package ..` 曾把 `<repo>/contrib` 整个 rmtree 掉（包名无校验）；
  2. 远程 sha256 不匹配只警告不阻断（供应链完整性等于没有）；
  3. 服务端未给 sha256 时客户端照样装；
  4. `DEFAULT_INSTALL` 在源码树内（`contrib/installed`），装包即污染工作树。

纪律：所有用例都在 tmp 隔离根目录里跑，绝不碰真实 `~/.light`、真实
`contrib/registry.json` 或源码树；不触网（HTTP 层全部打桩）。
"""
import argparse
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SRC = _REPO / 'src'
for _p in (str(_REPO), str(_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import lightpkg  # noqa: E402


# ── 夹具 ──────────────────────────────────────────────────────────

@pytest.fixture
def iso(tmp_path, monkeypatch):
    """把安装根 / 旧目录 / 注册表全部重定向到 tmp，避免污染真实环境。"""
    root = tmp_path / 'light' / 'packages'
    legacy = tmp_path / 'legacy' / 'installed'
    registry = tmp_path / 'light' / 'registry.json'
    monkeypatch.setattr(lightpkg, 'DEFAULT_INSTALL', str(root))
    monkeypatch.setattr(lightpkg, 'LEGACY_INSTALL', str(legacy))
    monkeypatch.setattr(lightpkg, 'DEFAULT_REGISTRY', str(registry))
    monkeypatch.setattr(lightpkg, 'DEFAULT_CONTRIB', str(tmp_path / 'contrib'))
    return {'root': root, 'legacy': legacy, 'registry': registry, 'tmp': tmp_path}


def _install_args(package, registry=None, version=None, force=False):
    return argparse.Namespace(package=package, registry=registry,
                              version=version, force=force)


def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _pkg_zip(name='网络请求', version='1.0.0', extra=None):
    entries = {
        'light.json': json.dumps({'name': name, 'version': version,
                                  'description': '测试包', 'entry': 'main.light'},
                                 ensure_ascii=False),
        'main.light': '输出 "你好"\n',
    }
    entries.update(extra or {})
    return _zip_bytes(entries)


# ── 1. 包名白名单 ─────────────────────────────────────────────────

@pytest.mark.parametrize('bad', [
    '..', '../..', '../../../../tmp', '../网络请求',
    '/etc', '/tmp/x', 'a/b', 'a\\b', 'C:\\temp', 'C:/temp',
    '', '.', ' x', 'x ', 'x' * 101, 'a\x00b', 'a b', 'a\tb', '~/.light',
])
def test_包名白名单拒绝穿越与控制字符(bad):
    ok, reason = lightpkg._校验包名(bad)
    assert ok is False, f'{bad!r} 不该通过校验'
    assert reason, '拒绝时必须给出原因'


@pytest.mark.parametrize('good', [
    '网络请求', 'HTTP客户端', 'tensor', 'foo.bar', 'a-b', 'v1.0.0+x',
    '数据库_驱动', '转整数',
])
def test_包名白名单放行中文与常规名(good):
    ok, reason = lightpkg._校验包名(good)
    assert ok is True, f'{good!r} 应当合法：{reason}'


def test_包名长度上限是100():
    assert lightpkg._校验包名('甲' * 100)[0] is True
    assert lightpkg._校验包名('甲' * 101)[0] is False


# ── 2. install_dir 推导：白名单 + resolve 边界双保险 ──────────────

def test_安装目录推导_合法名落在根目录下(iso):
    target = lightpkg._包安装目录('网络请求')
    assert target == iso['root'].resolve() / '网络请求'


@pytest.mark.parametrize('bad', ['..', '../..', '/etc', 'a/b', 'a\\b'])
def test_安装目录推导_非法名直接抛错(iso, bad):
    with pytest.raises(ValueError):
        lightpkg._包安装目录(bad)


def test_安装目录推导_越界名抛错(iso):
    """即便白名单被绕过，resolve() 边界也要把越界路径挡回去。"""
    # 模拟一个「过白名单但越界」的名字：白名单放行 `点`，但它不在根内不可能出现；
    # 这里直接验证边界判定函数本身对真实越界路径的态度。
    root = Path(iso['root']).expanduser().resolve()
    with pytest.raises(ValueError):
        lightpkg._包安装目录('../../etc')


# ── 3. cmd_install：穿越包名 rc≠0，且 victim 目录完好 ─────────────

@pytest.mark.parametrize('bad', ['..', '../..', '/etc', 'a/b', 'a\\b'])
def test_cmd_install_拒绝穿越包名且不删任何目录(tmp_path, monkeypatch, bad):
    # 复刻旧布局：<root>/installed 位于 <root> 内，`..` 曾会 rmtree 掉 <root>
    root = tmp_path / 'contrib'
    root.mkdir()
    (root / 'installed').mkdir()
    (root / 'victim.txt').write_text('不许删我', encoding='utf-8')
    monkeypatch.setattr(lightpkg, 'DEFAULT_INSTALL', str(root / 'installed'))
    monkeypatch.setattr(lightpkg, 'LEGACY_INSTALL', str(tmp_path / 'nowhere'))
    monkeypatch.setattr(lightpkg, 'DEFAULT_REGISTRY', str(tmp_path / 'reg.json'))

    rc = lightpkg.cmd_install(_install_args(bad))

    assert rc != 0, f'{bad!r} 必须失败'
    assert (root / 'victim.txt').exists(), 'victim 文件被删 —— 路径穿越没挡住'
    assert (root / 'installed').exists(), 'installed 目录被删 —— 路径穿越没挡住'


def test_cmd_remove_拒绝穿越包名且不删任何目录(tmp_path, monkeypatch):
    root = tmp_path / 'contrib'
    root.mkdir()
    (root / 'installed').mkdir()
    (root / 'victim.txt').write_text('不许删我', encoding='utf-8')
    monkeypatch.setattr(lightpkg, 'DEFAULT_INSTALL', str(root / 'installed'))
    monkeypatch.setattr(lightpkg, 'LEGACY_INSTALL', str(tmp_path / 'nowhere'))
    monkeypatch.setattr(lightpkg, 'DEFAULT_REGISTRY', str(tmp_path / 'reg.json'))

    rc = lightpkg.cmd_remove(argparse.Namespace(package='..'))

    assert rc != 0
    assert (root / 'victim.txt').exists()
    assert (root / 'installed').exists()


# ── 4. 远程安装：sha256 硬判 + 暂存目录不留半装 ───────────────────

def test_远程_sha256不匹配拒绝安装且不留残留(iso, monkeypatch):
    monkeypatch.setattr(lightpkg, '_http_get', lambda url: {
        'name': '网络请求', 'version': '1.0.0', 'sha256': '0' * 64})
    monkeypatch.setattr(lightpkg, '_http_download',
                        lambda url: _pkg_zip())

    rc = lightpkg._remote_install('http://127.0.0.1:1', '网络请求')

    assert rc != 0
    assert not (iso['root'] / '网络请求').exists(), '校验失败却留下了包目录'
    staging = list(iso['root'].glob('.staging-*')) if iso['root'].exists() else []
    assert staging == [], f'临时目录没清干净：{staging}'


def test_远程_缺sha256拒绝安装(iso, monkeypatch):
    monkeypatch.setattr(lightpkg, '_http_get',
                        lambda url: {'name': '网络请求', 'version': '1.0.0'})
    monkeypatch.setattr(lightpkg, '_http_download', lambda url: _pkg_zip())

    rc = lightpkg._remote_install('http://127.0.0.1:1', '网络请求')

    assert rc != 0, '服务端没给 sha256 也必须拒绝（警告不算校验）'
    assert not (iso['root'] / '网络请求').exists()


def test_远程_sha256匹配安装成功并写回校验和(iso, monkeypatch):
    data = _pkg_zip()
    import hashlib
    digest = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(lightpkg, '_http_get', lambda url: {
        'name': '网络请求', 'version': '1.0.0', 'sha256': digest})
    monkeypatch.setattr(lightpkg, '_http_download', lambda url: data)

    rc = lightpkg._remote_install('http://127.0.0.1:1', '网络请求')

    assert rc == 0
    assert (iso['root'] / '网络请求' / 'main.light').exists()
    reg = json.loads(Path(iso['registry']).read_text(encoding='utf-8'))
    assert reg['packages']['网络请求']['sha256'] == digest


@pytest.mark.parametrize('evil', ['../escaped.txt', '/abs_probe.txt', 'a/../../escaped2.txt'])
def test_远程_恶意zip成员被拒绝且不写出(iso, monkeypatch, evil):
    data = _pkg_zip(extra={evil: '逃逸'})
    import hashlib
    digest = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(lightpkg, '_http_get', lambda url: {
        'name': '网络请求', 'version': '1.0.0', 'sha256': digest})
    monkeypatch.setattr(lightpkg, '_http_download', lambda url: data)

    rc = lightpkg._remote_install('http://127.0.0.1:1', '网络请求')

    assert rc != 0, f'恶意成员 {evil!r} 没被拦下'
    assert not (iso['root'] / '网络请求').exists()
    assert not (iso['root'] / 'escaped.txt').exists()
    assert not (iso['root'] / 'abs_probe.txt').exists()
    assert not Path('/abs_probe.txt').exists(), '绝对路径成员被写到系统根目录'


# ── 5. 旧安装目录一次性迁移 ───────────────────────────────────────

def test_旧安装目录一次性迁移(iso):
    (iso['legacy'] / '网络请求').mkdir(parents=True)
    (iso['legacy'] / '网络请求' / 'light.json').write_text(
        json.dumps({'name': '网络请求', 'version': '1.0.0'}, ensure_ascii=False),
        encoding='utf-8')
    assert not iso['root'].exists()

    root = lightpkg._安装根目录()

    assert root.exists()
    assert (root / '网络请求' / 'light.json').exists(), '旧目录没搬过来'
    assert not iso['legacy'].exists(), '旧目录搬走后应已不存在'


def test_旧目录为空不迁移(iso):
    iso['legacy'].mkdir(parents=True)
    root = lightpkg._安装根目录()
    assert root == Path(iso['root']).expanduser()
    assert iso['legacy'].exists(), '空旧目录不该被搬（搬了也只剩空壳）'


def test_新目录已存在时不覆盖迁移(iso):
    (iso['root'] / '新包').mkdir(parents=True)
    (iso['root'] / '新包' / 'light.json').write_text('{}', encoding='utf-8')
    (iso['legacy'] / '老包').mkdir(parents=True)
    (iso['legacy'] / '老包' / 'light.json').write_text('{}', encoding='utf-8')

    root = lightpkg._安装根目录()

    assert (root / '新包' / 'light.json').exists()
    assert (iso['legacy'] / '老包' / 'light.json').exists(), '新目录已存在时不该动旧目录'


# ── 6. 本地安装：恶意 light.json 名字也要挡住 ────────────────────

def test_本地安装_恶意包名拒绝(iso, tmp_path):
    src = tmp_path / 'srcpkg'
    src.mkdir()
    (src / 'light.json').write_text(
        json.dumps({'name': '../..', 'version': '1.0.0'}, ensure_ascii=False),
        encoding='utf-8')

    rc = lightpkg._install_local(src)

    assert rc != 0
    assert not (iso['root'] / '..').exists()


def test_本地安装_正常包名成功(iso, tmp_path):
    src = tmp_path / 'srcpkg'
    src.mkdir()
    (src / 'light.json').write_text(
        json.dumps({'name': '网络请求', 'version': '1.0.0',
                    'description': '本地包'}, ensure_ascii=False), encoding='utf-8')
    (src / 'main.light').write_text('输出 "hi"\n', encoding='utf-8')

    rc = lightpkg._install_local(src)

    assert rc == 0
    assert (iso['root'] / '网络请求' / 'main.light').exists()


# ── 7. 静态判据：安装根不在源码树内 / .gitignore 已补 ─────────────

def test_DEFAULT_INSTALL不在源码树内():
    install = Path(lightpkg.DEFAULT_INSTALL).expanduser()
    repo = _REPO.resolve()
    resolved = install.resolve()
    assert resolved != repo and repo not in resolved.parents, \
        f'安装目录仍在源码树内：{resolved}'
    assert install.parts[-2:] == ('.light', 'packages')


def test_gitignore已忽略旧安装目录():
    # 目录形式规则 `contrib/installed/` 匹配的是目录内容，所以用目录下的文件探针
    r = subprocess.run(
        ['git', 'check-ignore', '-v', '--no-index', 'contrib/installed/main.light'],
        cwd=str(_REPO), capture_output=True, text=True, encoding='utf-8',
        errors='replace')
    assert r.returncode == 0, 'contrib/installed 下的内容未被 .gitignore 覆盖'
    assert 'contrib/installed' in (r.stdout or '')
