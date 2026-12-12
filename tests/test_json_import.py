import sys
import os

# 不在导入期 os.chdir：那会改掉同进程里其他测试的相对路径假设（T-0786）。
项目根 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(项目根, 'src'))

# 测试: 显式从《JSON》导入
source = """从《JSON》导入《解析JSON》，《序列化JSON》。

段落 主():
    设 数据 为 解析JSON("{\"name\": \"光明\"}")。
    打印输出(序列化JSON(数据))。
结束。
"""


def main():
    """脚本式跑这一条用例（导入本模块不执行）。"""
    import subprocess

    from light_parser_v3 import LightParser
    from code_generator import PythonCodeGenerator

    print("=== 测试: 显式导入 JSON ===")
    parser = LightParser()
    gen = PythonCodeGenerator()
    try:
        ast = parser.parse(source)
        code = gen.generate(ast)
        # 打印生成的代码（最后部分）
        print("生成的Python代码（最后20行）:")
        for line in code.split('\n')[-20:]:
            print(f"  {line}")
        code_to_run = code + "\n\n主()\n"
        result = subprocess.run(
            [sys.executable, '-c', code_to_run],
            capture_output=True, text=True, timeout=10, cwd=项目根,
        )
        if result.stdout:
            print("STDOUT:", result.stdout.strip())
        if result.stderr:
            print("STDERR:", result.stderr.strip())
    except Exception as e:
        print(f"错误: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()
