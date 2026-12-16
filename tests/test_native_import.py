"""原生腿的模块导入用例（B9 S1 2.3 / M23 前置）

第一层（test_llvm_*.py）验 IR 正确性、照发裸 clang；第二层（test_native_cli.py）
验 `light run/compile --backend native` 命令。本文件专挑「导入」这一条，且
**一律走生产路径 `compile_light_typed`**（有导入时内部委托 `compile_light_project`
递归编译）—— 不自己拼 IR、不发裸 clang，这正是用户敲 `compile --backend native`
走的链路。

四条判据（任务书 §2.3）：
① 单层导入真跑
② 两层传递导入真跑
③ `从 X 导入 Y` 别名真跑
④ **反跑**：导入空壳/纯 py 模块必须报 `NativeImportError`，绝不静默产出一个
   「跑起来就崩」的 exe。

T-0927 追加判据（§10 模块解析边界）：
⑤ Python 生态名（asyncio/codecs/json/urllib.parse/threading…）给出
   「原生腿不加载 Python 生态模块」明确报错，并给出同名纯光明门面/降级桩提示；
⑥ 项目 `stdlib/` 自动纳入默认搜索路径（免 `LIGHT_PATH` 真跑），同名门面
   优先命中，精确大小写匹配（`json` 不误命中 `JSON.light`）；
⑦ 缺失模块的候选列表收敛（去重、≤8 条、不列盘符根/文件系统根）。

产物一律落 `tempfile.TemporaryDirectory()`，源码树不留 `.ll`/`.o`/`.exe`。
"""
import os
import subprocess
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _native_helpers import 仓库根, skip_without_clang  # type: ignore[import]

sys.path.insert(0, os.path.join(仓库根, 'src'))

子进程口径 = dict(capture_output=True, text=True, encoding='utf-8', errors='replace')


def _路径键(p):
    return os.path.normcase(os.path.abspath(p))


