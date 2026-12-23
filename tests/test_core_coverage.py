# -*- coding: utf-8 -*-
"""
光明核心模块覆盖率补充测试

覆盖 parser_stmt / parser_expr / type_inferencer / code_generator 中
未被现有测试触达的语法分支，用于提升核心语言链路模块覆盖率（3.4.1）。

策略：对每个语法片段执行 词法→解析→适配→类型推断→代码生成 全链路，
断言流程不抛异常且生成代码非空。
"""

import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from compiler import LightCompiler
from code_generator_unified import UnifiedCodeGenerator


def _compile_ok(source: str) -> str:
    """编译光明源码，返回生成的 Python 代码；流程异常则抛出"""
    compiler = LightCompiler()
    result = compiler.compile(source)
    assert result.get('ast') is not None, f"AST 生成失败: {source}\n{result.get('errors')}"
    codegen = UnifiedCodeGenerator()
    code = codegen.generate(result['ast'])
    assert isinstance(code, str) and len(code) > 0, f"代码生成失败: {source}"
    return code


# ---------------------------------------------------------------------------
# FFI 声明（解析 + 生成，不执行）
# ---------------------------------------------------------------------------

class TestFFICoverage:
    """FFI 各类声明编译覆盖"""

    def test_ffi_function_decl(self):
        _compile_ok('外部 函数 加法 接收 甲: 整数, 乙: 整数 返回 整数 在 libc。')

    def test_ffi_struct_def(self):
        _compile_ok('外部 结构体 点 { 甲: 整数, 乙: 整数 }。')

    def test_ffi_enum_def(self):
        _compile_ok('外部 枚举 颜色 { 红 = 1, 蓝 = 2 }。')

    def test_ffi_callback_def(self):
        _compile_ok('外部 回调 比较器 接收 甲, 乙 返回 整数。')

    def test_ffi_union_def(self):
        _compile_ok('外部 联合体 数据 { 甲: 整数, 乙: 小数 }。')

    def test_ffi_typedef_def(self):
        _compile_ok('外部 类型别名 长度 为 整数。')

    def test_ffi_bitfield_def(self):
        _compile_ok('外部 位域 标志 { 位一: 整数 }。')

    def test_ffi_varargs_decl(self):
        _compile_ok('外部 变长参数 函数 打印格式 接收 格式: 串 返回 整数 在 libc。')

    def test_ffi_debug_config(self):
        _compile_ok('外部 调试 级别 3。')

    def test_ffi_load_library(self):
        _compile_ok('加载库 "libm" 为 库。')

    def test_ffi_funcptr_def(self):
        _compile_ok('外部 函数指针 比较器 接收 甲 返回 整数。')

    def test_ffi_preprocessor_macro(self):
        _compile_ok('外部 宏 PI 为 3.14。')

    def test_ffi_struct_usage(self):
        _compile_ok('''外部 结构体 点 { 甲: 整数, 乙: 整数 }。
设 p 为 新建 点(1, 2)。
打印(p.甲)
''')


# ---------------------------------------------------------------------------
# 接口 / 类实现
# ---------------------------------------------------------------------------

class TestInterfaceCoverage:
    """接口定义与类实现编译覆盖"""

    def test_interface_definition(self):
        _compile_ok('接口 可打印：\n  段落 输出 返回 串。')

    def test_interface_inheritance(self):
        _compile_ok('接口 可保存 继承 可打印：\n  段落 保存(路径)。')

    def test_class_implements_interface(self):
        _compile_ok('''接口 可打印：
  段落 输出 返回 串。
类 文档 实现 可打印：
  段落 输出 返回 串：
    返回 "doc"
''')


# ---------------------------------------------------------------------------
# 控制流 / 语句
# ---------------------------------------------------------------------------

