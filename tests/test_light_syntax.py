import sys
import os

# 不在导入期 os.chdir：那会改掉同进程里其他测试的相对路径假设（T-0786）。
项目根 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(项目根, 'src'))


def 测试1_当循环():
    """测试1: 基本当循环"""
    import subprocess

    from light_parser_v3 import LightParser
    from code_generator import PythonCodeGenerator

    source1 = """段落 主():
    设 计数 为 0。
    当 计数 小于 3:
        打印输出(计数)。
        设 计数 为 计数 加 1。
    结束。
结束。
"""
    print("=== 测试1: 当循环 ===")
    try:
        parser = LightParser()
        ast = parser.parse(source1)
        code = PythonCodeGenerator().generate(ast)
        print("✓ 编译成功")
        code_to_run = code + "\n\n主()\n"
        result = subprocess.run(
            [sys.executable, '-c', code_to_run],
            capture_output=True, text=True, timeout=10, cwd=项目根,
        )
        print("STDOUT:", result.stdout.strip())
        if result.stderr:
            print("STDERR:", result.stderr.strip())
    except Exception as e:
        print(f"错误: {e}")


def 测试2_条件判断():
    """测试2: 条件判断"""
    import subprocess

    from light_parser_v3 import LightParser
    from code_generator import PythonCodeGenerator

    source2 = """段落 主():
    设 名称 为 "Content-Length: 123"。
    如果 名称 等于 "Content-Length: 123" 那么:
        打印输出("完全匹配")。
    结束。
    设 前缀 为 名称的前15个字符。
    如果 前缀 等于 "Content-Length:" 那么:
        打印输出("前缀匹配")。
    结束。
结束。
"""
    print("\n=== 测试2: 条件判断 ===")
    try:
        gen2 = PythonCodeGenerator()
        ast = LightParser().parse(source2)
        code = gen2.generate(ast)
        print("✓ 编译成功")
        code_to_run = code + "\n\n主()\n"
        result = subprocess.run(
            [sys.executable, '-c', code_to_run],
            capture_output=True, text=True, timeout=10, cwd=项目根,
        )
        print("STDOUT:", result.stdout.strip())
        if result.stderr:
            print("STDERR:", result.stderr.strip())
    except Exception as e:
        print(f"错误: {e}")


def 测试3_子串提取():
    """测试3: 子串提取"""
    import subprocess

    from light_parser_v3 import LightParser
    from code_generator import PythonCodeGenerator

    source3 = """段落 主():
    设 文本 为 "Content-Length: 123"。
    设 值 为 文本的从第16个字符到最后。
    打印输出(值)。
结束。
"""
    print("\n=== 测试3: 子串提取 ===")
    try:
        gen3 = PythonCodeGenerator()
        ast = LightParser().parse(source3)
        code = gen3.generate(ast)
        # 打印生成的代码看看
        print("生成的代码（最后部分）:")
        lines = code.split('\n')
        for l in lines[-15:]:
            print(f"  {l}")
        code_to_run = code + "\n\n主()\n"
        result = subprocess.run(
            [sys.executable, '-c', code_to_run],
            capture_output=True, text=True, timeout=10, cwd=项目根,
        )
        print("STDOUT:", repr(result.stdout))
        if result.stderr:
            print("STDERR:", result.stderr.strip())
    except Exception as e:
        print(f"错误: {e}")


def main():
    """脚本式跑三条语法用例（导入本模块不执行）。"""
    测试1_当循环()
    测试2_条件判断()
    测试3_子串提取()


if __name__ == "__main__":
    main()
