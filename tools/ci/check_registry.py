#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""registry.json 真实性门禁（T-0856）。

## 为什么需要它

旧的 `registry/registry.json` 是「20 个包、mirrors 全 404、零 sha256」的清单：
`light install <包名>` 必然失败，但没人拦。本脚本把「清单」变成「可验证的承诺」：

1. 结构：`packages` 必须是字典（安装器按字典合并；列表会被静默丢弃）；
2. 完整性：每个包必须有 `sha256`（包目录树哈希）与 `source_sha256`（实现文件哈希）；
3. 可安装：用安装器真实的 `PackageInstaller.install()` 从本地 registry 装一遍，
   且落盘目录必须真的出现 `light.json` 与 `主.light`——只看 CLI RC 不算数，
   因为 `light install` 的 CLI 分支目前恒 `sys.exit(0)`；
4. 可跑：每个包的 `examples/packages/<包名>.light` 必须 `light run` rc=0。

## 口径

- 包体是薄引用：`主.light` 从同仓 `stdlib/<模块>.light` 重新导出，避免复制
  117KB 的拼音词典这类大文件；`source_sha256` 钉住实现，`sha256` 钉住包目录树。
- `mirrors` 允许为空：离线仓库没有可托管制品，安装走 `path`（本地索引）。
- 任何一项失败都会打印原因并以非零退出，供 CI / hive verify 直接判红。

用法：
    python tools/ci/check_registry.py            # 全量（结构 + 安装 + 示例）
    python tools/ci/check_registry.py --static   # 只做结构/哈希检查（离线快检）
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_REGISTRY = os.path.join(_ROOT, 'registry', 'registry.json')
_CLI = os.path.join(_ROOT, 'cli', 'light.py')

_REQUIRED = (
    'name', 'version', 'description', 'author', 'category', 'keywords',
    'min_light_version', 'status', 'source', 'source_sha256', 'sha256',
    'path', 'example', 'mirrors',
)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(4096), b''):
            h.update(chunk)
    return h.hexdigest()


def _tree_sha256(directory: str) -> str:
    """包目录树哈希：与 src/lightpkg.py::_install_local 同口径（排序、跳过点文件）。"""
    h = hashlib.sha256()
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d != '__pycache__')
        for name in sorted(files):
            if name.endswith(('.pyc', '.pyo')) or name.startswith('.'):
                continue
            with open(os.path.join(root, name), 'rb') as f:
                for chunk in iter(lambda: f.read(4096), b''):
                    h.update(chunk)
    return h.hexdigest()


def _load() -> dict:
    with open(_REGISTRY, encoding='utf-8') as f:
        return json.load(f)


def _check_static(entry: dict) -> list:
    errors = []
    name = entry.get('name', '?')
    for field in _REQUIRED:
        if field not in entry:
            errors.append(f'{name}: 缺字段 {field}')
    if entry.get('status') != 'available':
        errors.append(f'{name}: status 必须是 available（幽灵/规划条目不进本清单）')
    source = os.path.join(_ROOT, entry.get('source', ''))
    if not os.path.isfile(source):
        errors.append(f'{name}: source 不存在 {entry.get("source")}')
    elif _sha256_file(source) != entry.get('source_sha256'):
        errors.append(f'{name}: source_sha256 与 {entry["source"]} 不一致')
    pkg_dir = os.path.join(_ROOT, entry.get('path', ''))
    if not os.path.isdir(pkg_dir):
        errors.append(f'{name}: path 目录不存在 {entry.get("path")}')
    else:
        for need in ('light.json', '主.light'):
            if not os.path.isfile(os.path.join(pkg_dir, need)):
                errors.append(f'{name}: 包目录缺 {need}')
        if _tree_sha256(pkg_dir) != entry.get('sha256'):
            errors.append(f'{name}: sha256 与包目录树不一致')
        info_path = os.path.join(pkg_dir, 'light.json')
        if os.path.isfile(info_path):
            with open(info_path, encoding='utf-8') as f:
                info = json.load(f)
            if info.get('name') != name:
                errors.append(f'{name}: light.json 包名是 {info.get("name")!r}')
    example = os.path.join(_ROOT, entry.get('example', ''))
    if not os.path.isfile(example):
        errors.append(f'{name}: example 不存在 {entry.get("example")}')
    mirrors = entry.get('mirrors')
    if not isinstance(mirrors, list):
        errors.append(f'{name}: mirrors 必须是列表')
    return errors


