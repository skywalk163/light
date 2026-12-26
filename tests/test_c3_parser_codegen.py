# -*- coding: utf-8 -*-
"""任务 C3-6 / C3-7：语法坑指路 + 异步文件原语编译期报错。

· C3-6：`对于 每个 X 在 [...]` 从未被文档承诺过（口径 9）——parser 必须给指路
  文案（「遍历 X 于 表：」），而不是把用户引到「无法识别的语法元素」。
· C3-7：`异步读取文件/异步写入文件/异步追加文件` 只有词法名没有实现（真实现只在
  stdlib/lightpub/异步运行时.py，stdlib/ 是别人的地盘）。选方案 B：编译期报错 +
  指路同步替代，不许静默编译成功 → 运行期 NameError。

两处都是 parser/codegen 级别，不需要 LLVM 运行时目标码，做成轻量用例。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from light_parser_v3 import LightParser  # noqa: E402
from code_generator import PythonCodeGenerator, CodeGenError  # noqa: E402

_指路片段 = '「遍历 X 于 表：」'
_介词说明 = '推导式（列表/字典）的介词是「之/在」，遍历语句的介词是「于」'


# =============================================================================
# C3-6：`对于 … 在 …` 语法坑
# =============================================================================

@pytest.mark.parametrize('源码', [
    '对于 每个 i 在 [1, 2, 3]：\n  打印 i。\n',
    '对于 i 在 [1, 2, 3]：\n  打印 i。\n',
], ids=['对于-每个', '对于-不带每个'])
def test_对于在不是遍历写法要指路(源码):
    with pytest.raises(Exception) as ei:
        LightParser().parse(源码)
    文案 = str(ei.value)
    assert _指路片段 in 文案, f'没指到「遍历 X 于 表」，实际是：{文案[:200]}'
    assert _介词说明 in 文案, f'没把两套介词并列写明白，实际是：{文案[:200]}'


@pytest.mark.timeout(180)  # 需真执行产物（含 stdlib 导入），CI 覆盖统计下可能偏慢
def test_遍历写法仍然可用():
    """指路不破坏既有正确写法。"""
    src = '设 和 为 0。\n遍历 甲 于 [1, 2, 3]：\n  和 为 和 加 甲。\n打印 和。\n'
    module = LightParser().parse(src)
    py = PythonCodeGenerator().generate(module)
    ns = {}
    exec(compile(py, '<c3-foreach>', 'exec'), ns)
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        exec(py, ns)
    assert buf.getvalue().strip() == '6'


# =============================================================================
# C3-7：异步文件原语编译期报错
# =============================================================================

@pytest.mark.parametrize('原语', ['异步读取文件', '异步写入文件', '异步追加文件'])
def test_异步文件原语编译期报错并指路(原语):
    src = f'设 内容 为 {原语}("a")。\n打印 内容。\n'
    module = LightParser().parse(src)
    with pytest.raises(CodeGenError) as ei:
        PythonCodeGenerator().generate(module)
    文案 = str(ei.value)
    assert 原语 in 文案, f'没点出原语名，实际是：{文案}'
    assert '读取文件 / 写入文件 / 追加文件' in 文案, f'没指到同步替代，实际是：{文案}'


def test_同步文件原语不受影响():
    """编译期报错不能误伤同步读取/写入。"""
    for 原语, 实参 in [('读取文件', '"a"'), ('写入文件', '"a", "hi"')]:
        src = f'设 内容 为 {原语}({实参})。\n打印 内容。\n'
        module = LightParser().parse(src)
        py = PythonCodeGenerator().generate(module)
        assert '异步' not in py, f'同步 {原语} 被误伤成了异步路径: {py}'


# =============================================================================
# C3-8：code_generator.py 未覆盖分支补测（嵌入块/匹配/上下文/导入/f-string/类）
# 直接用 PythonCodeGenerator，确保真正覆盖 src/code_generator.py 而非 unified 腿。
# =============================================================================

def _gen(src: str) -> str:
    """解析并生成 Python 代码，返回产物"""
    module = LightParser().parse(src)
    py = PythonCodeGenerator().generate(module)
    assert isinstance(py, str) and len(py) > 0, f"代码生成为空: {src}"
    return py


class TestCodegenEmbedBlockCoverage:
    """L3/L4 嵌入块代码生成（code_generator._generate_embed_block）"""

    def test_embed_python_block(self):
        py = _gen('''引 Python:
def l4_hello(name):
    return f"你好，{name}！"
结束引
打印(l4_hello("世界"))。
''')
        assert 'L4 引 Python' in py or 'l4_hello' in py

    def test_embed_python_math_export(self):
        _gen('''引 Py:
def l4_square(x):
    return x * x
def l4_cube(x):
    return x * x * x
结束引
打印(l4_square(5))。
''')

    def test_embed_sql_block(self):
        _gen('''引 SQL 成绩:
CREATE TABLE 学生 (姓名 TEXT, 分数 INTEGER)
SELECT 姓名, 分数 FROM 学生 WHERE 分数 > 60
INSERT INTO 学生 VALUES ('甲', 90)
结束引
''')

    def test_embed_regex_named(self):
        _gen('''引 模式 邮箱:
(?P<user>[a-z]+)@(?P<domain>[a-z]+\\.com)
结束引
''')

    def test_embed_regex_no_named(self):
        _gen('''引 正则 数字:
\\d+
结束引
''')

    def test_embed_math_block(self):
        _gen('''引 公式 解方程:
解 2x^2+5x-3=0
d/dx (x^2 + 3x)
积分 f(x) 从 0 到 1
结束引
''')

    def test_embed_other_language_comment(self):
        _gen('''引 未知语言:
这是自定义嵌入内容
结束引
''')


class TestCodegenMatchWithImportCoverage:
    """匹配 / 上下文管理 / 导入 / f-string / 类 代码生成"""

    def test_match_basic_cases(self):
        _gen('''匹配 值:
  情况 1:
    打印("一")
  情况 2:
    打印("二")
  其他:
    打印("其他")
''')

    def test_match_tuple_pattern(self):
        _gen('''匹配 坐标:
  情况 (0, 0):
    打印("原点")
  情况 _:
    打印("其他")
''')

    def test_with_stmt(self):
        _gen('''使用 打开文件("a.txt"):
  读取全部()
结束
''')

    def test_import_math(self):
        _gen('''引 数学
段 主():
  打印(数学.平方(5))
主()
''')

    def test_fstring_interpolation(self):
        _gen('''设 名 为 "世界"
设 问候 为 f"你好，{名}！"
打印(问候)
''')

    def test_class_full_usage(self):
        _gen('''类 动物:
  属性 名称。
  构造(名):
    己名称 为 名
  段落 叫():
    返回 己名称
设 猫 为 新建 动物("喵")
打印(猫.叫())
''')

    def test_paragraph_and_call(self):
        _gen('''《计算》段(甲: 数, 乙: 数) -> 数：
  返回 甲 加 乙
结束
段 主():
  设 结果 为 计算(1, 2)
  打印(结果)
主()
''')


# =============================================================================
# C3-9：code_generator._generate_expr / _generate_statement 未覆盖分支补测
# =============================================================================

class TestCodegenExprCoverage:
    """各类表达式代码生成覆盖"""

    def test_binary_operators(self):
        _gen('''设 甲 为 1 + 2 * 3
设 乙 为 (4 - 2) / 2
设 丙 为 5 % 3
设 丁 为 2 ** 3
设 戊 为 7 // 2
设 己 为 -甲
设 庚 为 甲 > 乙
设 辛 为 (甲 > 1) 且 (乙 < 5)
设 壬 为 非 假
''')

    def test_function_calls(self):
        _gen('''设 甲 为 打印("x")
设 乙 为 文本长度("abc")
设 丙 为 排序([3, 1, 2])
设 映射函数 为 (x) -> x + 1
设 丁 为 映射([1, 2], 映射函数)
''')

    def test_comprehensions(self):
        _gen('''设 甲 为 [x * 2 遍历 x 之 [1, 2, 3]]
设 乙 为 {k: v 遍历 k, v 之 {"a": 1}}
设 丙 为 {x 遍历 x 之 [1, 2, 3]}
''')

    def test_lambda_and_conditional(self):
        _gen('''设 加 为 (甲, 乙) -> 甲 + 乙
设 单 为 x -> x * 2
设 甲 为 如果 真 那么 1 否则 2
设 乙 为 3 如果 真 否则 4
''')

    def test_slice_tuple_range(self):
        _gen('''设 甲 为 [1, 2, 3, 4]
设 乙 为 甲[1:3]
设 丙 为 甲[::2]
设 点 为 (1, 2, 3)
设 丁 为 点[0]
遍历 i 于 范围(1, 5):
  打印 i
''')

    def test_string_interpolation_embedded(self):
        _gen('''设 名字 为 "世界"
打印 "你好，{名字}"
设 问候 为 f"你好，{名字}"
''')


class TestCodegenStmtCoverage:
    """各类语句代码生成覆盖"""

    def test_try_except_finally(self):
        _gen('''尝试:
  设 甲 为 1
捕获 异常:
  打印("err")
最终:
  打印("done")
''')

    def test_loop_control(self):
        _gen('''遍历 i 于 [1, 2, 3]:
  如果 i 为 2:
    跳过
  如果 i 为 3:
    跳出
  打印 i
''')

    def test_while_loop(self):
        _gen('''设 i 为 0
当 i 小于 5:
  打印 i
  i 为 i + 1
''')

    def test_if_elif_else(self):
        _gen('''设 甲 为 5
如果 甲 大于 10:
  打印("大")
否则若 甲 大于 5:
  打印("中")
否则:
  打印("小")
''')

    def test_with_and_withclose(self):
        _gen('''使用 打开文件("a.txt"):
  读取全部()
结束
''')
        _gen('''与 打开文件("a.txt") 为 句柄:
  句柄.读取全部()
''')

    def test_import_multi(self):
        _gen('''引 数学
引 文件
引 正则
段 主():
  打印(数学.平方(5))
主()
''')


class TestCodegenFFICoverage:
    """FFI 声明代码生成（code_generator._generate_ffi_function_decl）"""

    def test_ffi_declarations(self):
        _gen('''外部 函数 加法 接收 甲: 整数, 乙: 整数 返回 整数 在 libc。
外部 结构体 点 { 甲: 整数, 乙: 整数 }。
外部 枚举 颜色 { 红 = 1, 蓝 = 2 }。
外部 回调 比较器 接收 甲, 乙 返回 整数。
外部 联合体 数据 { 甲: 整数, 乙: 小数 }。
外部 类型别名 长度 为 整数。
外部 位域 标志 { 位一: 整数 }。
外部 变长参数 函数 打印格式 接收 格式: 串 返回 整数 在 libc。
外部 调试 级别 3。
加载库 "libm" 为 库。
外部 函数指针 比较器 接收 甲 返回 整数。
外部 宏 PI 为 3.14。
''')


class TestCodegenClassInterfaceCoverage:
    """类 / 接口 / 方法代码生成覆盖"""

    def test_class_with_interface(self):
        _gen('''接口 可打印：
  段落 输出 返回 串。
类 文档 实现 可打印：
  段落 输出 返回 串：
    返回 "doc"
设 文 为 新建 文档()
打印(文.输出())
''')

    def test_class_inheritance(self):
        _gen('''类 动物:
  属性 名称。
  构造(名):
    己名称 为 名
  段落 叫():
    返回 己名称
类 猫 继承 动物:
  段落 叫():
    返回 "喵"
设 小猫 为 新建 猫("咪")
打印(小猫.叫())
''')

    def test_embed_c_block(self):
        _gen('''引 C:
int add(int a, int b) { return a + b; }
结束引
''')


# =============================================================================
# C3-10：更多表达式/语句/导入/导出 未覆盖分支补测
# =============================================================================

class TestCodegenExprCoverage2:
    """方法调用 / 位运算 / 链式比较 / 字符串字面量 / 解构 覆盖"""

    def test_method_call_and_attr(self):
        _gen('''类 计数器:
  属性 值。
  构造():
    己值 为 0
  段落 加(甲):
    己值 为 己值 + 甲
设 c 为 新建 计数器()
c.加(5)
打印(c.值)
''')

    def test_bitwise_operators(self):
        _gen('''设 甲 为 5 位与 3
设 乙 为 5 位或 2
设 丙 为 5 异或 1
设 丁 为 1 左移 3
设 戊 为 8 右移 1
''')

    def test_chained_comparison(self):
        _gen('''设 甲 为 5
设 乙 为 甲 大于 1 且 甲 小于 10
''')

    def test_string_literals(self):
        _gen('''设 甲 为 "hello"
设 乙 为 'world'
设 丙 为 "a" + "b"
设 丁 为 甲[0]
设 戊 为 文本长度(甲)
''')

    def test_destructuring(self):
        _gen('''设 (甲, 乙) 为 [10, 20]
设 (丙, 丁, 戊) 为 [1, 2, 3]
打印 甲
''')


class TestCodegenStmtCoverage2:
    """导入/导出 语句覆盖"""

    def test_import_from(self):
        _gen('''从 数学 导入 平方
段 主():
  打印(平方(5))
主()
''')

    def test_export_stmt(self):
        _gen('''导出 甲
设 甲 为 1
''')

    def test_import_aliased(self):
        _gen('''引 数学 为 数
段 主():
  打印(数.平方(5))
主()
''')


# =============================================================================
# C3-11：code_generator 嵌入块/表达式 边界分支补测
# =============================================================================

class TestCodegenEmbedBoundaryCoverage:
    """SQL 查询变体 / 数学矩阵 / 表达式边界 覆盖"""

    def test_sql_default_label(self):
        _gen('''引 SQL:
SELECT * FROM 学生
结束引
''')

    def test_sql_variants(self):
        _gen('''引 SQL 库:
PRAGMA table_info(学生)
WITH x AS (SELECT 1) SELECT * FROM x
EXPLAIN SELECT 1
SHOW TABLES
结束引
''')

    def test_math_matrix(self):
        _gen('''引 公式 矩阵:
矩阵乘 [[1,2],[3,4]] * [[5,6],[7,8]]
结束引
''')

    def test_none_and_empty(self):
        _gen('''设 甲 为 无
设 乙 为 空
''')

    def test_nullable_type(self):
        _gen('''设 甲: 可空 整数 为 无
''')

    def test_pass_stmt(self):
        _gen('''段落 空():
  过
''')

    def test_runtime_type_check(self):
        _gen('''检查 甲 大于 0
''')

    def test_bytes_literal(self):
        _gen('''设 甲 为 b"hello"
''')


# =============================================================================
# C3-12：code_generator 方法/导入/类/类型/段落 分支补测
# =============================================================================

class TestCodegenMethodImportCoverage:
    """方法参数/递归 / 导入形式 / 类实现 / 类型标注 / 段落变体 覆盖"""

    def test_method_params_and_static(self):
        _gen('''类 计算器:
  段落 加(甲: 数, 乙: 数 = 1) -> 数:
    返回 甲 + 乙
  静态 段落 制造() -> 计算器:
    返回 新建 计算器()
''')

    def test_method_recursion(self):
        _gen('''类 阶乘:
  段落 计算(甲: 数) -> 数:
    如果 甲 小于等于 1:
      返回 1
    否则:
      返回 甲 * 己.计算(甲 - 1)
''')

    def test_import_forms(self):
        _gen('''引 数学
引 文件 为 f
从 数学 导入 平方, 开方
段 主():
  打印(平方(4))
  打印(f.读取全部("a.txt"))
主()
''')

    def test_class_interface_impl(self):
        _gen('''接口 形状:
  段落 面积 返回 数。
类 矩形 实现 形状:
  属性 宽。
  属性 高。
  构造(w, h):
    己宽 为 w
    己高 为 h
  段落 面积 返回 数:
    返回 己宽 * 己高
设 r 为 新建 矩形(2, 3)
打印(r.面积())
''')

    def test_type_annotations(self):
        _gen('''段 标注(甲: 整数, 乙: 小数, 丙: 串, 丁: 布尔, 戊: 列表) -> 字典:
  返回 {"甲": 甲}
''')

    def test_paragraph_variants(self):
        _gen('''《问候》段(名: 串) -> 串:
  返回 "你好，" + 名
《默认》段():
  返回 问候("世界")
''')

    def test_async_method(self):
        _gen('''异步 段落 取数据() -> 串:
  返回 "data"
''')

    def test_lambda_multi_param(self):
        _gen('''设 双参 为 (甲, 乙, 丙) -> 甲 + 乙 + 丙
''')


# =============================================================================
# C3-13：code_generator 嵌入块 Go/数学积分化简/SQL 注释 边界补测
# =============================================================================

class TestCodegenEmbedExtendedCoverage:
    """Go 嵌入块 / 数学积分/化简 / SQL 注释 / 正则使用 覆盖"""

    def test_go_block(self):
        _gen('''引 Go:
//export 加法
func 加法(a, b int) int { return a + b }
结束引
''')

    def test_math_integral_arrow(self):
        _gen('''引 公式 定积分:
∫(0→1) x^2 dx
结束引
''')

    def test_math_simplify(self):
        _gen('''引 公式 化简:
化简 x^2 + 2x + 1
结束引
''')

    def test_sql_with_comments(self):
        _gen('''引 SQL 库:
-- 建表注释
CREATE TABLE t (a INT)
-- 查询注释
SELECT * FROM t
结束引
''')

    def test_regex_usage(self):
        _gen('''引 模式 邮箱:
(?P<user>[a-z]+)@(?P<domain>[a-z]+\\.com)
结束引
设 m 为 邮箱.匹配("a@b.com")
''')


# =============================================================================
# C3-14：code_generator 推迟/断言/异步运行 语句补测
# =============================================================================

class TestCodegenDeferAssertCoverage:
    """推迟 / 断言 / 异步运行 语句覆盖"""

    def test_defer_stmt(self):
        _gen('''段 主():
  推迟 打印("cleanup")
  打印("body")
主()
''')

    def test_assert_stmt(self):
        _gen('''段 主():
  断言 甲 大于 0, "甲 必须为正"
主()
''')

    def test_async_run(self):
        _gen('''异步 段落 取数据():
  返回 "data"
段 主():
  异步 运行 取数据()
主()
''')

    def test_pipeline_operator(self):
        _gen('''设 数据 为 [1, 2, 3]
设 结果 为 数据 管道 排序
''')


# =============================================================================
# 覆盖率补测：导入语句变体（code_generator._generate_import_stmt）
# =============================================================================

class TestCodegenImportVariantCoverage:
    """导入语句各变体：语言前缀 / 别名 / 多模块 / 从导入 / 自绑定"""

    def test_python_import_plain(self):
        _gen('导入 Python: os。')

    def test_python_import_alias(self):
        _gen('导入 Python: os 为 系统。')

    def test_python_import_multi(self):
        _gen('导入 Python: os, sys。')

    def test_python_from_plain(self):
        _gen('导入 Python: 从 数学 导入 平方根。')

    def test_python_from_alias(self):
        _gen('导入 Python: 从 数学 导入 平方根 为 开方。')

    def test_c_import_plain(self):
        _gen('导入 C: libm。')

    def test_c_import_alias(self):
        _gen('导入 C: libm 为 数学库。')

    def test_c_from_plain(self):
        _gen('导入 C: 从 libm 导入 sqrt。')

    def test_c_from_alias(self):
        _gen('导入 C: 从 libm 导入 sqrt 为 开方。')

    def test_c_import_multi(self):
        _gen('导入 C: libm, libc。')

    def test_light_import_alias(self):
        _gen('导入 数学 为 数。')

    def test_light_from_alias(self):
        _gen('从 数学 导入 平方根 为 开方。')

    def test_light_import_multi(self):
        _gen('导入 数学, 字符串处理。')

    def test_light_import_xu(self):
        _gen('导入 数学 出 平方根, 幂。')

    def test_light_import_zi(self):
        _gen('导入 数学 自 数学。')

    def test_light_from_inverted(self):
        _gen('导入 平方根 从 数学。')

    def test_light_import_httpclient(self):
        _gen('导入 HTTP客户端。')

    def test_light_import_std_fs(self):
        _gen('导入 标准文件系统。')


# =============================================================================
# 覆盖率补测：嵌入块 C / Go / Python-带标签（code_generator._generate_embed_block）
# =============================================================================

class TestCodegenEmbedCGoCoverage:
    """引 C: / 引 Go: / 引 Python 带标签 嵌入块生成（只生成不执行，无需工具链）"""

    def test_embed_c_block(self):
        _gen('''引 C:
int 加法(int a, int b) { return a + b; }
结束引
''')

    def test_embed_go_block(self):
        _gen('''引 Go:
package main
结束引
''')

    def test_embed_python_label(self):
        _gen('''引 Python 自定义:
x = 1
结束引
''')

    def test_embed_moonbit_block(self):
        _gen('''引 MoonBit:
fn main() { print("hi") }
结束引
''')

    def test_embed_sql_label(self):
        _gen('''引 SQL 库甲:
SELECT 1;
结束引
''')

    def test_embed_regex_label(self):
        _gen('''引 正则 名字:
abc
结束引
''')

    def test_embed_formula_label(self):
        _gen('''引 公式 表达式:
x**2
结束引
''')

    def test_embed_pattern_label(self):
        _gen('''引 模式 匹配器:
abc
结束引
''')


# =============================================================================
# 覆盖率补测：语句 / 表达式边界（code_generator 未覆盖段）
# =============================================================================

class TestCodegenStmtEdgeCoverage2:
    """导出 / 解构 / with / 索引赋值 / 抛 / 延迟 / C 风格 for / 等待 / 范围 / 推导式"""

    def test_export_stmt(self):
        _gen('导出 甲, 乙。')

    def test_destructure_assign(self):
        _gen('设 甲, 乙 为 解构 [1, 2]。')

    def test_with_stmt(self):
        _gen('''使用 资源 作为 句柄：
  打印 句柄。
''')

    def test_with_close_stmt(self):
        _gen('''使用后关闭 资源 作为 句柄：
  打印 句柄。
''')

    def test_indexed_assign(self):
        _gen('''设 表 为 [1, 2, 3]。
表[0] 为 5。
''')

    def test_throw_stmt(self):
        _gen('''段 主():
  抛 错误("失败")
主()
''')

    def test_c_for_stmt(self):
        _gen('''循环(令 甲 = 0; 甲 < 10; 甲 = 甲 + 2) {
  打印 甲。
}
''')

    def test_await_call(self):
        _gen('''异步 段落 取数据():
  返回 "d"

类 工人:
  异步 段落 执行():
    设 甲 为 等待 取数据()
    返回 甲
''')

    def test_range_expr(self):
        _gen('设 甲 为 范围 0 到 5。')

    def test_list_comp(self):
        _gen('设 甲 为 [x 之 x 在 范围 0 到 5]。')

    def test_dict_comp(self):
        _gen('设 甲 为 {x 之 x 在 范围 0 到 5}。')


# =============================================================================
# 覆盖率补测：类 / 方法 / 控制流 / 表达式 变体
# =============================================================================

class TestCodegenClassMethodEdgeCoverage:
    """类定义与方法（初始化 / 静态 / 继承 / 异步 / 属性）"""

    def test_class_init(self):
        _gen('''类 点：
  段 初始化(甲, 乙)：
    己.甲 为 甲
    己.乙 为 乙
''')

    def test_class_static_method(self):
        _gen('''类 工具：
  静态 段 加(甲, 乙)：
    返回 甲 加 乙
''')

    def test_class_inheritance(self):
        _gen('''类 子 继承 父：
  段 方法()：
    返回 1
''')

    def test_class_async_method(self):
        _gen('''类 工：
  异步 段 执行()：
    返回 1
''')

    def test_class_property(self):
        _gen('''类 工：
  段 值()：
    返回 1
''')


class TestCodegenControlFlowEdgeCoverage:
    """控制流变体（elif / while / foreach / try-finally / try-catch）"""

    def test_if_elif_else(self):
        _gen('''设 甲 为 1。
如果 甲 等于 1：
  打印 1。
否则如果 甲 等于 2：
  打印 2。
否则：
  打印 3。
''')

    def test_while_loop(self):
        _gen('''设 甲 为 0。
当 甲 小于 3：
  甲 为 甲 加 1。
''')

    def test_foreach_loop(self):
        _gen('''遍历 甲 于 [1, 2, 3]：
  打印 甲。
''')

    def test_try_finally(self):
        _gen('''尝试：
  打印 1。
最终：
  打印 2。
''')

    def test_try_catch(self):
        _gen('''尝试：
  打印 1。
捕获 异常：
  打印 2。
''')


class TestCodegenExprEdgeCoverage3:
    """表达式变体（三元 / f-string / 切片 / 属性 / lambda / 解包 / 字面量）"""

    def test_ternary(self):
        _gen('设 甲 为 如果 真 那么 1 否则 2。')

    def test_fstring(self):
        _gen('设 甲 为 "值{1}"。')

    def test_slice(self):
        _gen('''设 甲 为 [1, 2, 3]。
设 乙 为 甲[0:2]。
''')

    def test_attribute_access(self):
        _gen('''设 甲 为 {名称: 1}。
打印 甲.名称。
''')

    def test_lambda(self):
        _gen('设 函数 为 (x) -> x 加 1。')

    def test_unpack(self):
        _gen('设 甲, 乙 为 [1, 2]。')

    def test_none_literal(self):
        _gen('设 甲 为 无。')

    def test_bool_literal(self):
        _gen('设 甲 为 真。')

    def test_float_literal(self):
        _gen('设 甲 为 3.14。')


class TestCodegenMiscEdgeCoverage:
    """输出拼接 / 泛型 / 入口调用 / 并行 / 解构 / 类型标注 / 类型别名"""

    def test_output_concat(self):
        _gen('''设 甲 为 "a"。
设 乙 为 "b"。
打印 甲 加 乙。
''')

    def test_output_concat_with_literal(self):
        _gen('打印 "前缀" 加 1。')

    def test_generic_class(self):
        _gen('''类 栈[T]：
  段 推(值)：
    返回 值
''')

    def test_generic_paragraph(self):
        _gen('''段落 首个[T] 接收 表：
  返回 表[0]
''')

    def test_entry_invoked(self):
        _gen('''段落 主()：
  打印 1
主()
''')

    def test_entry_not_invoked(self):
        _gen('''段落 主()：
  打印 1
''')

    def test_parallel_block(self):
        _gen('''并行：
  甲 为 1
  乙 为 2
''')

    def test_destructure_bracket(self):
        _gen('设 [甲, 乙] 为 [1, 2]。')

    def test_destructure_multi(self):
        _gen('设 甲, 乙, 丙 为 [1, 2, 3]。')

    def test_method_self_param(self):
        _gen('''类 工：
  段 执行(自)：
    返回 自
''')

    def test_type_annotation(self):
        _gen('设 甲: 整数 为 1。')

    def test_type_alias(self):
        _gen('类型 序号 为 整数。')

    def test_string_method(self):
        _gen('''设 甲 为 "abc"。
打印 甲.上()。
''')


class TestCodegenOperatorCoverage:
    """运算符 / 字面量 / 方法调用变体"""

    def test_comparison_ops(self):
        _gen('''设 甲 为 1 小于 2。
设 乙 为 1 大于等于 1。
设 丙 为 1 不等于 2。
''')

    def test_logic_ops(self):
        _gen('''设 甲 为 真 且 假。
设 乙 为 真 或 假。
设 丙 为 非 真。
''')

    def test_str_concat(self):
        _gen('设 甲 为 "a" 加 "b"。')

    def test_tuple_literal(self):
        _gen('设 甲 为 (1, 2, 3)。')

    def test_set_literal(self):
        _gen('设 甲 为 集合(1, 2, 3)。')

    def test_nested_list(self):
        _gen('设 甲 为 [[1, 2], [3, 4]]。')

    def test_dict_method(self):
        _gen('''设 甲 为 {a: 1}。
打印 甲.取值("a")。
''')

    def test_list_method(self):
        _gen('''设 甲 为 [1, 2]。
甲.追加(3)。
''')

    def test_string_split(self):
        _gen('''设 甲 为 "a,b"。
打印 甲.分割(",")。
''')

    def test_unary_minus(self):
        _gen('设 甲 为 负 1。')

    def test_not_op(self):
        _gen('设 甲 为 非 真。')

    def test_chained_call(self):
        _gen('''设 甲 为 "abc"。
打印 甲.上().下()。
''')

    def test_nested_call(self):
        _gen('打印(长度([1, 2, 3]))。')

    def test_negative_index(self):
        _gen('''设 甲 为 [1, 2, 3]。
打印 甲[负 1]。
''')


class TestCodegenComprehensionMultiCoverage:
    """多重 generator 推导式（列表 / 集合 / 字典）"""

    def test_list_comp_multi(self):
        _gen('设 甲 为 [x 加 y 之 x 在 [1, 2] 之 y 在 [3, 4]]。')

    def test_set_comp_multi(self):
        _gen('设 甲 为 {x 加 y 之 x 在 [1, 2] 之 y 在 [3, 4]}。')

    def test_dict_comp_multi(self):
        _gen('设 甲 为 {x: y 之 x 在 [1] 之 y 在 [2]}。')


class TestCodegenEntryInvocationCoverage:
    """入口段落自动调用判定（generate(is_main=True)）"""

    def _gen_main(self, src):
        module = LightParser().parse(src)
        py = PythonCodeGenerator().generate(module, is_main=True)
        assert isinstance(py, str) and len(py) > 0, src
        return py

    def test_main_entry_invoked(self):
        self._gen_main('段落 主()：\n  打印 1\n')

    def test_main_entry_already_invoked(self):
        self._gen_main('段落 主()：\n  打印 1\n主()\n')

    def test_main_entry_with_arity(self):
        self._gen_main('段落 主(甲)：\n  打印 甲\n')

    def test_main_entry_async(self):
        self._gen_main('异步 段落 主()：\n  打印 1\n')







