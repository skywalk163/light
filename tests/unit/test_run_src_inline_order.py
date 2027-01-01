# -*- coding: utf-8 -*-
"""T-1816：src 后端 `_run_src` 依赖内联顺序回归测试。

背景（T-1789 双后端验收 mismatch 根因）：
    `cli/light.py::_resolve_local_imports` 原本是**预序**收集：先把当前模块
    写进 result，再递归子导入。入口导入 b、b 导入 c 时 result 顺序是 [b, c]。
    `_run_src` 按 result 顺序把依赖代码内联到主代码之前，并把
    `from <本地模块> import ...` 行注释掉（依赖「符号已在内联命名空间里定义」）。
    于是 b 的模块顶层代码（含 `段落 f(级别 = 级公开)` 默认参数在 def 时求值）
    先于 c 的 `设 级公开 ...` 执行 → NameError: name '级公开' is not defined。

本文件覆盖：
1. 三步最小复现（a→b→c）经 `_run_src` 实跑输出 public；并经真实 CLI
   `python -m light run a.light` 退出码 0、stdout 为 public；
2. 变体：4 层链、默认参数引用跨模块变量、模块顶层语句引用跨模块变量、
   类体赋值 / 方法默认参数引用跨模块变量；
3. 语法实测支持的别名形态：`导 c 出 加倍 为 别名`（`from c import 加倍 as 别名`）
   内联后别名必须绑定；逗号多符号、`导出` 变量/段落回归；
4. 环导入（a↔b）不 RecursionError、不丢模块：要么可运行、要么清晰 NameError；
5. 反证：
   - 直接断言 `_resolve_local_imports` 返回顺序为后序（c 在 b 之前）；
   - 把 `_resolve_local_imports` 结果反转为预序后再喂给同一 `_run_src` 夹具，
     必须复现 NameError（证明夹具抓得住预序坏顺序）。

定向运行：
    python -m pytest -q tests/unit/test_run_src_inline_order.py
"""

import os
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (os.path.join(_ROOT, 'src'), _ROOT, os.path.join(_ROOT, 'cli')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cli.light as light_cli  # noqa: E402
from cli.light import _run_src, _resolve_local_imports  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具与辅助
# ---------------------------------------------------------------------------

# 任务卡里的三步最小复现（入口 a → b → c）
_MINIMAL = {
    'a.light': '从 b 导入 f\n印(f())\n',
    'b.light': '从 c 导入 级公开\n段落 f(级别 = 级公开):\n  返回 级别\n导出 f\n',
    'c.light': '设 级公开 为 "public"\n导出 级公开\n',
}


def _write(tmp_path, files):
    """把 {文件名: 源码} 写进 tmp_path，返回入口路径。"""
    for name, src in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding='utf-8')
    return str(tmp_path / 'a.light')


def _run_files(tmp_path, files):
    entry = _write(tmp_path, files)
    return _run_src(files['a.light'], entry)


# ---------------------------------------------------------------------------
# 1. 正例：三步最小复现
# ---------------------------------------------------------------------------