def _check_install(name: str, registry_path: str) -> list:
    """用安装器真实装一遍；CLI 恒 0 不算数，必须核对落盘文件。

    安装器还会合并 `~/.cache/light/packages` 的本地索引 / 缓存；门禁把
    XDG_CACHE_HOME 指到临时目录，避免本机残留条目把结论带偏。
    """
    sys.path.insert(0, os.path.join(_ROOT, 'src'))
    from package_installer import PackageInstaller
    with tempfile.TemporaryDirectory(prefix='_registry_install_') as tmp:
        project = os.path.join(tmp, 'proj')
        os.makedirs(project)
        old_cache = os.environ.get('XDG_CACHE_HOME')
        os.environ['XDG_CACHE_HOME'] = os.path.join(tmp, 'cache')
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                installer = PackageInstaller(
                    project_root=project,
                    registry_url='file://' + os.path.abspath(registry_path),
                )
                ok = installer.install(name)
        finally:
            if old_cache is None:
                os.environ.pop('XDG_CACHE_HOME', None)
            else:
                os.environ['XDG_CACHE_HOME'] = old_cache
        installed = os.path.join(project, 'packages', name)
        missing = [
            f for f in ('light.json', '主.light')
            if not os.path.isfile(os.path.join(installed, f))
        ]
        if not ok:
            return [f'{name}: install() 返回 False\n{buf.getvalue()[-500:]}']
        if missing:
            return [f'{name}: install() 成功但落盘缺 {missing}']
    return []


def _check_example(entry: dict) -> list:
    name = entry['name']
    path = os.path.join(_ROOT, entry['example'])
    proc = subprocess.run(
        [sys.executable, _CLI, 'run', path],
        cwd=_ROOT, capture_output=True, text=True, timeout=600,
        stdin=subprocess.DEVNULL,
        env={**os.environ, 'PYTHONUTF8': '1'},
    )
    if proc.returncode != 0:
        return [f'{name}: example rc={proc.returncode}\n'
                f'{(proc.stdout + proc.stderr).strip()[-500:]}']
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description='registry.json 真实性门禁')
    parser.add_argument('--static', action='store_true', help='只做结构/哈希检查')
    parser.add_argument('-j', '--jobs', type=int, default=4, help='示例并发数')
    args = parser.parse_args()

    os.chdir(_ROOT)
    registry = _load()
    packages = registry.get('packages')
    if not isinstance(packages, dict):
        print('FAIL: registry.json 的 packages 必须是字典（列表会被安装器静默丢弃）')
        return 1
    if not packages:
        print('FAIL: registry.json 没有任何包')
        return 1

    errors = []
    for name, entry in packages.items():
        if entry.get('name') != name:
            errors.append(f'{name}: 键名与 name 字段不一致')
        errors.extend(_check_static(entry))
    for err in errors:
        print('FAIL:', err)

    if args.static:
        print(f'静态检查：{len(packages)} 个包，{len(errors)} 个错误')
        return 1 if errors else 0

    for name in packages:
        for err in _check_install(name, _REGISTRY):
            errors.append(err)

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
        for errs in ex.map(_check_example, packages.values()):
            errors.extend(errs)

    if errors:
        print(f'\n失败 {len(errors)} 项：')
        for err in errors:
            print(' -', err)
        return 1
    for name in sorted(packages):
        print(f'[ok] {name}')
    print(f'\nregistry 通过：{len(packages)} 个包全部可安装、示例全部 rc=0')
    return 0


if __name__ == '__main__':
    sys.exit(main())
