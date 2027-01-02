# -*- coding: utf-8 -*-
"""T-1877（4C）light pkg 接入纯光明包命令与发布 契约测试。

覆盖：
  1. subcommand `--json` map 契约（search/info/list/search 空结果/参数错误）；
  2. 本地离线 registry 发布 → 安装 → 运行 → 更新 → 卸载 闭环（含签名校验）；
  3. 错误码与安全：错签名、哈希不匹配、篡改归档、路径穿越、非法包名、发布远端待补；
  4. 独立路径静态边界（纯光明业务逻辑，CLI 薄入口）与 legacy 兼容开关保留。
全程不触网、不改仓库内 registry，使用 tmp 目录 + LIGHT_HOME 隔离。
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_CLI = REPO / 'cli' / 'light.py'
for _p in (str(REPO), str(REPO / 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _run(light_args, home: Path, extra_env=None, timeout=120):
    env = dict(os.environ)
    env['LIGHT_HOME'] = str(home)
    env.pop('LIGHT_PKG_BACKEND', None)
    env.pop('LIGHT_PKG_LEGACY', None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(_CLI)] + list(light_args),
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=timeout,
    )


def _run_json(light_args, home: Path, extra_env=None, timeout=120):
    proc = _run(list(light_args) + ['--json'], home, extra_env=extra_env, timeout=timeout)
    # 输出可能混有警告/诊断，取最后一行 JSON 对象
    payload = None
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if line.startswith('{') and line.endswith('}'):
            try:
                payload = json.loads(line)
                break
            except Exception:
                continue
    assert payload is not None, (
        f"light {light_args} 未输出 JSON map\nrc={proc.returncode}\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    return proc, payload


def _pkg_dir(name='示例包', version='0.1.0', marker='cli-v1'):
    return {
        'main.light': f'段落 主:\n  打印("{marker}")\n',
        'duanpub.json': json.dumps({
            'name': name,
            'version': version,
            'description': '4C 本地离线测试包',
            'author': 'light',
            'category': '测试',
            'keywords': ['模板', '离线'],
            'min_light_version': '0.1.0',
            'status': 'available',
            'dependencies': [],
        }, ensure_ascii=False),
    }


def _make_pkg(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
    return root


# ── 1. 子命令 map 契约 ─────────────────────────────────────────────

def test_01_search_info_list_map_contract(tmp_path):
    home = tmp_path / 'home'
    registry = REPO / 'registry' / 'registry.json'

    proc, res = _run_json(['pkg', 'search', '模板', '--registry', str(registry)], home)
    assert proc.returncode == 0 and res['ok'] is True and res['exit_code'] == 0
    assert res['command'] == 'search'
    assert isinstance(res['output'], list) and isinstance(res['data'], dict)
    assert res['error'] == ''
    names = [r['name'] for r in res['data']['results']]
    assert '模板' in names and res['data']['count'] >= 1
    assert any('模板' in line for line in res['output'])

    proc, res = _run_json(['pkg', 'info', '模板', '--registry', str(registry)], home)
    assert proc.returncode == 0 and res['ok'] is True
    assert res['command'] == 'info' and res['data']['found'] is True
    assert res['data']['package']['name'] == '模板'
    assert any('版本:' in line for line in res['output'])

    proc, res = _run_json(['pkg', 'list', '--available', '--registry', str(registry)], home)
    assert proc.returncode == 0 and res['ok'] is True
    assert res['command'] == 'list' and res['data']['count'] >= 15
    assert any(item['name'] == '模板' for item in res['data']['available'])

    proc, res = _run_json(['pkg', 'list'], home)
    assert proc.returncode == 0 and res['ok'] is True
    assert res['data']['count'] == 0 and res['data']['installed'] == []

    proc, res = _run_json(['pkg', 'info', '不存在包xyz', '--registry', str(registry)], home)
    assert proc.returncode == 1 and res['ok'] is False and res['exit_code'] == 1
    assert res['data']['found'] is False and '未找到' in res['error']



# ── 2. 本地离线 registry 发布 → 安装 → 运行 → 更新 → 卸载 ────────────

def test_02_publish_install_run_update_uninstall_offline(tmp_path):
    home = tmp_path / 'home'
    reg = tmp_path / 'reg' / 'registry.json'
    src = _make_pkg(tmp_path / 'pkg', _pkg_dir('示例包', '0.1.0', 'cli-v1'))
    key = 'offline-sign-key'

    # publish 本地通过、远端明确待补
    proc, res = _run_json([
        'pkg', 'publish', str(src), '--registry', str(reg),
        '--sign-key', key,
    ], home)
    assert proc.returncode == 0, proc.stderr
    assert res['ok'] is True and res['command'] == 'publish'
    assert res['data']['local_publish'] == 'ok'
    assert res['data']['remote_publish'] == 'pending'
    assert res['data']['signed'] is True
    archive = Path(res['data']['archive_path'])
    assert archive.is_file()
    assert archive.resolve().parent == (tmp_path / 'reg' / 'packages').resolve()
    index = json.loads(reg.read_text(encoding='utf-8'))
    assert index['schema_version'] == 2
    entry = index['packages']['示例包']
    assert entry['version'] == '0.1.0' and entry['archive_sha256'] == res['data']['archive_sha256']
    assert entry['signature_alg'] == 'HMAC-SHA256' and len(entry['signature']) == 64

    # 离线 registry（file://）安装 + 签名校验
    reg_url = 'file://' + reg.as_posix()
    proc, res = _run_json([
        'pkg', 'install', '示例包', '--registry', reg_url, '--sign-key', key,
    ], home)
    assert proc.returncode == 0, proc.stderr
    assert res['ok'] is True and res['data']['installed'] is True
    assert res['data']['signature_verified'] is True
    entry_path = Path(res['data']['entry_path'])
    assert entry_path.is_file()

    # 安装后能运行（入口文件可被 light run 执行）
    run_proc = _run(['run', '--backend', 'src', str(entry_path)], home)
    assert run_proc.returncode == 0, run_proc.stderr
    assert 'cli-v1' in run_proc.stdout

    # 已安装列表
    proc, res = _run_json(['pkg', 'list'], home)
    assert proc.returncode == 0 and res['data']['count'] == 1
    assert res['data']['installed'][0]['name'] == '示例包'
    assert res['data']['installed'][0]['version'] == '0.1.0'

    # 发布 0.2.0 → update --check → update 实际升级 → 运行新版本
    _make_pkg(src, _pkg_dir('示例包', '0.2.0', 'cli-v2'))
    proc, res2 = _run_json(['pkg', 'publish', str(src), '--registry', str(reg), '--sign-key', key], home)
    assert proc.returncode == 0 and res2['data']['version'] == '0.2.0'

    proc, res = _run_json(['pkg', 'update', '示例包', '--check', '--registry', str(reg)], home)
    assert proc.returncode == 0 and res['data']['checked'] == 1 and res['data']['updated'] == 0
    assert res['data']['results'][0]['status'] == 'update_available'

    proc, res = _run_json([
        'pkg', 'update', '示例包', '--registry', str(reg), '--sign-key', key,
    ], home)
    assert proc.returncode == 0 and res['data']['updated'] == 1
    assert res['data']['results'][0]['status'] == 'updated'
    run_proc = _run(['run', '--backend', 'src', str(entry_path)], home)
    assert run_proc.returncode == 0 and 'cli-v2' in run_proc.stdout

    # uninstall / remove 别名：卸载后条目消失，再 list 为空
    proc, res = _run_json(['pkg', 'uninstall', '示例包'], home)
    assert proc.returncode == 0 and res['data']['removed'] is True
    assert not entry_path.parent.exists()
    proc, res = _run_json(['pkg', 'list'], home)
    assert proc.returncode == 0 and res['data']['count'] == 0


# ── 3. 错误码 / 安全 / 本地归档 / 远端待补 ───────────────────────────

def test_03_errors_security_and_local_archive(tmp_path):
    home = tmp_path / 'home'
    reg = tmp_path / 'reg' / 'registry.json'
    key = 'sec-key'
    src = _make_pkg(tmp_path / 'pkg', _pkg_dir('安全包', '0.1.0', 'safe-v1'))

    proc, pub = _run_json(['pkg', 'publish', str(src), '--registry', str(reg), '--sign-key', key], home)
    assert proc.returncode == 0
    archive_text = Path(pub['data']['archive_path']).read_text(encoding='utf-8')
    archive_sha = pub['data']['archive_sha256']

    # 错误签名 → 退出码 1，不落盘
    proc, res = _run_json(['pkg', 'install', '安全包', '--registry', str(reg), '--sign-key', 'wrong'], home)
    assert proc.returncode == 1 and res['ok'] is False and '签名校验失败' in res['error']
    assert not (home / 'packages' / '安全包').exists()

    # 本地归档直接安装（带期望 sha 与签名密钥）
    local_pkg = tmp_path / 'copy.pkg'
    local_pkg.write_text(archive_text, encoding='utf-8')
    proc, res = _run_json([
        'pkg', 'install', str(local_pkg), '--sha256', archive_sha, '--sign-key', key,
    ], home)
    assert proc.returncode == 0 and res['data']['installed'] is True
    assert res['data']['signature_verified'] is False  # 离线归档无 registry 签名
    proc, res = _run_json(['pkg', 'uninstall', '安全包'], home)
    assert proc.returncode == 0

    # 外部 sha 不匹配
    proc, res = _run_json([
        'pkg', 'install', str(local_pkg), '--sha256', '0' * 64,
    ], home)
    assert proc.returncode == 1 and 'sha256 不匹配' in res['error']

    # 篡改归档内容（哈希未更新）→ 校验失败
    tampered = tmp_path / 'tampered.pkg'
    tampered.write_text(archive_text.replace('safe-v1', 'evil-v2'), encoding='utf-8')
    proc, res = _run_json(['pkg', 'install', str(tampered), '--sha256',
                           hashlib.sha256(tampered.read_text(encoding='utf-8').encode()).hexdigest()], home)
    assert proc.returncode == 1 and ('不匹配' in res['error'])

    # 路径穿越归档 → 拒绝，且不在安装根外落盘
    manifest = {
        'format': 'duanpub/1', 'name': 'evilpack', 'version': '0.1.0',
        'description': '', 'author': '', 'category': 'test',
        'entry': '../evil.light', 'source': '../evil.light',
        'source_sha256': '0' * 64, 'sha256': '0' * 64,
        'min_light_version': '0.1.0', 'status': 'available',
        'dependencies': [], 'files': ['../evil.light'],
    }
    bad_archive = tmp_path / 'bad.pkg'
    bad_archive.write_text(json.dumps({
        'format': 'duanpub-archive/1', 'manifest': manifest,
        'files': [{'path': '../evil.light', 'content': '段落 主:\n  打印("x")\n'}],
    }, ensure_ascii=False), encoding='utf-8')
    proc, res = _run_json(['pkg', 'install', str(bad_archive)], home)
    assert proc.returncode == 1 and res['ok'] is False
    assert not (tmp_path / 'evil.light').exists()

    # 非法包名 → 用法类错误码 2；未安装包卸载 → 1
    proc, res = _run_json(['pkg', 'uninstall', '../bad'], home)
    assert proc.returncode == 2 and res['exit_code'] == 2
    # publish 缺 --registry → 2；--remote → 3 且本地已通过/远端待补
    proc, res = _run_json(['pkg', 'publish', str(src)], home)
    assert proc.returncode == 2 and res['exit_code'] == 2
    proc, res = _run_json([
        'pkg', 'publish', str(src), '--registry', str(reg), '--remote',
    ], home)
    assert proc.returncode == 3 and res['ok'] is False
    assert res['data']['local_publish'] == 'ok'
    assert res['data']['remote_publish'] == 'pending'
    assert '远端发布待补' in res['error']


# ── 4. 独立路径边界与 legacy 兼容开关 ───────────────────────────────

def test_04_independent_boundary_and_legacy_switch(tmp_path):
    cmd_src = (REPO / 'stdlib' / '包命令.light').read_text(encoding='utf-8')
    # 业务逻辑纯光明：不得出现 Python 导入/包安装器/子进程/pip/PyPI
    for banned in ('lightpkg', 'package_installer', 'import os', 'import sys',
                   'subprocess', 'import pip', 'from pip', 'urllib', 'requests'):
        assert banned not in cmd_src, f"stdlib/包命令.light 不应包含 {banned!r}"
    assert '从 哈希 导入 SHA256 HMAC_SHA256' in cmd_src
    assert '导出 执行命令行' in cmd_src

    cli_src = (REPO / 'cli' / 'light.py').read_text(encoding='utf-8')
    start = cli_src.index('def _cmd_pkg_light(args):')
    end = cli_src.index('def _legacy_pkg_install(args):')
    body = cli_src[start:end]
    assert 'lightpkg' not in body and 'package_installer' not in body
    assert "os.path.join(_PROJECT_DIR, 'stdlib')" in body

    # 旧 lightpkg.py 保留函数与兼容开关
    import lightpkg
    for fn in ('cmd_install', 'cmd_remove', 'cmd_publish', 'cmd_search',
               'cmd_info', 'cmd_list', 'cmd_init', 'legacy_backend_enabled'):
        assert hasattr(lightpkg, fn), f"旧 src/lightpkg.py 缺少 {fn}"
    assert lightpkg.legacy_backend_enabled() is False
    os.environ['LIGHT_PKG_BACKEND'] = 'legacy'
    try:
        assert lightpkg.legacy_backend_enabled() is True
    finally:
        os.environ.pop('LIGHT_PKG_BACKEND', None)

    # legacy 开关仍可走旧 search 路径（输出旧 lightpub 命中模板）
    home = tmp_path / 'home'
    proc = _run(['pkg', 'search', '模板', '--legacy'], home)
    assert proc.returncode == 0, proc.stderr
    assert '模板' in proc.stdout
    env = {'LIGHT_PKG_BACKEND': 'legacy'}
    proc2 = _run(['pkg', 'search', '模板'], home, extra_env=env)
    assert proc2.returncode == 0 and '模板' in proc2.stdout

    # 文本模式（非 --json）错误输出到 stderr 且退出码非零
    proc3 = _run(['pkg', 'info', '不存在包xyz', '--registry', str(tmp_path / 'none.json')], home)
    assert proc3.returncode == 1
    assert 'registry 不存在' in (proc3.stderr + proc3.stdout)