class TestMinimalRepro:
    def test_run_src_outputs_public(self, tmp_path):
        out = _run_files(tmp_path, _MINIMAL)
        assert out == 'public'

    def test_cli_run_exits_zero_and_prints_public(self, tmp_path):
        entry = _write(tmp_path, _MINIMAL)
        proc = subprocess.run(
            [sys.executable, '-m', 'light', 'run', entry],
            cwd=_ROOT, capture_output=True, text=True, timeout=180,
        )
        assert proc.returncode == 0, (
            f"CLI 退出码 {proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
        assert proc.stdout.strip().splitlines()[-1] == 'public'


# ---------------------------------------------------------------------------
# 2. 变体：更深层链 / 顶层求值 / 类体
# ---------------------------------------------------------------------------

class TestVariants:
    def test_four_layer_chain(self, tmp_path):
        files = {
            'a.light': '从 b 导入 fb\n印(fb())\n',
            'b.light': ('从 c 导入 fc\n段落 fb:\n  返回 "b-" + fc()\n导出 fb\n'),
            'c.light': ('从 d 导入 级公开\n段落 fc(级别 = 级公开):\n'
                        '  返回 "c:" + 级别\n导出 fc\n'),
            'd.light': '设 级公开 为 "public"\n导出 级公开\n',
        }
        entry = _write(tmp_path, files)
        # 后序：d 最靠前，b 最后
        deps = _resolve_local_imports(files['a.light'], os.path.dirname(entry))
        assert list(deps) == ['d', 'c', 'b']
        assert _run_src(files['a.light'], entry) == 'b-c:public'

    def test_default_param_cross_module_var(self, tmp_path):
        # 最小复现本体：b 的 def 默认参数在 def 时求值，必须先于 b 定义 级公开
        assert _run_files(tmp_path, _MINIMAL) == 'public'

    def test_module_top_level_statement_cross_module_var(self, tmp_path):
        files = {
            'a.light': '从 b 导入 结果\n印(结果)\n',
            'b.light': ('从 c 导入 级公开\n印("顶层:" + 级公开)\n'
                        '设 结果 为 "got:" + 级公开\n导出 结果\n'),
            'c.light': '设 级公开 为 "public"\n导出 级公开\n',
        }
        out = _run_files(tmp_path, files)
        assert '顶层:public' in out.splitlines()
        assert 'got:public' in out.splitlines()

    def test_class_body_and_method_default_cross_module_var(self, tmp_path):
        files = {
            'a.light': '从 b 导入 类甲\n印(类甲().取())\n',
            'b.light': (
                '从 c 导入 级公开\n'
                '类 类甲：\n'
                '  设 默认 为 级公开\n'
                '  段落 取(级别 = 级公开)：\n'
                '    返回 级别 + ":" + 己默认\n'
                '导出 类甲\n'
            ),
            'c.light': '设 级公开 为 "public"\n导出 级公开\n',
        }
        out = _run_files(tmp_path, files)
        # 类体 `设 默认 为 级公开` 与 方法默认参数 都引用跨模块变量
        assert out == 'public:public'


# ---------------------------------------------------------------------------
# 3. from-import 形态回归（逗号多符号 / 导出 变量与段落 / 语法支持的内联别名）
# ---------------------------------------------------------------------------

class TestFromImportForms:
    _C = (
        '设 级公开 为 "public"\n'
        '段落 加倍(x):\n'
        '  返回 x * 2\n'
        '段落 加(a, b):\n'
        '  返回 a + b\n'
        '导出 级公开, 加倍, 加\n'
    )

    def test_comma_multi_symbols_and_export(self, tmp_path):
        files = {
            'a.light': '从 c 导入 加倍, 加\n印(加倍(3))\n印(加(1, 2))\n',
            'c.light': self._C,
        }
        out = _run_files(tmp_path, files)
        assert out.splitlines() == ['6', '3']

    def test_dao_chu_alias_binds_alias(self, tmp_path):
        # 语法实测支持的别名形态：`导 c 出 加倍 为 别名` → `from c import 加倍 as 别名`
        # T-1816：内联后不能整行注释掉，须改写为 `别名 = 加倍`
        files = {
            'a.light': '导 c 出 加倍 为 别名\n印(别名(3))\n',
            'c.light': self._C,
        }
        out = _run_files(tmp_path, files)
        assert out == '6'

    def test_alias_chain_across_dependency(self, tmp_path):
        # b 里用别名再导出，入口从 b 导入：别名改写覆盖依赖段而不只是入口段
        files = {
            'a.light': '从 b 导入 结果\n印(结果)\n',
            'b.light': ('导 c 出 加倍 为 别名\n设 结果 为 别名(5)\n导出 结果\n'),
            'c.light': self._C,
        }
        out = _run_files(tmp_path, files)
        assert out == '10'


# ---------------------------------------------------------------------------
# 4. 环导入夹具：不 RecursionError / 不丢模块
# ---------------------------------------------------------------------------

class TestCycleImport:
    def test_cycle_no_recursion_error_and_modules_kept(self, tmp_path):
        files = {
            'a.light': '从 b 导入 fb\n印(fb())\n',
            'b.light': '从 a 导入 fa\n段落 fb:\n  返回 "b"\n导出 fb\n',
        }
        entry = _write(tmp_path, files)
        deps = _resolve_local_imports(files['a.light'], os.path.dirname(entry))
        # 环上两个模块都在，不丢模块、不无限递归
        assert set(deps) == {'a', 'b'}

        try:
            out = _run_src(files['a.light'], entry)
        except RecursionError:  # pragma: no cover - 出现即判失败
            pytest.fail('环导入触发 RecursionError（应给出清晰报错或可运行）')
        except NameError as e:
            # 后序下环的回边相遇点（a）先内联：a 顶层调用 fb() 时 fb 未定义，
            # 按普通 NameError 暴露（与 Python 循环导入部分初始化语义一致）。
            assert 'fb' in str(e)
        else:
            assert out.splitlines() == ['b', 'b']


# ---------------------------------------------------------------------------
# 5. 反证：后序顺序断言 + 预序坏顺序必须被夹具抓到
# ---------------------------------------------------------------------------

class TestCounterEvidence:
    def test_resolve_order_is_postorder_c_before_b(self, tmp_path):
        entry = _write(tmp_path, _MINIMAL)
        deps = _resolve_local_imports(_MINIMAL['a.light'], os.path.dirname(entry))
        assert list(deps) == ['c', 'b'], (
            '依赖收集必须是后序（被依赖者 c 在依赖者 b 之前）；预序 [b, c] 即 T-1789 根因'
        )

    def test_preorder_bad_order_reproduces_nameerror(self, tmp_path, monkeypatch):
        # 反证夹具：把后序结果反转为预序（原缺陷顺序）再喂给同一 _run_src，
        # 同一最小复现必须复现 `级公开` NameError —— 证明用例抓得住坏顺序。
        entry = _write(tmp_path, _MINIMAL)
        real = _resolve_local_imports

        def _preorder(source, source_dir, stdlib_dir=None):
            deps = real(source, source_dir, stdlib_dir=stdlib_dir)
            return dict(reversed(list(deps.items())))

        assert list(_preorder(_MINIMAL['a.light'], os.path.dirname(entry))) == ['b', 'c']
        monkeypatch.setattr(light_cli, '_resolve_local_imports', _preorder)
        with pytest.raises(NameError, match='级公开'):
            _run_src(_MINIMAL['a.light'], entry)
