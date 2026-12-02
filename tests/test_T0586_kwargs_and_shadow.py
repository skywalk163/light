# -*- coding: utf-8 -*-
"""T-0586 · stdlib 中文关键字参数别名 + 导入名影子变量告警。

覆盖四个面：
  1. 中文关键字参数别名：别名调用 == 位置参数调用（等价性用例 ≥ 10 条，走真 CLI）；
  2. 未知别名：报 D201 提示并列出可用候选，不静默（同样走真 CLI）；
  3. 导入名被局部遮蔽：L-166 影子变量告警从「模块顶层段落」扩到类方法 / 内嵌段落；
  4. ``light ai builtins --json``：顶层输出 ``keyword_aliases`` 字段。

等价性别名用例统一用「同一份 .light 里各写一次位置调用 / 别名调用，打印两行，
断言两行逐字相等」的形式：这样比较的是同一运行环境下的真实执行结果，而不是
单元测试里另造的第二套语义。
"""

import json
import os
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from linter.light_linter import check_import_shadow  # noqa: E402


# =============================================================================
# 公共：真 CLI 跑一段光明代码
# =============================================================================
def _run_light(tmp_path, name, source):
    path = tmp_path / f'{name}.light'
    path.write_text(source, encoding='utf-8')
    return subprocess.run(
        [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'run', str(path)],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        cwd=REPO_ROOT,
    )


def _assert_two_lines_equal(tmp_path, name, source, tmpdir):
    src = source.replace('__TMP__', tmpdir)
    result = _run_light(tmp_path, name, src)
    assert result.returncode == 0, (
        f'{name} 运行失败\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}')
    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    assert len(lines) == 2, f'{name} 应打印两行，实际: {lines!r}'
    assert lines[0] == lines[1], (
        f'{name} 位置调用与别名调用结果不一致: {lines[0]!r} != {lines[1]!r}')


#: 每项 = (用例名, 光明源码)。源码须打印**两行且相等**。
ALIAS_EQUIVALENCE_CASES = [
    ('读取文件', '''
写入文件("__TMP__/a.txt", "甲")
打印 读取文件("__TMP__/a.txt")
打印 读取文件(path="__TMP__/a.txt", encoding="utf-8")
'''),
    ('写入文件', '''
写入文件("__TMP__/b1.txt", "乙")
写入文件(path="__TMP__/b2.txt", content="乙", encoding="utf-8")
打印 读取文件("__TMP__/b1.txt")
打印 读取文件("__TMP__/b2.txt")
'''),
    ('追加文件', '''
写入文件("__TMP__/c.txt", "甲")
追加文件("__TMP__/c.txt", "乙")
追加文件(文件名="__TMP__/c.txt", 文本="丙")
打印 "甲乙丙"
打印 读取文件("__TMP__/c.txt")
'''),
    ('原子写入', '''
打印 原子写入("__TMP__/d1.txt", "丁", "utf-8", 384)
打印 原子写入(path="__TMP__/d2.txt", content="丁", encoding="utf-8", permissions=384)
'''),
    ('文件存在', '''
写入文件("__TMP__/e.txt", "1")
打印 文件存在("__TMP__/e.txt")
打印 文件存在(path="__TMP__/e.txt")
'''),
    ('创建目录', '''
创建目录("__TMP__/x1")
创建目录(dir="__TMP__/x2")
打印 目录存在("__TMP__/x1")
打印 目录存在("__TMP__/x2")
'''),
    ('列出目录', '''
创建目录("__TMP__/l1")
写入文件("__TMP__/l1/f.txt", "1")
打印 列出目录("__TMP__/l1")
打印 列出目录(path="__TMP__/l1")
'''),
    ('文件大小', '''
写入文件("__TMP__/s.txt", "12345")
打印 文件大小("__TMP__/s.txt")
打印 文件大小(file="__TMP__/s.txt")
'''),
    ('分割字符串', '''
打印 分割字符串("a,b", ",")
打印 分割字符串(text="a,b", separator=",")
'''),
    ('连接字符串', '''
打印 连接字符串(["a", "b"], "-")
打印 连接字符串(parts=["a", "b"], sep="-")
'''),
    ('替换字符串', '''
打印 替换字符串("a-b", "-", "+")
打印 替换字符串(text="a-b", old="-", new="+")
'''),
    ('解析JSON', '''
打印 解析JSON("{\\"a\\": 1}")
打印 解析JSON(text="{\\"a\\": 1}")
'''),
    ('序列化JSON', '''
打印 替换字符串(序列化JSON({"a": 1}, 2), "\\n", "|")
打印 替换字符串(序列化JSON(value={"a": 1}, indent=2), "\\n", "|")
'''),
    ('排序列表', '''
打印 排序列表([3, 1, 2], 真)
打印 排序列表(seq=[3, 1, 2], reverse=真)
'''),
    ('环境变量', '''
打印 环境变量("T0586_NOPE_XYZ", "缺省")
打印 环境变量(name="T0586_NOPE_XYZ", default="缺省")
'''),
    ('格式化时间', '''
打印 格式化时间(0, "%Y")
打印 格式化时间(time=0, format="%Y")
'''),
]