class TestStmtCoverage:
    """match / with / 装饰器 / 异步 / 嵌入 / 异常 语句编译覆盖"""

    def test_match_stmt(self):
        _compile_ok('''段落 评级(分数)：
  匹配 分数：
    情况 100：
      返回 "满分"
    情况 _：
      返回 "其他"
''' + '设 结果 为 评级(85)\n')

    def test_match_string_pattern(self):
        _compile_ok('''段落 判断(颜色)：
  匹配 颜色：
    情况 "红"：
      返回 1
    情况 _：
      返回 0
''' + '设 结果 为 判断("红")\n')

    def test_with_stmt(self):
        _compile_ok('''使用 文件 为 打开("a.txt")：
  打印(文件)
''')

    def test_decorator(self):
        _compile_ok('@抽象\n段落 方法：\n  返回 1\n')

    def test_async_paragraph(self):
        _compile_ok('''异步 段落 获取数据：
  返回 42
''')

    def test_embed_block(self):
        _compile_ok('''嵌入 Python:
  x = 1
结束嵌入
''')

    def test_try_catch(self):
        _compile_ok('''尝试：
  抛出 错误("x")
捕获 错误 为 e：
  打印(e)
''')

    def test_throw_from(self):
        _compile_ok('''段落 测试：
  抛出 错误() from 原因。
''')

    def test_foreach_range(self):
        _compile_ok('''遍历 i 在 1 到 10：
  打印(i)
''')

    def test_foreach_dict(self):
        _compile_ok('''设 表 为 {"甲": 1, "乙": 2}
遍历 键, 值 之 表：
  打印(键, 值)
''')

    def test_foreach_tuple_unpack(self):
        _compile_ok('''遍历 i, c 于 枚举([1, 2, 3])：
  打印(i, c)
''')

    def test_while_stmt(self):
        _compile_ok('''设 计数 为 0。
当 计数 小于 10：
  计数 为 计数 加 1
''')

    def test_slice_with_step(self):
        _compile_ok('''设 列表 为 [1, 2, 3, 4, 5]。
设 段 为 列表[1:4:2]。
''')

    def test_generic_decl(self):
        _compile_ok('设 表 为 字典<字符串, 列表<整数>> = {}。')

    def test_compound_assign(self):
        _compile_ok('''设 计数 为 0。
计数 为 计数 加 1。
''')

    def test_indexed_compound_assign(self):
        _compile_ok('''设 列表 为 [1, 2, 3]。
列表[0] 为 列表[0] 加 1。
''')

    def test_member_assign(self):
        _compile_ok('''类 盒子：
  属性 值。
  构造(初值)：
    己值 为 初值
设 盒子1 为 新建 盒子(1)
盒子1.值 为 5
''')

    def test_destructure_tuple(self):
        _compile_ok('''设 点 为 (1, 2)。
设（甲，乙）为 点。
''')

    def test_destructure_list(self):
        _compile_ok('''设 列表 为 [1, 2, 3]。
设 [首, 余] 为 列表。
''')


# ---------------------------------------------------------------------------
# 表达式
# ---------------------------------------------------------------------------

class TestExprCoverage:
    """lambda / 三元 / 解包 / 切片 / 推导 / 管道 表达式编译覆盖"""

    def test_lambda(self):
        _compile_ok('设 平方 为 接收 甲：返回 甲 乘 甲。')

    def test_conditional_expr(self):
        _compile_ok('设 结果 为 如果 甲 那么 1 否则 2。')

    def test_unwrap_expr(self):
        _compile_ok('设 值 为 5!。')

    def test_slice(self):
        _compile_ok('''设 列表 为 [1, 2, 3, 4, 5]。
设 前段 为 列表[1:3]。
''')

    def test_range_expr(self):
        _compile_ok('设 序列 为 范围(1, 10)。')

    def test_pipeline(self):
        _compile_ok('''段落 处理(数据)：
  返回 数据 加 1
设 结果 为 数据 -> 处理。
''')

    def test_dict_comprehension(self):
        _compile_ok('设 表 为 {甲: 甲乘甲 遍历 甲 之 [1,2,3]}。')

    def test_set_comprehension(self):
        _compile_ok('设 集 为 {甲 遍历 甲 之 [1,2,2,3]}。')

    def test_string_interpolation(self):
        _compile_ok('''设 名字 为 "世界"。
打印 "你好，{名字}"。
''')

    def test_tuple_literal(self):
        _compile_ok('设 点 为 (1, 2)。')