def 写文件(目录, 文件名, 内容):
    """无 BOM 写入 .light/.py，避免词法层被 0xFEFF 卡掉"""
    路径 = os.path.join(目录, 文件名)
    with open(路径, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(内容)
    return 路径


def 编译并跑(主文件, 目录, 优化级别=2):
    """生产路径编译 + 跑产物，返回 (退出码, 非空输出行列表)"""
    from llvm.compiler import compile_light_typed  # type: ignore[import]

    exe = compile_light_typed(主文件, os.path.join(目录, '产物'),
                              optimize_level=优化级别)
    结果 = subprocess.run([exe], timeout=60, **子进程口径)
    return 结果.returncode, [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()]


@skip_without_clang
class Test原生导入真跑:
    """①~③：单层 / 传递 / 别名导入都能编译出可跑产物"""

    def test_单层导入真跑(self):
        with tempfile.TemporaryDirectory(prefix='_taskB9_') as 目录:
            写文件(目录, '丙.light', '段落 丙函数：\n  返回 7\n结束\n')
            主 = 写文件(目录, '主.light', '从 丙 导入 丙函数。\n输出(丙函数())\n')
            退出码, 输出行 = 编译并跑(主, 目录)
        assert 退出码 == 0, f'rc={退出码}'
        assert 输出行 == ['7'], f'单层导入输出不符: {输出行}'

    def test_两层传递导入真跑(self):
        """主 → 乙 → 丙；乙体内调用丙的段落，主只调乙的段落。"""
        with tempfile.TemporaryDirectory(prefix='_taskB9_') as 目录:
            写文件(目录, '丙.light', '段落 底层值：\n  返回 7\n结束\n')
            写文件(目录, '乙.light',
                    '从 丙 导入 底层值。\n段落 中层值：\n  返回 底层值() + 1\n结束\n')
            主 = 写文件(目录, '主.light', '从 乙 导入 中层值。\n输出(中层值())\n')
            退出码, 输出行 = 编译并跑(主, 目录)
        assert 退出码 == 0, f'rc={退出码}'
        assert 输出行 == ['8'], f'传递导入输出不符: {输出行}'

    def test_从X导入Y别名真跑(self):
        """`从 X 导入 Y`：一个模块里取多个符号，按名字直接调用（不挂模块名前缀）。"""
        with tempfile.TemporaryDirectory(prefix='_taskB9_') as 目录:
            写文件(目录, '工具.light',
                    '段落 甲：\n  返回 100\n结束\n段落 乙：\n  返回 200\n结束\n')
            主 = 写文件(目录, '主.light',
                        '从 工具 导入 甲。\n从 工具 导入 乙。\n输出(甲() + 乙())\n')
            退出码, 输出行 = 编译并跑(主, 目录)
        assert 退出码 == 0, f'rc={退出码}'
        assert 输出行 == ['300'], f'别名导入输出不符: {输出行}'


@skip_without_clang
class Test原生导入反跑:
    """④：导入「原生腿装不下的模块」必须显式报错，不许静默降级"""

    def test_导入同名py影子空壳模块必须报错(self):
        """`.light` 是 decl 0 空壳 + 同名 `.py` 实现在 → 必须 `NativeImportError`。"""
        from llvm.compiler import NativeImportError, compile_light_typed  # type: ignore[import]

        with tempfile.TemporaryDirectory(prefix='_taskB9_') as 目录:
            写文件(目录, '影子.light', '从 外部 导入 模板。\n')   # decl 0 空壳
            写文件(目录, '影子.py', 'def 模板():\n    return 1\n')
            主 = 写文件(目录, '主.light', '从 影子 导入 模板。\n输出(模板())\n')
            with pytest.raises(NativeImportError) as 错误:
                compile_light_typed(主, os.path.join(目录, '产物'))
        信息 = str(错误.value)
        assert '影子' in 信息, f'错误信息应点名模块: {信息!r}'
        assert '原生腿不加载 Python' in 信息, f'应说明不加载 py 实现: {信息!r}'

    def test_导入纯Python模块必须报错(self):
        """只有 `.py` 没有 `.light` → 解析到的是 python 文件，必须 `NativeImportError`。"""
        from llvm.compiler import NativeImportError, compile_light_typed  # type: ignore[import]

        with tempfile.TemporaryDirectory(prefix='_taskB9_') as 目录:
            写文件(目录, '纯py.py', 'def f():\n    return 1\n')
            主 = 写文件(目录, '主.light', '从 纯py 导入 f。\n输出(f())\n')
            with pytest.raises(NativeImportError) as 错误:
                compile_light_typed(主, os.path.join(目录, '产物'))
        信息 = str(错误.value)
        assert '原生腿不加载 .py' in 信息, f'错误信息应说明不加载 .py: {信息!r}'


class Test生态模块与候选收敛:
    """⑤⑦：Python 生态名明确报错；缺失模块候选去重/上限/无根。"""

    def test_导入python生态模块明确报错(self, monkeypatch):
        """asyncio/codecs/json/urllib.parse/threading 必须给出「不加载生态模块」口径。"""
        from llvm.compiler import NativeImportError, compile_light_typed  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        for 名 in ('asyncio', 'codecs', 'json', 'urllib.parse', 'threading'):
            with tempfile.TemporaryDirectory(prefix='_taskB9_eco_') as 目录:
                写文件(目录, 'pyproject.toml', '')
                主 = 写文件(目录, '主.light', f'导入 {名}。\n输出("ok")\n')
                with pytest.raises(NativeImportError) as 错误:
                    compile_light_typed(主, os.path.join(目录, '产物'))
            信息 = str(错误.value)
            assert '原生腿不加载 Python 生态模块' in 信息, f'{名}: 缺少明确口径: {信息!r}'
            assert f"'{名}'" in 信息, f'{名}: 应点名生态模块: {信息!r}'
            assert '同名纯光明门面（.light）' in 信息, f'{名}: 应给门面提示: {信息!r}'
            assert '降级桩' in 信息, f'{名}: 应给降级桩提示: {信息!r}'
            assert '模块未找到' not in 信息, f'{名}: 生态模块不应报成模块未找到: {信息!r}'

    def test_缺失模块候选列表去重且无盘符根(self, monkeypatch):
        """真·缺失模块：候选目录去重、最多 8 条、绝不列盘符根/文件系统根。"""
        from llvm.compiler import NativeImportError, compile_light_typed  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_miss_') as 目录:
            写文件(目录, 'pyproject.toml', '')
            主 = 写文件(目录, '主.light', '导入 根本不存在模块xyz。\n输出("ok")\n')
            with pytest.raises(NativeImportError) as 错误:
                compile_light_typed(主, os.path.join(目录, '产物'))
        信息 = str(错误.value)
        assert "模块 '根本不存在模块xyz' 未找到" in 信息, 信息
        assert '搜索路径（已去重，最多列 8 条）' in 信息, 信息
        候选 = [行.strip()[2:].strip() for 行 in 信息.splitlines()
                if 行.strip().startswith('- ')]
        assert 1 <= len(候选) <= 8, f'候选应收敛到 1~8 条: {候选}'
        assert len({_路径键(d) for d in 候选}) == len(候选), f'候选有重复: {候选}'
        for d in 候选:
            assert os.path.dirname(os.path.abspath(d)) != os.path.abspath(d), \
                f'候选不应是文件系统根: {d!r}'

    def test_候选目录格式化去重且最多8条(self):
        from llvm.compiler import _format_native_search_candidates  # type: ignore[import]

        with tempfile.TemporaryDirectory(prefix='_taskB9_fmt_') as 目录:
            dirs = []
            for i in range(12):
                d = os.path.join(目录, f'd{i:02d}')
                os.makedirs(d)
                dirs.append(d)
            根 = os.path.splitdrive(os.path.abspath(目录))[0] + os.sep
            文本 = _format_native_search_candidates(
                dirs + dirs + [根], limit=8)
            行们 = [行.strip()[2:].strip() for 行 in 文本.splitlines()
                   if 行.strip().startswith('- ')]
            assert len(行们) == 8, 文本
            assert len({_路径键(d) for d in 行们}) == 8, 文本
            assert '另有 4 条未列出' in 文本, 文本
            for d in 行们:
                assert os.path.dirname(os.path.abspath(d)) != os.path.abspath(d), d

    def test_python生态名判定覆盖标准库与大小写(self):
        from llvm.compiler import _is_python_module  # type: ignore[import]

        for 名 in ('asyncio', 'codecs', 'json', 'urllib.parse', 'threading',
                   'resource', 'math'):
            assert _is_python_module(名), 名
        # 非生态名不误判（stdlib/ 在 sys.path 上时同名 .py 可能被 find_spec
        # 找到，故只对明确不存在的名字断言 False；同名 .light 门面优先命中
        # 由 test_同名光明门面优先于python生态名 覆盖）。
        assert not _is_python_module('不存在的光明模块xyz')

    def test_精确大小写匹配_json不误命中大写JSON门面(self):
        from llvm.compiler import (  # type: ignore[import]
            _native_candidate_dirs, _resolve_native_module)

        with tempfile.TemporaryDirectory(prefix='_taskB9_case_') as 目录:
            写文件(目录, 'JSON.light', '段落 值：\n  返回 1\n结束\n')
            候选 = _native_candidate_dirs([目录], 目录)
            assert _resolve_native_module('json', 候选, {}) is None
            命中 = _resolve_native_module('JSON', 候选, {})
            assert 命中 is not None and 命中.name == 'JSON.light'


class Test搜索路径优先级:
    """⑥：项目 stdlib 自动纳入、LIGHT_PATH 覆写层、显式 search_paths 完全覆盖。"""

    def test_默认搜索路径含项目stdlib且无重复(self, monkeypatch):
        from llvm.compiler import _native_search_paths  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_proj_') as 目录:
            src = os.path.join(目录, 'src')
            sl = os.path.join(目录, 'stdlib')
            os.makedirs(src)
            os.makedirs(sl)
            写文件(目录, 'pyproject.toml', '')
            路径 = _native_search_paths(src)
        键们 = [_路径键(p) for p in 路径]
        assert len(键们) == len(set(键们)), f'搜索路径有重复: {路径}'
        assert 键们[0] == _路径键(src), 路径
        assert _路径键(sl) in 键们, f'项目 stdlib 未纳入默认搜索路径: {路径}'
        assert _路径键(os.path.join(仓库根, 'stdlib')) in 键们, 路径
        assert _路径键(os.path.join(仓库根, 'contrib')) in 键们, 路径
        assert 键们.index(_路径键(sl)) < 键们.index(
            _路径键(os.path.join(仓库根, 'stdlib'))), \
            f'项目 stdlib 应排在 canonical stdlib 之前: {路径}'
        for p in 路径:
            assert os.path.dirname(os.path.abspath(p)) != os.path.abspath(p), \
                f'搜索路径不应含文件系统根: {p}'

    def test_默认搜索路径不并入cwd(self, monkeypatch):
        from llvm.compiler import _native_search_paths  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        原目录 = os.getcwd()
        with tempfile.TemporaryDirectory(prefix='_taskB9_cwd_') as cwd, \
                tempfile.TemporaryDirectory(prefix='_taskB9_src_') as src:
            os.makedirs(os.path.join(src, 'stdlib'))
            写文件(src, 'pyproject.toml', '')
            monkeypatch.chdir(cwd)
            try:
                路径 = _native_search_paths(src)
                assert _路径键(cwd) not in {_路径键(p) for p in 路径}, \
                    f'cwd 不应被并入搜索路径: {路径}'
            finally:
                # Windows 上先离开临时目录，否则 TemporaryDirectory 清理报 WinError 32
                monkeypatch.chdir(原目录)

    def test_light_path优先级与显式search_paths完全覆盖(self, monkeypatch):
        from llvm.compiler import (  # type: ignore[import]
            _native_effective_search_paths, _native_search_paths)

        with tempfile.TemporaryDirectory(prefix='_taskB9_lp_') as 目录:
            src = os.path.join(目录, 'src')
            sl = os.path.join(目录, 'stdlib')
            stub = os.path.join(目录, 'stubs')
            os.makedirs(src)
            os.makedirs(sl)
            os.makedirs(stub)
            写文件(目录, 'pyproject.toml', '')
            不存在 = os.path.join(目录, 'no_such_dir')
            monkeypatch.setenv(
                'LIGHT_PATH',
                os.pathsep.join([stub, stub, 不存在]))
            默认 = _native_search_paths(src)
            键们 = [_路径键(p) for p in 默认]
            assert 键们[0] == _路径键(src), 默认
            assert 键们[1] == _路径键(stub), \
                f'LIGHT_PATH 应为显式覆写层（紧跟入口目录）: {默认}'
            assert 键们.index(_路径键(stub)) < 键们.index(_路径键(sl)) < \
                键们.index(_路径键(os.path.join(仓库根, 'stdlib'))), 默认
            assert _路径键(不存在) not in 键们, f'不存在的 LIGHT_PATH 不应入列: {默认}'
            assert len(键们) == len(set(键们)), 默认
            显式 = _native_effective_search_paths([src, 目录, 目录], src)
            assert 显式 == [os.path.abspath(src), os.path.abspath(目录)], \
                f'显式 search_paths 应去重且完全覆盖默认: {显式}'
            assert _路径键(stub) not in {_路径键(p) for p in 显式}, \
                f'显式 search_paths 不应再并入 LIGHT_PATH: {显式}'

    def test_同名光明门面优先于python生态名(self, monkeypatch):
        from llvm.compiler import (  # type: ignore[import]
            _native_candidate_dirs, _native_effective_search_paths,
            _resolve_native_module)

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_fac_') as 目录:
            src = os.path.join(目录, 'src')
            os.makedirs(src)
            os.makedirs(os.path.join(目录, 'stdlib'))
            写文件(目录, 'pyproject.toml', '')
            路径 = _native_effective_search_paths(None, src)
            候选 = _native_candidate_dirs(路径, src)
            缓存 = {}
            for 门面 in ('os', 'sys', 'time', 're', 'socket', 'selectors',
                       'errno', 'inspect', 'JSON'):
                命中 = _resolve_native_module(门面, 候选, 缓存)
                assert 命中 is not None, f'门面 {门面} 应可解析'
                assert 命中.suffix == '.light', f'{门面} 应命中 .light 门面: {命中}'
                assert 命中.name == 门面 + '.light', f'{门面} 命中了错误文件: {命中}'

    def test_库目录纯py回退到后续真实light(self, monkeypatch):
        from llvm.compiler import (  # type: ignore[import]
            _native_candidate_dirs, _native_effective_search_paths,
            _resolve_native_module)

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_pyfb_') as 目录:
            src = os.path.join(目录, 'src')
            sl = os.path.join(目录, 'stdlib')
            os.makedirs(src)
            os.makedirs(sl)
            写文件(目录, 'pyproject.toml', '')
            写文件(sl, 'Base64.py', 'def Base64编码(x):\n    return x\n')
            路径 = _native_effective_search_paths(None, src)
            命中 = _resolve_native_module(
                'Base64', _native_candidate_dirs(路径, src), {})
            预期 = os.path.join(仓库根, 'stdlib', 'Base64.light')
            assert 命中 is not None and _路径键(命中) == _路径键(预期), \
                f'库目录纯 .py 应继续向后找到真实 .light: {命中}'

    def test_入口目录空壳不回退(self, monkeypatch):
        """入口目录（非库目录）的空壳必须报错，不得回退到项目 stdlib。"""
        from llvm.compiler import NativeImportError, compile_light_typed  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_entry_') as 目录:
            写文件(目录, 'pyproject.toml', '')
            os.makedirs(os.path.join(目录, 'stdlib'))
            写文件(目录, '影子.light', '从 外部 导入 模板。\n')
            写文件(目录, '影子.py', 'def 模板():\n    return 1\n')
            写文件(os.path.join(目录, 'stdlib'), '影子.light',
                 '段落 模板：\n  返回 2\n结束\n')
            主 = 写文件(目录, '主.light', '从 影子 导入 模板。\n输出(模板())\n')
            with pytest.raises(NativeImportError, match='decl 0 空壳'):
                compile_light_typed(主, os.path.join(目录, '产物'))


@skip_without_clang
class Test项目stdlib真跑:
    """⑥：项目 stdlib/ 免 LIGHT_PATH 命中、同名模块优先、空壳回退。"""

    def test_项目stdlib免LIGHT_PATH真跑(self, monkeypatch):
        from llvm.compiler import compile_light_typed  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_pjrun_') as 目录:
            src = os.path.join(目录, 'src')
            sl = os.path.join(目录, 'stdlib')
            os.makedirs(src)
            os.makedirs(sl)
            写文件(目录, 'pyproject.toml', '')
            写文件(sl, '辅助.light', '段落 值：\n  返回 42\n结束\n')
            主 = 写文件(src, '主.light', '从 辅助 导入 值。\n输出(值())\n')
            exe = compile_light_typed(
                主, os.path.join(目录, '产物'), optimize_level=0)
            结果 = subprocess.run([exe], timeout=60, **子进程口径)
        assert 结果.returncode == 0, f'rc={结果.returncode}'
        assert [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()] == ['42']

    def test_项目同名模块优先于canonical真跑(self, monkeypatch):
        """项目 stdlib/SSE.light 优先于 canonical 的 SSE（后者导入 codecs）。"""
        from llvm.compiler import compile_light_typed  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_pjsse_') as 目录:
            src = os.path.join(目录, 'src')
            sl = os.path.join(目录, 'stdlib')
            os.makedirs(src)
            os.makedirs(sl)
            写文件(目录, 'pyproject.toml', '')
            写文件(sl, 'SSE.light', '段落 值：\n  返回 5\n结束\n')
            主 = 写文件(src, '主.light', '从 SSE 导入 值。\n输出(值())\n')
            exe = compile_light_typed(
                主, os.path.join(目录, '产物'), optimize_level=0)
            结果 = subprocess.run([exe], timeout=60, **子进程口径)
        assert 结果.returncode == 0, f'rc={结果.returncode}'
        assert [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()] == ['5']

    def test_库目录空壳回退canonical真实实现(self, monkeypatch):
        """项目 stdlib/Base64.light 是 decl 0 空壳 + .py → 回退 canonical 真实实现。"""
        from llvm.compiler import compile_light_typed  # type: ignore[import]

        monkeypatch.delenv('LIGHT_PATH', raising=False)
        with tempfile.TemporaryDirectory(prefix='_taskB9_pjfb_') as 目录:
            src = os.path.join(目录, 'src')
            sl = os.path.join(目录, 'stdlib')
            os.makedirs(src)
            os.makedirs(sl)
            写文件(目录, 'pyproject.toml', '')
            写文件(sl, 'Base64.light', '导出 Base64编码。\n')
            写文件(sl, 'Base64.py', 'def Base64编码(x):\n    return x\n')
            主 = 写文件(src, '主.light',
                       '从 Base64 导入 Base64编码。\n输出(Base64编码("hi"))\n')
            exe = compile_light_typed(
                主, os.path.join(目录, '产物'), optimize_level=0)
            结果 = subprocess.run([exe], timeout=60, **子进程口径)
        assert 结果.returncode == 0, f'rc={结果.returncode}'
        assert [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()] == ['aGk=']