#: 完成标准要求覆盖的别名组（16 个规范形参各一组）。用集合对账而不是计数，
#: 免得「凑够 10 条」被复制粘贴满足。允许以后再加组，不许少。
REQUIRED_ALIAS_CASES = frozenset({
    '读取文件', '写入文件', '追加文件', '原子写入', '文件存在', '创建目录',
    '列出目录', '文件大小', '分割字符串', '连接字符串', '替换字符串',
    '解析JSON', '序列化JSON', '排序列表', '环境变量', '格式化时间',
})


@pytest.mark.parametrize('case', ALIAS_EQUIVALENCE_CASES, ids=[c[0] for c in ALIAS_EQUIVALENCE_CASES])
def test_alias_equals_positional(tmp_path, case):
    """每个新增别名一条：中文/英文别名调用 == 位置参数调用。"""
    name, source = case
    _assert_two_lines_equal(tmp_path, name, source, tmp_path.as_posix())


def test_alias_case_count_at_least_ten():
    """完成标准：别名等价性用例 ≥ 10 条。

    原断言只有 `len(ALIAS_EQUIVALENCE_CASES) >= 10`：把 10 条用例全换成同一个别名、
    或者复制粘贴 10 份同名用例，都算「达标」。这里改为点名对账——16 个规范形参的
    别名组必须一组不少（下面是集合包含，允许再加，不许少），且用例名不许重复
    （重名会让 pytest 的 ids 撞车、等价性只验了其中一条）。
    """
    现有 = {name for name, _source in ALIAS_EQUIVALENCE_CASES}
    缺失 = sorted(REQUIRED_ALIAS_CASES - 现有)
    assert not 缺失, f"别名等价性用例缺这些形参组：{缺失}"
    assert len(现有) == len(ALIAS_EQUIVALENCE_CASES), (
        "用例名有重复：%r"
        % sorted(n for n in 现有 if [c[0] for c in ALIAS_EQUIVALENCE_CASES].count(n) > 1))
    for name, source in ALIAS_EQUIVALENCE_CASES:
        # 每组必须同时含「name 的位置参数调用」与「name 的别名关键字调用」。
        # 原来只有一条计数断言，把 10 条用例全写成同一个别名也照样绿；
        # 这里逐组验形状（名字对得上、两种调用都在），运行时等价性仍由上面
        # 的 parametrize 用例对拍输出。
        调用行 = [line.strip() for line in source.strip().splitlines() if line.strip()]
        本组调用 = [line for line in 调用行 if f"{name}(" in line]
        if not 本组调用:
            pytest.fail(f"{name} 组的样本里没有调用 {name}：{source!r}")
        位置调用 = [line for line in 本组调用 if "=" not in line]
        别名调用 = [line for line in 本组调用 if "=" in line]
        assert 位置调用, f"{name} 组没有位置参数调用：{本组调用}"
        assert 别名调用, f"{name} 组没有别名关键字调用：{本组调用}"


# =============================================================================
# 2. 未知别名 → D201 提示（不是静默 TypeError）
# =============================================================================
def test_unknown_alias_reports_d201_with_candidates(tmp_path):
    src = '读取文件(pth="__TMP__/不存在.txt")\n打印 "不应执行到这里"\n'
    result = _run_light(tmp_path, 'unknown_alias', src.replace('__TMP__', tmp_path.as_posix()))
    assert result.returncode != 0, '未知别名必须报错，不能静默'
    output = result.stdout + result.stderr
    assert 'D201' in output, f'未知别名应带 D201 提示，实际输出:\n{output}'
    assert '不认识关键字参数' in output
    assert 'pth' in output
    assert '路径' in output, '候选里应列出规范形参 路径'
    assert 'path' in output, '候选里应列出别名 path'


def test_alias_conflict_reports_clearly(tmp_path):
    """同一个规范形参收到两个别名（path 与 file）应报冲突，而不是后者覆盖前者。"""
    src = '读取文件(path="__TMP__/a", file="__TMP__/b")\n'
    result = _run_light(tmp_path, 'alias_conflict', src.replace('__TMP__', tmp_path.as_posix()))
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert 'D201' in output
    assert '同一个形参' in output


# =============================================================================
# 3. 导入名影子变量告警（L-166 / W016）
# =============================================================================
def test_import_shadow_top_level_paragraph():
    src = (
        '从 环境 导入 主机名\n'
        '段落 登记:\n'
        '  设 主机名 为 主机名()\n'
        '  打印 主机名\n'
        '结束\n'
    )
    warns = check_import_shadow(src, filename='甲.light')
    assert warns
    joined = '\n'.join(warns)
    assert '主机名' in joined
    assert '导入名被局部遮蔽' in joined
    assert 'L-166' in joined
    assert '甲.light' in joined


