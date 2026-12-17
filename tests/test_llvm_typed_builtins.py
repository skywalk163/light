"""T-0957：原生内建段落映射与模块内异常类构造回归测试。

判据一律「真编译 + 真运行产物」：用 `compile_light_typed` 编译最小 Light 程序，
执行编译产物并核对 stdout 行（不内嵌 CPython、不靠空壳返回冒充成功）。

覆盖：
  1. 查找子串(文本, 子串)：首次位置（字符偏移，未找到 -1、空串、中文 UTF-8 边界）。
  2. 最后索引(文本, 子串)：最后位置（多次出现/未找到/空串/中文边界）。
  3. 随机整数(最小, 最大值)：闭区间 [min,max]（区间边界、固定端点、多次调用）。
  4. 模块内自定义异常类（继承 Exception，构造调 父.构造）`抛 类名("消息")` →
     `尝试/捕获` 捕获并按 Python str(e) 口径得到消息；直接 `类名("消息")` 构造同样保留消息。
  5. 跨模块导入自定义异常类：模块内抛出，主模块按类名捕获 / 捕获 异常 兜底。
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _native_helpers import 仓库根, skip_without_clang  # type: ignore[import]

if os.path.join(仓库根, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(仓库根, 'src'))

子进程口径 = dict(capture_output=True, text=True, encoding='utf-8', errors='replace')


def 编译并运行(源码文本, 名字, 附加模块=None):
    """`compile_light_typed` 真编译 → 跑产物 → 返回 (退出码, 非空输出行)。"""
    from llvm.compiler import compile_light_typed  # type: ignore[import]

    with tempfile.TemporaryDirectory(prefix='_taskT0957_') as 临时目录:
        for 模块名, 模块源码 in (附加模块 or {}).items():
            with open(os.path.join(临时目录, f'{模块名}.light'), 'w',
                      encoding='utf-8', newline='\n') as fh:
                fh.write(模块源码)
        源文件 = os.path.join(临时目录, f'{名字}.light')
        with open(源文件, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(源码文本)
        产物基名 = os.path.join(临时目录, 名字)
        exe = compile_light_typed(
            源文件, 产物基名, optimize_level=0,
            search_paths=[临时目录] if 附加模块 else None,
        )
        assert os.path.exists(exe), f'编译产物不存在: {exe}'
        结果 = subprocess.run([exe], timeout=30, **子进程口径)
        assert 结果.returncode == 0, (
            f'运行返回码异常: {结果.returncode}\n'
            f'stdout={结果.stdout[:500]}\nstderr={结果.stderr[:500]}'
        )
        return 结果.returncode, [行.strip() for 行 in 结果.stdout.splitlines() if 行.strip()]


查找源码 = '''段落 主():
  打印("F1=" + 转字符串(查找子串("abcabc", "c")))
  打印("F2=" + 转字符串(查找子串("abcabc", "abc")))
  打印("F3=" + 转字符串(查找子串("abc", "z")))
  打印("F4=" + 转字符串(查找子串("中文abc", "abc")))
  打印("F5=" + 转字符串(查找子串("中文abc", "文")))
  打印("F6=" + 转字符串(查找子串("abc", "")))
  打印("F7=" + 转字符串(查找子串("", "")))
  打印("F8=" + 转字符串(查找子串("", "a")))
  打印("F9=" + 转字符串(查找子串("ab😀cd", "cd")))
  返回 0
'''


@skip_without_clang
def test_查找子串_首次位置与中文空串边界():
    _, 输出 = 编译并运行(查找源码, 'builtin_find')
    # "ab😀cd" 中 emoji 占 1 个字符：a0 b1 😀2 c3 d4 → "cd" 首次位置=3
    assert 输出 == [
        'F1=2', 'F2=0', 'F3=-1', 'F4=2', 'F5=1', 'F6=0', 'F7=0', 'F8=-1', 'F9=3',
    ], f'输出不符: {输出}'


最后索引源码 = '''段落 主():
  打印("R1=" + 转字符串(最后索引("abcabc", "c")))
  打印("R2=" + 转字符串(最后索引("abcabc", "abc")))
  打印("R3=" + 转字符串(最后索引("abc", "z")))
  打印("R4=" + 转字符串(最后索引("中文abc", "文")))
  打印("R5=" + 转字符串(最后索引("中文abc", "abc")))
  打印("R6=" + 转字符串(最后索引("abc", "")))
  打印("R7=" + 转字符串(最后索引("", "")))
  打印("R8=" + 转字符串(最后索引("", "a")))
  打印("R9=" + 转字符串(最后索引("中文中文", "中")))
  返回 0
'''


@skip_without_clang
def test_最后索引_最后位置与中文空串边界():
    _, 输出 = 编译并运行(最后索引源码, 'builtin_rfind')
    assert 输出 == [
        'R1=5', 'R2=3', 'R3=-1', 'R4=1', 'R5=2', 'R6=3', 'R7=0', 'R8=-1', 'R9=2',
    ], f'输出不符: {输出}'


随机源码 = '''段落 主():
  设 越界 为 假
  设 最小值 为 100
  设 最大值 为 -100
  设 不同值 为 新建列表()
  设 i 为 0
  当 i < 300:
    设 x 为 随机整数(3, 7)
    如果 x < 3 或 x > 7:
      设 越界 为 真
    如果 x < 最小值:
      设 最小值 为 x
    如果 x > 最大值:
      设 最大值 为 x
    设 j 为 0
    设 已见 为 假
    当 j < 长(不同值):
      如果 不同值[j] == x:
        设 已见 为 真
      设 j 为 j 加 1
    如果 已见 == 假:
      不同值.追加(x)
    设 i 为 i 加 1
  打印("IN_RANGE=" + 转字符串(越界 == 假))
  打印("BOUNDS_OK=" + 转字符串(最小值 >= 3 且 最大值 <= 7))
  打印("VARIED=" + 转字符串(长(不同值) > 1))
  打印("FIXED=" + 转字符串(随机整数(5, 5)))
  打印("NEG=" + 转字符串(随机整数(-4, -4)))
  设 大范围好 为 真
  设 k 为 0
  当 k < 50:
    设 y 为 随机整数(100000000, 999999999)
    如果 y < 100000000 或 y > 999999999:
      设 大范围好 为 假
    设 k 为 k 加 1
  打印("BIG_RANGE=" + 转字符串(大范围好))
  返回 0
'''


@skip_without_clang
def test_随机整数_闭区间与多次调用():
    _, 输出 = 编译并运行(随机源码, 'builtin_randint')
    assert 输出 == [
        'IN_RANGE=真', 'BOUNDS_OK=真', 'VARIED=真', 'FIXED=5', 'NEG=-4', 'BIG_RANGE=真',
    ], f'输出不符: {输出}'


异常源码 = '''类 路径护栏错误 继承 Exception:
  段落 构造(消息):
    父.构造(消息)

段落 检查根目录(根):
  如果 根 == "":
    抛 路径护栏错误("根目录不能为空")
  如果 根 == "/":
    抛 路径护栏错误("不能直接使用文件系统根")
  返回 真

段落 主():
  尝试:
    检查根目录("")
    打印("BAD1")
  捕获 路径护栏错误 e:
    打印("CAP1=" + 转字符串(e))
  尝试:
    检查根目录("/")
    打印("BAD2")
  捕获 异常 e:
    打印("CAP2=" + 转字符串(e))
  设 e2 为 路径护栏错误("直接构造消息")
  打印("DIRECT=" + 转字符串(e2))
  打印("OK=" + 转字符串(检查根目录("/tmp/work")))
  返回 0
'''


@skip_without_clang
def test_异常类_模块内定义抛出捕获保留消息():
    _, 输出 = 编译并运行(异常源码, 'builtin_exc_local')
    assert 输出 == [
        'CAP1=根目录不能为空',
        'CAP2=不能直接使用文件系统根',
        'DIRECT=直接构造消息',
        'OK=真',
    ], f'输出不符: {输出}'


护栏模块 = '''导出 路径护栏错误, 检查根目录

类 路径护栏错误 继承 Exception:
  段落 构造(消息):
    父.构造(消息)

段落 检查根目录(根):
  如果 根 == "":
    抛 路径护栏错误("根目录不能为空")
  返回 真
'''

跨模块源码 = '''导入 护栏

段落 主():
  尝试:
    护栏.检查根目录("")
    打印("BAD")
  捕获 路径护栏错误 e:
    打印("CROSS1=" + 转字符串(e))
  尝试:
    护栏.检查根目录("")
  捕获 异常 e:
    打印("CROSS2=" + 转字符串(e))
  返回 0
'''


@skip_without_clang
def test_异常类_跨模块导入抛出与捕获():
    _, 输出 = 编译并运行(跨模块源码, 'builtin_exc_cross', {'护栏': 护栏模块})
    assert 输出 == ['CROSS1=根目录不能为空', 'CROSS2=根目录不能为空'], f'输出不符: {输出}'
