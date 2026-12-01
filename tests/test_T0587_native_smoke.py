# -*- coding: utf-8 -*-
"""T-0587：native / llvm-typed 后端 `印` 别名 smoke 门禁。

修复前原文（FreeBSD 15.1 实测）::

    原生编译失败（--backend native）: 未定义的段落：印
    （源码行 未知（适配层未保留行号））。本模块已定义：（本模块未定义任何段落）。
    原生后端暂不支持，请用转译后端（python -m cli.light_unified run）

本测试**不拿转译腿冒充 native**：只有 clang 真正能编译带 stdio.h 的 C 文件时
才跑真实原生 smoke；否则显式 skip 并写清原因，绝不把 `--backend src` 的结果判绿。
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

BEFORE_ERROR = '未定义的段落：印'
SOURCES = {
    '打印': '打印("你好")\n',
    '印': '印("你好")\n',
}
BACKENDS = ('native', 'llvm-typed')


def _clang_toolchain_ready() -> bool:
    """clang 存在且真能链接 libc 头文件，才认为原生腿可测。"""
    if not shutil.which('clang'):
        return False
    with tempfile.TemporaryDirectory(prefix='t0587-clang-') as directory:
        source = Path(directory) / 'probe.c'
        exe = Path(directory) / 'probe'
        source.write_text('#include <stdio.h>\nint main(void) { printf(""); return 0; }\n',
                          encoding='utf-8')
        proc = subprocess.run(
            ['clang', str(source), '-o', str(exe)],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=60,
        )
        return proc.returncode == 0 and exe.exists()


@pytest.fixture(scope='module')
def native_toolchain():
    if not _clang_toolchain_ready():
        pytest.skip(
            '本机 clang 不能编译含 stdio.h 的 C 文件（Windows 实测如此）；'
            '原生 smoke 必须在 FreeBSD 15.1 上跑，skip 不等于通过'
        )


def test_native_builtin_alias_installed():
    from src.c_backend import NATIVE_BUILTIN_ALIASES, install_native_builtin_aliases

    assert NATIVE_BUILTIN_ALIASES['印'] == '打印'
    install_native_builtin_aliases()
    from src.llvm.codegen_typed import TypedLLVMCodeGen

    assert getattr(TypedLLVMCodeGen, '_t0587_builtin_alias_installed', False) is True
    assert TypedLLVMCodeGen._gen_typed_builtin.__name__ == '_gen_typed_builtin'


@pytest.mark.parametrize('backend', BACKENDS)
@pytest.mark.parametrize('keyword', ('打印', '印'))
def test_native_smoke_prints_hello(native_toolchain, backend, keyword):
    with tempfile.TemporaryDirectory(prefix='t0587-smoke-') as directory:
        source = Path(directory) / 'hello.light'
        source.write_text(SOURCES[keyword], encoding='utf-8')
        proc = subprocess.run(
            [sys.executable, '-m', 'cli.light', 'run', str(source), '--backend', backend],
            cwd=str(REPO_ROOT), capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=300,
        )
    assert proc.returncode == 0, (
        f'--backend {backend} + {keyword} 编译/运行失败: {proc.stderr[:500]}')
    assert proc.stdout.strip() == '你好', repr(proc.stdout)
    assert BEFORE_ERROR not in proc.stderr
