"""T-0956：可调用值（函数值/类值）与链式调用原生回归测试。

判据一律「真编译 + 真运行产物」：用 `compile_light_typed` 编译最小 Light 程序
（多模块时用 search_paths 指向本测试临时目录里的纯光明模块），执行编译产物并
核对 stdout 行；不内嵌 CPython，不靠字符串/空壳冒充可调用值。

覆盖：
  A. 纯光明模块 工厂返回类 + 链式 `codecs.getincrementaldecoder("utf-8")()`
     构造实例，`解码器.decode(...)` 真实解码 UTF-8（含跨块多字节缓冲）。
  B. 拆两步：`设 f 为 模块.工厂`（模块有参段作为函数值读取）→ `设 d 为 f()()`。
  C. 普通函数值存变量调用、函数返回函数再链式 `f()()`、函数返回类后调用。
  D. 类值存变量：`k(...)` 动态构造、`新建 k(...)`、实例属性/方法、`类型(x) == 类`。
  E. 纯光明模块属性读取非空：零参段属性（模拟 ssl.CERT_NONE）、模块类属性/调用。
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

    with tempfile.TemporaryDirectory(prefix='_taskT0956_') as 临时目录:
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


# Gate0 codecs.light 最小桩同形态：类 + 返回类的工厂 + 跨块 UTF-8 增量解码。
CODECS_模块 = '''类 增量解码器:
  属性 缓冲 等于 b""
  属性 编码 等于 "utf-8"

  段落 初始化(编码 = "utf-8"):
    设 己.编码 为 编码
    设 己.缓冲 为 b""

  段落 decode(数据, 最终 = 假):
    设 组合 为 己.缓冲 + 数据
    如果 长(组合) == 0:
      返回 ""
    尝试:
      设 文本 为 字符串(组合, "utf-8")
      设 己.缓冲 为 b""
      返回 文本
    捕获 异常 e:
      如果 最终 == 真:
        设 己.缓冲 为 b""
        返回 ""
      设 己.缓冲 为 组合
      返回 ""

段落 getincrementaldecoder(编码 = "utf-8"):
  返回 增量解码器

导出 getincrementaldecoder, 增量解码器
'''

A_源码 = '''导入 codecs

段落 主():
  设 解码器 为 codecs.getincrementaldecoder("utf-8")()
  设 文 为 解码器.decode("你好世界".encode("utf-8"), 假)
  打印("A1=" + 文)
  设 解码器2 为 codecs.getincrementaldecoder("utf-8")()
  设 首 为 解码器2.decode(b"ab", 假)
  设 尾 为 解码器2.decode(b"cd", 真)
  打印("A2=" + 首 + "," + 尾)
  返回 0
'''


@skip_without_clang
def test_A_模块工厂返回类_链式构造并真实解码():
    _, 输出 = 编译并运行(A_源码, 'callable_a', {'codecs': CODECS_模块})
    assert 输出 == ['A1=你好世界', 'A2=ab,cd'], f'输出不符: {输出}'


B_源码 = '''导入 codecs

段落 主():
  设 f 为 codecs.getincrementaldecoder
  设 d 为 f("utf-8")()
  设 文 为 d.decode(b"abc", 假)
  打印("B1=" + 文)
  设 g 为 f
  设 e 为 g("utf-8")()
  打印("B2=" + e.decode(b"xyz", 真))
  设 f2 为 codecs.getincrementaldecoder("utf-8")
  设 d2 为 f2()
  打印("B3=" + d2.decode(b"uvw", 假))
  返回 0
'''


@skip_without_clang
def test_B_拆两步_工厂存变量再调用链式构造():
    _, 输出 = 编译并运行(B_源码, 'callable_b', {'codecs': CODECS_模块})
    assert 输出 == ['B1=abc', 'B2=xyz', 'B3=uvw'], f'输出不符: {输出}'


C_源码 = '''段落 加一(x):
  返回 x + 1

段落 工厂():
  返回 加一

段落 选函数(名):
  返回 加一

段落 主():
  设 f 为 加一
  打印("C1=" + 转字符串(f(4)))
  设 g 为 工厂()
  打印("C2=" + 转字符串(g(5)))
  打印("C3=" + 转字符串(工厂()(6)))
  设 h 为 选函数("x")
  打印("C4=" + 转字符串(h(7)))
  打印("C5=" + 转字符串(加一(8)))
  返回 0
'''


@skip_without_clang
def test_C_函数值存变量_函数返回函数链式调用():
    _, 输出 = 编译并运行(C_源码, 'callable_c')
    assert 输出 == ['C1=5', 'C2=6', 'C3=7', 'C4=8', 'C5=9'], f'输出不符: {输出}'


D_源码 = '''类 盒:
  属性 值 等于 0

  段落 初始化(x):
    设 己.值 为 x

  段落 取():
    返回 己.值

  段落 加(y):
    设 己.值 为 己.值 + y
    返回 己.值

段落 选类():
  返回 盒

段落 主():
  设 k 为 盒
  设 a 为 k(11)
  打印("D1=" + 转字符串(a.取()))
  设 b 为 新建 k(20)
  打印("D2=" + 转字符串(b.取()))
  设 c 为 k(5)
  打印("D3=" + 转字符串(c.加(3)))
  打印("D4=" + 转字符串(类型(a) == 盒))
  设 mk 为 选类()
  设 d 为 mk(33)
  打印("D5=" + 转字符串(d.取()))
  返回 0
'''


@skip_without_clang
def test_D_类值存变量_动态构造与新建_属性方法类型比较():
    _, 输出 = 编译并运行(D_源码, 'callable_d')
    assert 输出 == ['D1=11', 'D2=20', 'D3=8', 'D4=真', 'D5=33'], f'输出不符: {输出}'


SSL_模拟模块 = '''段落 CERT_NONE():
  返回 0

段落 CERT_REQUIRED():
  返回 2

类 SSL上下文:
  属性 check_hostname 等于 真
  属性 verify_mode 等于 2

  段落 初始化():
    设 己.check_hostname 为 真
    设 己.verify_mode 为 2

  段落 取模式():
    返回 己.verify_mode

段落 create_default_context():
  返回 新建 SSL上下文()

导出 CERT_NONE, CERT_REQUIRED, SSL上下文, create_default_context
'''

E_源码 = '''导入 ssl
导入 codecs

段落 主():
  设 v 为 ssl.CERT_NONE
  打印("E1=" + 转字符串(v != 空))
  打印("E2=" + 转字符串(v == 0))
  打印("E3=" + 转字符串(ssl.CERT_REQUIRED() == 2))
  打印("E4=" + 转字符串(ssl.SSL上下文 != 空))
  设 ctx 为 ssl.create_default_context()
  打印("E5=" + 转字符串(ctx.verify_mode == 2))
  打印("E6=" + 转字符串(ctx.check_hostname == 真))
  打印("E7=" + 转字符串(ctx.取模式() == 2))
  打印("E8=" + 转字符串(codecs.增量解码器 != 空))
  返回 0
'''


@skip_without_clang
def test_E_模块属性读取非空_零参段与模块类值():
    _, 输出 = 编译并运行(E_源码, 'callable_e', {'ssl': SSL_模拟模块, 'codecs': CODECS_模块})
    assert 输出 == [
        'E1=真', 'E2=真', 'E3=真', 'E4=真', 'E5=真', 'E6=真', 'E7=真', 'E8=真',
    ], f'输出不符: {输出}'