# ---------------------------------------------------------------------------
# 类型检查器（显式启用分级检查）
# ---------------------------------------------------------------------------

class TestTypeCheckerCoverage:
    """类型检查器文件指令 / 严格段落检查覆盖"""

    @staticmethod
    def _check(source, level='表达式'):
        from type_checker import TypeCheckerConfig, GradedTypeChecker, TypeCheckLevel
        from type_inferencer import TypeInferencer
        c = LightCompiler()
        module = c.parse_raw(source)
        module = c.adapt(module)
        inf = TypeInferencer()
        inf.infer(module)
        level_map = {'签名': 1, '变量': 2, '表达式': 3}
        checker = GradedTypeChecker(TypeCheckerConfig(
            check_level=TypeCheckLevel(level_map.get(level, 3))))
        results = checker.check(module, inf)
        return results

    def test_signature_level_check(self):
        """签名级别：段落参数与返回类型检查"""
        src = ('段落 加法(a: 整数, b: 整数) 返回 整数：\n'
               '  返回 a 加 b\n')
        results = self._check(src, '签名')
        assert results is not None

    def test_expression_level_check(self):
        """表达式级别检查"""
        src = ('段落 双倍(n: 整数)：\n'
               '  返回 n 乘 2\n')
        results = self._check(src, '表达式')
        assert results is not None

    def test_strict_segment(self):
        """严格 修饰段落：强制表达式级检查"""
        src = ('严格 段落 处理(数据: 整数)：\n'
               '  返回 数据 加 1\n')
        results = self._check(src, '签名')
        assert results is not None

    def test_file_directive(self):
        """文件级指令：类型检查级别 签名 / 类型模式 严格"""
        src = ('# 类型检查级别: 签名\n'
               '# 类型模式: 严格\n'
               '段落 处理(数据: 整数) 返回 整数：\n'
               '  返回 数据 加 1\n')
        from type_checker import TypeCheckerConfig, GradedTypeChecker
        c = LightCompiler()
        module = c.parse_raw(src)
        module = c.adapt(module)
        from type_inferencer import TypeInferencer
        inf = TypeInferencer()
        inf.infer(module)
        config = TypeCheckerConfig()
        config = config.apply_file_directives(src)
        checker = GradedTypeChecker(config)
        results = checker.check(module, inf)
        assert results is not None


# ---------------------------------------------------------------------------
# 高密度语法覆盖（赋值形式 / 类完整用法 / 运算符）
# ---------------------------------------------------------------------------

class TestDenseCoverage:
    """多种赋值形式与运算符的编译覆盖"""

    def test_assignment_forms(self):
        _compile_ok('''设 甲 为 1
甲 为 甲 加 1
甲 为 甲 减 1
甲 为 甲 乘 2
甲 为 甲 除 2
甲 为 甲 模 2
设 丙 为 甲 且 真
设 丁 为 甲 或 假
设 戊 为 非 甲
''')

    def test_class_full_usage(self):
        _compile_ok('''类 动物：
  静态 属性 种类 等于 "动物"
  属性 名称。
  构造(名字)：
    己名称 为 名字
  段落 叫声：
    返回 "..."
类 狗 继承 动物：
  段落 叫声：
    返回 "汪汪"
设 狗子 为 新建 狗("旺财")
打印(动物.种类)
打印(狗子.名称)
打印(狗子.叫声())
''')

    def test_arithmetic_operators(self):
        _compile_ok('''设 甲 为 10
设 乙 为 甲 加 5
设 丙 为 甲 减 5
设 丁 为 甲 乘 5
设 戊 为 甲 除 5
设 己 为 甲 模 3
设 庚 为 甲 整除 2
''')

    def test_comparison_operators(self):
        _compile_ok('''设 甲 为 10
设 乙 为 20
设 子 为 甲 大于 乙
设 丑 为 甲 小于 乙
设 寅 为 甲 等于 乙
设 卯 为 甲 不等于 乙
设 辰 为 甲 大于等于 乙
设 巳 为 甲 小于等于 乙
''')

    def test_logic_operators(self):
        _compile_ok('''设 甲 为 真
设 乙 为 假
设 丙 为 甲 且 乙
设 丁 为 甲 或 乙
设 戊 为 非 甲
''')

    def test_index_and_member(self):
        _compile_ok('''类 计数器：
  属性 当前。
  构造(初值)：
    己当前 为 初值
  段落 增加：
    己当前 为 己当前 加 1
设 计数 为 新建 计数器(0)
计数.增加()
设 列表 为 [1, 2, 3]
打印(列表[0])
设 表 为 {"键": 值}
打印(表["键"])
''')

    def test_nested_control_flow(self):
        _compile_ok('''设 总分 为 0
遍历 i 在 1 到 5：
  如果 i 模 2 等于 0：
    总分 为 总分 加 i
  否则：
    总分 为 总分 加 1
打印(总分)
''')

    def test_string_and_list_ops(self):
        _compile_ok('''设 文本 为 "你好，世界"
设 长度 为 文本长度(文本)
设 列表 为 [3, 1, 2]
列表 为 列表排序(列表)
设 拼接 为 "a" 加 "b"
打印(长度, 拼接)
''')


