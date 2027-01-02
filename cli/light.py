#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
光明（Light）编译器命令行工具 — 统一入口（默认使用 SRC 后端）

用法：
  light run <源文件.light>            解释执行
  light compile <源文件.light> [-o 输出]  编译为 Python 文件
  light ast <源文件.light>            显示 AST
  light tokens <源文件.light>         显示 Token 流
  light --help
  light --version

示例：
  light run hello.light                # 用 SRC 后端执行（无需额外依赖）
  light run hello.light --backend antlr  # 用 ANTLR 后端执行（需安装 antlr4-python3-runtime）
  light compile hello.light -o out.py  # 编译为 Python
"""

import ast
import difflib
import re
import sys
import os
import json
import argparse
import importlib
import importlib.util  # T-0586 的别名注册表按路径加载需要 util 子模块（3.13 不再隐式导入）
import subprocess
import time
from pathlib import Path

# ── 路径设置 ──────────────────────────────────────────────────────
_CLI_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_CLI_DIR)

# 确保各模块路径可访问
sys.path.insert(0, os.path.join(_PROJECT_DIR, 'antlrparser'))
sys.path.insert(0, os.path.join(_PROJECT_DIR, 'src'))
sys.path.insert(0, _PROJECT_DIR)

# 从 version 模块导入版本信息
try:
    from src.version import DEV_BRANCH, VERSION as LANG_VERSION, is_dev_branch, get_dev_version_string
    VERSION = f'光明编译器 v{LANG_VERSION}'
    if is_dev_branch():
        VERSION = f'光明编译器 v{LANG_VERSION}dev (开发分支)'
except ImportError:
    VERSION = '光明编译器 v0.4.6'

# 反馈收集子命令
from feedback_collector import setup_feedback_subparser, run_feedback_cli


# ═══════════════════════════════════════════════════════════════════
# guard:_MISSING_CAPABILITY_GATE_R96
# R96 能力闸门：子命令依赖的可选能力缺失时给出可读中文提示，而非 traceback
# 详见 docs/community/未实现命令.md
# ═══════════════════════════════════════════════════════════════════
_AVAILABLE_COMMANDS = ('run', 'compile', 'ast', 'tokens', 'check', 'type-check',
                       'init', 'pkg', 'test', 'harness', 'py2light', 'feedback',
                       'repl', 'tutorial')



# ── ADR-2D（T-1857）：D7 默认后端矩阵与平台 M1b 门禁 ──────────────────────
# 冻结口径（ADR-0E D7 / ADR-1D M1b / ADR-0G）：
#   * 该平台 M1b 通过 → run/compile 默认 llvm-typed（X/Y）；--backend src 永久保留（需要 Python）。
#   * 该平台 M1b 未通过/未验证 → 该平台默认仍为 src，不强行切换，并在帮助/诊断中说明。
# 权威策略来自 reports/light_indep/1d_m1_report.json 的
# m1b.release_policy.per_platform_default_switch_allowed；报告缺失时回退到本文件
# 记录的已验证平台常数（当前仅 macOS x86_64 通过 M1b；Windows/Linux 未验证）。
_M1B_DEFAULT_SWITCH_ALLOWED_FALLBACK = {'macos': True, 'windows': False, 'linux': False}
_M1B_REPORT_PATH = Path(_PROJECT_DIR) / 'reports' / 'light_indep' / '1d_m1_report.json'
_SRC_BACKEND_NEEDS_PYTHON = True


def _current_platform_name() -> str:
    import platform as _platform
    name = _platform.system().strip().lower()
    return {'darwin': 'macos', 'linux': 'linux', 'windows': 'windows'}.get(name, name)


def m1b_default_switch_allowed(platform_name: str | None = None,
                               report_path=None) -> bool:
    """该平台是否允许默认切换到原生后端（M1b 门禁；未通过/未验证返回 False）。"""
    name = platform_name or _current_platform_name()
    path = Path(report_path) if report_path else _M1B_REPORT_PATH
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            policy = (data.get('m1b') or {}).get('release_policy') or {}
            allowed = policy.get('per_platform_default_switch_allowed') or {}
            if name in allowed:
                return bool(allowed[name])
        except Exception:
            pass
    return bool(_M1B_DEFAULT_SWITCH_ALLOWED_FALLBACK.get(name, False))


def default_backend_for(command: str, platform_name: str | None = None,
                        report_path=None) -> str:
    """D7 矩阵：run/compile 在 M1b 通过平台默认 llvm-typed；否则保持 src。"""
    if command in ('run', 'compile') and m1b_default_switch_allowed(platform_name, report_path):
        return 'llvm-typed'
    return 'src'


DEFAULT_RUN_BACKEND = default_backend_for('run')
DEFAULT_COMPILE_BACKEND = default_backend_for('compile')


def _argv_has_explicit_backend(argv) -> bool:
    for token in argv or ():
        if token == '--backend' or (isinstance(token, str) and token.startswith('--backend=')):
            return True
    return False


def _src_python_available() -> bool:
    """显式 --backend src 的 Python 运行环境检查（测试可用 LIGHT_NO_PYTHON=1 模拟无 Python）。"""
    if os.environ.get('LIGHT_NO_PYTHON') == '1':
        return False
    exe = getattr(sys, 'executable', None)
    if not exe:
        return False
    if os.path.sep in exe:
        return os.path.exists(exe)
    import shutil
    return shutil.which(exe) is not None


def _require_python_for_src() -> bool:
    if _src_python_available():
        return True
    print('错误: --backend src 需要 Python 运行环境，但当前环境未找到可用的 Python（缺依赖）。'
          '请安装 Python，或使用默认原生后端（llvm-typed/native）。', file=sys.stderr)
    return False

def _导入能力(模块名, 命令, 属性=None):
    """导入子命令依赖的能力模块；缺失时打印中文说明并以退出码 2 结束。"""
    try:
        模块 = importlib.import_module(模块名)
    except (ImportError, AttributeError):
        which = ('属性 ' + 属性) if 属性 else ('模块 ' + 模块名)
        print('')
        print('⚠️  `light %s` 尚未实现（缺少 %s）。' % (命令, which))
        print('')
        print('   这不是你操作的错误：该命令目前仍在规划中，是 R96 社区建设计划')
        print('   「Phase 1 · 工具兑现」的落地项，进度见 docs/community/未实现命令.md。')
        print('')
        print('   当前可用命令：' + ' / '.join(_AVAILABLE_COMMANDS))
        print('   查看全部：light --help')
        print('')
        sys.exit(2)
    if 属性:
        return getattr(模块, 属性)
    return 模块



# ═══════════════════════════════════════════════════════════════════
# ANTLR 后端（默认）
# ═══════════════════════════════════════════════════════════════════

def _preprocess_v3(source: str) -> str:
    """预处理 v3 纯缩进语法（转换为带结束标记的形式）"""
    from indent_preprocessor import preprocess_v3_syntax
    return preprocess_v3_syntax(source)


def _run_antlr(source: str) -> str:
    """用 ANTLR 解释器执行代码，返回输出"""
    from light_visitor import LightParser
    from light_interpreter import Interpreter

    # 预处理 v3 语法
    processed_source = _preprocess_v3(source)

    parser = LightParser()
    module = parser.parse(processed_source)
    if module is None:
        errors = '\n'.join(parser.errors)
        raise RuntimeError(f"解析失败:\n{errors}")

    interpreter = Interpreter()
    interpreter.interpret(module)
    return interpreter.get_output()


def _ast_antlr(source: str):
    """用 ANTLR 后端构建并打印 AST"""
    from light_visitor import LightParser

    # 预处理 v3 语法
    processed_source = _preprocess_v3(source)

    parser = LightParser()
    module = parser.parse(processed_source)
    if module is None:
        errors = '\n'.join(parser.errors)
        raise RuntimeError(f"解析失败:\n{errors}")
    _print_ast(module)


# ═══════════════════════════════════════════════════════════════════
# SRC 后端（旧版）
# ═══════════════════════════════════════════════════════════════════

def _warn_shadow_scope(module, file_label: str = '', source=None) -> None:
    """L-166：透出「影子变量」编译告警（函数内写模块级同名变量但未声明 全局）。

    L-165 那类缺陷（模块级变量被函数内的同名赋值静默遮蔽，写不回去）在编译期
    没有任何报错，运行期症状离现场极远。这里是唯一的静态可检信号点。

    输出到 **stderr**（stdout 是程序输出，不能被污染）；
    环境变量 `LIGHT_WARN_GLOBAL_SHADOW=0` 可关闭（CI 需要绝对干净输出时用）。

    :param source: 源码文本。**必须传**——抑制标记是注释，AST 不保留注释，没有源码
        就无法判断某行是否带 `# 抑制L166`，抑制功能会静默失效（表现为「明明写了
        抑制却还在告警」）。
    """
    import os as _os
    if _os.environ.get('LIGHT_WARN_GLOBAL_SHADOW', '1') == '0':
        return
    try:
        from scope_shadow_check import check_global_shadow
        for _w in check_global_shadow(module, file_label, source=source):
            print(_w, file=sys.stderr)
    except Exception:  # noqa: BLE001 —— 告警绝不能阻断编译
        pass


def _find_src_shadow(mod_name: str, base_dir: str):
    """L-094：从 base_dir 逐级向上，在各级祖先目录的 src/ 里查找同名模块。

    典型场景：入口在 examples/，真实模块住在项目 src/，而 examples/ 里恰好有
    同名空壳——解析会静默命中空壳，运行期才炸 `name '...' is not defined`。
    这里只负责**找到并返回**候选路径，供 `_warn_import_shadow` 出诊断。

    :return: 同名模块路径（与解析结果不同时）；找不到返回 None。
    """
    parts = mod_name.split('.')
    d = Path(base_dir).resolve()
    for _ in range(4):  # 最多向上找 4 级，避免一路翻到盘根
        parent = d.parent
        if parent == d:
            break
        d = parent
        cand_src = d / 'src'
        if not cand_src.is_dir():
            continue
        for ext in ('.light', '.py'):
            cand = cand_src.joinpath(*parts)
            if cand.suffix != ext:
                cand = cand.with_suffix(ext)
            if cand.is_file():
                return cand
    return None


def _warn_import_shadow(mod_name: str, mod_path, base_dir: str) -> None:
    """L-094：导入名在入口目录命中同名文件、而项目 src/ 下存在同名模块时，
    输出点名两条路径的中文诊断（禁止静默遮蔽）。

    输出到 **stderr**（stdout 是程序输出，不能被污染）；
    环境变量 `LIGHT_WARN_IMPORT_SHADOW=0` 可关闭（CI 需要绝对干净输出时用）。
    告警绝不阻断编译/解析（与 `_warn_shadow_scope` 同一口径）。

    裁决说明：采用「诊断」而非「src/ 优先」——本仓 src/ 是编译器自身 Python
    包，全局改解析优先级会劫持所有导入路径、风险不可控；先让遮蔽可见，
    由用户在源码层消歧（改名/删空壳/调整目录）。
    """
    if os.environ.get('LIGHT_WARN_IMPORT_SHADOW', '1') == '0':
        return
    try:
        shadow = _find_src_shadow(mod_name, base_dir)
        if shadow is None:
            return
        if shadow.resolve() == Path(mod_path).resolve():
            return  # 解析结果就是 src/ 那份，不构成遮蔽
        print(
            f"[L-094] 导入警告: 模块「{mod_name}」解析到 {Path(mod_path).resolve()}；"
            f"而项目 src/ 下存在同名模块 {shadow.resolve()}，可能遮蔽"
            f"（导入到空壳/错误实现时请核对此处）。",
            file=sys.stderr,
        )
    except Exception:  # noqa: BLE001 —— 告警绝不能阻断编译
        pass


def _compile_src(source: str, stdlib_dir: str | None = None,
                 file_label: str | None = None, enable_l4: bool | None = None) -> str:
    """用 src 后端编译为 Python 代码

    L-070：这里是「主文件」编译入口（`light run` 与 `light compile --backend src`
    都走它），故 is_main=True —— 产物末尾会按光明入口约定追加
    `if __name__ == '__main__': 主()`。
    依赖模块走 `_resolve_local_imports`（is_main=False），其 `主` 不被调用。

    stdlib_dir：显式 stdlib 目录（R98/D 修复），透传给生成代码引导。
    T-1869（3F）：enable_l4 控制 L4 外语嵌入块（默认关闭；None 读 LIGHT_ENABLE_L4）。
    file_label 用于错误信息里的「文件:行号」。
    """
    from ai_pyisms import check_l4_source
    from light_parser_v3 import LightParser
    from code_generator import PythonCodeGenerator

    check_l4_source(source, file_label=file_label or '<source>', enable_l4=enable_l4)
    parser = LightParser()
    module = parser.parse(source)

    # L-068：透出编译器警告（类结束标记 / 模块级函数与类成员同名预警等）
    for _w in getattr(parser, 'warnings', []) or []:
        print(_w, file=sys.stderr)
    # L-166：影子变量告警（见 _warn_shadow_scope 的说明）
    _warn_shadow_scope(module, source=source)

    generator = PythonCodeGenerator(stdlib_dir=stdlib_dir, enable_l4=enable_l4)
    code = generator.generate(module, is_main=True)
    # L-172：透出 codegen 侧编译告警（入口静默阻断等）。
    # 输出到 stderr（stdout 只放程序输出）；`LIGHT_WARN_ENTRY=0` 可关闭。
    if os.environ.get('LIGHT_WARN_ENTRY', '1') != '0':
        for _w in getattr(generator, 'compile_warnings', None) or []:
            print(_w, file=sys.stderr)
    return code


def _已安装包目录(base_dir: str):
    """R137-A：沿 `base_dir` 向上找出 `light install` 的落地目录 `<项目根>/packages/`。

    `src/package_installer.py` 把包装到 `<项目>/packages/<包名>/`，但 CLI 原先只按
    入口目录平铺查找，导致「安装成功、从项目根却 `No module named`」——这是 T12
    端到端判据（`从 <包名> 导入 <符号>` 跑通）的真实阻塞。这里只**追加**候选目录，
    不改变既有解析结果（仅当原路径全部未命中时才参与），因此对既有用例零影响。

    向上最多回溯 6 层：足够覆盖 `<项目根>/packages/` 与 `<项目根>/子目录/` 两种摆放，
    又不会一路扫到磁盘根。
    """
    from pathlib import Path
    候选 = []
    cur = Path(base_dir).resolve()
    for _ in range(6):
        pkg = cur / 'packages'
        if pkg.is_dir():
            候选.append(pkg)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return 候选


def _resolve_module_path(mod_name: str, base_dir: str):
    """把模块名解析为磁盘上的 .light / .py 文件（L-001 修复核心）。

    支持点号分层目录：
      - 平铺 `数据`              → `<base_dir>/数据.light`（或 .py）
      - 点号 `a.b.c`             → `<base_dir>/a/b/c.light`（或 .py）
      - 点号 `_import_test.数据` → `<base_dir>/_import_test/数据.light`

    原实现只认平铺 `<base_dir>/<mod_name>.light`，导致
    `从 子目录.模块 导入 符号` 永远找不到文件，运行期 `No module named`。

    R137-A 追加：`light install` 的落地布局 `<项目根>/packages/<包名>/<包名>.light`
    也纳入候选（见 `_已安装包目录`）。既有优先级不变——`base_dir` 仍排第一。
    """
    if not mod_name:
        return None
    from pathlib import Path
    parts = mod_name.split('.')
    base = Path(base_dir)

    # 候选根目录：入口目录优先，其后依次为各级 packages/ 及其同名包子目录
    候选根目录 = [base]
    for pkg_root in _已安装包目录(base_dir):
        候选根目录.append(pkg_root)
        pkg_sub = pkg_root / parts[0]
        if pkg_sub.is_dir():
            候选根目录.append(pkg_sub)

    for cand_base in 候选根目录:
        for ext in ('.light', '.py'):
            cand = cand_base.joinpath(*parts)
            if cand.suffix != ext:
                cand = cand.with_suffix(ext)
            if cand.is_file():
                return cand
    return None


def _resolve_local_imports(source: str, source_dir: str, stdlib_dir: str | None = None,
                           enable_l4: bool | None = None) -> dict:
    """解析源代码中的本地模块导入，递归查找所有 .light 依赖（含点号分层目录）。

    Returns:
        {module_name: {'code': compiled_python_code, 'source': 光明源码文本,
                       'path': 模块绝对路径}, ...}
        其中 module_name 保留原始点号形式（如 '_import_test.数据' 或 'pkg.sub.深层'），
        编译产物会被内联进主代码，import 语句随后被注释掉（见 _run_src）。
        附带 'source' 供 L-093 跨模块异常位置块归因（异常需知道每行属于哪个 .light 模块）。

    L-001 修复点：
      1. 用 `_resolve_module_path` 解析点号分层模块（a.b.c → a/b/c.light）。
      2. 子导入基于「被解析模块自身所在目录」继续查找，而非入口目录，
         使分层包内的相对点号导入也能正确定位。

    stdlib_dir：显式 stdlib 目录（R98/D 修复），透传给依赖模块的 PythonCodeGenerator，
    使依赖模块的生成代码引导也按同一 stdlib 解析地板（与 cwd 无关）。
    """
    from ai_pyisms import check_l4_source
    from light_parser_v3 import LightParser, ImportStmt
    from code_generator import PythonCodeGenerator

    parser = LightParser()
    module = parser.parse(source)
    if module is None:
        return {}

    def _collect_imports(mod):
        """从模块的 statements 中收集所有 ImportStmt"""
        result = []
        for stmt in getattr(mod, 'statements', None) or []:
            if isinstance(stmt, ImportStmt):
                result.append(stmt)
        return result

    result = {}
    visited = set()

    def _resolve_one(mod_name: str, base_dir: str):
        if mod_name in visited:
            return
        visited.add(mod_name)

        # 查找 .light / .py 文件（支持点号分层目录，L-001）
        mod_path = _resolve_module_path(mod_name, base_dir)
        if mod_path is None:
            return

        # L-094：命中入口目录同名文件、而项目 src/ 下还有同名模块时，
        # 给出点名两条路径的遮蔽诊断（禁止静默）。
        _warn_import_shadow(mod_name, mod_path, base_dir)

        mod_src = mod_path.read_text(encoding='utf-8')
        check_l4_source(mod_src, file_label=str(mod_path), enable_l4=enable_l4)
        mod_parser = LightParser()
        mod_module = mod_parser.parse(mod_src)
        if mod_module is None:
            return

        # L-166：依赖模块同样做影子变量检查（L-165 就发生在被导入的
        # mock大模型服务器.light 里，只查主文件会漏掉它）
        _warn_shadow_scope(mod_module, mod_path.name, source=mod_src)

        # 编译（T-1869：把 L4 开关透传到依赖模块）
        gen = PythonCodeGenerator(stdlib_dir=stdlib_dir, enable_l4=enable_l4)
        code = gen.generate(mod_module)

        # 递归解析子导入（L-001 修正）：
        # - 点号模块名（a.b.c）是「从项目根目录出发的绝对包路径」，
        #   必须基于入口搜索根 source_dir 解析；否则包内子模块再导入点号模块
        #   （如 pkg/sub/内嵌.light 里的 `从 pkg.sub.深层 导入`）会落到
        #   pkg/sub/pkg/sub/深层.light 这种错误目录。
        # - 平铺模块名（相对/兄弟模块）才基于「被解析模块自身所在目录」解析。
        mod_dir = str(mod_path.parent)
        for imp in _collect_imports(mod_module):
            child_mod = imp.module_name
            if child_mod not in visited and getattr(imp, 'language', None) is None:
                child_base = source_dir if ('.' in child_mod) else mod_dir
                _resolve_one(child_mod, child_base)

        # T-1816：后序写入 result（先子依赖、后当前模块）。
        # _run_src 按 result 的插入顺序把依赖代码内联到主代码之前，并把
        # `from <模块> import ...` 行注释掉（依赖「被导入符号在内联命名空间
        # 里已定义」）。若这里预序写入，入口导入 b、b 导入 c 时 result 顺序
        # 是 [b, c]，b 的模块顶层代码（含 `段落 f(级别 = 级公开)` 的默认参数
        # 在 def 时求值）会先于 c 的 `设 级公开 ...` 执行 → NameError
        # （T-1789 src 后端 `级公开` is not defined 的根因）。
        # 后序写入使顺序变为 [c, b]：被依赖者恒在依赖者之前。
        # 环（a↔b）：visited 在进入时登记，回边直接跳过，不会无限递归/丢模块；
        # result 保留回边相遇点的相对顺序（先被回边指向者、后发起回边者），
        # 环上模块顶层互相引用无法线性满足，按普通 NameError 暴露，不 RecursionError。
        # L-093：附带 .light 源码文本与路径，供跨模块异常位置块归因。
        result[mod_name] = {'code': code, 'source': mod_src,
                            'path': str(mod_path)}

    # 解析主文件的所有导入
    for imp in _collect_imports(module):
        mod_name = imp.module_name
        if getattr(imp, 'language', None) is None:
            _resolve_one(mod_name, source_dir)

    return result


def _run_src(source: str, file_path: str | None = None, stdlib_dir: str | None = None,
             用户实参: list | None = None, enable_l4: bool | None = None) -> str:
    """用 src 后端执行，返回输出（支持多模块依赖自动解析）

    stdlib_dir：显式 stdlib 目录（R98/D 修复）。传入后生成代码的引导跳过 cwd 探测、
    直接用该目录作为地板 builtins.py 来源，使 转字符串 等内置与 cwd 无关（英文 str 口径）。

    用户实参（L-262 / LH-41）：`light run <入口> -- 甲 乙` 里 `--` 之后那批实参。
    给了就把执行期（**只在此期间**）的 `sys.argv` 设成这批实参，并在此命名空间里补一个
    `用户参数` 别名 —— 于是 src 腿的 `参数列表()` / `用户参数()` 都恰好是 `['甲','乙']`，
    与原生腿 `dv_get_args`（已跳过 argv[0]）**逐元素相等**。不给（None）则口径逐字不变
    （`参数列表()` 仍是宿主 `sys.argv`，存量脚本零影响）。
    """
    import os
    from ai_pyisms import check_l4_source
    from pathlib import Path

    # T-1869（3F）：L4 开关默认关闭；入口先检查，错误带真实文件:行号
    _entry_label = file_path or '<stdin>'
    check_l4_source(source, file_label=_entry_label, enable_l4=enable_l4)

    # 解析本地模块依赖
    source_dir = os.path.dirname(os.path.abspath(file_path)) if file_path else os.getcwd()
    dep_modules = _resolve_local_imports(source, source_dir, stdlib_dir=stdlib_dir,
                                         enable_l4=enable_l4)
    # L-093：入口模块的"模块名"（用于跨模块异常位置块归因）
    entry_name = os.path.splitext(os.path.basename(file_path))[0] if file_path else '<主>'

    # 编译主文件
    main_code = _compile_src(source, stdlib_dir=stdlib_dir, file_label=_entry_label,
                             enable_l4=enable_l4)

    # 构建完整代码：依赖模块在前，主文件在后
    # 注意：生成的代码中 import 语句会引用光明模块名（如 '引擎'），
    # 而 Python 找不到这些模块。因此我们注入依赖模块的代码，
    # 并替换所有代码中的 "from 模块名 import" 为注释，
    # 因为依赖模块的代码已经定义了所有需要的符号。

    import re

    # 先收集所有代码（deps + main）到一个字符串
    combined_parts = []
    for mod_name, dep_info in dep_modules.items():
        combined_parts.append(f"# === 光明模块: {mod_name} ===\n")
        combined_parts.append(dep_info['code'])
        # L-093：每段依赖代码补「结束」标记，让 build_full_mapping_with_module
        # 的模块归属扫描在依赖段之后复位回入口模块——否则入口段的行号会被
        # 永久错记到最后一个依赖模块名下，入口自身报错时片段错锚到依赖源码。
        combined_parts.append(f"\n# === 光明模块: {mod_name} 结束 ===\n")
        combined_parts.append("\n")
    combined_parts.append(main_code)
    py_code = ''.join(combined_parts)

    # ── L-001：识别「点号 + 普通 import」(`导入 a.b.c` → `import a.b.c`) ──
    # 这类导入 Python 只会把顶层包 `a` 绑进命名空间，末段 `c` 不会绑定，
    # 导致 `c.符号` 成员访问 NameError。收集它们以便下面构造模块对象并绑定末段名。
    # （`从 a.b.c 导入 符号` 形式由下方注释替换直接把符号提到顶层，无需模块对象。）
    _dotted_plain_set = set()
    _dotted_plain_list = []  # (fullname, bind_name)
    try:
        from light_parser_v3 import LightParser as _LP, ImportStmt as _IS
        _main_ast = _LP().parse(source)
        for _stmt in getattr(_main_ast, 'statements', None) or []:
            if (isinstance(_stmt, _IS) and getattr(_stmt, 'language', None) is None
                    and getattr(_stmt, 'symbols', None) is None
                    and '.' in _stmt.module_name):
                _bind = _stmt.alias or _stmt.module_name.split('.')[-1]
                _dotted_plain_set.add(_stmt.module_name)
                _dotted_plain_list.append((_stmt.module_name, _bind))
    except Exception:
        _dotted_plain_list = []
        _dotted_plain_set = set()

    # 对所有代码，替换本地模块的 import 为注释
    # T-1816：`from 模块 import 符号 as 别名`（光明写法 `导 模块 出 符号 为 别名`）
    # 不能整行注释掉——注释后 `别名` 一个名字都没绑定，用到即 NameError。
    # 内联后 `符号` 已在命名空间里，改写为 `别名 = 符号`。
    def _rewrite_from_import(match, _mod):
        body = match.group(1)
        binds = []
        for _item in body.split(','):
            _item = _item.strip()
            _m = re.match(r'^(.*?)\s+as\s+(\S+)$', _item)
            if _m:
                _sym, _alias = _m.group(1).strip(), _m.group(2).strip()
                if _sym.isidentifier() and _alias.isidentifier():
                    binds.append(f'{_alias} = {_sym}')
        if binds:
            return '\n'.join(binds)
        return f'# 已注入: from {_mod} import ... (模块代码已内联)'

    for mod_name in dep_modules:
        py_code = re.sub(
            rf'^from\s+{re.escape(mod_name)}\s+import\s+(.*)$',
            lambda m, _mn=mod_name: _rewrite_from_import(m, _mn),
            py_code,
            flags=re.MULTILINE
        )
        # 点号普通 import 不在此处注释——下方会构造模块对象并替换该行
        if mod_name not in _dotted_plain_set:
            py_code = re.sub(
                rf'^import\s+{re.escape(mod_name)}\s*$',
                f'# 已注入: import {mod_name} (模块代码已内联)',
                py_code,
                flags=re.MULTILINE
            )

    # 执行
    output_lines = []
    import sys as _sys
    def _capture_print(*args, **kwargs):
        line = ' '.join(str(a) for a in args)
        output_lines.append(line)
        # 实时输出并立即刷新，避免运行中途异常导致缓冲内容（已打印的部分）丢失
        print(*args, **kwargs)
        _sys.stdout.flush()

    namespace = {'print': _capture_print, '__name__': '__main__'}
    if file_path:
        namespace['__file__'] = os.path.abspath(file_path)
    # L-262：`用户参数` 是 `参数列表()` 的显式别名。地板 builtins.py 里没有它时
    # （main 上 LH-05 的别名未落地），这里按同一份「本次用户实参」兜底绑定，
    # 保证「同一条源码换后端不 NameError」。有用户实参时两者同源；没有时
    # 两者都是宿主 sys.argv（口径与 `参数列表()` 一致）。
    用户实参_ = list(用户实参) if 用户实参 is not None else None
    namespace['用户参数'] = lambda: (
        list(sys.argv) if 用户实参_ is None else list(用户实参_)
    )
    # 添加源文件目录到 Python 路径，确保 `导入 Python:` 能找到本地 .py 模块
    import sys
    sys.path.insert(0, source_dir)

    # ── L-001：为「点号普通 import」构造真正的模块对象并绑定末段名 ──
    # `导入 a.b.c` 生成 `import a.b.c`，Python 只绑定顶层包 `a`，末段 `c` 不绑定。
    # 这里把内联的模块代码执行进一个 ModuleType，注册进 sys.modules，并把末段名
    # （或 as 别名）绑定进执行命名空间，使 `c.符号` / `别名.符号` 成员访问可用。
    import types as _types
    for _full, _bind in _dotted_plain_list:
        _code = dep_modules.get(_full, {}).get('code')
        if _code is None:
            continue
        _mod = _types.ModuleType(_full)
        _path = _resolve_module_path(_full, source_dir)
        if _path is not None:
            _mod.__file__ = str(_path)
        # 执行内联代码进独立模块命名空间（借 __file__ 让 stdlib 引导找到正确 stdlib）
        try:
            exec(compile(_code, _full, 'exec'), _mod.__dict__)
        except Exception:
            pass
        _sys.modules[_full] = _mod
        # 建立父包链，使 `a` / `a.b` 也可被访问
        _parts = _full.split('.')
        for _i in range(len(_parts) - 1):
            _pname = '.'.join(_parts[:_i + 1])
            _pm = _sys.modules.get(_pname)
            if _pm is None:
                _pm = _types.ModuleType(_pname)
                _sys.modules[_pname] = _pm
            _child = '.'.join(_parts[:_i + 2])
            if _child not in _sys.modules:
                _sys.modules[_child] = _mod
            setattr(_pm, _parts[_i + 1], _sys.modules[_child])
        # 末段 / 别名 绑定进执行命名空间，使 `c.符号` / `别名.符号` 可用
        namespace[_bind] = _mod
        # 同时把顶层包名（如 `pkg`）绑进命名空间，使 `pkg.sub.深层.符号`
        # 这类全路径成员访问也可用（Python 的 `import a.b.c` 本就只绑顶层包）。
        _top = _parts[0]
        if _top in _sys.modules:
            namespace[_top] = _sys.modules[_top]
        # 中性化原 import 行（模块对象已注册，无需 Python 再次发起 import）
        py_code = re.sub(
            rf'^import\s+{re.escape(_full)}(\s+as\s+\w+)?\s*$',
            f'# 已内联: import {_full} (模块对象已注册，"{_bind}" 已绑定)',
            py_code,
            flags=re.MULTILINE
        )

    # L-262：带 `--` 用户实参时，本次执行期内的 sys.argv 就是这批实参
    # （`参数列表()` 读 sys.argv，地板与内联模块都看同一份），跑完（含异常路径）还原。
    _argv原值 = list(sys.argv)
    if 用户实参_ is not None:
        # 口径：`参数列表()` 在地板就是 `sys.argv` 整表，故这里把整表设成用户实参
        # （不再是宿主 argv），于是 `参数列表()` == `用户参数()` == ['甲','乙']，
        # 与原生腿 dv_get_args 跳过 argv[0] 后的结果逐元素相等。
        sys.argv = list(用户实参_)
    try:
        exec(py_code, namespace)
    except Exception:
        # L-061：把生成代码挂到异常对象上，供 format_error 解析 LIGHT_SRC 行号映射，
        # 将 traceback 的 .py 行号还原为光明源码行号（非 SRC 后端无此属性）。
        # L-093：同时挂上「模块名 -> 光明源码」映射，使跨模块异常能定位到真实抛出
        # 模块（而非入口调用点）。py_code 已含 `# === 光明模块: X ===` 标记，
        # error_formatter.build_full_mapping_with_module 据此把 py 行号归到具体模块。
        _exc = sys.exc_info()[1]
        if _exc is not None:
            try:
                _exc._light_py_code = py_code
                _modules = {entry_name: source}
                for _n, _i in dep_modules.items():
                    _modules[_n] = _i.get('source', '')
                _exc._light_modules = _modules
                _exc._light_entry_name = entry_name
                # L-093：附带「模块名 -> 磁盘路径」，供错误标注显示真实文件路径。
                _exc._light_module_paths = {entry_name: file_path} if file_path else {}
                for _n, _i in dep_modules.items():
                    _p = _i.get('path')
                    if _p:
                        _exc._light_module_paths[_n] = _p
            except Exception:
                pass
        raise
    finally:
        # L-262：还原 sys.argv（只在本次执行期间设过；没设过时还原成同一份清单，无副作用）
        if 用户实参_ is not None:
            sys.argv = _argv原值
        # 执行后移除临时路径，避免影响后续调用
        if sys.path[0] == source_dir:
            sys.path.pop(0)
    return '\n'.join(output_lines)


def _tokens_src(source: str) -> list:
    """用 src 后端获取 Token 流"""
    from lexer import Lexer
    lexer = Lexer()
    return lexer.tokenize(source)


def _ast_src(source: str):
    """用 src 后端构建并打印 AST"""
    from light_parser_v3 import LightParser
    parser = LightParser()
    module = parser.parse(source)
    _print_ast(module)


# ═══════════════════════════════════════════════════════════════════
# 通用工具
# ═══════════════════════════════════════════════════════════════════

def _print_ast(node, indent=0):
    """递归打印 AST 节点"""
    prefix = "  " * indent
    node_type = type(node).__name__
    print(f"{prefix}{node_type}")

    if hasattr(node, '__dict__'):
        for key, value in node.__dict__.items():
            if isinstance(value, list):
                print(f"{prefix}  {key}:")
                for item in value:
                    if hasattr(item, '__dict__'):
                        _print_ast(item, indent + 2)
                    else:
                        print(f"{'  ' * (indent + 2)}{item}")
            elif hasattr(value, '__dict__'):
                print(f"{prefix}  {key}:")
                _print_ast(value, indent + 2)
            elif value is not None:
                print(f"{prefix}  {key}: {value}")


_SMART_DIRECTIVE_RE = re.compile(
    r"^[ \t]*#[ \t]*@智能弹性[ \t]*(开|关|on|off)", re.IGNORECASE)
# 与 smart_primitives._TRUTHY 保持同步；这里只做快判，方向是「宁可多重解析一次」
_SMART_TRUTHY = frozenset({"1", "on", "true", "yes", "开", "启用"})


def _smart_elastic_maybe_on(text: str) -> bool:
    """零依赖快判：默认关闭时返回 False，从而连 smart_primitives 都不 import。

    快判只认三种信号：文件头指令、LIGHT_SMART_ELASTIC 显式真值、
    LIGHT_SMART_ELASTIC_MAP 存在（自定义表内 enabled 可能为 true）。
    真正的开关裁决仍在 smart_primitives.resolve_config，快判误判只会多重解析一次。
    """
    for line in text.splitlines()[:30]:
        m = _SMART_DIRECTIVE_RE.match(line.lstrip("\ufeff"))
        if m:
            return m.group(1).lower() in ("开", "on")
    if "LIGHT_SMART_ELASTIC_MAP" in os.environ:
        return True
    return os.environ.get("LIGHT_SMART_ELASTIC", "").strip().lower() in _SMART_TRUTHY


#: 源码解码（T-0787）。UTF-8 BOM 是合法的文件前缀，主流工具链都静默剥离；
#: 剩下唯一接受的编码就是 UTF-8。探测到别的编码只用于**把话说清楚**，
#: 不做「猜对了就编」——猜错会让用户拿到一堆莫名其妙的中文语法错误。
_UTF8_BOM = b'\xef\xbb\xbf'


def _解码源码(原始: bytes):
    """bytes → ``(源码文本, 实际编码)``。

    返回的编码取值：``UTF-8`` / ``UTF-8（带 BOM）`` / ``GB18030`` / ``未知``。
    只有前两种是**可以编译**的；后两种调用方必须报 L1008 而不是继续往下跑。
    BOM 在解码前剥掉，源码里不会留下 U+FEFF（否则首列就是「未知字符」，
    把编码问题伪装成词法错误）。
    """
    if 原始.startswith(_UTF8_BOM):
        try:
            return 原始[len(_UTF8_BOM):].decode('utf-8'), 'UTF-8（带 BOM）'
        except UnicodeDecodeError:
            return '', '未知'
    try:
        return 原始.decode('utf-8'), 'UTF-8'
    except UnicodeDecodeError:
        pass
    # 中文 Windows 记事本/Excel 最常见的另一种存盘方式。只用标准库试解码，
    # 目的是给出「探测到 GB18030，另存为 UTF-8」这种可操作的话，不引入 chardet。
    for 编码 in ('gb18030', 'gbk'):
        try:
            return 原始.decode(编码), 'GB18030'
        except UnicodeDecodeError:
            continue
    return '', '未知'


def _编码错误提示(编码: str, file_path: str = '') -> str:
    """把「不是 UTF-8」翻译成一句能直接照做的话（带位置，方便 agent 定位）。"""
    位置 = f'（{file_path}）' if file_path else ''
    探测 = f'探测到 {编码}' if 编码 and 编码 != '未知' else '无法按 UTF-8 解码'
    return (f'源码不是 UTF-8 编码{位置}：{探测}。'
            f'请用记事本 / VS Code 另存为 UTF-8（带不带 BOM 都可以）后重跑；'
            f'GBK 源码需要先转成 UTF-8。')


def _read_source(file_path: str) -> str:
    """读取源代码文件"""
    path = Path(file_path)
    if not path.exists():
        print(f"错误: 文件不存在: {file_path}", file=sys.stderr)
        sys.exit(1)
    文本, 编码 = _解码源码(path.read_bytes())
    if not 编码.startswith('UTF-8'):
        print(f"错误（{_ENCODING_CODE}）: {_编码错误提示(编码, file_path)}",
              file=sys.stderr)
        sys.exit(1)
    text = 文本
    # 智能原语弹性适配层（L1 前端）：默认关闭，仅 LIGHT_SMART_ELASTIC=1 或
    # 文件头「# @智能弹性 开」时生效；不启用时源码对象原样返回。
    # 只做文本级标识符归一化，不改 keywords.py / lexer / parser / codegen。
    if _smart_elastic_maybe_on(text):
        try:
            from smart_primitives import apply_smart_elastic
            text = apply_smart_elastic(text, file_path=str(path))
        except ImportError:
            pass
        except Exception as exc:     # 弹性层任何故障都不得让编译器崩溃
            print(f"[智能弹性·warning] 已跳过（{exc.__class__.__name__}: {exc}）",
                  file=sys.stderr)
    return text


# ═══════════════════════════════════════════════════════════════════
# 子命令实现
# ═══════════════════════════════════════════════════════════════════

def cmd_harness(args):
    """light harness run：deepseek-harness MVP 的 CLI 包装（第五轮 D5）。

    把 --channel/--eval-set/--report/--concurrency/--rate/--retries/--delay 映射成
    HARNESS_* 环境变量，转发到 examples/harness/评测驱动.light 的 run。
    评测驱动.light 是 D5 的端到端主入口（读 JSONL → 并发跑 LLM → 打分 →
    Markdown+JSON 报告），CLI 包装只是让它有一个干净的入口，不重复实现。

    `--channel real` 走真实 DeepSeek（第六轮把真实通道从「临时文件跑完即删」
    改成常驻可选后端）；缺 DEEPSEEK_API_KEY 时驱动直接退 2，不降级回 mock。
    """
    if getattr(args, 'harness_cmd', None) != 'run':
        print("用法: light harness run [--channel mock|real] [--eval-set 路径] "
              "[--report 前缀] [--concurrency N] [--rate N] [--retries N] [--delay 秒] "
              "[--mode single|agent] [--tools off|on] [--price-in 单价] [--price-out 单价]",
              file=sys.stderr)

        sys.exit(1)

    评测驱动 = os.path.join(_PROJECT_DIR, "examples", "harness", "评测驱动.light")
    if not os.path.exists(评测驱动):
        print(f"错误: 未找到 harness 主入口 {评测驱动}", file=sys.stderr)
        sys.exit(2)
    # 参数 → 环境变量（未传的参数不覆盖，让 评测驱动.light 用它的默认值）
    参数表 = [
        ("channel", "HARNESS_CHANNEL"),
        ("eval_set", "HARNESS_EVAL_SET"),
        ("report", "HARNESS_REPORT"),
        ("concurrency", "HARNESS_CONCURRENCY"),
        ("rate", "HARNESS_RATE"),
        ("retries", "HARNESS_RETRIES"),
        ("delay", "HARNESS_DELAY_SEC"),
        # 第七轮 §4.2 冻结的三组：语义归 C7/D7，转发归 A7。
        # A7 排在合并顺序第 2 位，C7/D7 在后面，所以这里先只保证
        # 「参数被转发成正确的环境变量」，`.light` 侧何时消费与本条无关。
        ("mode", "HARNESS_MODE"),
        ("tools", "HARNESS_TOOLS"),
        ("price_in", "HARNESS_PRICE_IN"),
        ("price_out", "HARNESS_PRICE_OUT"),
    ]


    for 属性, 环境名 in 参数表:
        值 = getattr(args, 属性, None)
        # 注意判空口径：`if 值:` 会把 `--delay 0`、`--rate 0` 这类**有意义的 0**
        # 当假值静默丢弃，于是用户以为自己关掉了延迟、实际跑的是驱动默认 0.2s。
        # 只有「没传」才不覆盖，传了就一律转发。
        if 值 is not None:
            os.environ[环境名] = 值

    # 复用 cmd_run 的执行链路（src 后端，依赖内联 + import hook）
    run_args = argparse.Namespace(
        file=评测驱动,
        backend=args.backend,
        watch=False,
        verbose=args.verbose,
    )
    cmd_run(run_args)


def _ensure_native_builtin_aliases():
    """T-0587：原生编译前安装 `印` → `打印` 兼容别名（幂等）。

    只在 native/llvm-typed 入口调用；src 转译腿、ANTLR 腿与基准 runner 不受影响。
    """
    try:
        from src.c_backend import install_native_builtin_aliases
    except ImportError:
        from c_backend import install_native_builtin_aliases
    install_native_builtin_aliases()


def _native_backend_compile(file_path: str, backend: str, out_base: str,
                            opt_level: int, verbose: bool, optimize_size: bool = False):
    """走生产路径把 .light 编成可执行文件，返回 exe 路径

    与 `cmd_compile` 用的是同一批入口（`compile_light_typed`），
    刻意不另开一条链路：`run --backend native` 必须和
    `compile --backend native` 编出来的是同一个东西（B9 S1 2.2）。

    `native` 与 `llvm-typed` 等价，都走 `compile_light_typed`；
    `--backend llvm`（string 腿，引用不存在的 runtime.c）已在 B9 删除，不接受该值。
    """
    _ensure_native_builtin_aliases()
    try:
        from src.llvm.compiler import compile_light_typed
    except ImportError:
        try:
            from llvm.compiler import compile_light_typed
        except ImportError:
            from ..llvm.compiler import compile_light_typed

    return compile_light_typed(file_path, out_base, verbose=verbose,
                              optimize_level=opt_level, optimize_size=optimize_size)


def _run_native(args):
    """原生后端的 run：编译到临时目录 → 执行产物 → 透传退出码

    三条硬口径：
    1. **产物一律落 `tempfile.TemporaryDirectory()`**，不写源码树（`.ll`/`.o`/
       `.exe` 都在临时目录里生灭）。
    2. **退出码原样透传**：源码里 `退出(3)` → 本命令 rc == 3。
       不做 `rc in [0,1]` 那种「反正非崩就算过」的处理。
    3. 编译失败时给一行人能读的错误（clang 的 stderr 摘要），
       traceback 只在 `--verbose` 下出现。
    """
    import tempfile

    opt_level = 2
    optimize_size = False
    优化 = getattr(args, 'optimize', None)
    if 优化 in ('Os', 'Oz'):
        optimize_size = True
    elif 优化 and 优化.startswith('O'):
        try:
            opt_level = int(优化[1:])
        except ValueError:
            opt_level = 2

    源文件 = args.file
    if not os.path.exists(源文件):
        print(f"错误: 文件不存在 {源文件}", file=sys.stderr)
        sys.exit(1)

    # T-1869（3F）：原生腿同样受统一 L4 开关约束；默认关闭按统一错误报出，
    # 显式开启后对不支持的 L4 语言给明确诊断（不静默回退 Python）。
    try:
        from ai_pyisms import check_l4_native_source
        check_l4_native_source(_read_source(源文件), file_label=源文件,
                               enable_l4=getattr(args, 'enable_l4', None))
    except Exception as e:
        print(f"原生编译失败（--backend {args.backend}）: {e}", file=sys.stderr)
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)

    with tempfile.TemporaryDirectory(prefix='light_native_') as 临时目录:
        产物基名 = os.path.join(临时目录, Path(源文件).stem)


        try:
            exe = _native_backend_compile(源文件, args.backend, 产物基名,
                                          opt_level, args.verbose,
                                          optimize_size)
        except Exception as e:
            print(f"原生编译失败（--backend {args.backend}）: {e}", file=sys.stderr)
            if args.verbose:
                import traceback
                traceback.print_exc()
            sys.exit(1)

        if not os.path.exists(exe):
            print(f"原生编译未产出可执行文件: {exe}", file=sys.stderr)
            sys.exit(1)

        # 不捕获子进程输出：让它直接写到本进程的 stdout/stderr，
        # 避免多一层编码转换（中文输出在 Windows 控制台上尤其容易被打坏）。
        # `--` 之后的用户实参必须**真的传到产物命令行**上 —— 原生产物是
        # 独立进程，argv[0] 是它自己的路径，实参只有真传进去才在 argv[1:] 里。
        # （runtime 的 dv_get_args 已跳过 argv[0]，跨腿口径与转译腿一致。）
        结果 = subprocess.run([exe] + _当前用户实参())
        sys.stdout.flush()
        if 结果.returncode != 0:
            sys.exit(结果.returncode)




def cmd_run(args):
    """运行光明源代码（默认按 D7 走原生 X；--backend src 永久保留，需要 Python）"""
    from enhanced_errors import format_error

    if args.backend in ('native', 'llvm-typed'):
        # 原生后端不是解释执行：编译到临时目录再跑产物（ADR-2B X 核心入口）
        if args.watch:
            print("错误: --watch 不支持原生后端（native/llvm-typed）", file=sys.stderr)
            sys.exit(1)
        if not os.path.exists(args.file):
            print(f"错误: 文件不存在 {args.file}", file=sys.stderr)
            sys.exit(1)
        # T-1869（3F）：ADR-2D 的原生默认路径（native_runner）同样先走统一 L4 门禁：
        # 默认关闭在编译期报错；显式开启后对不支持的 L4 语言给明确诊断（不静默回退 Python）。
        try:
            from ai_pyisms import check_l4_native_source
            check_l4_native_source(_read_source(args.file), file_label=args.file,
                                   enable_l4=getattr(args, 'enable_l4', None))
        except Exception as e:
            print(f"原生编译失败（--backend {args.backend}）: {e}", file=sys.stderr)
            if args.verbose:
                import traceback
                traceback.print_exc()
            sys.exit(1)
        try:
            from src.indep.native_runner import run_native_args as _run_native_args
        except Exception:
            try:
                from indep.native_runner import run_native_args as _run_native_args
            except Exception:
                _run_native(args)
                return
        rc = _run_native_args(args, capture=False)
        if rc:
            sys.exit(rc)
        return

    if args.backend == 'src' and not _require_python_for_src():
        sys.exit(1)

    if args.watch:

        from file_watcher import run_with_watch
        run_with_watch(args.file, backend=args.backend)
        return

    source = _read_source(args.file)

    try:
        if args.backend == 'src':
            # 输出已由 _run_src 实时打印（含异常前的部分），不再二次打印
            _run_src(source, file_path=args.file,
                     stdlib_dir=getattr(args, 'stdlib_dir', None),
                     用户实参=getattr(args, '用户实参', None),
                     enable_l4=getattr(args, 'enable_l4', None))
        else:
            from ai_pyisms import check_l4_source
            check_l4_source(source, file_label=args.file,
                            enable_l4=getattr(args, 'enable_l4', None))
            _run_antlr(source)

    except SystemExit:
        # 运行期若经 光明 运行时走到 sys.exit（含非零码，代表运行期错误），
        # 必须原样上浮，不能当作成功（rc==0 会被护栏误判为通过）。
        raise
    except Exception as e:
        # 运行期错误（越界/除零/NameError…）必须「浮出水面」：打 stderr 且返回非零 rc，
        # 否则护栏（组合.py `_成功` / 冒烟.py）依赖的「rc==0 且 非空 stdout」会把它误判为成功。
        # L-061：把 _run_src 挂到异常上的生成代码传给 format_error，用于 LIGHT_SRC
        # 行号映射归因（非 SRC 后端/无生成代码时 py_code=None，退回原逻辑）。
        _py = getattr(e, '_light_py_code', None)
        print(format_error(source, e, py_code=_py, file_path=args.file), file=sys.stderr)
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)


def cmd_compile(args):
    """编译光明源代码（默认按 D7 走原生 Y；--backend src 才生成 Python 文件，需要 Python）"""
    if args.backend == 'src' and not _require_python_for_src():
        sys.exit(1)
    source = _read_source(args.file)

    # 解析优化级别（'O0' -> 0, 'O1' -> 1, etc.；'Os'/'Oz' -> 体积优化）
    opt_level = 2
    optimize_size = False
    if args.optimize in ('Os', 'Oz'):
        optimize_size = True
    elif args.optimize and args.optimize.startswith('O'):
        try:
            opt_level = int(args.optimize[1:])
        except ValueError:
            opt_level = 2

    # 原生后端（native / llvm-typed，同一生产路径：compile_light_typed）。
    # --backend llvm（string 死腿，引用不存在的 runtime.c）已在 B9 S1 2.1 删除。
    if args.backend in ('native', 'llvm-typed'):
        try:
            from ai_pyisms import check_l4_native_source
            check_l4_native_source(source, file_label=args.file,
                                   enable_l4=getattr(args, 'enable_l4', None))
        except Exception as e:
            print(f"原生（{args.backend}）编译错误: {e}", file=sys.stderr)
            if args.verbose:
                import traceback
                traceback.print_exc()
            sys.exit(1)
        _ensure_native_builtin_aliases()
        try:
            from src.llvm.compiler import compile_light_typed, get_exe_extension
        except ImportError:
            try:
                from llvm.compiler import compile_light_typed, get_exe_extension
            except ImportError:
                from ..llvm.compiler import compile_light_typed, get_exe_extension
        # 默认输出名用平台扩展名（Windows .exe / 其他无后缀），不再硬编码 .exe（B9 S1 2.2）
        output = args.output or (Path(args.file).stem + get_exe_extension())
        try:
            compile_light_typed(args.file, output, verbose=args.verbose,
                               optimize_level=opt_level,
                               optimize_size=optimize_size, debug=args.debug)
            return
        except Exception as e:
            print(f"原生（{args.backend}）编译错误: {e}", file=sys.stderr)
            if args.verbose:
                import traceback
                traceback.print_exc()
            sys.exit(1)

    if args.backend != 'src':
        from ai_pyisms import check_l4_source
        try:
            check_l4_source(source, file_label=args.file,
                            enable_l4=getattr(args, 'enable_l4', None))
        except Exception as e:
            print(f"编译错误: {e}", file=sys.stderr)
            if args.verbose:
                import traceback
                traceback.print_exc()
            sys.exit(1)

    try:
        if args.backend == 'src':
            py_code = _compile_src(source, file_label=args.file,
                                   enable_l4=getattr(args, 'enable_l4', None))
        else:
            # ANTLR 后端：使用 code_generator_unified 生成 Python
            from light_visitor import LightParser
            from code_generator_unified import UnifiedCodeGenerator

            # 预处理 v3 语法
            processed_source = _preprocess_v3(source)

            parser = LightParser()
            module = parser.parse(processed_source)
            if module is None:
                errors = '\n'.join(parser.errors)
                raise RuntimeError(f"解析失败:\n{errors}")
            generator = UnifiedCodeGenerator()
            py_code = generator.generate(module)

    except Exception as e:
        print(f"编译错误: {e}", file=sys.stderr)
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)

    # 确定输出路径
    output_path = args.output or (Path(args.file).stem + '.py')
    output_path = Path(output_path)

    # 如果目标是 .exe，使用 PyInstaller 打包
    if output_path.suffix.lower() == '.exe':
        _compile_to_exe(py_code, output_path, args)
    else:
        output_path.write_text(py_code, encoding='utf-8')
        print(f"编译成功: {args.file} -> {output_path}")


def _compile_to_exe(py_code: str, exe_path: Path, args):
    """使用 PyInstaller 将 Python 代码打包为 .exe"""
    import tempfile
    import subprocess
    import shutil

    exe_name = exe_path.stem
    exe_dir = exe_path.parent.resolve()

    # 写入临时 .py 文件
    py_path = exe_dir / f"{exe_name}.py"
    py_path.write_text(py_code, encoding='utf-8')
    print(f"生成 Python 代码: {py_path}")

    # 调用 PyInstaller 打包
    print(f"正在打包为 .exe（使用 PyInstaller）...")
    try:
        result = subprocess.run(
            [
                sys.executable, '-m', 'PyInstaller',
                '--onefile', '--console',
                '--name', exe_name,
                '--distpath', str(exe_dir),
                '--workpath', str(exe_dir / 'build'),
                '--specpath', str(exe_dir / 'build'),
                str(py_path),
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=str(exe_dir),
        )
        if result.returncode != 0:
            # 输出 PyInstaller 的错误信息
            error_msg = result.stderr or result.stdout
            if error_msg:
                # 只显示最后几行关键错误
                lines = error_msg.strip().split('\n')
                error_detail = '\n'.join(lines[-10:])
                print(f"PyInstaller 错误:\n{error_detail}", file=sys.stderr)
            raise RuntimeError(f"PyInstaller 打包失败 (exit code {result.returncode})")

        # 清理构建文件
        build_dir = exe_dir / 'build'
        if build_dir.exists():
            shutil.rmtree(build_dir, ignore_errors=True)

        print(f"编译成功: {args.file} -> {exe_path}")

    except FileNotFoundError:
        print("错误: 未找到 PyInstaller。请运行: pip install pyinstaller", file=sys.stderr)
        print(f"已生成 Python 文件: {py_path}，可直接用 python 运行", file=sys.stderr)
        sys.exit(1)


def cmd_ast(args):
    """显示 AST"""
    if getattr(args, 'json', False):
        sys.exit(_ast_json(args))
    source = _read_source(args.file)

    try:
        if args.backend == 'src':
            _ast_src(source)
        else:
            _ast_antlr(source)
    except Exception as e:
        print(f"AST 错误: {e}", file=sys.stderr)
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)


def cmd_tokens(args):
    """显示 Token 流"""
    source = _read_source(args.file)

    try:
        tokens = _tokens_src(source)
        print("Token 流:")
        print("-" * 60)
        for i, token in enumerate(tokens, 1):
            print(f"{i:3d}. {token}")
    except Exception as e:
        print(f"Token 分析错误: {e}", file=sys.stderr)
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)


def cmd_check(args):
    """语法检查：解析源代码但不执行"""
    # 机器可读路径（R222/T-0382）：stdout 只有一个 JSON 对象，rc 0/1/2。
    # 没带 --json 时继续走下面的原有文本路径，输出与退出码逐字不变。
    if getattr(args, 'json', False):
        sys.exit(_check_json(args))

    from enhanced_errors import format_error
    source = _read_source(args.file)

    # --partial（R222/T-0382）：只解析、不要求整文件闭合——按可解析的最长
    # 前缀检查，未闭合尾巴只在 stderr 提示，不 fail。不带 --partial 时行为不变。
    if getattr(args, 'partial', False):
        source, closed, total = _partial_prefix(source)
        if closed < total:
            print(f"⚠ 部分检查（--partial）：第 {closed + 1} 行起内容尚未闭合，"
                  f"只检查前 {closed}/{total} 行", file=sys.stderr)

    errors = []
    warnings = []
    module = None

    try:
        if args.backend == 'src':
            from light_parser_v3 import LightParser
            parser = LightParser()
            module = parser.parse(source)
            # L-068：透出编译器警告（类结束标记 / 模块级函数与类成员同名预警等）
            for _w in getattr(parser, 'warnings', []) or []:
                warnings.append(_w)
            if module is None:
                first_unparsed = None
                for i in range(parser.pos, len(parser.tokens)):
                    t = parser.tokens[i]
                    if t.type.name not in ('NEWLINE', 'DEDENT', 'INDENT', 'DOT', 'EOF'):
                        first_unparsed = t
                        break
                if first_unparsed:
                    err_msg = f"解析失败：无法识别语法 '{first_unparsed.value}'"
                    formatted = format_error(source, Exception(err_msg), first_unparsed.line, first_unparsed.col)
                    errors.append(formatted)
                else:
                    errors.append("解析失败：返回空模块")
            else:
                # 检查是否有未消费的实质性 token（解析器提前停止）
                first_unparsed = None
                for i in range(parser.pos, len(parser.tokens)):
                    t = parser.tokens[i]
                    if t.type.name not in ('NEWLINE', 'DEDENT', 'INDENT', 'DOT', 'EOF'):
                        first_unparsed = t
                        break
                if first_unparsed:
                    err_msg = f"解析失败：无法识别语法 '{first_unparsed.value}'"
                    formatted = format_error(source, Exception(err_msg), first_unparsed.line, first_unparsed.col)
                    errors.append(formatted)
        else:
            from light_visitor import LightParser
            from code_generator_unified import UnifiedCodeGenerator
            processed_source = _preprocess_v3(source)
            parser = LightParser()
            module = parser.parse(processed_source)
            if module is None:
                for err in parser.errors:
                    errors.append(err)
    except Exception as e:
        # 使用增强错误格式化器
        try:
            formatted = format_error(source, e)
            errors.append(formatted)
        except Exception:
            errors.append(str(e))

    # 解析通过 ≠ 能跑：再走一遍代码生成，拦截「check 通过但 run 失败」的情况
    if not errors and module is not None and args.backend == 'src':
        try:
            from code_generator import PythonCodeGenerator
            generated = PythonCodeGenerator().generate(module)
            try:
                compile(generated, args.file, 'exec')
            except SyntaxError as se:
                errors.append(
                    f"代码生成结果非法（生成的 Python 无法编译）：{se.msg}"
                    f"（生成代码第 {se.lineno} 行）"
                )
        except Exception as e:
            errors.append(f"代码生成失败：{type(e).__name__}: {e}")

    # 简单统计
    lines = source.split('\n')
    def _is_comment_line(l):
        s = l.strip()
        return s.startswith('#') or s.startswith('//')
    stats = {
        'total_lines': len(lines),
        'code_lines': sum(1 for l in lines if l.strip() and not _is_comment_line(l)),
        'comment_lines': sum(1 for l in lines if _is_comment_line(l)),
    }

    print(f"📄 检查文件: {args.file}")
    print(f"   总行数: {stats['total_lines']}")
    print(f"   代码行: {stats['code_lines']}")
    print(f"   注释行: {stats['comment_lines']}")

    # T-0464：--strict（默认关）额外把别名/中文标点/省略类型作为 warning 输出。
    # 放在错误清单之前：语法错误与「非规范写法」经常同时出现，两段都要能看见。
    if getattr(args, 'strict', False):
        _print_strict_warnings(source)

    if errors:
        print(f"\n❌ 发现 {len(errors)} 个错误:")
        for err in errors:
            print(f"  {err}")
        sys.exit(1)
    else:
        print(f"\n✅ 语法检查通过，未发现错误。")

    # L-068：编译器警告（非致命，仅提示）
    if warnings:
        print(f"\n⚠ 警告 ({len(warnings)} 个):")
        for w in warnings:
            print(f"  {w}")

    # 默认启用类型检查（除非显式指定 --no-type-check）
    if not getattr(args, 'no_type_check', False):
        _run_type_check(source, getattr(args, 'type_check', '表达式'), args.file, suppress=set(warnings))


def _run_type_check(source: str, level_str: str, file_path: str, suppress: set = None):
    """运行类型检查并输出结果"""
    from compiler import LightCompiler
    from core.config import TypeCheckLevel
    from enhanced_errors import format_error

    level_map = {
        '签名': TypeCheckLevel.SIGNATURE, 'signature': TypeCheckLevel.SIGNATURE,
        '变量': TypeCheckLevel.VARIABLE, 'variable': TypeCheckLevel.VARIABLE,
        '表达式': TypeCheckLevel.EXPRESSION, 'expression': TypeCheckLevel.EXPRESSION,
    }
    level = level_map.get(level_str, TypeCheckLevel.EXPRESSION)

    # 创建编译器实例并配置类型检查级别
    compiler = LightCompiler()
    compiler._config.type_check_level = level

    # 解析并运行类型检查
    try:
        result = compiler.compile(source, optimize=False)
    except Exception as e:
        print(format_error(source, e), file=sys.stderr)
        sys.exit(1)

    print(f"\n━━━ 类型检查（级别: {level_str}）━━━")

    # L-068 去重：语法检查阶段已打印的编译器警告（如类结束/模块级同名函数预警）
    # 在类型检查阶段会经 compiler.parse_raw 再次汇总，这里剔除已展示项，避免重复。
    shown = [w for w in compiler.warnings if w not in (suppress or set())]
    if shown:
        print(f"\n⚠ 警告 ({len(shown)} 个):")
        for w in shown:
            print(f"  {w}")

    type_errors = [e for e in compiler.errors if '类型错误' in e]
    if type_errors:
        print(f"\n❌ 类型错误 ({len(type_errors)} 个):")
        for e in type_errors:
            # 尝试提取行号并显示源码上下文
            import re
            line_match = re.search(r'第(\d+)行', e)
            if line_match:
                line_num = int(line_match.group(1))
                formatted = format_error(source, Exception(e), line_num)
                print(f"  {formatted}")
            else:
                print(f"  {e}")
        sys.exit(1)
    else:
        print("✅ 类型检查通过")


def cmd_type_check(args):
    """独立类型检查命令"""
    source = _read_source(args.file)
    _run_type_check(source, args.level, args.file)


def cmd_init(args):
    """初始化光明项目"""
    from templates import create_project, list_templates

    project_name = args.name
    project_dir = Path(project_name)

    if project_dir.exists():
        print(f"错误: 目录已存在: {project_dir}", file=sys.stderr)
        sys.exit(1)

    project_dir.mkdir(parents=True)

    template = create_project(project_dir, args.template)

    print(f"✅ 项目 '{project_name}' 初始化完成")
    print(f"   模板: {template.name} ({template.description})")
    print(f"   目录: {project_dir.resolve()}")
    print(f"   配置: light.json")
    print(f"   入口: 主.light")
    print(f"   目录结构:")
    print(f"     {project_name}/")
    print(f"     ├── light.json      项目配置文件")
    print(f"     ├── 主.light        入口文件")
    print(f"     ├── src/            源代码目录")
    print(f"     └── tests/          测试目录")
    print(f"\n可用命令:")
    print(f"   light pkg run                  运行项目")
    print(f"   light pkg build                编译项目")
    print(f"   light run {project_name}/主.light      直接运行入口")
    print(f"\n可用模板:")
    for t in list_templates():
        print(f"   {t['name']:8} - {t['description']}")


def _load_lightpub_index():
    """加载 lightpub 包索引"""
    try:
        from stdlib.lightpub.__index__ import PACKAGES, CATEGORIES, PRIORITY
        return PACKAGES, CATEGORIES, PRIORITY
    except ImportError:
        try:
            sys.path.insert(0, os.path.join(_PROJECT_DIR, 'stdlib'))
            from lightpub.__index__ import PACKAGES, CATEGORIES, PRIORITY
            return PACKAGES, CATEGORIES, PRIORITY
        except ImportError:
            return {}, {}, {}


CATEGORY_NAMES = {
    'dev': '开发工具', 'net': '网络通信', 'database': '数据库',
    'security': '安全加密', 'language': '语言特性', 'media': '多媒体',
    'graphics': '图形渲染', 'infrastructure': '基础设施', 'output': '输出生成',
}


def cmd_pkg_search(args):
    """按关键词搜索 lightpub 包"""
    # 远程搜索
    if getattr(args, 'remote', False):
        from package_installer import PackageInstaller
        project_root = Path(getattr(args, 'project', '.')).resolve()
        # R144-E：不传 --registry-url 时按区域走默认远端（默认 domestic=gitcode），
        # 取代原先硬编码的 http://localhost:8000；非法区域快速失败。
        try:
            installer = PackageInstaller(
                project_root=project_root,
                registry_url=getattr(args, 'registry_url', None),
                registry_region=getattr(args, 'registry_region', None),
            )
        except ValueError as e:
            print(f"错误: {e}", file=sys.stderr)
            sys.exit(1)
        results = installer.remote_search(args.keyword)
        if not results:
            print(f"未找到匹配 '{args.keyword}' 的包")
        return

    PACKAGES, _, _ = _load_lightpub_index()
    keyword = args.keyword.lower()
    results = []

    for name, info in PACKAGES.items():
        # 搜索包名
        if keyword in name.lower():
            results.append((name, info))
            continue
        # 搜索关键词
        for kw in info.get('keywords', []):
            if keyword in kw.lower():
                results.append((name, info))
                break
        # 搜索描述
        if keyword in info.get('description', '').lower():
            if (name, info) not in results:
                results.append((name, info))

    if not results:
        print(f"未找到匹配 '{args.keyword}' 的包")
        return

    print(f"找到 {len(results)} 个匹配包:")
    print()
    for name, info in sorted(results, key=lambda x: x[0]):
        priority = info.get('priority', '')
        desc = info.get('description', '')
        version = info.get('version', '')
        print(f"  {name:20} v{version:6} [{priority}] {desc}")


def cmd_pkg_info(args):
    """查看包详情"""
    PACKAGES, _, _ = _load_lightpub_index()
    pkg_name = args.package_name
    info = PACKAGES.get(pkg_name)

    if not info:
        # 尝试模糊匹配
        matches = [n for n in PACKAGES if pkg_name.lower() in n.lower()]
        if matches:
            print(f"未找到包 '{pkg_name}'，您是不是要找：")
            for m in matches[:5]:
                print(f"  - {m}")
        else:
            print(f"错误: 未找到包 '{pkg_name}'")
        return

    cat_name = CATEGORY_NAMES.get(info.get('category', ''), info.get('category', '未分类'))
    print(f"=== {pkg_name} ===")
    print(f"  描述:     {info.get('description', '')}")
    print(f"  版本:     {info.get('version', '')}")
    print(f"  分类:     {cat_name}")
    print(f"  优先级:   {info.get('priority', '')}")
    print(f"  函数数:   {info.get('function_count', 0)}")
    print(f"  FFI 数:   {info.get('ffi_count', 0)}")

    stdlib_eq = info.get('stdlib_equivalent')
    if stdlib_eq:
        print(f"  stdlib:   {stdlib_eq}")

    deps = info.get('dependencies', [])
    if deps:
        print(f"  依赖:     {', '.join(deps)}")

    keywords = info.get('keywords', [])
    if keywords:
        print(f"  关键词:   {', '.join(keywords)}")

    note = info.get('note', '')
    if note:
        print(f"  备注:     {note}")

    functions = info.get('functions', [])
    if functions:
        print(f"\n  函数列表 ({len(functions)} 个):")
        for func in functions:
            print(f"    - {func}")

    print(f"\n  导入方式: 导入 {pkg_name} 或 导入 标准{pkg_name}")


def cmd_pkg_list(args):
    """按类别列出包"""
    PACKAGES, CATEGORIES, PRIORITY = _load_lightpub_index()

    if args.category:
        cat_name = CATEGORY_NAMES.get(args.category, args.category)
        pkg_list = CATEGORIES.get(args.category, [])
        if not pkg_list:
            print(f"分类 '{cat_name}' 中没有包")
            return
        print(f"=== {cat_name} ({len(pkg_list)} 个包) ===")
        print()
        for name in sorted(pkg_list):
            info = PACKAGES.get(name, {})
            desc = info.get('description', '')
            priority = info.get('priority', '')
            print(f"  {name:20} [{priority}] {desc}")
    elif args.priority:
        label = {'P0': '核心包', 'P1': '高频包', 'P2': '扩展包'}.get(args.priority, args.priority)
        pkg_list = PRIORITY.get(args.priority, [])
        if not pkg_list:
            print(f"优先级 '{args.priority}' 中没有包")
            return
        print(f"=== {label} ({len(pkg_list)} 个包) ===")
        print()
        for name in sorted(pkg_list):
            info = PACKAGES.get(name, {})
            desc = info.get('description', '')
            print(f"  {name:20} {desc}")
    else:
        print(f"=== lightpub 包列表 ({len(PACKAGES)} 个包) ===")
        print()
        print(f"可用分类: {', '.join(sorted(CATEGORIES.keys()))}")
        print(f"可用优先级: P0 (核心), P1 (高频), P2 (扩展)")
        print()
        print(f"用法: light pkg list --category <分类名>")
        print(f"      light pkg list --priority P0")
        print(f"      light pkg search <关键词>")


def _pkg_legacy_enabled(args) -> bool:
    """旧 lightpkg/包安装器兼容开关（默认走纯光明独立包命令）。

    开关：--legacy，或环境变量 LIGHT_PKG_BACKEND=legacy/python/lightpkg，
    或 LIGHT_PKG_LEGACY=1。旧实现保留不删。
    """
    if getattr(args, 'legacy', False):
        return True
    backend = (os.environ.get('LIGHT_PKG_BACKEND') or '').strip().lower()
    if backend in ('legacy', 'python', 'lightpkg'):
        return True
    return (os.environ.get('LIGHT_PKG_LEGACY') or '').strip() == '1'


def _pkg_light_argv(args):
    """把 argparse 命名空间转成纯光明 包命令 的 argv 列表。"""
    cmd = getattr(args, 'pkg_command', None) or ''
    if cmd == 'remove':
        cmd = 'uninstall'
    argv = [cmd]
    if cmd == 'search':
        kw = getattr(args, 'keyword', None)
        if kw:
            argv.append(str(kw))
    elif cmd == 'info':
        name = getattr(args, 'package_name', None)
        if name:
            argv.append(str(name))
    elif cmd == 'install':
        src = getattr(args, 'source', None)
        if src:
            argv.append(str(src))
    elif cmd == 'uninstall':
        name = getattr(args, 'package_name', None)
        if name:
            argv.append(str(name))
    elif cmd == 'update':
        name = getattr(args, 'package', None)
        if name:
            argv.append(str(name))
    elif cmd == 'publish':
        pkg = getattr(args, 'package', None)
        path = getattr(args, 'path', None)
        if pkg:
            argv.append(str(pkg))
        elif path:
            argv.extend(['--path', str(path)])

    # 选项透传（仅传非空项）
    for opt, attr in (
        ('--registry', 'registry'),
        ('--registry-url', 'registry_url'),
        ('--sha256', 'sha256'),
        ('--sign-key', 'sign_key'),
        ('--root', 'root'),
        ('--version', 'version'),
        ('--path', 'path'),
        ('--name', 'name'),
        ('--description', 'description'),
        ('--author', 'author'),
        ('--category', 'category'),
    ):
        val = getattr(args, attr, None)
        if val is not None and str(val) != '':
            # publish 的 path 已在上面按需传递，避免重复也不影响解析
            if opt == '--path' and cmd == 'publish' and getattr(args, 'package', None):
                continue
            argv.extend([opt, str(val)])
    for flag, attr in (
        ('--json', 'json'),
        ('--all', 'all'),
        ('--check', 'check'),
        ('--installed', 'installed'),
        ('--available', 'available'),
        ('--remote', 'remote'),
        ('--force', 'force'),
    ):
        if getattr(args, attr, False):
            argv.append(flag)
    return argv


def _cmd_pkg_light(args):
    """薄入口：仅调用纯光明 stdlib/包命令.light，输出 text 或 --json map。"""
    import contextlib
    import io
    import json
    import tempfile

    argv = _pkg_light_argv(args)
    driver = (
        '从 包命令 导入 执行命令行\n'
        '从 JSON 导入 序列化JSON\n'
        '段落 主:\n'
        '  打印(序列化JSON(执行命令行(参数列表())))\n'
    )
    # 关键：驱动文件路径放在临时目录而非 stdlib，避免把 stdlib 模块当本地源码内联；
    # 真正模块解析走 stdlib_dir。
    driver_path = os.path.join(tempfile.gettempdir(), 'light_pkg_cli_driver.light')
    stdlib_dir = os.path.join(_PROJECT_DIR, 'stdlib')
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            out = _run_src(driver, file_path=driver_path, stdlib_dir=stdlib_dir,
                           用户实参=argv)
    except SystemExit:
        raise
    except Exception as e:
        print(f"错误: 包命令执行失败: {e}", file=sys.stderr)
        sys.exit(1)
    text = out if isinstance(out, str) and out.strip() else buf.getvalue()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    result = None
    for ln in reversed(lines):
        ln = ln.strip()
        if ln.startswith('{') and ln.endswith('}'):
            try:
                result = json.loads(ln)
                break
            except Exception:
                continue
    if not isinstance(result, dict):
        print("错误: 包命令未返回可解析的 JSON 结果", file=sys.stderr)
        if text.strip():
            print(text.strip(), file=sys.stderr)
        sys.exit(1)
    result.setdefault('command', getattr(args, 'pkg_command', ''))
    result.setdefault('ok', False)
    code = int(result.get('exit_code', 0) or 0)
    result['exit_code'] = code
    if getattr(args, 'json', False):
        print(json.dumps(result, ensure_ascii=False))
    else:
        stream = sys.stdout if code == 0 else sys.stderr
        for line in result.get('output') or []:
            print(line, file=stream)
        if code != 0 and not result.get('output') and result.get('error'):
            print(result['error'], file=stream)
    if code != 0:
        sys.exit(code)


def _legacy_pkg_install(args):
    """兼容旧 src/lightpkg.py 的 install 路径（仅在 legacy 开关打开时走）。"""
    try:
        from lightpkg import cmd_install
    except Exception as e:
        print(f"错误: 旧包安装器不可用: {e}", file=sys.stderr)
        sys.exit(1)
    ns = argparse.Namespace(
        package=getattr(args, 'source', None),
        version=getattr(args, 'version', None),
        registry=(getattr(args, 'registry_url', None) or getattr(args, 'registry', None)),
        force=bool(getattr(args, 'force', False)),
    )
    rc = cmd_install(ns)
    if isinstance(rc, int) and rc != 0:
        sys.exit(rc)
    if rc is False:
        sys.exit(1)


def _legacy_pkg_remove(args):
    """兼容旧 src/lightpkg.py 的 remove 路径（仅在 legacy 开关打开时走）。"""
    try:
        from lightpkg import cmd_remove
    except Exception as e:
        print(f"错误: 旧包安装器不可用: {e}", file=sys.stderr)
        sys.exit(1)
    ns = argparse.Namespace(package=getattr(args, 'package_name', None))
    rc = cmd_remove(ns)
    if isinstance(rc, int) and rc != 0:
        sys.exit(rc)
    if rc is False:
        sys.exit(1)


def cmd_pkg(args):
    """包管理子命令（统一入口：init/build/run/native/search/info/list/update/publish/install/uninstall/blocks）"""
    pkg_command = getattr(args, 'pkg_command', None)

    # 积木库对接子命令（R137 B 线）
    if pkg_command == 'blocks':
        cmd_pkg_blocks(args)
        return

    # 兼容开关：默认走纯光明独立包命令；legacy 时保留旧 Python 路径
    if _pkg_legacy_enabled(args):
        if pkg_command == 'search':
            cmd_pkg_search(args)
            return
        elif pkg_command == 'info':
            cmd_pkg_info(args)
            return
        elif pkg_command == 'list':
            cmd_pkg_list(args)
            return
        elif pkg_command == 'update':
            cmd_pkg_update(args)
            return
        elif pkg_command == 'publish':
            cmd_pkg_publish(args)
            return
        elif pkg_command == 'install':
            _legacy_pkg_install(args)
            return
        elif pkg_command in ('uninstall', 'remove'):
            _legacy_pkg_remove(args)
            return

    # 独立纯光明包命令路径（search/info/list/install/update/publish/uninstall）
    if pkg_command in ('search', 'info', 'list', 'install', 'update', 'publish', 'uninstall', 'remove'):
        if pkg_command == 'remove':
            args.pkg_command = 'uninstall'
        _cmd_pkg_light(args)
        return

    # 其余命令需要 PackageManager
    from package_manager import PackageManager

    project_root = Path(getattr(args, 'project', None) or '.').resolve()

    if pkg_command == 'init':
        name = args.name
        if name:
            # 在 ./name/ 子目录下初始化
            target_root = project_root / name
            if target_root.exists():
                print(f"错误: 目录已存在: {target_root}", file=sys.stderr)
                sys.exit(1)
            target_root.mkdir(parents=True)
            pkg_name = name
        else:
            target_root = project_root
            pkg_name = project_root.name
        pm = PackageManager(project_root=target_root)
        if pm.init_project(name=pkg_name):
            print(f"✅ 包 '{pkg_name}' 初始化完成")
            print(f"   配置: {target_root / 'package.toml'}")
            if pm.config:
                print(f"   入口: {target_root / pm.config.entry}")
        else:
            print("❌ 初始化失败", file=sys.stderr)
            sys.exit(1)

    elif args.pkg_command == 'build':
        if getattr(args, 'incremental', False):
            # 增量编译
            try:
                from incremental_build import incremental_build_cli
                result = incremental_build_cli(
                    project_dir=project_root,
                    force=getattr(args, 'force', False),
                    verbose=True
                )
                if result == 0:
                    print(f"✅ 增量构建成功")
                else:
                    print(f"❌ 增量构建失败", file=sys.stderr)
                    sys.exit(1)
            except ImportError as e:
                print(f"❌ 增量编译模块不可用: {e}", file=sys.stderr)
                sys.exit(1)
        else:
            pm = PackageManager(project_root=project_root)
            result = pm.build_project()
            if result.get('success'):
                print(f"✅ 构建成功")
                print(f"   入口: {result.get('entry', '')}")
                order = result.get('order', [])
                if order:
                    print(f"   模块拓扑顺序: {' -> '.join(order)}")
            else:
                print("❌ 构建失败:", file=sys.stderr)
                for err in result.get('errors', []):
                    print(f"   - {err}", file=sys.stderr)
                sys.exit(1)

    elif args.pkg_command == 'run':
        pm = PackageManager(project_root=project_root)
        ret = pm.run_project()
        if ret != 0:
            sys.exit(ret)

    elif args.pkg_command == 'native':
        _ensure_native_builtin_aliases()
        pm = PackageManager(project_root=project_root)
        try:
            output = pm.build_project_native(
                output_path=args.output,
                verbose=args.verbose,
                target=args.target
            )
            print(f"✅ 原生编译成功: {output}")
        except Exception as e:
            print(f"❌ 原生编译失败: {e}", file=sys.stderr)
            if args.verbose:
                import traceback
                traceback.print_exc()
            sys.exit(1)

    else:
        print(f"未知子命令: {args.pkg_command}", file=sys.stderr)
        sys.exit(1)


def cmd_test(args):
    """运行光明测试"""
    from test_runner import run_tests, run_single_file

    if args.file:
        if os.path.isdir(args.file):
            return run_tests(
                args.file,
                filter_pattern=args.filter,
                verbose=args.verbose
            )
        return run_single_file(args.file, verbose=args.verbose)
    else:
        return run_tests(
            os.getcwd(),
            filter_pattern=args.filter,
            verbose=args.verbose
        )


def cmd_fmt(args):
    """格式化光明代码（空白安全子集，R97 起默认开放）"""
    run_formatter = _导入能力('formatter', 'fmt', 'run_formatter')
    exit_code = run_formatter(args.target, check_only=args.check)
    sys.exit(exit_code)


def cmd_doc(args):
    """生成光明代码文档"""
    run_doc = _导入能力('doc_generator', 'doc', 'run_doc')
    fmt = 'html' if args.html else 'markdown'
    run_doc(args.target, fmt, args.output)


def cmd_profile(args):
    """性能分析"""
    run_profile = _导入能力('profiler', 'profile', 'run_profile')
    run_profile(args.file, memory=args.memory, report=args.report, cprofile=args.cprofile)


def cmd_install(args):
    """安装光明包"""
    run_install = _导入能力('package_installer', 'install', 'run_install')
    _ok = run_install(args)
    # R137-A：安装失败必须以非零退出码体现（原先 RC 恒为 0，失败会被 CI 判成通过）
    if _ok is False:
        sys.exit(1)


def cmd_publish(args):
    """发布光明包"""
    run_publish = _导入能力('package_installer', 'publish', 'run_publish')
    _ok = run_publish(args)
    if _ok is False:
        sys.exit(1)


def cmd_pkg_update(args):
    """更新光明包"""
    run_update = _导入能力('package_installer', 'pkg update', 'run_update')
    _ok = run_update(args)
    if _ok is False:
        sys.exit(1)


def cmd_pkg_publish(args):
    """发布光明包（pkg 子命令）"""
    run_publish = _导入能力('package_installer', 'publish', 'run_publish')
    _ok = run_publish(args)
    if _ok is False:
        sys.exit(1)


# ═══════════════════════════════════════════════════════════════════
# 积木库对接（R137 B 线）与 LSP 语义诊断服务器（R137 C 线）
# ═══════════════════════════════════════════════════════════════════

def cmd_pkg_blocks(args):
    """R137 B 线：积木库 ↔ light pkg 打通（list / install / publish）。

    只读积木库（不写回 lighting 仓库），把领域积木装进光明项目供 `从 ... 导入`。
    """
    blocks_cmd = getattr(args, 'pkg_blocks_command', None)
    try:
        import lighting_bridge as lb
    except ImportError as e:
        print("错误: 无法导入 lighting_bridge 适配层: %s" % e, file=sys.stderr)
        sys.exit(1)

    if not blocks_cmd or blocks_cmd == 'list':
        try:
            domains = lb.list_domains(来源=getattr(args, 'sources', None))
        except Exception as e:
            print("错误: 读取积木库领域失败: %s" % e, file=sys.stderr)
            sys.exit(1)
        print("积木库共 %d 个领域：" % len(domains))
        for d in domains:
            print("  - %s" % d)
        return

    if blocks_cmd == 'install':
        target = getattr(args, 'target', '.')
        blocks = getattr(args, 'blocks', None)
        wanted = [b.strip() for b in blocks.split(',') if b.strip()] if blocks else None
        try:
            res = lb.install_from_blocks(
                领域=getattr(args, 'domain'),
                目标目录=target,
                blocks=wanted,
                包名=getattr(args, 'name', '积木库'),
                来源=getattr(args, 'source', None),
                限制=getattr(args, 'limit', None),
            )
        except Exception as e:
            print("错误: 安装领域「%s」失败: %s" % (getattr(args, 'domain'), e), file=sys.stderr)
            sys.exit(1)
        print("✅ 已装领域「%s」→ %s" % (res.get('领域'), res.get('包目录')))
        print("   共 %s 个积木，导入前缀：%s" % (res.get('已装数量'), res.get('导入前缀')))
        print("   导入示例：%s" % res.get('导入示例'))
        return

    if blocks_cmd == 'publish':
        from_dir = getattr(args, 'from_dir', '.')
        block = getattr(args, 'block', None)
        try:
            res = lb.publish_to_blocks(
                项目路径=from_dir,
                积木名=block if block else None,
                目标目录=getattr(args, 'output', None),
                落地=bool(getattr(args, 'land', False)),
            )
        except Exception as e:
            print("错误: 反向导出积木候选失败: %s" % e, file=sys.stderr)
            sys.exit(1)
        print("状态：%s（%s）" % (res.get('状态'), res.get('原因')))
        print("   输出目录：%s" % res.get('输出目录'))
        for c in res.get('候选列表', [])[:20]:
            print("   - %s" % c)
        if res.get('备注'):
            print("   备注：%s" % res.get('备注'))
        return

    print("用法: light pkg blocks <list|install|publish>", file=sys.stderr)
    sys.exit(2)


def cmd_lsp(args):
    """R137 C 线：启动语义诊断增强型 LSP 服务器。

    诊断服务器是独立新增模块 `lsp/diagnostic_server.py`，不改写既有 `lsp/` 文件。
    `--diagnostic` 默认 off（对齐 R135 假阳性策略），显式 `semantic` 才开启。
    """
    if getattr(args, 'version', False):
        print("光明 语义诊断增强型 LSP 服务器 v5.1.0 (R137)")
        return
    diag = getattr(args, 'diagnostic', 'off')
    cmd = [sys.executable, "-m", "lsp.diagnostic_server", "--stdio", "--diagnostic", diag]
    import subprocess
    try:
        proc = subprocess.run(cmd, cwd=_PROJECT_DIR)
        sys.exit(proc.returncode)
    except KeyboardInterrupt:
        sys.exit(0)


# ═══════════════════════════════════════════════════════════════════
# py2light 转译命令
# ═══════════════════════════════════════════════════════════════════

def cmd_py2light(args):
    """将 Python 代码转译为光明代码"""
    _AI_DIR = os.path.join(_PROJECT_DIR, 'tools', 'ai_copilot')
    sys.path.insert(0, _AI_DIR)

    from py2light_transpiler import Py2LightTranspiler, TranspileError, FeatureUsageCollector

    if args.file:
        with open(args.file, 'r', encoding='utf-8') as f:
            code = f.read()
    else:
        code = sys.stdin.read()

    if args.stats:
        collector = FeatureUsageCollector()
        tree = compile(code, '<input>', 'exec', ast.PyCF_ONLY_AST)
        collector.visit(tree)
        print("Python 特性统计:")
        for line in collector.get_report_lines():
            print(line)
        return

    transpiler = Py2LightTranspiler()
    try:
        result = transpiler.transpile(code)
        print(result)
    except TranspileError as e:
        print(f"转译错误: {e}", file=sys.stderr)
        sys.exit(1)


# ═══════════════════════════════════════════════════════════════════
# R222 / T-0382 · 机器可读输出接线（spec / ast --json / check --json
#                              / symbols / patch）
# ═══════════════════════════════════════════════════════════════════
# 纪律：本段只做**薄转发**。解析、诊断、补丁、规格表的实现全部留在
# A/B/C/D 四张卡的纯模块里（``spec/build_spec.py``、``src/diagnostics``、
# ``src/patch_engine.py``）；``cli/light.py`` 只负责读文件、拼 payload、
# 定退出码，绝不复制模块内部逻辑，也不产生「自动写文件」这类副作用。
#
# 退出码口径（所有 --json 子命令一致）：
#   0 = 成功 / 只有 warning 级诊断
#   1 = 有 error 级诊断（代码确实有问题，或补丁校验被拒）
#   2 = 用法或文件错误（路径不存在、stdin 冲突、产物模块缺失）
# ═══════════════════════════════════════════════════════════════════

CLI_JSON_SCHEMA_VERSION = 1
CLI_JSON_EXIT_OK = 0
CLI_JSON_EXIT_DIAGNOSTIC = 1
CLI_JSON_EXIT_USAGE = 2

#: 归因不上任何已注册码时的兜底码（T-0787 起**已登记**为 L4003）。
#: 与 ``light ai check --json`` 同一口径：兜底码只表示「未归类」，绝不臆造一个
#: 看着合理的具体码（见 docs/错误码规范.md）。历史上那个四位零码只是个从未
#: 登记进注册表的字面量，T-0787 已全仓替换成这个已登记的兜底码。
_UNCLASSIFIED_CODE = 'L4003'

#: 源码编码诊断（T-0787）：非 UTF-8 存盘的源码不再落兜底码。
_ENCODING_CODE = 'L1008'


#: 判「整文件闭合」时忽略的 token 类型（与 cmd_check 的「未消费 token」口径一致）。
_UNCONSUMED_IGNORED_TOKENS = frozenset({'NEWLINE', 'DEDENT', 'INDENT', 'DOT', 'EOF'})

#: ``--partial`` 前缀回退最多试多少次解析，防止超大文件把 CLI 拖死。
_PARTIAL_MAX_PROBES = 200


def _cli_json_emit(payload):
    """stdout 只写一个 JSON 对象（单行），不夹进度、不夹 emoji。"""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def _cli_elapsed_ms(started):
    """本轮耗时（毫秒），与 ``ai check --json`` 的 duration_ms 同口径。"""
    return int(round((time.monotonic() - started) * 1000))


def _cli_json_read_source(path):
    """读源码。返回 ``(source, error, code)``；成功时后两项都是 None。

    T-0787：UTF-8 BOM 静默剥离；非 UTF-8 返回 ``L1008``（编码诊断），
    不再把「存盘编码」混进未分类兜底码；路径/IO 错误仍走兜底码。
    """
    try:
        原始 = Path(path).read_bytes()
    except FileNotFoundError:
        return None, f'文件不存在: {path}', _UNCLASSIFIED_CODE
    except OSError as exc:
        return None, f'文件读取失败: {exc}', _UNCLASSIFIED_CODE
    文本, 编码 = _解码源码(原始)
    if not 编码.startswith('UTF-8'):
        return None, _编码错误提示(编码, str(path)), _ENCODING_CODE
    return 文本, None, None


def _cli_json_diagnostic(code, severity, stage, line, column, message, hint='',
                         fixes=None, candidates=None, provisional=False,
                         anchor='parser', file_label=None, detail=None):
    """一条诊断：字段口径与 ``light ai check --json`` 完全一致，另加 anchor/file/detail。"""
    payload = _ai_json_diagnostic(code, severity, stage, line, column, message,
                                  hint, fixes, candidates, provisional)
    payload['anchor'] = anchor
    payload['file'] = file_label
    payload['detail'] = detail if detail is not None else message
    return payload


#: 报错文本里的「行 N, 列 M」（check 的边框块 / 纯文本都可能是这种写法）。
_CLI_POSITION_RE = re.compile(r'\u884c\s*(\d+)\s*[，,]\s*\u5217\s*(\d+)')
#: 边框块里的原因行前缀（``│ 原因:``）。
_CLI_REASON_RE = re.compile(r'^\s*(?:\u2502\s*)?\u539f\u56e0\s*[:：]\s*(.*)$')


def _cli_position_from_text(text):
    """从报错文本里取**真实**行列：``(line, column)``；取不到就 ``(0, 0)``。"""
    match = _CLI_POSITION_RE.search(text or '')
    if not match:
        return 0, 0
    return int(match.group(1)), int(match.group(2))


def _cli_reason_from_text(text):
    """从边框块里取一行「原因」，取不到就用原文首行（去掉框线）。"""
    for line in (text or '').splitlines():
        match = _CLI_REASON_RE.match(line)
        if match and match.group(1).strip():
            return match.group(1).strip()
    for line in (text or '').splitlines():
        cleaned = re.sub(r'[┌└│─]', '', line).strip()
        if cleaned:
            return cleaned
    return (text or '').strip()


def _cli_diagnostic_from_text(text, file_label, default_stage='语法',
                              line=0, column=0, severity=None):
    """把一段报错文本归因成结构化诊断（薄转发 ``src/diagnostics``）。

    命中码表时用 ``format_diagnostic`` 产出规范字段（码 / 严重度 / 规范一句话 /
    最小修复 / anchor），原始报错文本保留在 ``detail``；未命中落 ``L4003`` +
    ``provisional=True``。位置优先用调用方给的**真实**行列；没给就从报错文本
    的「行 N, 列 M」里取，取不到仍然是 0（绝不编造）。
    """
    raw = (text or '').strip() or '未归因的错误'
    summary = _cli_reason_from_text(raw)
    if line <= 0:
        line, column = _cli_position_from_text(raw)
    try:
        from src.diagnostics import explain, format_diagnostic
    except Exception:
        explain = format_diagnostic = None

    diag = None
    if explain is not None:
        try:
            diag = explain(raw)
        except Exception:
            diag = None

    if diag is not None and format_diagnostic is not None:
        try:
            fmt = format_diagnostic(
                diag.code, file_label or '<memory>', line, column,
                extra={'stage': diag.stage or default_stage,
                       'fixes': list(diag.fixes),
                       'candidates': list(diag.candidates),
                       'provisional': True})
        except Exception:
            fmt = None
        if fmt is not None:
            return _cli_json_diagnostic(
                fmt['code'], severity or fmt['severity'],
                fmt.get('stage') or default_stage,
                fmt['line'], fmt['column'],
                fmt['message'], fmt['hint'],
                fmt.get('fixes') or [], fmt.get('candidates') or [],
                bool(fmt.get('provisional', True)),
                fmt.get('anchor') or 'parser', file_label, detail=raw)

    return _cli_json_diagnostic(
        _UNCLASSIFIED_CODE, severity or 'error', default_stage, line, column, summary,
        '这段报错没有命中已注册错误码；先按原文修，再跑 light check --json 复验',
        [], [], True, 'parser', file_label, detail=raw)


def _cli_patch_engine():
    """懒加载 A 线模块 ``src/patch_engine``；缺失返回 None（调用方报 rc=2）。"""
    import importlib
    for name in ('src.patch_engine', 'patch_engine'):
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


def _source_stats(source):
    """行数统计（与 cmd_check 打印的那三行同口径）。"""
    lines = source.split('\n')

    def _is_comment(line):
        stripped = line.strip()
        return stripped.startswith('#') or stripped.startswith('//')

    return {
        'total_lines': len(lines),
        'code_lines': sum(1 for line in lines if line.strip() and not _is_comment(line)),
        'comment_lines': sum(1 for line in lines if _is_comment(line)),
    }


def _src_source_ok(source):
    """整份源码能否被 src 后端完整解析（没有未消费的实质 token）。"""
    try:
        from light_parser_v3 import LightParser
        parser = LightParser()
        module = parser.parse(source)
    except Exception:
        return False
    if module is None:
        return False
    return _first_unconsumed_token(parser) is None


def _partial_prefix(source):
    """``--partial``：找出**能完整解析的最长前缀**。

    返回 ``(prefix, closed_lines, total_lines)``。整份都闭合时
    ``closed_lines == total_lines`` 且 ``prefix`` 就是原文；否则从后往前
    逐行回退（最多 ``_PARTIAL_MAX_PROBES`` 次），仍找不到就返回空前缀。
    """
    lines = source.split('\n')
    total = len(lines)
    if _src_source_ok(source):
        return source, total, total
    for count in range(total - 1, -1, -1):
        if total - count > _PARTIAL_MAX_PROBES:
            break
        prefix = '\n'.join(lines[:count])
        if _src_source_ok(prefix):
            return prefix, count, total
    return '', 0, total


def _first_unconsumed_token(parser):
    """解析器提前停止时，第一个未被消费的实质 token；没有返回 None。"""
    try:
        tokens = parser.tokens
        pos = parser.pos
    except AttributeError:
        return None
    for index in range(pos, len(tokens)):
        token = tokens[index]
        if token.type.name not in _UNCONSUMED_IGNORED_TOKENS:
            return token
    return None


def _codegen_check(module, file_label):
    """解析通过后再走一遍代码生成：拦住「check 通过但 run 失败」。"""
    try:
        from code_generator import PythonCodeGenerator
        generated = PythonCodeGenerator().generate(module)
    except Exception as exc:
        return _cli_diagnostic_from_text(
            f'代码生成失败：{type(exc).__name__}: {exc}', file_label, '语法', 0, 0)
    try:
        compile(generated, file_label, 'exec')
    except SyntaxError as exc:
        return _cli_diagnostic_from_text(
            f'代码生成结果非法（生成的 Python 无法编译）：{exc.msg}'
            f'（生成代码第 {exc.lineno} 行）',
            file_label, '语法', getattr(exc, 'lineno', 0) or 0, 0)
    return None


def _type_check_diagnostics(source, level_str, file_label):
    """静默跑一次类型检查（不打印、不 sys.exit），只收诊断。"""
    try:
        from compiler import LightCompiler
        from core.config import TypeCheckLevel
    except Exception:
        return []
    level_map = {
        '签名': TypeCheckLevel.SIGNATURE, 'signature': TypeCheckLevel.SIGNATURE,
        '变量': TypeCheckLevel.VARIABLE, 'variable': TypeCheckLevel.VARIABLE,
        '表达式': TypeCheckLevel.EXPRESSION, 'expression': TypeCheckLevel.EXPRESSION,
    }
    compiler = LightCompiler()
    compiler._config.type_check_level = level_map.get(level_str, TypeCheckLevel.EXPRESSION)
    try:
        compiler.compile(source, optimize=False)
    except Exception as exc:
        return [_cli_diagnostic_from_text(str(exc), file_label, '类型', 0, 0)]

    diagnostics = []
    for text in getattr(compiler, 'errors', []) or []:
        if '类型错误' not in text:
            continue
        match = re.search(r'第(\d+)行', text)
        line = int(match.group(1)) if match else 0
        diagnostics.append(_cli_diagnostic_from_text(str(text), file_label, '类型', line, 0))
    for text in getattr(compiler, 'warnings', []) or []:
        diagnostics.append(_cli_diagnostic_from_text(
            str(text), file_label, '类型', 0, 0, severity='warning'))
    return diagnostics


def _check_json_diagnostics(source, file_label, backend, type_check_level=None):
    """收集诊断（不打印）：解析 → 代码生成合法性 → 类型检查。"""
    diagnostics = []

    if backend == 'src':
        module = None
        parser = None
        failed = False
        try:
            from light_parser_v3 import LightParser
            parser = LightParser()
            module = parser.parse(source)
            for warning in getattr(parser, 'warnings', []) or []:
                diagnostics.append(_cli_diagnostic_from_text(
                    str(warning), file_label, '语法', 0, 0, severity='warning'))
        except Exception as exc:
            diagnostics.append(_cli_diagnostic_from_text(str(exc), file_label, '语法', 0, 0))
            failed = True

        if module is None:
            if not failed:
                diagnostics.append(_cli_diagnostic_from_text(
                    '解析失败：返回空模块', file_label, '语法', 0, 0))
        else:
            first_unparsed = _first_unconsumed_token(parser)
            if first_unparsed is None:
                residual = _codegen_check(module, file_label)
                if residual is not None:
                    diagnostics.append(residual)
            else:
                diagnostics.append(_cli_diagnostic_from_text(
                    f"解析失败：无法识别语法 '{first_unparsed.value}'",
                    file_label, '语法', first_unparsed.line, first_unparsed.col))
    else:
        try:
            from light_visitor import LightParser
            parser = LightParser()
            module = parser.parse(_preprocess_v3(source))
            if module is None:
                for err in getattr(parser, 'errors', []) or []:
                    diagnostics.append(_cli_diagnostic_from_text(
                        str(err), file_label, '语法', 0, 0))
        except Exception as exc:
            diagnostics.append(_cli_diagnostic_from_text(str(exc), file_label, '语法', 0, 0))

    # 与 cmd_check 的顺序一致：语法有 error 就不再做类型检查（免得同一个错误报两遍）。
    has_error = any(diag['severity'] == 'error' for diag in diagnostics)
    if type_check_level and not has_error:
        diagnostics.extend(_type_check_diagnostics(source, type_check_level, file_label))
    return diagnostics


def _check_json(args):
    """``light check --json``：stdout 只有一个 JSON 对象；rc 0/1/2。"""
    started = time.monotonic()
    filepath = args.file
    backend = getattr(args, 'backend', 'src')
    type_checked = (not getattr(args, 'no_type_check', False)) and backend == 'src'
    payload = {
        'schema_version': CLI_JSON_SCHEMA_VERSION,
        'ok': False,
        'file': filepath,
        'backend': backend,
        'partial': False,
        'partial_from_line': 0,
        'type_check': {'enabled': bool(type_checked),
                       'level': getattr(args, 'type_check', '表达式')},
        'summary': {},
        'diagnostics': [],
        'duration_ms': 0,
    }

    source, error, code = _cli_json_read_source(filepath)
    if source is None:
        payload['diagnostics'].append(_cli_json_diagnostic(
            code or _UNCLASSIFIED_CODE, 'error', '用法', 0, 0, error,
            '确认路径拼写或改用绝对路径；位置未知时不编造行号',
            [], [], True, 'cli', filepath))
        payload['duration_ms'] = _cli_elapsed_ms(started)
        _cli_json_emit(payload)
        return CLI_JSON_EXIT_USAGE

    if getattr(args, 'partial', False):
        prefix, closed, total = _partial_prefix(source)
        if closed < total:
            payload['partial'] = True
            payload['partial_from_line'] = closed + 1
            payload['diagnostics'].append(_cli_json_diagnostic(
                _UNCLASSIFIED_CODE, 'warning', '语法', closed + 1, 0,
                f'第 {closed + 1} 行起内容尚未闭合（共 {total} 行）；'
                f'--partial 只检查前 {closed} 行，不 fail',
                '补齐未闭合的括号 / 结束标记后重跑；Agent 分段写可按块送检',
                [], [], True, 'parser', filepath))
        source = prefix

    payload['summary'] = _source_stats(source)
    payload['diagnostics'].extend(_check_json_diagnostics(
        source, filepath, backend,
        getattr(args, 'type_check', '表达式') if type_checked else None))
    payload['ok'] = not any(diag['severity'] == 'error'
                            for diag in payload['diagnostics'])
    payload['duration_ms'] = _cli_elapsed_ms(started)
    _cli_json_emit(payload)
    return CLI_JSON_EXIT_OK if payload['ok'] else CLI_JSON_EXIT_DIAGNOSTIC


def _ast_json(args):
    """``light ast --json``：薄转发 ``patch_engine.ast_to_json``。rc 0/1/2。"""
    started = time.monotonic()
    payload = {
        'schema_version': CLI_JSON_SCHEMA_VERSION,
        'ok': False,
        'file': args.file,
        'producer': 'src/patch_engine.ast_to_json',
        'ast': None,
        'error': None,
        'duration_ms': 0,
    }
    module = _cli_patch_engine()
    if module is None:
        payload['error'] = 'patch_engine 模块缺失（A 线产物未合入）'
        payload['duration_ms'] = _cli_elapsed_ms(started)
        _cli_json_emit(payload)
        return CLI_JSON_EXIT_USAGE

    source, error, _code = _cli_json_read_source(args.file)
    if source is None:
        payload['error'] = error
        payload['duration_ms'] = _cli_elapsed_ms(started)
        _cli_json_emit(payload)
        return CLI_JSON_EXIT_USAGE

    try:
        payload['ast'] = module.ast_to_json(source, args.file)
    except Exception as exc:
        payload['error'] = f'{type(exc).__name__}: {exc}'
        payload['duration_ms'] = _cli_elapsed_ms(started)
        _cli_json_emit(payload)
        return CLI_JSON_EXIT_DIAGNOSTIC

    payload['ok'] = True
    payload['duration_ms'] = _cli_elapsed_ms(started)
    _cli_json_emit(payload)
    return CLI_JSON_EXIT_OK


def cmd_symbols(args):
    """``light symbols``：导出符号表；``--json`` 走 ``patch_engine.symbols_json``。"""
    module = _cli_patch_engine()
    if module is None:
        print('错误: 符号表模块缺失（src/patch_engine.py 未合入）', file=sys.stderr)
        return CLI_JSON_EXIT_USAGE

    started = time.monotonic()
    if getattr(args, 'json', False):
        payload = {
            'schema_version': CLI_JSON_SCHEMA_VERSION,
            'ok': False,
            'file': args.file,
            'producer': 'src/patch_engine.symbols_json',
            'symbols': None,
            'error': None,
            'duration_ms': 0,
        }
        source, error, _code = _cli_json_read_source(args.file)
        if source is None:
            payload['error'] = error
            payload['duration_ms'] = _cli_elapsed_ms(started)
            _cli_json_emit(payload)
            return CLI_JSON_EXIT_USAGE
        try:
            payload['symbols'] = module.symbols_json(source, args.file)
        except Exception as exc:
            payload['error'] = f'{type(exc).__name__}: {exc}'
            payload['duration_ms'] = _cli_elapsed_ms(started)
            _cli_json_emit(payload)
            return CLI_JSON_EXIT_DIAGNOSTIC
        payload['ok'] = True
        payload['duration_ms'] = _cli_elapsed_ms(started)
        _cli_json_emit(payload)
        return CLI_JSON_EXIT_OK

    source = _read_source(args.file)
    try:
        data = module.symbols_json(source, args.file)
    except Exception as exc:
        print(f"符号表错误: {exc}", file=sys.stderr)
        return CLI_JSON_EXIT_DIAGNOSTIC

    definitions = data.get('definitions') or []
    print(f"🔎 符号表: {args.file}")
    print(f"   定义 {len(definitions)} 个 / 导入 {len(data.get('imports') or [])} 条"
          f" / 导出 {len(data.get('exports') or [])} 个")
    for item in definitions:
        span = item.get('span') or {}
        print(f"   - {item.get('kind')} {item.get('name')}"
              f"（第 {span.get('start_line', 0)} 行，被引用 {item.get('references', 0)} 次）")
    return CLI_JSON_EXIT_OK


def cmd_patch(args):
    """``light patch``：按 span 做确定性局部替换；**不写文件**，结果只走 stdout。"""
    module = _cli_patch_engine()
    if module is None:
        print('错误: 补丁引擎模块缺失（src/patch_engine.py 未合入）', file=sys.stderr)
        return CLI_JSON_EXIT_USAGE

    started = time.monotonic()
    json_mode = getattr(args, 'json', False)
    file_arg = getattr(args, 'file', '-') or '-'
    edits_arg = getattr(args, 'edits', None)

    payload = {
        'schema_version': CLI_JSON_SCHEMA_VERSION,
        'ok': False,
        'file': file_arg,
        'producer': 'src/patch_engine.patch',
        'changed': False,
        'patched_source': None,
        'diff_summary': None,
        'error': None,
        'duration_ms': 0,
    }

    def _fail(message, exit_code):
        """统一失败出口：JSON 模式只吐一个对象，文本模式写 stderr 然后返回码。"""
        if json_mode:
            payload['error'] = message
            payload['duration_ms'] = _cli_elapsed_ms(started)
            _cli_json_emit(payload)
        else:
            print(f"错误: {message}", file=sys.stderr)
        return exit_code

    if file_arg == '-' and edits_arg in (None, '-'):
        return _fail('源码与编辑列表不能都从 stdin 读；用 --edits 显式给编辑 JSON', CLI_JSON_EXIT_USAGE)

    if file_arg == '-':
        source = sys.stdin.read()
    else:
        source, error, _code = _cli_json_read_source(file_arg)
        if source is None:
            return _fail(error, CLI_JSON_EXIT_USAGE)

    if edits_arg in (None, '-'):
        edits_text = sys.stdin.read()
    else:
        edits_text = edits_arg

    try:
        edits = json.loads(edits_text)
    except ValueError as exc:
        return _fail(f'编辑列表不是合法 JSON: {exc}', CLI_JSON_EXIT_USAGE)

    try:
        patched = module.patch(source, edits)
    except Exception as exc:
        return _fail(f'补丁被拒: {exc}', CLI_JSON_EXIT_DIAGNOSTIC)

    diff = None
    if getattr(args, 'diff', False) or json_mode:
        try:
            diff = module.diff_summary(source, patched)
        except Exception as exc:
            diff = {'available': False, 'error': f'{type(exc).__name__}: {exc}'}

    if json_mode:
        payload.update({
            'ok': True,
            'changed': bool(patched != source),
            'patched_source': patched,
            'diff_summary': diff,
            'duration_ms': _cli_elapsed_ms(started),
        })
        _cli_json_emit(payload)
        return CLI_JSON_EXIT_OK

    sys.stdout.write(patched)
    if getattr(args, 'diff', False) and diff:
        changed = diff.get('changed_lines') or {}
        print(f"\n# 改动行: 旧 {changed.get('old') or []} / 新 {changed.get('new') or []}",
              file=sys.stderr)
    return CLI_JSON_EXIT_OK


def cmd_spec(args):
    """``light spec``：只读输出或校验权威表；``--check`` 转发 build_spec 的退出码。"""
    if getattr(args, 'check', False):
        return _spec_check(args)

    started = time.monotonic()
    path = Path(_PROJECT_DIR) / 'spec' / 'light.spec.json'
    message = '缺少 spec/light.spec.json；先跑 PYTHONPATH=src python3 -m spec.build_spec'
    if not path.is_file():
        if getattr(args, 'json', False):
            _cli_json_emit({
                'schema_version': CLI_JSON_SCHEMA_VERSION,
                'ok': False,
                'file': 'spec/light.spec.json',
                'error': message,
                'duration_ms': _cli_elapsed_ms(started),
            })
        else:
            print(f'错误: {message}', file=sys.stderr)
        return CLI_JSON_EXIT_USAGE

    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        message = f'spec/light.spec.json 读取失败: {exc}'
        if getattr(args, 'json', False):
            _cli_json_emit({
                'schema_version': CLI_JSON_SCHEMA_VERSION,
                'ok': False,
                'file': 'spec/light.spec.json',
                'error': message,
                'duration_ms': _cli_elapsed_ms(started),
            })
        else:
            print(f'错误: {message}', file=sys.stderr)
        return CLI_JSON_EXIT_USAGE

    if getattr(args, 'json', False):
        # 权威表本身就是 JSON：原样吐，不加壳字段（它是要被 diff 的规格文档）。
        _cli_json_emit(data)
        return CLI_JSON_EXIT_OK

    print(f"📘 语言规格表: spec/light.spec.json"
          f"（v{data.get('version')}，schema {data.get('schema_version')}）")
    for key in ('keywords', 'operators', 'stdlib', 'syntax_forms', 'diagnostics'):
        value = data.get(key)
        size = len(value) if isinstance(value, (list, dict)) else value
        print(f"   {key}: {size}")
    print('提示: light spec --json 输出完整 JSON；light spec --check 校验是否陈旧')
    return CLI_JSON_EXIT_OK


def _spec_check(args):
    """``light spec --check``：转发 ``spec.build_spec --check`` 的退出码，不写文件。"""
    import contextlib
    import importlib
    import io

    buffer = io.StringIO()
    code = CLI_JSON_EXIT_DIAGNOSTIC
    try:
        builder = importlib.import_module('spec.build_spec')
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = int(builder.main(['--check']))
    except SystemExit as exc:
        code = int(exc.code or 0)
    except Exception as exc:
        buffer.write(f'spec --check 执行失败: {type(exc).__name__}: {exc}\n')
        code = CLI_JSON_EXIT_USAGE

    output = buffer.getvalue().strip()
    if getattr(args, 'json', False):
        _cli_json_emit({
            'schema_version': CLI_JSON_SCHEMA_VERSION,
            'ok': code == CLI_JSON_EXIT_OK,
            'check': True,
            'exit_code': code,
            'output': output,
        })
        return code

    if output:
        print(output)
    return code


# ═══════════════════════════════════════════════════════════════════
# AI Copilot 子命令
# ═══════════════════════════════════════════════════════════════════

def _ensure_utf8():
    """确保 stdout 使用 UTF-8 编码"""
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')


# 后端感知关键字表：文本路径与 `--json` 路径共用同一份（避免两处口径漂移）。
# 值 = (人读描述, 给 Agent 的候选修复)。
_AI_BACKEND_KEYWORDS = {
    '类': ('class 定义', '改用 --backend llvm-typed'),
    '继承': ('类继承', '改用 --backend llvm-typed'),
    '构造': ('构造函数', '改用 --backend llvm-typed'),
    '属性': ('类属性', '改用 --backend llvm-typed'),
    '方法': ('类方法', '改用 --backend llvm-typed'),
    '静态方法': ('静态方法', '改用 --backend llvm-typed'),
    '抽象': ('抽象类/方法', '改用 --backend llvm-typed'),
}


# ═══════════════════════════════════════════════════════════════════
# `light ai check --json`：机器可读诊断（T-0318）
# ═══════════════════════════════════════════════════════════════════
# 契约（本文件是唯一来源，`--help` 与 docs/AI编程指南.md 同步）：
#   * stdout 只输出一个 JSON 对象（schema_version=1），前后不带杂字；
#   * 进度/日志全部走 stderr；无 `--json` 时仍走原有文本路径，逐字不变；
#   * 退出码：0=无 error 级诊断，1=有 error 级诊断，2=用法/文件错误。
AI_CHECK_SCHEMA_VERSION = 1
AI_CHECK_EXIT_OK = 0
AI_CHECK_EXIT_DIAGNOSTIC = 1
AI_CHECK_EXIT_USAGE = 2
AI_CHECK_SEVERITIES = ('error', 'warning', 'info')
AI_CHECK_MAX_FIXES = 3

# enhanced_errors 的边框块：`┌─ 语法错误` … `└─`；以及块内的定位/归因行。
_AI_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')
_AI_BLOCK_START = re.compile(r'^[┌+][─-]')
_AI_BLOCK_END = re.compile(r'^└[─-]')
_AI_POS_RE = re.compile(r'位置:\s*行\s*(\d+)(?:\s*[,，]\s*列\s*(\d+))?')
_AI_REASON_RE = re.compile(r'^原因:\s*(.*)$')
_AI_NOTE_RE = re.compile(r'^(建议|提示|教程|说明):\s*(.*)$')
_AI_LINE_CN_RE = re.compile(r'第\s*(\d+)\s*行')
_AI_RUNTIME_POS_RE = re.compile(r'（[^（）\n]{1,40}?:\s*(\d+)）')
_AI_SUGGEST_RE = re.compile(r'^\s*建议:\s*(.+)$', re.MULTILINE)

# 边框块标题 → 诊断阶段（阶段名与文本路径的 [0/2]/[1/2]/[2/2] 对应）。
_AI_STAGE_BY_LABEL = {
    '语法错误': '语法检查',
    '解析错误': '语法检查',
    '类型错误': '类型检查',
    '运行错误': '运行',
    '索引错误': '运行',
    '名称错误': '运行',
}


def _ai_log(message):
    """`--json` 路径的进度/日志：一律走 stderr，不污染 stdout 的 JSON。"""
    print(message, file=sys.stderr)


def _ai_json_diagnostic(code, severity, stage, line, column, message,
                        hint='', fixes=None, candidates=None,
                        provisional=False):
    """按固定字段顺序造一条诊断（字段口径见 docs/AI编程指南.md）。

    位置未知时 `line`/`column` 恒为 0——宁可写「未知」，也不猜一个看着合理的数。
    """
    return {
        'code': str(code),
        'severity': severity if severity in AI_CHECK_SEVERITIES else 'error',
        'stage': str(stage),
        'line': int(line) if isinstance(line, int) and line > 0 else 0,
        'column': int(column) if isinstance(column, int) and column > 0 else 0,
        'message': str(message),
        'hint': str(hint),
        'fixes': [str(x) for x in (fixes or []) if x][:AI_CHECK_MAX_FIXES],
        'candidates': [str(x) for x in (candidates or []) if x],
        'provisional': bool(provisional),
        # T-0464：机器可套用的修复（span + replacement），与 `light patch --edits`
        # 同一口径。`fixes` 仍是人读的中文（T-0318 契约把 fixes 锁成 str 列表），
        # 可套用结构另开这个字段，避免破坏存量 consumer。
        'fix_edits': [],
    }


def _ai_normalize_diagnostic(data):
    """把 T-0316 的 ``Diagnostic.to_dict()``（或任意 dict）归一成本卡 schema。"""
    data = data if isinstance(data, dict) else {}
    return _ai_json_diagnostic(
        data.get('code') or 'L4003',
        data.get('severity') or 'error',
        data.get('stage') or '',
        data.get('line') or 0,
        data.get('column') or 0,
        data.get('message') or '',
        data.get('hint') or '',
        data.get('fixes') or [],
        data.get('candidates') or [],
        data.get('provisional', False),
    )


def _ai_explain(message):
    """优先用 T-0316 的码表（``src.diagnostics.explain``）解释报错文本。

    那套码表尚未合入本分支、或函数本身抛错时返回 ``None``；调用方据此落
    ``L4003`` + ``provisional=True``，**不臆造具体错误码**。
    """
    try:
        from src.diagnostics import explain
    except Exception:
        return None
    try:
        diag = explain(message)
    except Exception:
        return None
    if diag is None:
        return None
    try:
        data = diag.to_dict() if hasattr(diag, 'to_dict') else dict(diag)
    except Exception:
        return None
    return _ai_normalize_diagnostic(data)


def _ai_split_fixes(hint):
    """把「建议:」文本切成可执行的候选修复（≤3 条），供 Agent 逐条试。"""
    if not hint:
        return []
    parts = [part.strip(' 。；;') for part in re.split(r'[；;]', hint)]
    return [part for part in parts if part][:AI_CHECK_MAX_FIXES]


def _ai_blocks(text):
    """把 enhanced_errors 的边框块拆成 ``[{'label', 'lines'}]``；没有块返回空表。"""
    blocks = []
    current = None
    for raw in _AI_ANSI_RE.sub('', text).splitlines():
        stripped = raw.strip()
        if _AI_BLOCK_START.match(stripped):
            current = {'label': stripped.lstrip('┌+- ').strip(), 'lines': []}
            continue
        if current is None:
            continue
        if _AI_BLOCK_END.match(stripped):
            blocks.append(current)
            current = None
            continue
        current['lines'].append(stripped.lstrip('│ ').strip())
    if current and current['lines']:
        blocks.append(current)
    return blocks


# 没有边框块时的纯文本兜底：`错误: 词法分析错误` + `词法错误 (行2, 列10): …` + `建议: …`
_AI_PLAIN_POS_RE = re.compile(r'[(（]\s*行\s*(\d+)\s*[,，]\s*列\s*(\d+)\s*[)）]')
_AI_ERR_HEAD_RE = re.compile(r'^\s*错误[:：]\s*(.+)$')
_AI_SUGGEST_LINE_RE = re.compile(r'^\s*建议[:：]\s*(.+)$')
_AI_NOISE_PREFIXES = ('📄', '总行数', '代码行', '注释行', '❌', '✅', '━━━', '参考示例', '教程')


def _ai_text_summary(text, limit=3):
    """取前几行非空、且不是检查头/计数的文本，最后兜底用。"""
    lines = []
    for line in _AI_ANSI_RE.sub('', text).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(_AI_NOISE_PREFIXES):
            continue
        lines.append(stripped)
    return ' '.join(lines[:limit])


def _ai_diagnostic_from_plain(text, default_stage):
    """没有边框块时，从 `错误:` / `(行N, 列M)` / `建议:` 这些行里取诊断。

    词法错误（如 `&&`）走的就是这条路：check 只打印文本，没有 `┌─` 块。
    拿不到的位置写 0，不猜。
    """
    raw = _AI_ANSI_RE.sub('', text)
    lines = raw.splitlines()
    title = ''
    detail = ''
    suggestions = []
    for index, line in enumerate(lines):
        head = _AI_ERR_HEAD_RE.match(line)
        if head and not title:
            title = head.group(1).strip()
            for follow in lines[index + 1:]:
                candidate = follow.strip()
                if not candidate or candidate.startswith(_AI_NOISE_PREFIXES):
                    continue
                if _AI_SUGGEST_LINE_RE.match(candidate) or candidate.startswith('参考示例'):
                    continue
                if re.match(r'^\d+\s', candidate):   # 源码片段行：` 2 如果 …`
                    continue
                detail = candidate
                break
        suggest = _AI_SUGGEST_LINE_RE.match(line)
        if suggest:
            suggestions.append(suggest.group(1).strip())
    if not title and not detail:
        summary = _ai_text_summary(text)
        if not summary:
            return None
        title = summary

    message = ' '.join(part for part in (title, detail) if part)
    line = column = 0
    match = _AI_PLAIN_POS_RE.search(detail) or _AI_POS_RE.search(detail)
    if match:
        line = int(match.group(1))
        column = int(match.group(2) or 0)
    else:
        match = _AI_LINE_CN_RE.search(raw)
        if match:
            line = int(match.group(1))
    if not line:
        # 运行期报错的位置写在括号里：`列表索引越界（rt:2）` / `（位置: 文件:3）`
        match = _AI_RUNTIME_POS_RE.search(detail) or _AI_RUNTIME_POS_RE.search(raw)
        if match:
            line = int(match.group(1))
    hint = '；'.join(suggestions)
    fixes = _ai_split_fixes(hint)
    explained = _ai_explain(message)
    if explained is not None:
        explained['line'] = line
        explained['column'] = column
        explained['stage'] = default_stage
        if not explained['hint']:
            explained['hint'] = hint
        if not explained['fixes']:
            explained['fixes'] = fixes
        return explained
    return _ai_json_diagnostic(
        'L4003', 'error', default_stage, line, column, message, hint, fixes, [], True)


def _ai_diagnostic_from_block(block, default_stage):
    """一条边框块 → 一条诊断；行列取块内真实值，取不到就 0（不猜）。"""
    label = block['label']
    stage = _AI_STAGE_BY_LABEL.get(label, default_stage)
    line = column = 0
    reason = ''
    suggestions = []
    references = []
    extra = []
    for text in block['lines']:
        match = _AI_POS_RE.search(text)
        if match and line == 0:
            line = int(match.group(1))
            column = int(match.group(2) or 0)
            continue
        match = _AI_REASON_RE.match(text)
        if match:
            reason = match.group(1).strip()
            continue
        match = _AI_NOTE_RE.match(text)
        if match:
            kind, value = match.group(1), match.group(2).strip()
            if kind in ('建议', '提示'):
                suggestions.append(value)
            else:
                references.append(value)
            continue
        if text:
            extra.append(text)
    message = reason or ' '.join(extra) or label
    hint = '；'.join([item for item in suggestions + references if item])
    fixes = _ai_split_fixes('；'.join(suggestions))
    explained = _ai_explain(message)
    if explained is not None:
        # 码表内部阶段名（如「运行时」）与 --json 契约的阶段名（语法检查/运行）不同，
        # 接线后统一取调用侧阶段，避免 Agent 拿到的 stage 随码表合入而漂移。
        explained['stage'] = stage
        explained['line'] = line
        explained['column'] = column
        # 阶段用 CLI 自己的口径（用法/语法检查/类型检查/运行）；码表的内部
        # 阶段名（如「运行时」）不进对外契约，免得 Agent 侧口径漂移。
        explained['stage'] = stage
        if not explained['hint']:
            explained['hint'] = hint
        if not explained['fixes']:
            explained['fixes'] = fixes
        return explained
    return _ai_json_diagnostic(
        'L4003', 'error', stage, line, column, message, hint, fixes, [], True)


def _ai_diagnostics_from_check(text, default_stage='语法检查'):
    """``light check`` 子进程输出 → 诊断列表；无边框块时退化成整段一条。"""
    blocks = _ai_blocks(text)
    if blocks:
        return [_ai_diagnostic_from_block(block, default_stage) for block in blocks]
    plain = _ai_diagnostic_from_plain(text, default_stage)
    return [plain] if plain is not None else []


def _ai_diagnostics_from_run(text, default_stage='运行'):
    """``light run`` 子进程输出（运行期报错）→ 诊断列表。"""
    blocks = _ai_blocks(text)
    if blocks:
        return [_ai_diagnostic_from_block(block, default_stage) for block in blocks]
    # 冲突解决（T-0326 land，2026-11-11）：保留 main 侧 T-0318 的通用兜底
    # _ai_diagnostic_from_plain()。326 分支里的内联 fallback 是同一逻辑的旧实现
    # （只取 line、column 恒 0），main 版在 check/run 两条路径共用且能解析
    # 「错误:/行N,列M/建议:」；保留旧实现会回退 11dd29911 的修复。
    plain = _ai_diagnostic_from_plain(text, default_stage)
    return [plain] if plain is not None else []


def _ai_emit_json(payload, started, exit_code):
    """stdout 只写一个 JSON 对象（前后无杂字），然后返回进程退出码。"""
    payload['duration_ms'] = int(round((time.monotonic() - started) * 1000))
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + '\n')
    sys.stdout.flush()
    return exit_code


# T-0326：check → 报错数据集 → 速查卡的反馈闭环接线。
# 归档只落本地磁盘（error_corpus.record），不联网、不上传、不加遥测；
# 任何失败只给一行 stderr 提醒，绝不改变 check 的退出码语义。
_AI_CORPUS_OFF_VALUES = frozenset(('off', '0', 'false', 'no', 'disabled'))


def _ai_corpus_enabled(args):
    """默认开启；--no-corpus 或 LIGHT_ERROR_CORPUS=off 关闭。"""
    if getattr(args, 'no_corpus', False):
        return False
    value = (os.environ.get('LIGHT_ERROR_CORPUS') or '').strip().lower()
    return value not in _AI_CORPUS_OFF_VALUES


def _ai_archive_diagnostics(diagnostics, source, args):
    """把 error 级诊断写进本地报错数据集；失败不阻断 check。"""
    if not _ai_corpus_enabled(args):
        return
    errors = [d for d in diagnostics if d.get('severity') == 'error']
    if not errors:
        return
    try:
        # 只调用公共接口 record()，不改 error_corpus 内部实现。
        from tools.ai_copilot.error_corpus import record
        try:
            from src.version import VERSION as lang_version
        except Exception:
            lang_version = str(VERSION)
        for diag in errors:
            record(diag, source, context={
                'line': diag.get('line', 0),
                'lang_level': 'v3',
                'backend': 'src',
                'light_version': str(lang_version),
            })
    except Exception as exc:
        _ai_log(f'[报错归档] 失败（不影响检查结果）：{exc}')


def _ai_stage_name(stage):
    """把内部阶段名归一到任务卡口径：词法 / 语法 / 类型 / 运行。"""
    text = str(stage or '')
    for key, name in (('词法', '词法'), ('语法', '语法'), ('类型', '类型'), ('运行', '运行')):
        if key in text:
            return name
    return '语法'


def _ai_fix_suggestions(diagnostics):
    """把各条诊断的 hint/fixes 聚合成可直接照做的修复清单（R222/T-0382）。"""
    suggestions = []
    for diag in diagnostics:
        fixes = list(diag.get('fixes') or [])
        hint = str(diag.get('hint') or '')
        if not fixes and not hint:
            continue
        suggestions.append({
            'code': diag.get('code'),
            'stage': diag.get('stage'),
            'line': diag.get('line'),
            'column': diag.get('column'),
            'hint': hint,
            'fixes': fixes,
            # T-0464：可套用的编辑（span + replacement），Agent 直接喂 `light patch`。
            'fix_edits': list(diag.get('fix_edits') or []),
        })
    return suggestions


# ═══════════════════════════════════════════════════════════════════
# T-0464：把 ①–⑤ 的纯模块接进 `ai check`（D1xx 惯性 / D2xx 归一 / 三层卡）
# ═══════════════════════════════════════════════════════════════════
# 设计取舍（写给后来人）：
#   * `fixes` 仍是**人读的中文**（T-0318 的 `--json` 契约把它锁定为 str 列表，
#     tests/test_ai_check_json.py 直接断言 `isinstance(x, str)`），所以「可套用」
#     的修复另开 `fix_edits`，结构 `{span:{start_line,start_col,end_line,end_col},
#     replacement}`，列 1-based、end 开区间，和 `light patch --edits` 同一口径。
#   * D1xx / D2xx 都是**增强**：模块缺失、扫描抛错时静默跳过，绝不能把
#     `ai check` 本身带崩；这是 T-0457/T-0458 卡面就定好的「纯模块」边界。
_STRICT_CODE_BY_KIND = {'ALIAS': 'D201', 'PUNCT': 'D202', 'TYPE': 'D203'}
_STRICT_KIND_NAMES = {'ALIAS': '别名', 'PUNCT': '中文标点', 'TYPE': '省略类型'}


def _ai_edit(start_line, start_col, end_line, end_col, replacement):
    """造一条可套用编辑（span 与 `light patch --edits` 同口径）。"""
    return {
        'span': {
            'start_line': int(start_line), 'start_col': int(start_col),
            'end_line': int(end_line), 'end_col': int(end_col),
        },
        'replacement': str(replacement),
    }


def _ai_import_module(name):
    """优先 `src.<name>`，退回顶层 `<name>`；两处都拿不到返回 None。"""
    for mod in ('src.' + name, name):
        try:
            return importlib.import_module(mod)
        except Exception:
            continue
    return None


def _ai_pyism_findings(source):
    """跑一次 D1xx 惯性扫描（T-0457）；模块缺失/扫描失败一律返回空表。"""
    module = _ai_import_module('ai_pyisms')
    scan = getattr(module, 'scan', None) if module is not None else None
    if scan is None:
        return []
    try:
        return list(scan(source))
    except Exception:
        return []


def _ai_pyism_diagnostic(finding, line_text=''):
    """`ai_pyisms.Finding` → `--json` 诊断（D1xx，位置取 token 真值）。"""
    module = _ai_import_module('ai_pyisms')
    code_info = getattr(module, 'code_info', None) if module is not None else None
    info = None
    if code_info is not None:
        try:
            info = code_info(finding.code)
        except Exception:
            info = None
    severity = getattr(info, 'severity', 'error')
    hint = getattr(info, 'hint', '')
    diag = _ai_json_diagnostic(
        finding.code, severity, '语法检查', finding.line, finding.column,
        finding.message, hint, [finding.message],
        [finding.replacement] if finding.replacement else [], False)
    if finding.replacement:
        end_col = len(line_text) + 1 if line_text else finding.end_column
        diag['fix_edits'] = [_ai_edit(
            finding.line, 1, finding.line, max(end_col, finding.column + 1),
            finding.replacement)]
    return diag


def _ai_wire_pyisms(diagnostics, source):
    """用 D1xx 的真实码**替换**同义行上的 `L4003` 占位诊断。

    为什么按行替换而不是无条件追加：`def 问候():` 这类源码的报错文本落在行尾
    冒号上，归因不出所以然 → `L4003`；而 `ai_pyisms.scan()` 已经知道「整行该
    写成什么」。两套并存会让 Agent 收到自相矛盾的两条。

    例外（保留 L4003 并追加 D1xx）：编译器已经给出「词法错误」这种**位置可信**
    的词法诊断时（如 `&&` 报 2:10），原文比 D1xx 的一句话更精确——保留原文，
    D1xx 只作为「该怎么改」的补充，不覆盖。tests/test_ai_check_json.py 的
    `TestPlainTextFallback` 就锁着这条口径。
    """
    findings = _ai_pyism_findings(source)
    if not findings:
        return diagnostics
    lines = source.split('\n')
    hit_lines = {finding.line for finding in findings}
    kept = [d for d in diagnostics
            if d.get('line') not in hit_lines
            or '词法' in str(d.get('message') or '')]
    wired = list(kept)
    for finding in findings:
        index = finding.line - 1
        line_text = lines[index] if 0 <= index < len(lines) else ''
        wired.append(_ai_pyism_diagnostic(finding, line_text))
    wired.sort(key=lambda d: (d.get('line', 0), d.get('column', 0)))
    return wired


def _ai_strict_diagnostics(source):
    """`ai check --strict`：别名/中文标点/省略类型全部作为 warning 输出。

    T-0458 的 `StrictFinding` 没有码，这里按 kind 落 D201/D202/D203
    （D2xx 段位 = 「非规范写法」，与 D1xx「Python 惯性」并列）。
    """
    module = _ai_import_module('ai_strict')
    check = getattr(module, 'check', None) if module is not None else None
    if check is None:
        return []
    try:
        findings = list(check(source))
    except Exception as exc:       # spec 读不到等：只提醒，不影响检查结果
        _ai_log(f'[strict] 跳过：{type(exc).__name__}: {exc}')
        return []
    diagnostics = []
    for finding in findings:
        code = _STRICT_CODE_BY_KIND.get(finding.kind, 'D200')
        diag = _ai_json_diagnostic(
            code, 'warning', '语法检查', finding.line, finding.column,
            finding.message, f'改为「{finding.expected}」', [finding.message], [], False)
        diag['strict_kind'] = finding.kind
        diag['expected'] = finding.expected
        diag['actual'] = finding.actual
        if finding.replacement:
            diag['fix_edits'] = [_ai_edit(
                finding.line, finding.column, finding.line, finding.end_column,
                finding.replacement)]
        diagnostics.append(diag)
    return diagnostics


def _ai_print_form_diagnostics(source):
    """T-0853：`印` 形态的 **error 级** 静态诊断（L4004–L4006）。

    与 D2xx（`--strict` 的文体 warning）分工：这三种写法运行期必炸，属于
    「语法检查」真错误，因此不看 `--strict`，`ai check --fast` 也照报。
    判据只读 token 流（`src/ai_strict.py::check_print_forms`），模块缺失 /
    分词失败一律静默跳过——增强模块不能把 `ai check` 本身带崩。
    """
    module = _ai_import_module('ai_strict')
    scan = getattr(module, 'check_print_forms', None) if module is not None else None
    if scan is None:
        return []
    try:
        findings = list(scan(source))
    except Exception as exc:
        _ai_log(f'[print-form] 跳过：{type(exc).__name__}: {exc}')
        return []
    diagnostics = []
    for finding in findings:
        diag = _ai_json_diagnostic(
            finding.code, 'error', '语法检查', finding.line, finding.column,
            finding.message, finding.hint, [finding.message], [], False)
        diag['expected'] = '印(值)'
        diag['actual'] = ''
        diagnostics.append(diag)
    return diagnostics


def _print_strict_warnings(source):
    """`light check --strict` 的文本版 warning 段（默认关，不改变既有输出）。"""
    diagnostics = _ai_strict_diagnostics(source)
    if not diagnostics:
        print('\n⚠ 非规范写法：未发现（--strict）')
        return
    print(f'\n⚠ 非规范写法 ({len(diagnostics)} 处，--strict):')
    for diag in diagnostics:
        kind = _STRICT_KIND_NAMES.get(diag.get('strict_kind'), '')
        print(f'  · 第 {diag["line"]} 行第 {diag["column"]} 列 '
              f'[{diag["code"]} {kind}] {diag["message"]}')


# ═══════════════════════════════════════════════════════════════════
# T-0585：`light ai lint --style=工程体|教学体`（文体收敛，只告警不阻塞）
# ═══════════════════════════════════════════════════════════════════
AI_LINT_SCHEMA_VERSION = 1
AI_LINT_EXIT_OK = 0
AI_LINT_EXIT_USAGE = 2
AI_LINT_DEFAULT_STYLE = '工程体'
AI_LINT_STYLES = ('工程体', '教学体')
#: 卡面红线：stdlib/ 存量双轨名是兼容契约，一律不扫。
_AI_LINT_SKIP_DIRS = frozenset({'stdlib', '.git', '__pycache__', 'node_modules'})


def _ai_lint_style_from_config():
    """从最近的 light.toml 读 ``[linter].style``；没有就返回 None。"""
    try:
        import tomllib
    except ImportError:          # py<3.11：不引入新依赖，退回默认文体
        return None
    candidates = []
    here = os.path.abspath(os.getcwd())
    while True:
        candidates.append(os.path.join(here, 'light.toml'))
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    candidates.append(os.path.join(_PROJECT_DIR, 'light.toml'))
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, 'rb') as f:
                data = tomllib.load(f)
        except Exception:
            continue
        section = data.get('linter') if isinstance(data, dict) else None
        value = section.get('style') if isinstance(section, dict) else None
        if value in AI_LINT_STYLES:
            return value
    return None


def _ai_lint_collect(target):
    """收集待检查的 .light 文件（目录递归；跳过 stdlib/ 等）。"""
    if os.path.isfile(target):
        return [target]
    files = []
    for root, dirs, names in os.walk(target):
        dirs[:] = sorted(
            d for d in dirs
            if d not in _AI_LINT_SKIP_DIRS and not d.startswith('.'))
        for name in sorted(names):
            if name.endswith('.light'):
                files.append(os.path.join(root, name))
    return files


def _ai_lint_display_path(path):
    """尽量给相对路径，失败退绝对值。"""
    try:
        rel = os.path.relpath(path)
    except ValueError:
        return path
    return rel if not rel.startswith('..') else path


def _ai_lint_usage_error(args, message, started):
    """用法错：JSON 时也输出一个可消费的诊断，退出码 2。"""
    if getattr(args, 'json', False):
        payload = {
            'schema_version': AI_LINT_SCHEMA_VERSION,
            'ok': False,
            'style': getattr(args, 'style', None),
            'style_kind': getattr(args, 'style', None),
            'target': getattr(args, 'target', None),
            'rule_count': 0,
            'files': 0,
            'diagnostics': [_ai_json_diagnostic(
                'L4003', 'error', '用法', 0, 0, message, '', [], [], True)],
            'duration_ms': 0,
        }
        return _ai_emit_json(payload, started, AI_LINT_EXIT_USAGE)
    print(f'用法错误: {message}', file=sys.stderr)
    return AI_LINT_EXIT_USAGE


def _ai_lint(args):
    """``light ai lint`` 主流程：只告警不阻塞，成功时退出码恒 0。"""
    started = time.monotonic()
    style = getattr(args, 'style', None) or _ai_lint_style_from_config()
    if style is None:
        style = AI_LINT_DEFAULT_STYLE
    if style not in AI_LINT_STYLES:
        return _ai_lint_usage_error(
            args, f'未知文体 {style!r}（只允许 {AI_LINT_STYLES}）', started)

    target = args.target
    if not os.path.exists(target):
        return _ai_lint_usage_error(args, f'路径不存在: {target}', started)

    module = _ai_import_module('ai_strict')
    check_style = getattr(module, 'check_style', None) if module is not None else None
    if check_style is None:
        return _ai_lint_usage_error(
            args, '找不到 src/ai_strict.py（文体规则表入口）', started)

    files = _ai_lint_collect(target)
    diagnostics = []
    rule_count = 0
    for filepath in files:
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                source = f.read()
        except (OSError, UnicodeDecodeError) as exc:
            _ai_log(f'[文体] 跳过不可读文件 {filepath}: {exc}')
            continue
        try:
            report = module.check_style_report(source, style=style)
        except Exception as exc:
            # spec 读不到 / 分词失败：不硬凑结果，按用法错退出。
            return _ai_lint_usage_error(
                args, f'文体检查失败: {type(exc).__name__}: {exc}', started)
        rule_count = max(rule_count, int(getattr(report, 'rule_count', 0)))
        for finding in getattr(report, 'findings', []):
            diag = _ai_json_diagnostic(
                finding.code, 'warning', '文体检查', finding.line, finding.column,
                finding.message, finding.hint, list(finding.fixes), [], False)
            diag['style_kind'] = finding.style_kind
            diag['file'] = _ai_lint_display_path(filepath)
            diag['actual'] = finding.actual
            diag['expected'] = finding.expected
            diag['fix_edits'] = [_ai_edit(
                finding.line, finding.column, finding.line, finding.end_column,
                finding.expected)]
            diagnostics.append(diag)

    payload = {
        'schema_version': AI_LINT_SCHEMA_VERSION,
        'ok': True,       # 文体只告警，永不阻塞
        'style': style,
        'style_kind': style,
        'target': target,
        'rule_count': rule_count,
        'files': len(files),
        'diagnostics': diagnostics,
        'duration_ms': 0,
    }
    if getattr(args, 'json', False):
        return _ai_emit_json(payload, started, AI_LINT_EXIT_OK)

    print(f'[文体] 目标={style}，规则 {rule_count} 条，扫描 {len(files)} 个文件')
    for diag in diagnostics:
        print(f"  {diag['file']}:{diag['line']}:{diag['column']}  "
              f"[{diag['code']}] {diag['message']} → {diag['hint']}")
    print(f'共 {len(diagnostics)} 处风格告警（只告警，不阻塞）')
    return AI_LINT_EXIT_OK


# ═══════════════════════════════════════════════════════════════════
# T-0586 · light ai builtins：内置名 / 签名 / 中文关键字别名
# ═══════════════════════════════════════════════════════════════════
AI_BUILTINS_SCHEMA_VERSION = 1


def _load_kwarg_alias_registry():
    """按文件路径加载 stdlib/_kwarg_alias_runtime.py。

    走 spec 直接加载而不是 `import stdlib...`：stdlib 包的 ``__init__`` 会
    star-import 一长串模块并安装导入钩子，查个签名不该触发这些副作用。
    """
    path = os.path.join(_PROJECT_DIR, 'stdlib', '_kwarg_alias_runtime.py')
    if not os.path.isfile(path):
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            '_kwarg_alias_runtime_ai', path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as exc:  # noqa: BLE001 —— 查名字失败不该让 CLI 崩
        _ai_log(f'[内置] 别名注册表加载失败: {exc}')
        return None


def _ast_signatures(path):
    """用 AST 取 .py 顶层函数签名（不执行被查模块）。"""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            tree = ast.parse(f.read())
    except (OSError, SyntaxError):
        return {}
    out = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        args = list(node.args.posonlyargs) + list(node.args.args)
        defaults = list(node.args.defaults)
        n_def = len(defaults)
        parts = []
        for i, a in enumerate(args):
            if i >= len(args) - n_def:
                d = defaults[i - (len(args) - n_def)]
                try:
                    parts.append(f"{a.arg}={ast.unparse(d)}")
                except Exception:  # noqa: BLE001
                    parts.append(f"{a.arg}=…")
            else:
                parts.append(a.arg)
        if node.args.vararg:
            parts.append('*' + node.args.vararg.arg)
        if node.args.kwarg:
            parts.append('**' + node.args.kwarg.arg)
        out[node.name] = f"{node.name}({', '.join(parts)})"
    return out


def _ai_builtins_index():
    """从 spec 汇总一份「可调用名 → 模块 / 签名」索引（T-0540）。

    不新造第二份名字清单：L0 动词来自 ``spec.keywords``，标准库导出来自
    ``spec.stdlib.模块[].导出``。同名（如「求和」在多模块出现）合并成一条，
    模块列表保留全部来源，避免 agent 误以为只有一个。
    """
    spec_path = os.path.join(_PROJECT_DIR, 'spec', 'light.spec.json')
    with open(spec_path, 'r', encoding='utf-8') as handle:
        spec = json.load(handle)
    index = {}
    for keyword in spec.get('keywords', []):
        name = keyword.get('字')
        if not name or keyword.get('类别') != '运算符动词':
            continue
        index[name] = {
            'name': name,
            'signature': name + '(…)',
            'module': '内建',
            'modules': ['内建'],
            'alias_of': keyword.get('主形式') or '',
            'source': keyword.get('来源') or '',
        }
    for module in spec.get('stdlib', {}).get('模块', []):
        module_name = module.get('模块', '')
        for entry in module.get('导出', []):
            name = entry.get('名字')
            if not name:
                continue
            required = entry.get('必填参数', 0)
            total = entry.get('参数个数', required)
            signature = '%s(%s)' % (name, '…' if total == required else '…[, …]')
            record = index.setdefault(name, {
                'name': name, 'signature': signature, 'module': module_name,
                'modules': [], 'alias_of': '', 'source': entry.get('来源', ''),
            })
            if module_name and module_name not in record['modules']:
                record['modules'].append(module_name)
            if record['module'] == '内建':
                record['module'] = module_name
            record['source'] = record['source'] or entry.get('来源') or ''
    return index


def _ai_builtins(args):
    """``light ai builtins`` 主流程：列内置名、签名与中文关键字别名。

    ``--json`` 时 stdout 只有一个 JSON 对象。T-0586 合并要点：spec 索引
    （``items``，1000+ 条、含 ``module`` 与 ``closest`` 最近名）与 T-0586 的
    ``builtins`` / ``keyword_aliases`` / ``coverage`` 并存——两套契约各有
    消费者（T-0540 的机器查询测试锁 ``items``/``found``/``closest``，
    T-0586 的别名测试锁 ``builtins``/``keyword_aliases``），不能二选一。
    退出码恒 0（查询类命令，不含判据）。
    """
    started = time.monotonic()
    registry = _load_kwarg_alias_registry()
    if registry is None:
        return 2
    aliases = dict(getattr(registry, 'KEYWORD_ALIASES', {}) or {})
    source_callable = dict(getattr(registry, 'SOURCE_CALLABLE', {}) or {})
    uncovered = dict(getattr(registry, '未覆盖说明', {}) or {})

    # T-0540：spec 是单一事实源，全量名与最近名都以它为准。
    index = _ai_builtins_index()
    spec_names = sorted(index)

    # T-0586：AST 签名（真实形参名），给别名归一后的签名展示用。
    signatures = {}
    signatures.update(_ast_signatures(
        os.path.join(_PROJECT_DIR, 'stdlib', 'builtins.py')))
    signatures.update(_ast_signatures(
        os.path.join(_PROJECT_DIR, 'stdlib', 'HTTP.py')))

    wanted = getattr(args, 'name', None)
    # 名字全集 = spec 索引 ∪ 别名注册表（后者含打开文件等 Python 侧补充）。
    all_names = sorted(set(spec_names) | set(aliases))
    if wanted:
        all_names = [n for n in all_names if n == wanted]

    entries = []
    for name in all_names:
        record = index.get(name) or {}
        entries.append({
            'name': name,
            'signature': signatures.get(name) or record.get('signature') or name,
            'module': record.get('module', ''),
            'modules': record.get('modules', []),
            'alias_of': record.get('alias_of', ''),
            'source': record.get('source', ''),
            'keyword_aliases': dict(aliases.get(name, {})),
            '源码直呼可用': bool(source_callable.get(name, name not in aliases)),
        })

    payload = {
        'schema_version': AI_BUILTINS_SCHEMA_VERSION,
        # count 语义取 T-0586（本次返回条数）；T-0540 断言 count == len(items)，
        # 故单名查询时 items 也只放命中的那一条，全量时两者自然相等。
        'count': len(entries),
        # T-0586 契约
        'builtins': entries,
        'keyword_aliases': aliases,
        'coverage': {
            '源码直呼可用': sorted(
                n for n in aliases if source_callable.get(n, True)),
            '仅Python侧': sorted(
                n for n in aliases if not source_callable.get(n, True)),
            '未覆盖说明': uncovered,
        },
        # T-0540 契约（同一批数据，键名不同）
        'query': wanted or '',
        'found': bool(wanted and wanted in index),
        'matches': ([index[wanted]] if wanted and wanted in index else []),
        'closest': ([] if not wanted or wanted in index
                    else difflib.get_close_matches(wanted, spec_names,
                                                   n=3, cutoff=0.4)),
        # items 与 entries 同一批数据（含 3 个仅在别名注册表里的名字），
        # 这样 T-0540 的 `count == len(items)` 恒成立，不必依赖两套计数。
        'items': [{
            'name': e['name'],
            'signature': e['signature'],
            'module': e['module'] or '内建',
            'modules': e['modules'],
            'alias_of': e['alias_of'],
            'source': e['source'],
        } for e in entries],
    }

    if getattr(args, 'json', False):
        return _ai_emit_json(payload, started, 0)

    aliased = [e for e in entries if e['keyword_aliases']]
    if wanted:
        if payload['found']:
            item = entries[0] if entries else {}
            print(f"找到：{item.get('name')}  签名：{item.get('signature')}  "
                  f"模块：{item.get('module') or '（未知）'}")
            if item.get('keyword_aliases'):
                grouped = {}
                for a, c in item['keyword_aliases'].items():
                    if a != c:
                        grouped.setdefault(c, []).append(a)
                for c, als in grouped.items():
                    print(f"  关键字别名: {' / '.join(sorted(als))} -> {c}")
        else:
            print(f"未找到：{wanted}")
            if payload['closest']:
                print('最接近的名字：' + '、'.join(payload['closest']))
        return 0

    print(f"[内置] {len(entries)} 个名字，其中 {len(aliased)} 个带中文关键字别名")
    for e in aliased:
        print(f"  {e['signature']}  [{e['module'] or e['source'] or '标准库'}]")
        grouped = {}
        for a, c in e['keyword_aliases'].items():
            if a != c:
                grouped.setdefault(c, []).append(a)
        for c, als in grouped.items():
            print(f"    关键字别名: {' / '.join(sorted(als))} -> {c}")
    if payload['coverage']['仅Python侧']:
        print('  仅 Python 侧可用（.light 源码直呼需改代码生成器）: '
              + '、'.join(payload['coverage']['仅Python侧']))
    if '请求' in uncovered:
        print('  说明: 光明没有名为「请求」的全局内置，请用 HTTP获取 / HTTP发送 家族。')
    return 0


def _ai_fast_syntax_diagnostics(source, filepath):
    """`ai check --fast`：进程内只做语法解析（不起子进程、不跑类型检查/运行检查）。

    解析逻辑与 `cmd_check` 的 src 后端保持同一套判据（parser 返回 None 时找
    第一个未消费的实质 token；抛异常时走 `enhanced_errors.format_error`），
    因此同一份坏文件的 error 与默认路径同源，不另造第二套判断。
    """
    try:
        from light_parser_v3 import LightParser
        from enhanced_errors import format_error
    except Exception as exc:
        return [_ai_json_diagnostic(
            'L4003', 'error', '语法检查', 0, 0, f'语法检查模块加载失败: {exc}', '', [], [], True)]
    try:
        parser = LightParser()
        module = parser.parse(source)
        if module is not None:
            first_unparsed = None
            for index in range(parser.pos, len(parser.tokens)):
                token = parser.tokens[index]
                if token.type.name not in ('NEWLINE', 'DEDENT', 'INDENT', 'DOT', 'EOF'):
                    first_unparsed = token
                    break
            if first_unparsed is not None:
                message = f"解析失败：无法识别语法 '{first_unparsed.value}'"
                return _ai_diagnostics_from_check(
                    format_error(source, Exception(message), first_unparsed.line,
                                 first_unparsed.col))
            return []
        first_unparsed = None
        for index in range(parser.pos, len(parser.tokens)):
            token = parser.tokens[index]
            if token.type.name not in ('NEWLINE', 'DEDENT', 'INDENT', 'DOT', 'EOF'):
                first_unparsed = token
                break
        if first_unparsed is None:
            return [_ai_json_diagnostic(
                'L4003', 'error', '语法检查', 0, 0, '解析失败：返回空模块', '', [], [], True)]
        message = f"解析失败：无法识别语法 '{first_unparsed.value}'"
        return _ai_diagnostics_from_check(
            format_error(source, Exception(message), first_unparsed.line,
                         first_unparsed.col))
    except Exception as exc:
        try:
            text = format_error(source, exc)
        except Exception:
            text = f'错误: {exc}'
        return _ai_diagnostics_from_check(text)


def _ai_check_json(args):
    """``light ai check --json`` 主流程：返回退出码 0/1/2。"""
    started = time.monotonic()
    # T-0540（0.4.3）：agent 按相对路径自查时，子进程固定 cwd=_PROJECT_DIR，
    # 相对路径会被解释成「仓库根下的同名文件」→ 60/60 假「文件不存在」。
    # 这里按**调用方 cwd** 解析成绝对路径后再走原有流程；`file` 仍回显原输入，
    # 兼容既有 consumer，新增 `resolved_path` 给需要落盘的调用方。
    requested_path = args.file
    filepath = os.path.abspath(os.path.expanduser(requested_path))
    # T-0583：`--agent` 是 agent 侧预设，等价于 `--strict --fast`。只在显式给出时
    # 改变本次调用；默认 strict/fast 关态与存量语义逐字不变。
    agent = bool(getattr(args, 'agent', False))
    strict = agent or bool(getattr(args, 'strict', False))
    fast = agent or bool(getattr(args, 'fast', False))
    payload = {
        'schema_version': AI_CHECK_SCHEMA_VERSION,
        'ok': False,
        'file': requested_path,
        'resolved_path': filepath,
        'backend_hints': [],
        'diagnostics': [],
        'duration_ms': 0,
    }
    if agent:
        payload['profile'] = 'agent'

    if not os.path.isfile(filepath):
        payload['diagnostics'].append(_ai_json_diagnostic(
            'L4003', 'error', '用法', 0, 0, f'文件不存在: {filepath}',
            '确认路径拼写，或改用绝对路径', [], [], True))
        return _ai_emit_json(payload, started, AI_CHECK_EXIT_USAGE)

    try:
        with open(filepath, 'rb') as f:
            source, 编码 = _解码源码(f.read())
    except OSError as exc:
        payload['diagnostics'].append(_ai_json_diagnostic(
            _UNCLASSIFIED_CODE, 'error', '用法', 0, 0, f'文件读取失败: {exc}',
            '确认文件可读（路径、权限、是否被占用）', [], [], True))
        return _ai_emit_json(payload, started, AI_CHECK_EXIT_USAGE)

    # T-0787：存盘编码不该伪装成语法错误，也不该落未分类兜底码。
    # 退出码按 CLI 契约走 1（这是「有 error」），不是 2（用法错）。
    if not 编码.startswith('UTF-8'):
        payload['diagnostics'].append(_ai_json_diagnostic(
            _ENCODING_CODE, 'error', '词法', 0, 0, _编码错误提示(编码, filepath),
            '用记事本 / VS Code 另存为 UTF-8（带不带 BOM 都可以）；'
            'GBK/GB18030 源码需要先转码', [], [], False))
        return _ai_emit_json(payload, started, AI_CHECK_EXIT_DIAGNOSTIC)

    for keyword, (desc, suggestion) in _AI_BACKEND_KEYWORDS.items():
        # 匹配独立关键字：前后都不是标识符字符
        if re.search(r'(?<![a-zA-Z0-9_\u4e00-\u9fff])' + re.escape(keyword)
                     + r'(?![a-zA-Z0-9_\u4e00-\u9fff])', source):
            payload['backend_hints'].append({
                'keyword': keyword, 'desc': desc, 'suggestion': suggestion})
    for hint in payload['backend_hints']:
        _ai_log(f"[0/2] 后端感知：检测到「{hint['keyword']}」({hint['desc']})"
                f" → {hint['suggestion']}")

    if fast:
        _ai_log(f'[1/2] 语法检查（--fast：进程内，跳过类型检查/运行检查）: {filepath}')
        payload['diagnostics'].extend(_ai_fast_syntax_diagnostics(source, filepath))
    else:
        _ai_log(f'[1/2] 语法检查: {filepath}')
        try:
            checked = subprocess.run(
                [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'check', filepath],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                cwd=_PROJECT_DIR,
            )
            check_text = (checked.stdout or '')
            if checked.stderr:
                check_text += '\n' + checked.stderr
            if checked.returncode != 0:
                diagnostics = _ai_diagnostics_from_check(check_text)
                for diag in diagnostics:
                    _ai_log(f"  ✗ {diag['code']}（第 {diag['line']} 行）: "
                            f"{diag['message'][:60]}")
                payload['diagnostics'].extend(diagnostics)
            else:
                _ai_log('  ✓ 语法检查通过')
        except Exception as exc:
            # 子进程本身起不来：也要给出可消费的诊断，而不是把 traceback 丢给调用方
            payload['diagnostics'].append(_ai_json_diagnostic(
                'L4003', 'error', '语法检查', 0, 0, f'语法检查进程启动失败: {exc}',
                '', [], [], True))

    # T-0464：D1xx 惯性诊断接管同义行上的 L4003（`def`/`if`/`&&`/单引号…）。
    payload['diagnostics'] = _ai_wire_pyisms(payload['diagnostics'], source)
    # T-0853：`印` 形态的 error 级静态诊断（与下面的 D2xx warning 分开：这里是
    # 「运行期一定炸」的真错误，--fast / --agent 一律报，不看 --strict）。
    payload['diagnostics'].extend(_ai_print_form_diagnostics(source))
    # T-0464/T-0583：--strict 或 --agent 才输出 D2xx（别名/中文标点/省略类型），默认关。
    if strict:
        strict_diags = _ai_strict_diagnostics(source)
        if strict_diags:
            _ai_log(f'[strict] 非规范写法 {len(strict_diags)} 处（warning，不影响退出码）')
            payload['diagnostics'].extend(strict_diags)

    if fast and getattr(args, 'run', False):
        if agent:
            _ai_log('[2/2] --agent 预设跳过 --run（与 --fast 同口径）：运行检查已跳过')
        else:
            _ai_log('[2/2] --fast 与 --run 互斥：已跳过运行检查')
    elif args.run:
        _ai_log(f'[2/2] 运行测试: {filepath}')
        try:
            ran = subprocess.run(
                [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'run', filepath],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                cwd=_PROJECT_DIR, timeout=args.timeout,
            )
            if ran.returncode != 0:
                run_text = (ran.stderr or '')
                if ran.stdout:
                    run_text += '\n' + ran.stdout
                diagnostics = _ai_diagnostics_from_run(run_text)
                for diag in diagnostics:
                    _ai_log(f"  ✗ 运行: {diag['message'][:60]}")
                payload['diagnostics'].extend(diagnostics)
            else:
                _ai_log('  ✓ 运行成功')
        except subprocess.TimeoutExpired:
            payload['diagnostics'].append(_ai_json_diagnostic(
                'L4003', 'error', '运行', 0, 0, f'运行超时（{args.timeout}秒）',
                '用 --timeout 放宽，或检查是否存在死循环', [], [], True))
    else:
        _ai_log('[2/2] 跳过运行检查（使用 --run 启用）')

    payload['ok'] = not any(
        diag['severity'] == 'error' for diag in payload['diagnostics'])
    # R222/T-0382：补两个顶层字段（既有字段一个不动，向后兼容）。
    # stage = 首个诊断的归一阶段；没有诊断时 = 实际跑到的最后阶段。
    first = payload['diagnostics'][0] if payload['diagnostics'] else None
    payload['stage'] = (_ai_stage_name(first['stage']) if first
                        else ('运行' if args.run and not fast else '语法'))
    payload['fix_suggestions'] = _ai_fix_suggestions(payload['diagnostics'])
    _ai_archive_diagnostics(payload['diagnostics'], source, args)
    return _ai_emit_json(
        payload, started,
        AI_CHECK_EXIT_OK if payload['ok'] else AI_CHECK_EXIT_DIAGNOSTIC)


def _cmd_ai(args):
    """AI Copilot 入口"""
    _ensure_utf8()

    # 动态导入，避免影响非 AI 命令的启动速度
    _AI_DIR = os.path.join(_PROJECT_DIR, 'tools', 'ai_copilot')
    sys.path.insert(0, _AI_DIR)

    ai_cmd = getattr(args, 'ai_command', None)
    if not ai_cmd:
        print('用法: light ai <子命令> [选项]')
        print('子命令: prompt, card, snippets, examples, check, lint, builtins')
        return

    if ai_cmd == 'prompt':
        from prompt_generator import generate_prompt
        mode = args.mode or 'auto'
        compact = not args.full
        user_input = args.input
        if os.path.isfile(user_input):
            with open(user_input, encoding='utf-8') as f:
                user_input = f.read()
        prompt = generate_prompt(user_input, mode=mode, compact=compact)
        print(prompt)

    elif ai_cmd == 'card':
        from syntax_card import generate_syntax_card, status_banner
        level = getattr(args, 'level', None)
        if level is None:
            level = 'standard' if getattr(args, 'full', False) else 'compact'
        ranked = None
        if getattr(args, 'rank_pitfalls', False):
            try:
                from error_stats import rank_pitfalls
                ranked = rank_pitfalls()
            except Exception:
                ranked = None          # 模块缺失/无数据 → 静态卡，输出不变
        card = generate_syntax_card(
            level=level, include_verbs=args.verbs, ranked=ranked)
        # 状态 banner 在 standard/full 前置；compact 默认不前置——它有 ≤300 字符
        # 硬上限（T-0459 判据按 len() 计），72 字符的 banner 会直接破线。
        # 例外：`--rank-pitfalls` 时 compact 也带 banner——反馈闭环要求卡片顶部
        # 引用 STATUS.md（tests/test_ai_feedback_loop.py 锁着这条），此时卡片本
        # 已因为置顶区块超出 compact 的信息预算，不再受 300 字符约束。
        if level != 'compact' or ranked:
            try:
                banner = status_banner()   # STATUS.md 读不到时返回空串
            except Exception:
                banner = ''
            if banner:
                card = banner + card
        if getattr(args, 'json', False):
            print(json.dumps({'ranked': ranked or [], 'card': card},
                             ensure_ascii=False))
        else:
            print(card)

    elif ai_cmd == 'snippets':
        from snippets import list_snippets, get_snippet
        if args.name:
            snippet = get_snippet(args.name)
            if not snippet:
                print(f"片段不存在: {args.name}")
                return
            print(f"名称：{args.name}")
            print(f"用途：{snippet['desc']}")
            print(f"模板：\n{snippet['code']}")
            if 'example' in snippet:
                print(f"示例：\n{snippet['example']}")
            if 'pitfall' in snippet:
                print(f"⚠暗坑：{snippet['pitfall']}")
        else:
            print(list_snippets())

    elif ai_cmd == 'examples':
        from syntax_card import generate_example_pairs
        print(generate_example_pairs())

    elif ai_cmd == 'lint':
        # 文体收敛：只告警不阻塞，退出码恒 0（用法错 2）。
        sys.exit(_ai_lint(args))

    elif ai_cmd == 'builtins':
        # T-0586：查询类命令，退出码恒 0（注册表缺失时 2）。
        # 合并时这里曾有两条同名分支（T-0540 的旧实现在前），导致本条不可达；
        # 已删除旧分支，`ai builtins --json` 统一走 T-0586 实现。
        sys.exit(_ai_builtins(args))

    elif ai_cmd == 'check':
        # 机器可读路径：单条 JSON、进度走 stderr、退出码 0/1/2（T-0318）。
        # 没有 --json 时继续走下面这段原有文本路径，输出逐字不变。
        if getattr(args, 'json', False):
            sys.exit(_ai_check_json(args))

        filepath = args.file
        if not os.path.isfile(filepath):
            print(f"文件不存在: {filepath}")
            return

        # ── 后端感知检测 ──
        # T-0787：BOM 静默剥离；非 UTF-8 直接按「有 error」退出 1，
        # 不要再让下游 `light check` 抛一串看不懂的异常。
        try:
            with open(filepath, 'rb') as f:
                source, 编码 = _解码源码(f.read())
        except OSError as exc:
            print(f"文件读取失败: {exc}")
            sys.exit(AI_CHECK_EXIT_USAGE)
        if not 编码.startswith('UTF-8'):
            print(f"[0/2] ✗ 源码编码（{_ENCODING_CODE}）")
            print(f"  {_编码错误提示(编码, filepath)}")
            sys.exit(AI_CHECK_EXIT_DIAGNOSTIC)

        detected = []
        for kw, (desc, _suggestion) in _AI_BACKEND_KEYWORDS.items():
            # 匹配独立关键字：前面不是标识符字符，后面是空格/冒号/换行/括号
            if re.search(r'(?<![a-zA-Z0-9_\u4e00-\u9fff])' + re.escape(kw) + r'(?![a-zA-Z0-9_\u4e00-\u9fff])', source):
                detected.append((kw, desc))

        if detected:
            print(f"[0/2] ⚠ 后端感知检测")
            for kw, desc in detected:
                print(f"  · 检测到「{kw}」({desc})")
            print(f"  → 类系统在 SRC 后端下运行无输出，建议使用 LLVM 后端：")
            print(f"     light compile {filepath} --backend llvm-typed")
            print()

        # 语法检查
        print(f"[1/2] 语法检查: {filepath}")
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'check', filepath],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            cwd=_PROJECT_DIR,
        )
        if result.returncode != 0:
            print(f"  ✗ 语法检查失败:")
            if result.stdout:
                print(result.stdout)
            if result.stderr:
                print(result.stderr)
        else:
            print(f"  ✓ 语法检查通过")

        if args.run:
            print(f"[2/2] 运行测试: {filepath}")
            try:
                result = subprocess.run(
                    [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'run', filepath],
                    capture_output=True, text=True, encoding='utf-8', errors='replace',
                    cwd=_PROJECT_DIR,
                    timeout=args.timeout,
                )
                if result.returncode != 0:
                    print(f"  ✗ 运行失败:")
                    if result.stdout:
                        print(result.stdout)
                    if result.stderr:
                        print(result.stderr)
                else:
                    print(f"  ✓ 运行成功")
                    if result.stdout and result.stdout.strip():
                        print(f"  输出:")
                        for line in result.stdout.strip().split('\n'):
                            print(f"    {line}")
            except subprocess.TimeoutExpired:
                print(f"  ✗ 运行超时（{args.timeout}秒）")
        else:
            print("[2/2] 跳过运行检查（使用 --run 启用）")

    elif ai_cmd == 'generate':
        from pipeline import generate_pipeline
        prompt = generate_pipeline(
            requirement=args.requirement,
            model_size=args.model_size,
            mode=args.mode,
        )
        print(prompt)

    elif ai_cmd == 'fix':
        from pipeline import fix_pipeline
        if not os.path.isfile(args.file):
            print(f"文件不存在: {args.file}")
            return
        prompt = fix_pipeline(
            filepath=args.file,
            error=args.error,
            model_size=args.model_size,
        )
        print(prompt)

    elif ai_cmd == 'translate':
        from translator import PythonToLightTranslator, LightToPythonTranslator

        if args.to_light:
            src_path, translator, err_label = args.to_light, PythonToLightTranslator(), 'Python 语法错误'
        else:
            src_path, translator, err_label = args.to_python, LightToPythonTranslator(), '光明语法错误'

        if not os.path.isfile(src_path):
            print(f"文件不存在: {src_path}")
            return
        try:
            result = translator.translate_file(src_path)
        except (SyntaxError, ValueError) as e:
            print(f"{err_label}: {e}", file=sys.stderr)
            sys.exit(1)

        if args.output:
            with open(args.output, 'w', encoding='utf-8') as f:
                f.write(result)
            print(f"翻译完成，输出到: {args.output}")
        else:
            print(result)



# ═══════════════════════════════════════════════════════════════════
# 主入口
# ═══════════════════════════════════════════════════════════════════

# LH-05 / L-241：用户实参的注入点。
# `light run <入口> -- 甲 乙` 里 `--` 之后的实参是**给脚本的**，不是给 CLI 的：
# 直接留给 argparse 会被当成 CLI 自己的非法选项拒掉（rc=2，历史上阻塞了一切
# 用光明写的 CLI 工具）。做法是在 parse_args 之前把 argv 在第一个裸 `--` 处切开，
# 后半段一条不动地经环境变量交给脚本（`stdlib/_userargs_runtime.py` 读）。
# 用 JSON 而不是空格拼接：含空格 / 引号 / 中文的实参要原样到达。
用户实参环境变量 = 'LIGHT_USER_ARGS'


def 切开用户实参(argv):
    """把 `['run', '<入口>', '--', '甲', '乙']` 切成 `(CLI 侧 argv, 用户实参)`。

    只在第一个裸 `--` 处切，且**只对 `run` 子命令生效**（别的子命令一律不切，
    避免 `--` 在它们那里的既有语义被改）。没有 `--` 时返回 `(原 argv, None)`，
    调用方据此维持现状（不注入，参数列表() 仍返回宿主 argv）。
    """
    if not argv or argv[0] != 'run':
        return argv, None
    for i, a in enumerate(argv):
        if a == '--':
            return argv[:i], argv[i + 1:]
    return argv, None


def 注入用户实参(用户实参):
    """把用户实参写进环境变量；None 表示「没传 --」，要把上一轮的可能残留清掉。"""
    global _已注入用户实参
    if 用户实参 is None:
        os.environ.pop(用户实参环境变量, None)
        _已注入用户实参 = []
        return []
    os.environ[用户实参环境变量] = json.dumps(用户实参, ensure_ascii=False)
    _已注入用户实参 = list(用户实参)
    return 用户实参


# 本进程这一轮 `run` 收到的用户实参（原生腿要把它们交给编译产物）。
_已注入用户实参 = []


def _当前用户实参():
    """本轮 run 的用户实参（没传 `--` 时为空列表）。环境变量是跨进程面，这是进程内面。"""
    if _已注入用户实参:
        return list(_已注入用户实参)
    原始 = os.environ.get(用户实参环境变量)
    if not 原始:
        return []
    try:
        值 = json.loads(原始)
    except Exception:
        return []
    return [str(项) for 项 in 值] if isinstance(值, list) else []



# ═══════════════════════════════════════════════════════════════════
# 用户实参（L-262 / LH-41 与 LH-05 合并后的唯一实现）
# ═══════════════════════════════════════════════════════════════════
# 两条历史实现都在这里收口：
#   * LH-05（远端）：`--` 之后的实参经环境变量 LIGHT_USER_ARGS 注入，
#     `stdlib/_userargs_runtime.py` 读；原生腿把实参交给产物；
#   * L-262（本机）：`_run_src` 执行期内把 `sys.argv` 设成这批实参，并补
#     `用户参数` 别名；`_run_native` 真把实参传给产物。
# 现在只保留**一条**切分（argparse 之前、只对 run 生效），两条腿各取所需：
# 转译腿读注入点（`参数列表()` 在 stdlib/builtins.py 里已认注入），
# 原生腿读产物 argv（runtime 的 dv_get_args 已跳过 argv[0]）。
用户实参环境变量 = 'LIGHT_USER_ARGS'
_已注入用户实参 = []


# T-0464：中文子命令别名。docs/AI编程指南.md 早就对公众承诺了 `light 运行 x.light`
# 这套写法，`argparse` 却不认（`invalid choice: '运行'`）。选择「加别名」而不是
# 「改文档」：读过文档的人不该因为文档改口而继续踩。别名只替换**第一个非选项
# token**，`--` 之后是给脚本的实参，一个字符都不动，因此与英文命令逐字等价。
中文子命令别名 = {
    '运行': 'run',
    '检查': 'check',
    '编译': 'compile',
    '测试': 'test',
    '格式化': 'fmt',
}


def 翻译中文子命令(argv):
    """把中文子命令别名换成英文；不是别名就原样返回（argparse 照旧报错）。"""
    for index, token in enumerate(argv):
        if token == '--':
            break
        if token.startswith('-'):
            continue
        translated = 中文子命令别名.get(token)
        if translated is None:
            return list(argv)
        return list(argv[:index]) + [translated] + list(argv[index + 1:])
    return list(argv)


def 切开用户实参(argv):
    """把 `['run', '<入口>', '--', '甲', '乙']` 切成 `(CLI 侧 argv, 用户实参)`。

    只在第一个裸 `--` 处切，且**只对 `run` 子命令生效**（别的子命令一律不切）。
    没有 `--` 时返回 `(原 argv, None)`，调用方据此维持现状。

    子命令判定用「第一个不带 `-` 前缀的 token」，这样 `light -v run x -- a b`
    这类全局选项排在前面也能认出来（LH-05 版本只认 `argv[0] == 'run'`）。
    """
    if not argv:
        return argv, None
    sep = next((i for i, a in enumerate(argv) if a == '--'), None)
    if sep is None:
        return argv, None
    命令 = next((t for t in argv[:sep] if not t.startswith('-')), None)
    if 命令 != 'run':
        return argv, None
    return argv[:sep], list(argv[sep + 1:])


def 注入用户实参(用户实参):
    """把用户实参写进环境变量；None 表示「没传 --」，把上一轮残留清掉。"""
    global _已注入用户实参
    if 用户实参 is None:
        os.environ.pop(用户实参环境变量, None)
        _已注入用户实参 = []
        return []
    os.environ[用户实参环境变量] = json.dumps(用户实参, ensure_ascii=False)
    _已注入用户实参 = list(用户实参)
    return 用户实参


def _当前用户实参():
    """本轮 run 的用户实参（没传 `--` 时为空列表）。环境变量是跨进程面，这是进程内面。"""
    if _已注入用户实参:
        return list(_已注入用户实参)
    原始 = os.environ.get(用户实参环境变量)
    if not 原始:
        return []
    try:
        值 = json.loads(原始)
    except Exception:
        return []
    return [str(项) for 项 in 值] if isinstance(值, list) else []


def main():
    parser = argparse.ArgumentParser(
        prog='light',
        description='光明（Light）编程语言编译器',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  light run hello.light                 原生编译执行（M1b 通过平台默认；Windows/Linux 未过 M1b 时仍用 src）
  light compile hello.light             编译为原生可执行文件（默认，Y）
  light run hello.light --backend src   旧版 Python 解释执行（永久保留，需要 Python）
  light compile hello.light --backend src -o hello.py  生成 Python 文件（需要 Python）
  light run --enable-l4 文件.light      显式开启 L4 外语嵌入块（默认关闭）
  light ast hello.light                 显示 AST
  light tokens hello.light              显示 Token 流
  light ai check --agent --json x.light  Agent 自查预设（strict+fast）
  light ai check --json --fast x.light  机器可读诊断（快路径）
  light ai card --level compact         三层语法卡（compact/standard/full）
  light --version                      显示版本

中文子命令别名（与英文命令逐字等价，含退出码）:
  light 运行 ≡ light run       light 检查 ≡ light check
  light 编译 ≡ light compile   light 测试 ≡ light test
  light 格式化 ≡ light fmt
        """
    )

    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument('--dev-version', action='store_true', help='显示开发分支版本信息')
    parser.add_argument('-v', '--verbose', action='store_true', help='详细输出')
    parser.add_argument('--enable-l4', action='store_true', default=None,
                        help='显式开启 L4 外语嵌入块（引 Python/Py/C/Go/MoonBit）；'
                             '默认关闭，遇到 L4 块在编译期报错。等价环境变量 LIGHT_ENABLE_L4=1')

    subparsers = parser.add_subparsers(dest='command', help='可用命令')

    # ── run ──
    run_p = subparsers.add_parser(
        'run', help='运行光明源代码（默认按 D7 原生编译执行 X；别名: light 运行）',
        description='运行光明源代码。该平台通过 M1b 时默认走原生 X（llvm-typed），\n'
                    '否则按 D7 门禁保持 src；显式 `--backend src` 永久保留（需要 Python）并保持旧契约。\n\n'
                    '给**脚本**传参请用 `--` 分隔符：`--` 之后的实参一条不动地交给脚本，\n'
                    '不经过 argparse，因此不会和 `--backend` 这类 CLI 选项冲突：\n\n'
                    '    light run 工具.light -- 甲 乙\n'
                    '    light run 工具.light --backend src -- --开关 带空格的参数\n\n'
                    '脚本侧用 `用户参数()` 取这批实参（明确、推荐）；\n'
                    '`参数列表()` 在这条路径下同样返回它们，未传 `--` 时仍返回宿主 argv（存量行为不变）。',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    run_p.add_argument('file', help='源文件路径')
    run_p.add_argument('--backend', choices=['antlr', 'src', 'native', 'llvm-typed'], default='src',
                       help='需要 Python：--backend src 永久保留；使用的后端（D7 默认: '
                            '该平台 M1b 通过时为 llvm-typed（当前平台: %s）；'
                            'M1b 未通过/未验证平台默认 src。'
                            'antlr 需安装 antlr4-python3-runtime；native/llvm-typed 走原生腿：'
                            '编译到临时目录再执行产物，需安装 clang）。'
                            'native 是 llvm-typed 的一等别名（B9 S1 2.2）；--backend llvm（string 死腿，'
                            '引用不存在的 runtime.c）已在 B9 移除。' % DEFAULT_RUN_BACKEND)
    run_p.add_argument('--optimize', choices=['O0', 'O1', 'O2', 'O3', 'Os', 'Oz'], default='O2',
                       help='原生后端（native/llvm-typed）的优化级别（默认: O2；Os/Oz 为体积优化；'
                            '解释后端忽略此项）')

    run_p.add_argument('--watch', '-w', action='store_true',
                       help='监视文件变化，自动重新运行')
    # R98/D 修复：显式指定 stdlib 目录（地板 _light_builtin 来源）。
    # 生成代码以字符串 exec 时 __file__ 不可得，引导只能靠 os.getcwd()/'stdlib'
    # 探测 —— 从非项目根目录运行（如 pytest 子进程 cwd=临时目录）会找不到地板、
    # 回退到中文 转字符串 兜底 lambda（'真'/'假'/'空'），与地板英文 str() 口径冲突。
    # 由 运行.py 显式传入 lightharness 自带 stdlib，使地板稳定加载（英文），与 cwd 无关。
    run_p.add_argument('--stdlib-dir', default=None,
                       help='显式指定光明 stdlib 目录（地板 builtins.py 来源）；'
                            '缺省仍按脚本目录/cwd 探测。传入后不再依赖 cwd 解析 stdlib。'
                            '原生后端遵守同一契约：有效目录作为模块搜索第一优先级，无效/缺省回退探测链。')
    run_p.add_argument('--enable-l4', action='store_true', default=argparse.SUPPRESS,
                       help='显式开启 L4 外语嵌入块（引 Python/Py/C/Go/MoonBit）；默认关闭。'
                            '等价环境变量 LIGHT_ENABLE_L4=1')

    # ── harness（第五轮 D5：deepseek-harness MVP 的 CLI 包装）──
    # 转发到 examples/harness/评测驱动.light；参数映射为 HARNESS_* 环境变量。
    harness_p = subparsers.add_parser('harness', help='deepseek-harness MVP（examples/harness/）')
    harness_sub = harness_p.add_subparsers(dest='harness_cmd', help='harness 子命令')
    harness_run_p = harness_sub.add_parser('run', help='端到端评测：读 JSONL → 并发跑 LLM → 打分 → 出报告')
    harness_run_p.add_argument('--channel', choices=['mock', 'real'], default=None,
                               help='LLM 通道：mock=确定性桩零发网（默认）/ real=真实 DeepSeek（需 DEEPSEEK_API_KEY）')

    harness_run_p.add_argument('--eval-set', default=None, help='评测集 JSONL 路径（默认 examples/harness/评测集.jsonl）')
    harness_run_p.add_argument('--report', default=None, help='报告输出前缀（默认 examples/harness/评测报告）')
    harness_run_p.add_argument('--concurrency', default=None, help='并发上限（默认 2）')
    harness_run_p.add_argument('--rate', default=None, help='每秒请求上限（默认 10）')
    harness_run_p.add_argument('--retries', default=None, help='重试次数（默认 3）')
    harness_run_p.add_argument('--delay', default=None, help='mock 通道每请求延迟秒（默认 0.2）')
    # 第七轮 §4.2：语义由 C7/D7 定义，A7 只负责转发成 HARNESS_* 环境变量。
    harness_run_p.add_argument('--mode', choices=['single', 'agent'], default=None,
                               help='评测模式：single=单轮（默认，保持现有行为）/ agent=多轮 agent（C7）')
    harness_run_p.add_argument('--tools', choices=['off', 'on'], default=None,
                               help='是否给模型下发工具（默认 off）（C7）')
    harness_run_p.add_argument('--price-in', default=None,
                               help='输入词元单价（默认空 = 不算成本）（D7）')
    harness_run_p.add_argument('--price-out', default=None,
                               help='输出词元单价（默认空 = 不算成本）（D7）')

    harness_run_p.add_argument('--backend', choices=['antlr', 'src'], default='src',
                               help='使用的后端（默认: src）')
    harness_run_p.add_argument('--verbose', action='store_true', help='详细输出')

    # ── compile ──
    comp_p = subparsers.add_parser('compile', help='编译为原生产物（默认 Y；--backend src 生成 Python 文件；别名: light 编译）')
    comp_p.add_argument('file', help='源文件路径')
    comp_p.add_argument('-o', '--output', help='输出文件路径（默认: 原生为同名可执行文件；--backend src 为同名 .py）')
    comp_p.add_argument('--backend', choices=['antlr', 'src', 'native', 'llvm-typed'], default='src',
                        help='需要 Python：--backend src 永久保留；使用的后端（D7 默认: '
                             '该平台 M1b 通过时为 llvm-typed（当前平台: %s）；'
                             'M1b 未通过/未验证平台默认 src。'
                             'antlr 需安装 antlr4-python3-runtime；native/llvm-typed 走原生腿，需安装 clang）。'
                             'native 是 llvm-typed 的一等别名'
                             '（B9 S1 2.2）；--backend llvm（string 死腿，引用不存在的 runtime.c）已在 B9 移除。' % DEFAULT_COMPILE_BACKEND)
    comp_p.add_argument('--optimize', choices=['O0', 'O1', 'O2', 'O3', 'Os', 'Oz'], default='O2',
                        help='原生后端（native/llvm-typed）优化级别（默认: O2；Os/Oz 为体积优化）')
    comp_p.add_argument('--debug', action='store_true',
                        help='生成 DWARF 调试信息')
    comp_p.add_argument('--enable-l4', action='store_true', default=argparse.SUPPRESS,
                        help='显式开启 L4 外语嵌入块（引 Python/Py/C/Go/MoonBit）；默认关闭。'
                             '等价环境变量 LIGHT_ENABLE_L4=1')

    # ── ast ──
    ast_p = subparsers.add_parser('ast', help='显示 AST')
    ast_p.add_argument('file', help='源文件路径')
    ast_p.add_argument('--backend', choices=['antlr', 'src'], default='src',
                       help='使用的后端（默认: src）')
    ast_p.add_argument('--json', action='store_true',
                       help='输出机器可读 AST（src/patch_engine.ast_to_json）；stdout 单 JSON 对象')

    # ── tokens ──
    tok_p = subparsers.add_parser('tokens', help='显示 Token 流')
    tok_p.add_argument('file', help='源文件路径')

    # ── symbols ──
    symbols_p = subparsers.add_parser('symbols', help='导出符号表（定义/导入/导出/作用域/引用）')
    symbols_p.add_argument('file', help='源文件路径')
    symbols_p.add_argument('--json', action='store_true',
                           help='输出 src/patch_engine.symbols_json 的 JSON')

    # ── patch ──
    patch_p = subparsers.add_parser('patch', help='按 span 做确定性局部替换（只输出结果，不写文件）')
    patch_p.add_argument('file', nargs='?', default='-',
                         help='源文件路径；- 表示从 stdin 读源码')
    patch_p.add_argument('--edits', default=None,
                         help='编辑列表 JSON（[{span:{start_line,start_col,end_line,end_col},text}]）；'
                              '缺省或 - 时从 stdin 读')
    patch_p.add_argument('--json', action='store_true',
                         help='输出 {ok,file,changed,patched_source,diff_summary}')
    patch_p.add_argument('--diff', action='store_true',
                         help='附带 diff_summary（改了哪些行 / 涉及哪些符号）')

    # ── spec ──
    spec_p = subparsers.add_parser('spec', help='输出/校验语言规格表（spec/light.spec.json）')
    spec_p.add_argument('--json', action='store_true',
                        help='把权威表原文当一个 JSON 对象吐到 stdout')
    spec_p.add_argument('--check', action='store_true',
                        help='只比对仓内 spec 是否陈旧（不写文件）；陈旧 rc=1')

    # ── check ──
    check_p = subparsers.add_parser('check', help='语法检查（默认启用类型检查；别名: light 检查）')
    check_p.add_argument('file', help='源文件路径')
    check_p.add_argument('--backend', choices=['antlr', 'src'], default='src',
                         help='使用的后端（默认: src）')
    check_p.add_argument('--type-check', choices=['签名', '变量', '表达式', 'signature', 'variable', 'expression'],
                         default='表达式', help='类型检查级别（默认: 表达式）')
    check_p.add_argument('--no-type-check', action='store_true',
                         help='跳过类型检查')
    check_p.add_argument('--json', action='store_true',
                         help='输出机器可读诊断（src/diagnostics.format_diagnostic）；'
                              'stdout 单 JSON 对象，rc 0=无 error / 1=有 error / 2=用法错误')
    check_p.add_argument('--partial', action='store_true',
                         help='只解析不要求整文件闭合：按可解析的最长前缀检查，'
                              '未闭合块记 warning、不 fail（partial: true）')
    # T-0464：--strict 默认关（存量 9981 条测试默认不被 warning 打扰）。
    check_p.add_argument('--strict', action='store_true',
                         help='额外把别名/中文标点/省略类型作为 warning 输出'
                              '（默认关；对应 D2xx，见 docs/AI编程指南.md）')

    # ── type-check ──
    tc_p = subparsers.add_parser('type-check', help='独立类型检查')
    tc_p.add_argument('file', help='源文件路径')
    tc_p.add_argument('--level', choices=['签名', '变量', '表达式', 'signature', 'variable', 'expression'],
                      default='表达式', help='类型检查级别（默认: 表达式）')

    # ── init ──
    init_p = subparsers.add_parser('init', help='初始化光明项目')
    init_p.add_argument('name', help='项目名称')
    init_p.add_argument('--template', '-t', choices=['default', 'cli', 'lib', 'web'],
                        default='default', help='项目模板（默认: default）')

    # ── pkg ──
    pkg_p = subparsers.add_parser('pkg', help='包管理（init/build/run/native/search/info/list/update/publish）')
    pkg_p.add_argument('--project', '-p', default='.', help='项目根目录（默认: 当前目录）')
    pkg_sub = pkg_p.add_subparsers(dest='pkg_command', help='包管理子命令')

    pkg_init = pkg_sub.add_parser('init', help='初始化新包（创建 package.toml 与 主.light）')
    pkg_init.add_argument('name', nargs='?', default=None, help='包名（默认: 目录名）')

    pkg_build = pkg_sub.add_parser('build', help='编译整个项目')
    pkg_build.add_argument('--incremental', action='store_true', help='使用增量编译（仅编译变更文件）')
    pkg_build.add_argument('--force', '-f', action='store_true', help='强制全量编译（忽略增量缓存）')

    pkg_sub.add_parser('run', help='运行项目入口')

    pkg_native = pkg_sub.add_parser('native', help='使用 LLVM 后端编译为原生可执行文件')
    pkg_native.add_argument('-o', '--output', default=None, help='输出文件路径')
    pkg_native.add_argument('-v', '--verbose', action='store_true', help='详细输出')
    pkg_native.add_argument('--target', default=None,
                            choices=['auto', 'macos', 'linux', 'windows'],
                            help='目标平台（auto/macos/linux/windows，默认 auto 自动检测）')

    # ── pkg search ──
    pkg_search = pkg_sub.add_parser('search', help='搜索 lightpub 包')
    pkg_search.add_argument('keyword', help='搜索关键词（包名/描述/关键词）')
    pkg_search.add_argument('--remote', '-r', action='store_true', help='从远程注册中心搜索')
    pkg_search.add_argument('--registry-url', default=None,
                            help='显式远端注册中心 URL（优先于区域默认）')
    pkg_search.add_argument('--registry-region', default=None, choices=['domestic', 'foreign'],
                            help='区域默认远端：domestic=gitcode（默认）/ foreign=github；环境变量 LIGHT_REGISTRY_REGION 亦可')
    pkg_search.add_argument('--registry', default=None, help='本地 registry.json 路径（独立包命令）')
    pkg_search.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_search.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')

    # ── pkg info ──
    pkg_info = pkg_sub.add_parser('info', help='查看 lightpub 包详情')
    pkg_info.add_argument('package_name', help='包名')
    pkg_info.add_argument('--registry', default=None, help='本地 registry.json 路径（独立包命令）')
    pkg_info.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_info.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')

    # ── pkg list ──
    pkg_list = pkg_sub.add_parser('list', help='列出 lightpub 包')
    pkg_list.add_argument('--category', '-c', default=None, help='按分类筛选（dev/net/database/security/language 等）')
    pkg_list.add_argument('--priority', '-p', default=None, choices=['P0', 'P1', 'P2'], help='按优先级筛选')
    pkg_list.add_argument('--registry', default=None, help='本地 registry.json 路径（独立包命令）')
    pkg_list.add_argument('--installed', action='store_true', help='列出已安装包（默认）')
    pkg_list.add_argument('--available', action='store_true', help='列出 registry 可用包')
    pkg_list.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_list.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')

    # ── pkg update ──
    pkg_update = pkg_sub.add_parser('update', help='更新包到最新版本')
    pkg_update.add_argument('package', nargs='?', default=None, help='包名（默认空）')
    pkg_update.add_argument('--all', '-a', action='store_true', help='更新所有已安装包')
    pkg_update.add_argument('--check', '-c', action='store_true', help='检查可用更新，不安装')
    pkg_update.add_argument('--registry', default=None, help='本地 registry.json 路径（独立包命令）')
    pkg_update.add_argument('--sign-key', default=None, help='HMAC-SHA256 验签密钥（或 LIGHT_PKG_SIGN_KEY）')
    pkg_update.add_argument('--root', default=None, help='已安装包根目录（默认 LIGHT_HOME/packages）')
    pkg_update.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_update.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')

    # ── pkg publish ──
    pkg_publish = pkg_sub.add_parser('publish', help='发布包到本地索引')
    pkg_publish.add_argument('package', nargs='?', default=None, help='包名（默认: 项目根目录）')
    pkg_publish.add_argument('--path', default=None, help='包项目路径（默认: 当前目录）')
    pkg_publish.add_argument('--registry', default=None,
                             help='同时把条目写入指定的 registry.json（本地路径或 file:// URL）')
    pkg_publish.add_argument('--registry-url', default=None, help='远端发布目标（未实现，仅记录待补）')
    pkg_publish.add_argument('--remote', action='store_true', help='要求远端发布（当前明确返回远端待补）')
    pkg_publish.add_argument('--sign-key', default=None, help='HMAC-SHA256 签名密钥（或 LIGHT_PKG_SIGN_KEY）')
    pkg_publish.add_argument('--version', default=None, help='发布版本号（缺省取元数据/0.1.0）')
    pkg_publish.add_argument('--name', default=None, help='发布包名（缺省取元数据/目录名）')
    pkg_publish.add_argument('--description', default=None, help='发布描述')
    pkg_publish.add_argument('--author', default=None, help='发布作者')
    pkg_publish.add_argument('--category', default=None, help='发布分类')
    pkg_publish.add_argument('--root', default=None, help='保留参数（发布不使用）')
    pkg_publish.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_publish.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')

    # ── pkg install（独立纯光明）──
    pkg_install = pkg_sub.add_parser('install', help='安装包（包名/归档路径，纯光明独立路径）')
    pkg_install.add_argument('source', help='包名、归档路径或 file:// 路径')
    pkg_install.add_argument('--registry', default=None, help='本地 registry.json 路径')
    pkg_install.add_argument('--registry-url', default=None, help='兼容旧参数（远端安装）')
    pkg_install.add_argument('--sha256', default=None, help='期望归档 sha256')
    pkg_install.add_argument('--sign-key', default=None, help='HMAC-SHA256 验签密钥（或 LIGHT_PKG_SIGN_KEY）')
    pkg_install.add_argument('--root', default=None, help='安装根目录（默认 LIGHT_HOME/packages）')
    pkg_install.add_argument('--version', default=None, help='版本范围/精确版本')
    pkg_install.add_argument('--force', '-f', action='store_true', help='强制覆盖（兼容参数）')
    pkg_install.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_install.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')

    # ── pkg uninstall / remove ──
    pkg_uninstall = pkg_sub.add_parser('uninstall', help='卸载包（纯光明独立路径）')
    pkg_uninstall.add_argument('package_name', help='包名')
    pkg_uninstall.add_argument('--root', default=None, help='安装根目录（默认 LIGHT_HOME/packages）')
    pkg_uninstall.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_uninstall.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')
    pkg_remove = pkg_sub.add_parser('remove', help='卸载包（uninstall 别名）')
    pkg_remove.add_argument('package_name', help='包名')
    pkg_remove.add_argument('--root', default=None, help='安装根目录（默认 LIGHT_HOME/packages）')
    pkg_remove.add_argument('--json', action='store_true', help='输出 JSON 结果 map')
    pkg_remove.add_argument('--legacy', action='store_true', help='使用旧 lightpkg 兼容路径')

    # ── pkg blocks（R137 B 线：积木库 ↔ light pkg 打通）──
    pkg_blocks = pkg_sub.add_parser('blocks', help='积木库对接：从积木库安装/发布光明包')
    pkg_blocks_sub = pkg_blocks.add_subparsers(dest='pkg_blocks_command', help='积木库子命令')

    pkg_blocks_list = pkg_blocks_sub.add_parser('list', help='列出积木库全部领域')
    pkg_blocks_list.add_argument('--sources', default=None,
                                help='领域来源筛选：blocks（全量树）/ 根（根树）/ 留空（两树并集）')

    pkg_blocks_install = pkg_blocks_sub.add_parser('install', help='把一个领域的积木装进当前项目')
    pkg_blocks_install.add_argument('domain', help='领域名，如 数学')
    pkg_blocks_install.add_argument('--target', '-t', default='.', help='目标光明项目根目录（默认: 当前目录）')
    pkg_blocks_install.add_argument('--blocks', '-b', default=None,
                                    help='只要这几个积木（名称/导出名/模块名任一匹配，逗号分隔）；留空表示全部')
    pkg_blocks_install.add_argument('--name', default='积木库', help='安装根包名（默认: 积木库）')
    pkg_blocks_install.add_argument('--source', default=None,
                                    help='树筛选：blocks / 根；留空由 install_from_blocks 自动选代')
    pkg_blocks_install.add_argument('--limit', type=int, default=None, help='最多装多少个（调试用）')

    pkg_blocks_publish = pkg_blocks_sub.add_parser('publish', help='把项目里的导出段落反向导出为积木候选')
    pkg_blocks_publish.add_argument('block', nargs='*', default=None, help='只导出这些积木名；留空表示全部')
    pkg_blocks_publish.add_argument('--from', dest='from_dir', default='.',
                                    help='光明项目根目录（默认: 当前目录）')
    pkg_blocks_publish.add_argument('--output', default=None, help='候选输出目录（默认: <项目>/导出积木）')
    pkg_blocks_publish.add_argument('--落地', dest='land', action='store_true',
                                    help='真正落盘（默认 False：只出计划，人工确认后再置 True）')

    # ── ai ──
    ai_p = subparsers.add_parser('ai', help='AI Copilot 辅助工具（算力不足场景下的光明代码生成）')
    ai_sub = ai_p.add_subparsers(dest='ai_command', help='AI 子命令')

    ai_prompt = ai_sub.add_parser('prompt', help='生成让 AI 写光明代码的 prompt')
    ai_prompt.add_argument('input', help='需求描述或 Python 代码（也支持文件路径）')
    ai_prompt.add_argument('--mode', choices=['auto', 'translate', 'create', 'paragraph'],
                           default='auto', help='生成模式（默认 auto 自动检测）')
    ai_prompt.add_argument('--full', action='store_true', help='使用完整语法卡（默认精简卡）')

    ai_card = ai_sub.add_parser('card', help='输出光明语法速查卡（三层：compact/standard/full）')
    # T-0464：接 T-0459 的三层生成器。默认 compact（≤300 字符，agent 开机记忆）；
    # --full 保留为旧用法，等价 --level standard（历史输出就是非 compact 版）。
    ai_card.add_argument('--level', choices=['compact', 'standard', 'full'], default=None,
                         help='卡层级（默认 compact；standard ≤3000 字符；full 是索引页）')
    ai_card.add_argument('--full', action='store_true', help='旧用法：等价 --level standard')
    ai_card.add_argument('--verbs', action='store_true', help='包含动词参数参照表')
    ai_card.add_argument(
        '--rank-pitfalls', action='store_true',
        help='按近 30 天报错频次把高频坑置顶（读本地报错数据集；无数据时输出与静态卡一致）')
    ai_card.add_argument(
        '--json', action='store_true',
        help='与 --rank-pitfalls 组合时输出结构化 {ranked: [...], card: "..."}')

    ai_snippets = ai_sub.add_parser('snippets', help='列出代码片段库')
    ai_snippets.add_argument('name', nargs='?', help='查看指定片段详情')

    # T-0586：内置名 + 签名 + 中文关键字别名查询（agent 查签名时一并看到别名）。
    # 取代 T-0540 的旧实现（_ai_builtins_payload），合并时两套曾并存导致
    # dispatch 出现重复分支、新实现变死代码，这里统一收敛到 T-0586 版。
    ai_builtins = ai_sub.add_parser(
        'builtins', help='列出内置名 / 签名 / 中文关键字别名')
    ai_builtins.add_argument(
        'name', nargs='?', help='只看指定名字（缺省列出全部）')
    ai_builtins.add_argument(
        '--json', action='store_true',
        help='输出机器可读 JSON：含 builtins[] 与顶层 keyword_aliases；退出码恒 0')

    ai_sub.add_parser('examples', help='Python→光明对照示例')

    ai_lint = ai_sub.add_parser(
        'lint', help='文体收敛检查（工程体/教学体，只告警不阻塞）')
    ai_lint.add_argument('target', help='光明代码文件或目录路径')
    ai_lint.add_argument(
        '--style', choices=list(AI_LINT_STYLES), default=None,
        help='目标文体（默认读 light.toml 的 [linter].style，缺省 工程体）')
    ai_lint.add_argument(
        '--json', action='store_true',
        help='输出机器可读诊断：stdout 只有一个 JSON 对象（schema_version=1）；'
             '每条诊断沿用 ai check --json 的字段形状，另加 style_kind / file / '
             'actual / expected。退出码：0=只告警不阻塞，2=用法或文件错误。')

    ai_check = ai_sub.add_parser('check', help='校验光明代码（语法+运行+后端感知）')
    ai_check.add_argument('file', help='光明代码文件路径')
    ai_check.add_argument('--run', action='store_true', help='同时运行测试')
    ai_check.add_argument(
        '--timeout', type=int, default=30,
        help='运行超时秒数（默认30；Windows 冷启动 light run 可能超过 10 秒，'
             '过短的默认值会把真实运行期错误误报成「运行超时」）')
    ai_check.add_argument(
        '--no-corpus', action='store_true',
        help='关闭本次 check 的报错归档（也可用环境变量 LIGHT_ERROR_CORPUS=off）')
    ai_check.add_argument(
        '--json', action='store_true',
        help='输出机器可读诊断：stdout 只有一个 JSON 对象（schema_version=1，含 '
             'code/severity/stage/line/column/message/hint/fixes/fix_edits/candidates/provisional），'
             '进度与日志走 stderr。退出码：0=无 error 级诊断，1=有 error 级诊断，'
             '2=用法或文件错误。可与 --run 组合（运行失败记为 stage="运行"）。')
    # T-0464：两个新开关。默认行为与 T-0318 逐字一致（--strict 默认关、--fast 默认关）。
    ai_check.add_argument(
        '--strict', action='store_true',
        help='额外把别名/中文标点/省略类型作为 warning 输出（D2xx，来自 src/ai_strict.py）；'
             '默认关，不影响现有输出的退出码')
    ai_check.add_argument(
        '--fast', action='store_true',
        help='快路径：进程内只做语法解析 + D1xx 诊断，跳过类型检查、代码生成与运行检查'
             '（与 --run 互斥）；不改变 error 判据，只省时间')
    ai_check.add_argument(
        '--agent', action='store_true',
        help='Agent 自查预设：等价于 --strict --fast，输出顶层 profile="agent"；'
             '与 --run 同给时跳过运行检查并在 stderr 提示；默认关，退出码 0/1/2 不变')

    ai_gen = ai_sub.add_parser('generate', help='★ 一键生成：需求→完整prompt（推荐）')
    ai_gen.add_argument('requirement', help='代码需求描述，如"写一个冒泡排序"')
    ai_gen.add_argument('--model-size', choices=['small', 'medium', 'large'],
                        default='medium', help='目标模型大小（默认medium）：small≤7B / medium7-14B / large≥14B')
    ai_gen.add_argument('--mode', choices=['auto', 'translate', 'create', 'paragraph'],
                        default='auto', help='生成模式（默认auto）')

    ai_fix = ai_sub.add_parser('fix', help='★ 一键修复：出错代码→修复prompt')
    ai_fix.add_argument('file', help='出错的光明代码文件路径')
    ai_fix.add_argument('error', help='错误信息（可用引号包裹）')
    ai_fix.add_argument('--model-size', choices=['small', 'medium', 'large'],
                        default='medium', help='目标模型大小（默认medium）')

    ai_translate = ai_sub.add_parser(
        'translate',
        help='Python ↔ 光明 双向翻译（文件级；交互模式见 tools/ai_copilot/cli.py translate --interactive）')
    ai_tr_group = ai_translate.add_mutually_exclusive_group(required=True)
    ai_tr_group.add_argument('--to-light', metavar='FILE', help='将 Python 文件翻译为光明')
    ai_tr_group.add_argument('--to-python', metavar='FILE', help='将光明文件翻译为 Python')
    ai_translate.add_argument('-o', '--output', metavar='FILE',
                              help='输出文件路径（默认打印到标准输出）')


    # ── test ──
    test_p = subparsers.add_parser('test', help='运行光明测试（别名: light 测试）')
    test_p.add_argument('file', nargs='?', help='测试文件路径（默认自动发现）')
    test_p.add_argument('-v', '--verbose', action='store_true', help='详细输出')
    test_p.add_argument('--filter', help='按文件名过滤测试')

    # ── fmt ──
    fmt_p = subparsers.add_parser('fmt', help='格式化光明代码（空白安全；别名: light 格式化）')
    fmt_p.add_argument('target', help='文件或目录路径')
    fmt_p.add_argument('--check', action='store_true', help='仅检查格式，不修改文件')
    fmt_p.add_argument('--force', action='store_true',
                       help='保留兼容项（无操作）；fmt 自 R97 起默认开放且安全')

    # ── doc ──
    doc_p = subparsers.add_parser('doc', help='生成光明代码文档')
    doc_p.add_argument('target', help='文件或目录路径')
    doc_p.add_argument('--html', action='store_true', help='生成 HTML 格式文档')
    doc_p.add_argument('-o', '--output', help='输出文件或目录路径')

    # ── profile ──
    profile_p = subparsers.add_parser('profile', help='性能分析')
    profile_p.add_argument('file', help='源文件路径')
    profile_p.add_argument('--memory', '-m', action='store_true', help='包含内存分析')
    profile_p.add_argument('--report', '-r', action='store_true', help='生成详细报告')
    profile_p.add_argument('--cprofile', action='store_true', help='使用 cProfile 详细分析')

    # ── install ──
    install_p = subparsers.add_parser('install', help='安装光明包')
    install_p.add_argument('package', nargs='?', default=None, help='包名')
    install_p.add_argument('--git', default=None, help='从 Git 仓库安装')
    install_p.add_argument('--path', default=None, help='从本地路径安装')
    install_p.add_argument('--search', default=None, help='搜索包')
    install_p.add_argument('--list', action='store_true', help='列出已安装的包')
    install_p.add_argument('--registry', action='store_true', help='列出包库中所有包')
    install_p.add_argument('--uninstall', default=None, help='卸载包')
    install_p.add_argument('--update-registry', action='store_true', help='从远程更新本地包库缓存')
    install_p.add_argument('--registry-url', default=None, help='显式远端 registry URL（优先于区域默认）')
    install_p.add_argument('--registry-region', default=None, choices=['domestic', 'foreign'],
                           help='区域默认远端：domestic=gitcode（默认）/ foreign=github；环境变量 LIGHT_REGISTRY_REGION 亦可')
    install_p.add_argument('--with-deps', action='store_true', help='自动安装依赖')
    install_p.add_argument('-p', '--project', default='.', help='项目目录')

    # ── publish ──
    publish_p = subparsers.add_parser('publish', help='发布包到本地索引')
    publish_p.add_argument('package', nargs='?', default=None, help='包名（默认: 项目根目录）')
    publish_p.add_argument('--path', default=None, help='包项目路径（默认: 当前目录）')
    publish_p.add_argument('--registry', default=None,
                           help='同时把条目写入指定的 registry.json（本地路径或 file:// URL）')
    publish_p.add_argument('-p', '--project', default='.', help='项目目录')

    # ── repl ──
    repl_p = subparsers.add_parser('repl', help='启动光明交互式解释器 (REPL)')
    repl_p.add_argument('--enhanced', action='store_true', help='使用增强模式（prompt_toolkit，需安装）')

    # ── tutorial ──
    tutorial_p = subparsers.add_parser('tutorial', help='30 分钟入门光明交互式教程')
    tutorial_p.add_argument('--step', action='store_true', help='逐步运行（每节暂停）')
    tutorial_p.add_argument('--repl', action='store_true', help='交互式练习模式')

    # ── py2light ──
    py2light_p = subparsers.add_parser('py2light', help='将 Python 代码转译为光明代码')
    py2light_p.add_argument('file', nargs='?', help='Python 源文件路径（默认从 stdin 读取）')
    py2light_p.add_argument('--stats', action='store_true', help='显示 Python 特性统计信息')

    # ── lsp（R137 C 线：语义诊断增强型语言服务器）──
    lsp_p = subparsers.add_parser('lsp', help='启动光明语言服务器（LSP），支持语义诊断')
    lsp_p.add_argument('--stdio', action='store_true', help='通过 stdio 通信（默认即此模式，供编辑器接入）')
    lsp_p.add_argument('--diagnostic', choices=['off', 'semantic'], default='off',
                       help='语义诊断开关：off（默认，关闭）/ semantic（开启未定义符号等语义诊断）')
    lsp_p.add_argument('--version', action='store_true', help='显示版本信息')

    # ── feedback ──
    setup_feedback_subparser(subparsers)

    # 用户实参：在 argparse **之前**按第一个裸 `--` 硬切，只对 `run` 生效
    # （`--` 之前照旧交给 argparse，`--` 之后一个字节都不进，所以
    #  `run --backend native -- 甲 乙` 里的 `--backend` 不会被实参污染）。
    # 不用 REMAINDER / parse_known_args：前者在没有 `--` 时也张口（实测把
    # tests/test_native_cli.py 的 3 条原生腿用例打红），后者靠猜哪些是选项。
    argv, 用户实参 = 切开用户实参(翻译中文子命令(sys.argv[1:]))
    注入用户实参(用户实参)

    args = parser.parse_args(argv)
    # ADR-2D D7：用户未显式指定 --backend 时按平台 M1b 门禁选择默认后端
    # （run → X/llvm-typed，compile → Y/llvm-typed；未过 M1b 的平台保持 src）。
    # argparse 的 default='src' 作为冻结契约字面量保留（0E 静态门禁依赖它），
    # 真正的默认切换在这里生效；显式 `--backend src|llvm-typed|native|antlr` 始终优先。
    if args.command in ('run', 'compile') and not _argv_has_explicit_backend(argv):
        args.backend = default_backend_for(args.command)
        if args.command in ('run', 'compile') and args.backend == 'src' and args.command == 'run':
            # 未切默认的平台不向运行期输出多余噪声；帮助/ADR/诊断已明确说明未启用切换。
            pass
    # 挂在 args 上，供 cmd_run 两条腿各取所需（缺省 None = 没写 `--`）
    args.用户实参 = 用户实参


    # 处理 --dev-version 标志
    if getattr(args, 'dev_version', False):
        try:
            from src.version import get_dev_version_string
            print(get_dev_version_string())
        except ImportError:
            print(VERSION)
        sys.exit(0)

    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == 'run':
        cmd_run(args)
    elif args.command == 'compile':
        cmd_compile(args)
    elif args.command == 'ast':
        cmd_ast(args)
    elif args.command == 'tokens':
        cmd_tokens(args)
    elif args.command == 'check':
        cmd_check(args)
    elif args.command == 'spec':
        sys.exit(cmd_spec(args))
    elif args.command == 'symbols':
        sys.exit(cmd_symbols(args))
    elif args.command == 'patch':
        sys.exit(cmd_patch(args))
    elif args.command == 'type-check':
        cmd_type_check(args)
    elif args.command == 'init':
        cmd_init(args)
    elif args.command == 'ai':
        _cmd_ai(args)
    elif args.command == 'pkg':
        if not getattr(args, 'pkg_command', None):
            parser.parse_args(['pkg', '--help'])
        else:
            cmd_pkg(args)
    elif args.command == 'test':
        exit_code = cmd_test(args)
        sys.exit(exit_code)
    elif args.command == 'fmt':
        exit_code = cmd_fmt(args)
        sys.exit(exit_code)
    elif args.command == 'doc':
        cmd_doc(args)
        sys.exit(0)
    elif args.command == 'profile':
        cmd_profile(args)
        sys.exit(0)
    elif args.command == 'install':
        cmd_install(args)
        sys.exit(0)
    elif args.command == 'publish':
        cmd_publish(args)
        sys.exit(0)
    elif args.command == 'repl':
        from src.repl.core import LightREPL
        repl = LightREPL(enhanced=args.enhanced)
        repl.run()
    elif args.command == 'tutorial':
        from cli.tutorial import main as tutorial_main
        sys.argv = ['light tutorial']
        if args.step:
            sys.argv.append('--step')
        if args.repl:
            sys.argv.append('--repl')
        tutorial_main()

    elif args.command == 'py2light':
        cmd_py2light(args)

    elif args.command == 'feedback':
        exit_code = run_feedback_cli(args)
        sys.exit(exit_code)

    elif args.command == 'lsp':
        cmd_lsp(args)

    elif args.command == 'harness':
        cmd_harness(args)


if __name__ == '__main__':
    main()
# guard:_HELP_FIX_R96