def test_import_shadow_inside_nested_block():
    """T-0586：段落内嵌块（如果/循环）里的赋值同属该函数作用域，必须告警。"""
    src = (
        '从 环境 导入 主机名\n'
        '段落 外层:\n'
        '  如果 真:\n'
        '    设 主机名 为 主机名()\n'
        '  结束\n'
        '结束\n'
    )
    assert check_import_shadow(src)


def test_import_shadow_inside_nested_paragraph():
    """T-0586：段落内再定义段落，内层段落是独立作用域，同样要告警。"""
    src = (
        '从 环境 导入 主机名\n'
        '段落 外层:\n'
        '  段落 内层:\n'
        '    设 主机名 为 主机名()\n'
        '  结束\n'
        '结束\n'
    )
    assert check_import_shadow(src)


def test_import_shadow_inside_class_method():
    """T-0586：类方法此前完全漏报，现在必须告警。"""
    src = (
        '从 环境 导入 主机名\n'
        '类 包装:\n'
        '  段落 登记:\n'
        '    设 主机名 为 主机名()\n'
        '  结束\n'
        '结束\n'
    )
    warns = check_import_shadow(src)
    assert warns
    assert '登记' in '\n'.join(warns)


def test_import_shadow_negative_renamed_local():
    src = (
        '从 环境 导入 主机名\n'
        '段落 登记:\n'
        '  设 主机文本 为 主机名()\n'
        '  打印 主机文本\n'
        '结束\n'
    )
    assert check_import_shadow(src) == []


def test_import_shadow_wildcard_import_silent():
    """通配导入无法静态判定名字来源，宁可漏报也不误报。"""
    src = (
        '从 环境 导入 全部\n'
        '段落 登记:\n'
        '  设 主机名 为 主机名()\n'
        '结束\n'
    )
    assert check_import_shadow(src) == []


def test_shadow_warning_is_warning_not_error():
    """禁止项：影子变量只能是 warning，不能升级成 error。"""
    from linter.light_linter import RULES
    assert RULES['W016']['severity'] == 'warning'


# =============================================================================
# 4. light ai builtins --json：keyword_aliases 字段
# =============================================================================
def _ai_builtins_json(*extra):
    result = subprocess.run(
        [sys.executable, '-X', 'utf8', '-m', 'cli.light', 'ai', 'builtins', '--json', *extra],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_ai_builtins_json_has_keyword_aliases():
    payload = _ai_builtins_json()
    assert payload['schema_version'] == 1
    assert isinstance(payload['builtins'], list) and payload['builtins']
    aliases = payload['keyword_aliases']
    assert isinstance(aliases, dict)
    assert '读取文件' in aliases
    assert aliases['读取文件']['path'] == '路径'
    assert aliases['读取文件']['encoding'] == '编码'


def test_ai_builtins_alias_registry_is_idempotent():
    """规范形参名必须映射到自己，否则归一不幂等。"""
    payload = _ai_builtins_json()
    for fn, table in payload['keyword_aliases'].items():
        for alias, canonical in table.items():
            assert table.get(canonical) == canonical, (
                f'{fn} 的规范形参 {canonical} 未映射到自己（别名 {alias}）')


def test_ai_builtins_json_reports_uncovered():
    payload = _ai_builtins_json()
    coverage = payload['coverage']
    assert '打开文件' in coverage['仅Python侧']
    assert '打开文件' in coverage['未覆盖说明']
    assert '请求' in coverage['未覆盖说明']


def test_ai_builtins_json_name_filter():
    payload = _ai_builtins_json('读取文件')
    assert payload['count'] == 1
    assert payload['builtins'][0]['name'] == '读取文件'
    assert payload['builtins'][0]['keyword_aliases']


# =============================================================================
# 5. 注册表自身不变式（不依赖 CLI，快）
# =============================================================================
def test_registry_normalization_and_open_wrapper(tmp_path):
    import _kwarg_alias_runtime as rt

    assert rt.归一关键字('读取文件', {'path': 'x', 'encoding': 'utf-8'}) == {
        '路径': 'x', '编码': 'utf-8'}
    # 幂等：规范名原样保留
    assert rt.归一关键字('读取文件', {'路径': 'x'}) == {'路径': 'x'}

    # Python 侧 `打开文件` 薄包装（.light 源码直呼需 codegen，见 coverage）
    p = tmp_path / 'o.txt'
    f = rt.打开文件(path=p.as_posix(), mode='w', encoding='utf-8')
    f.write('甲')
    f.close()
    assert p.read_text(encoding='utf-8') == '甲'