# ---------------------------------------------------------------------------
# 嵌入块 / 匹配 / 上下文 / 导入 / f-string / 类与段 覆盖率补测
# 目标：触达 code_generator._generate_embed_block / _generate_match_pattern /
#       _generate_with_stmt / _generate_import_stmt / _generate_class_definition
#       与 lexer._tokenize_fstring / _tokenize_embed_block 的未覆盖分支。
# ---------------------------------------------------------------------------

class TestEmbedBlockCoverage:
    """L3/L4 嵌入块代码生成覆盖（引 Python/SQL/模式/公式）"""

    def test_embed_python_block(self):
        _compile_ok('''引 Python:
def l4_hello(name):
    return f"你好，{name}！"
结束引
打印(l4_hello("世界"))。
''')

    def test_embed_python_math_export(self):
        _compile_ok('''引 Py:
def l4_square(x):
    return x * x
def l4_cube(x):
    return x * x * x
结束引
打印(l4_square(5))。
''')

    def test_embed_sql_block(self):
        _compile_ok('''引 SQL 成绩:
CREATE TABLE 学生 (姓名 TEXT, 分数 INTEGER)
SELECT 姓名, 分数 FROM 学生 WHERE 分数 > 60
INSERT INTO 学生 VALUES ('甲', 90)
结束引
''')

    def test_embed_regex_block(self):
        _compile_ok('''引 模式 邮箱:
(?P<user>[a-z]+)@(?P<domain>[a-z]+\\.com)
结束引
''')

    def test_embed_regex_no_named(self):
        _compile_ok('''引 正则 数字:
\\d+
结束引
''')

    def test_embed_math_block(self):
        _compile_ok('''引 公式 解方程:
解 2x^2+5x-3=0
d/dx (x^2 + 3x)
积分 f(x) 从 0 到 1
结束引
''')

    def test_embed_other_language_comment(self):
        _compile_ok('''引 未知语言:
这是自定义嵌入内容
结束引
''')


class TestMatchWithImportCoverage:
    """匹配 / 上下文管理 / 导入 / f-string 覆盖"""

    def test_match_basic_cases(self):
        _compile_ok('''匹配 值:
  情况 1:
    打印("一")
  情况 2:
    打印("二")
  其他:
    打印("其他")
''')

    def test_match_tuple_pattern(self):
        _compile_ok('''匹配 坐标:
  情况 (0, 0):
    打印("原点")
  情况 _:
    打印("其他")
''')

    def test_with_stmt(self):
        _compile_ok('''使用 打开文件("a.txt"):
  读取全部()
结束
''')

    def test_import_math(self):
        _compile_ok('''引 数学
段 主():
  打印(数学.平方(5))
主()
''')

    def test_fstring_interpolation(self):
        _compile_ok('''设 名 为 "世界"
设 问候 为 f"你好，{名}！"
打印(问候)
''')


