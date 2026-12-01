# -*- coding: utf-8 -*-
"""C/LLVM 原生后端的调用名兼容层（T-0587）。

问题原文（`--backend native` / `--backend llvm-typed`）::

    原生编译失败（--backend native）: 未定义的段落：印（源码行 未知（适配层未保留行号））。
    本模块已定义：（本模块未定义任何段落）。
    原生后端暂不支持，请用转译后端（python -m cli.light_unified run）

根因：转译腿的 ``src/code_generator.py::builtin_map`` 把 ``印`` 映射到 ``print``，
但 typed codegen 的内置分派只认 ``输出`` / ``打印``，``印`` 落到
``_reject_unknown_call``。这里在**不改 codegen_typed.py**的前提下，给原生后端的
内置分派装一层最小别名映射：只补 ``印``，不动 L3–L7，不动其它 runner。

安装是幂等的；未显式调用 ``install_native_builtin_aliases()`` 时行为逐字不变。
"""

from __future__ import annotations

#: 原生腿缺失、但转译腿 builtin_map 已登记的输出别名。
#: 只放「同名同义」的别名，不放会改变语义的写法。
NATIVE_BUILTIN_ALIASES = {
    '印': '打印',
}


def install_native_builtin_aliases() -> bool:
    """给 ``TypedLLVMCodeGen._gen_typed_builtin`` 装别名归一化，返回是否新安装。

    CLI 在原生编译入口显式调用；调用后 native/llvm-typed 共用同一分派路径。
    """
    # codegen_typed 顶层 `import ast_nodes as ast` 依赖 src/ 在 sys.path 上；
    # 直接 `from src.c_backend import ...` 时该路径未必被加过，先补上。
    import sys
    from pathlib import Path

    src_dir = str(Path(__file__).resolve().parent)
    for candidate in (src_dir, str(Path(src_dir).parent)):
        if candidate not in sys.path:
            sys.path.insert(0, candidate)

    try:
        from .llvm.codegen_typed import TypedLLVMCodeGen
    except ImportError:  # 顶层 `llvm` 包布局
        try:
            from llvm.codegen_typed import TypedLLVMCodeGen
        except ImportError:
            return False

    if getattr(TypedLLVMCodeGen, '_t0587_builtin_alias_installed', False):
        return False

    original = TypedLLVMCodeGen._gen_typed_builtin

    def _gen_typed_builtin_with_aliases(self, name, args, arg_asts=None):
        normalized = NATIVE_BUILTIN_ALIASES.get(name, name) if isinstance(name, str) else name
        return original(self, normalized, args, arg_asts)

    _gen_typed_builtin_with_aliases.__name__ = '_gen_typed_builtin'
    _gen_typed_builtin_with_aliases.__qualname__ = (
        'TypedLLVMCodeGen._gen_typed_builtin')
    TypedLLVMCodeGen._gen_typed_builtin = _gen_typed_builtin_with_aliases
    TypedLLVMCodeGen._t0587_builtin_alias_installed = True
    return True