class TestClassMethodCoverage:
    """类定义 / 方法 / 段调用 / 项目编译 覆盖"""

    def test_class_full_usage(self):
        _compile_ok('''类 动物:
  属性 名称。
  构造(名):
    己名称 为 名
  段落 叫():
    返回 己名称
设 猫 为 新建 动物("喵")
打印(猫.叫())
''')

    def test_function_call_and_paragraph(self):
        _compile_ok('''《计算》段(甲: 数, 乙: 数) -> 数：
  返回 甲 加 乙
结束
段 主():
  设 结果 为 计算(1, 2)
  打印(结果)
主()
''')


class TestLightParserV3SelfTest:
    """执行 light_parser_v3 的 __main__ 自测块，覆盖其未触达分支"""

    def test_run_light_parser_v3_self_test(self):
        import runpy
        import os
        import sys
        path = os.path.join(os.path.dirname(__file__), '..', 'src', 'light_parser_v3.py')
        # 以 __main__ 身份执行，触发文件尾部的自测块
        runpy.run_path(os.path.abspath(path), run_name='__main__')


class TestCompilerCacheCoverage:
    """CompilerCache 缓存管理（三级缓存 + LRU 淘汰 + 失效）"""

    def test_content_hash(self):
        from compiler import CompilerCache
        h = CompilerCache.content_hash('abc')
        assert len(h) == 64
        assert h == CompilerCache.content_hash('abc')

    def test_file_hash(self, tmp_path):
        from compiler import CompilerCache
        p = tmp_path / 'a.light'
        p.write_text('abc', encoding='utf-8')
        assert len(CompilerCache.file_hash(str(p))) == 64

    def test_token_cache_miss_hit(self):
        from compiler import CompilerCache
        c = CompilerCache()
        assert c.get_token_cache('k') is None
        c.set_token_cache('k', ['t'])
        assert c.get_token_cache('k') == ['t']

    def test_ast_cache_miss_hit(self):
        from compiler import CompilerCache
        c = CompilerCache()
        assert c.get_ast_cache('k') is None
        c.set_ast_cache('k', 'ast')
        assert c.get_ast_cache('k') == 'ast'

    def test_codegen_cache_miss_hit(self):
        from compiler import CompilerCache
        c = CompilerCache()
        assert c.get_codegen_cache('k') is None
        c.set_codegen_cache('k', 'code')
        assert c.get_codegen_cache('k') == 'code'

    def test_clear_and_stats(self):
        from compiler import CompilerCache
        c = CompilerCache()
        c.set_token_cache('k', ['t'])
        c.set_ast_cache('k', 'a')
        c.set_codegen_cache('k', 'c')
        stats = c.get_stats()
        assert stats['token_cache_size'] == 1
        assert stats['ast_cache_size'] == 1
        assert stats['codegen_cache_size'] == 1
        assert 0.0 <= stats['hit_rate'] <= 1.0
        c.clear()
        assert c.get_stats()['token_cache_size'] == 0
        assert c.get_stats()['ast_cache_size'] == 0
        c.set_codegen_cache('k2', 'c2')
        c.clear_codegen()
        assert c.get_stats()['codegen_cache_size'] == 0

    def test_invalidate_source(self):
        from compiler import CompilerCache
        c = CompilerCache()
        c.set_token_cache('k', ['t'])
        c.set_ast_cache('k', 'a')
        c.set_codegen_cache('k', 'c')
        c.invalidate_source('k')
        assert c.get_token_cache('k') is None
        assert c.get_ast_cache('k') is None
        assert c.get_codegen_cache('k') is None

    def test_evict_if_needed(self):
        from compiler import CompilerCache
        c = CompilerCache(max_size=4)
        for i in range(5):
            c.set_token_cache('k%d' % i, [i])
        assert c.get_stats()['evictions'] >= 1


class TestCompilerApiCoverage:
    """编译 API：compile_file / describe / CompilerQuery / parse_source / 错误收集"""

    def test_compile_file(self, tmp_path):
        from compiler import compile_file
        p = tmp_path / 'main.light'
        p.write_text('设 甲 为 1。\n打印 甲。\n', encoding='utf-8')
        result = compile_file(str(p))
        assert isinstance(result, dict)
        assert 'ast' in result

    def test_describe(self):
        from compiler import LightCompiler
        c = LightCompiler()
        r = c.compile('设 甲 为 1。\n打印 甲。\n')
        assert isinstance(c.describe(r['ast']), str)

    def test_compiler_query(self):
        from compiler import LightCompiler, CompilerQuery
        c = LightCompiler()
        c.compile('设 甲 为 1。\n')
        assert isinstance(CompilerQuery(c).has_type_errors(), bool)

    def test_parse_source(self):
        from compiler import parse_source
        assert parse_source('设 甲 为 1。\n') is not None

    def test_tokenize_source(self):
        from compiler import tokenize_source
        assert len(tokenize_source('设 甲 为 1。\n')) > 0

    def test_error_collector_and_summary(self):
        from compiler import LightCompiler
        c = LightCompiler()
        c.compile('设 甲 为 1。\n')
        assert c.get_error_collector() is not None
        assert isinstance(c.get_error_summary(), str)
        assert isinstance(c.has_errors, bool)

    @pytest.mark.timeout(120)
    def test_compile_project(self, tmp_path, monkeypatch):
        from compiler import LightCompiler
        (tmp_path / 'package.toml').write_text(
            '[package]\nname = "t"\nversion = "0.1.0"\nentry = "main.light"\n',
            encoding='utf-8')
        (tmp_path / 'main.light').write_text('设 甲 为 1。\n打印 甲。\n', encoding='utf-8')
        c = LightCompiler()
        # preload_stdlib 会解析全部标准库模块（很慢），此处只为覆盖 compile_project 主路径
        monkeypatch.setattr(c, 'preload_stdlib', lambda: None)
        r = c.compile_project(str(tmp_path))
        assert r.get('success') is True
        assert 'main' in r.get('modules', {})

    def test_generate_llvm_ir(self):
        from compiler import LightCompiler
        c = LightCompiler()
        r = c.compile('设 甲 为 1。\n打印 甲。\n')
        assert isinstance(c.generate_llvm_ir(r['ast']), str)

    def test_infer_variable_type(self):
        from compiler import LightCompiler, CompilerQuery
        c = LightCompiler()
        c.compile('设 甲 为 1。\n')
        q = CompilerQuery(c)
        assert q.infer_variable_type('甲') is not None

    def test_get_formatted_errors(self):
        from compiler import LightCompiler
        c = LightCompiler()
        c.compile('设 甲 为 1。\n')
        assert isinstance(c.get_formatted_errors('设 甲 为 1。\n'), str)


class TestAstAdapterConversionCoverage:
    """AstAdapter 节点转换覆盖：pass/break/continue/条件/管道/接口/with/字典推导/lambda/导入/导出/match/作用域/关键字参数"""

    def test_pass_stmt(self):
        _compile_ok('''段落 主()：
  跳过。
主()
''')

    def test_break_stmt(self):
        _compile_ok('''段落 主()：
  遍历 甲 于 [1]：
    跳出。
主()
''')

    def test_continue_stmt(self):
        _compile_ok('''段落 主()：
  遍历 甲 于 [1]：
    继续。
主()
''')

    def test_conditional_expression(self):
        _compile_ok('设 甲 为 如果 真 那么 1 否则 2。')

    def test_pipeline(self):
        _compile_ok('设 甲 为 [3, 1, 2] 管道 排序。')

    def test_interface_definition(self):
        _compile_ok('''接口 可打印：
  段 打印自己()：
    跳过。
''')

    def test_with_stmt(self):
        _compile_ok('''使用 资源 作为 句柄：
  打印 句柄。
''')

    def test_dict_comprehension(self):
        _compile_ok('设 甲 为 {x 之 x 在 [1, 2]}。')

    def test_lambda_expression(self):
        _compile_ok('设 函数 为 (x) -> x 加 1。')

    def test_import_stmt(self):
        _compile_ok('导入 数学。')

    def test_export_stmt(self):
        _compile_ok('导出 甲。')

    def test_match_case(self):
        _compile_ok('''匹配 1：
  情况 1：
    打印 1。
  情况 _：
    打印 2。
''')

    def test_scope_declaration(self):
        _compile_ok('''段落 主()：
  局 甲 为 1。
主()
''')

    def test_keyword_arg(self):
        _compile_ok('打印(甲 为 1)。')

