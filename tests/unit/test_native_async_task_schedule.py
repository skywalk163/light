# -*- coding: utf-8 -*-
"""T-1321 原生运行时协程调度：创建任务 并发推进与任务句柄 done()。

覆盖（对应任务卡 T-1321「要做什么」2/3 节）：
  1. 两个以上并发子任务交错推进（记录事件序列，证明真并发而非串行跑完）；
  2. accept 轮询循环 + 2 个慢连接任务与主循环交替推进（父协程让出期间子任务
     被公平调度，且活动任务表按 done() 正确裁剪）；
  3. `任务.done()` 完成前后取值正确（未完成→假、完成→真，等待后仍可查询）；
  4. 子任务抛异常可观测（`任务.exception()` 可读取异常对象；`等待 任务` 原样
     重抛到等待方，不静默吞；已异常的句柄 done() 仍为真）；
  5. 既有单任务/睡眠/超时取消（协程库 选择睡眠）语义双腿对拍不回归。

最小复现（修复前实测）：
  - 原生腿 `任务.done()` 恒为 空（type=100 协程句柄无方法分派）；
  - 事件循环 `dv_process_timers` 唤醒到期协程后，仍按「下一个更晚的定时器」
    阻塞睡眠，导致 accept 轮询（1ms 让出）期间 创建任务 的连接协程先跑完、
    父循环被拖慢；
  - 任务句柄被 `等待` 后由 R119-B 引用计数回收整块 free ⇒ 再调 done() 读
    悬垂内存（use-after-free）。
修复后：`创建任务` 句柄标记任务（完成后保留句柄壳 + result/pending_exc，
释放 args/locals/env 重帧）；`dv_call_method` 为 type=100 句柄分派
done/exception/result/cancelled；事件循环在定时器唤醒协程后立刻回到就绪队列。

仍不支持：`任务.cancel()`（原生腿无强制取消，超时/竞速走协程库协作式收口）。
"""

import os
import subprocess
import sys
import tempfile

import pytest

_TESTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ROOT = os.path.dirname(_TESTS_DIR)
for _p in (_TESTS_DIR, os.path.join(_ROOT, 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _native_helpers import 仓库根, skip_without_clang  # type: ignore[import]  # noqa: E402

_STDLIB = os.path.join(仓库根, 'stdlib')
_SUBPROC_ENV = {**os.environ, 'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'}


def _写源(目录, 文件名, 内容):
    路径 = os.path.join(目录, 文件名)
    with open(路径, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(内容)
    return 路径


def _原生跑(源码, 优化档=0):
    """编译原生腿并运行，返回 (rc, stdout行列表, stderr文本)。

    注：默认 O0。O2 下既有「协程内 await 异常捕获」路径存在与本卡无关的
    优化器问题（异常从 catch 重抛到顶层），故本文件不拿 O2 作判据。
    """
    from llvm.compiler import compile_light_typed  # type: ignore[import]
    with tempfile.TemporaryDirectory(prefix='_t1321_nat_') as d:
        主 = _写源(d, '主.light', 源码)
        exe = compile_light_typed(主, os.path.join(d, '产物'),
                                  optimize_level=优化档, search_paths=[_STDLIB])
        r = subprocess.run([exe], capture_output=True, timeout=90, cwd=d)
        out = r.stdout.decode('utf-8', 'replace').replace('\r', '')
        err = r.stderr.decode('utf-8', 'replace')
        return r.returncode, [x.strip() for x in out.splitlines() if x.strip()], err


def _源码腿跑(源码):
    """转译腿（Python asyncio）运行，返回 (rc, stdout行列表, stderr文本)。"""
    with tempfile.TemporaryDirectory(prefix='_t1321_src_') as d:
        主 = _写源(d, '主.light', 源码)
        r = subprocess.run(
            [sys.executable, '-m', 'cli.light_unified', 'run', 主],
            capture_output=True, timeout=180, cwd=仓库根, env=_SUBPROC_ENV)
        out = r.stdout.decode('utf-8', 'replace').replace('\r', '')
        err = r.stderr.decode('utf-8', 'replace')
        return r.returncode, [x.strip() for x in out.splitlines() if x.strip()], err


def _双腿(源码, 原生期望行, 源码期望行=None):
    """原生腿 + 转译腿都真跑；断言原生腿行列表，并在两腿期望一致时对拍。"""
    rc_n, out_n, err_n = _原生跑(源码)
    assert rc_n == 0, f'原生腿 rc={rc_n}\nstdout={out_n}\nstderr={err_n}'
    assert out_n == 原生期望行, f'原生腿输出不符：\n实际={out_n}\n期望={原生期望行}\nstderr={err_n}'
    rc_s, out_s, err_s = _源码腿跑(源码)
    assert rc_s == 0, f'转译腿 rc={rc_s}\nstdout={out_s}\nstderr={err_s}'
    期望_s = 源码期望行 if 源码期望行 is not None else 原生期望行
    assert out_s == 期望_s, f'转译腿输出不符：\n实际={out_s}\n期望={期望_s}\nstderr={err_s}'


# ── ① 并发子任务交错推进 ────────────────────────────────────────────────────
# 甲（0.3s）/乙（0.5s）两个子任务：若 创建任务 同步跑完，轨迹会是 甲1,甲2,乙1,乙2；
# 真并发交错则两个 start 都在任何 end 之前，且 甲2 先于 乙2。
_源_并发交错 = '''设 轨迹 为 []

异步 段落 工人(名, 秒):
  轨迹.追加(名 + "1")
  等待 异步睡眠(秒)
  轨迹.追加(名 + "2")
  返回 名

异步 段落 主流程():
  设 甲 为 创建任务(工人("甲", 0.3))
  设 乙 为 创建任务(工人("乙", 0.5))
  等待 异步睡眠(0.05)
  打印("中途=" + 转字符串(甲.done()) + "," + 转字符串(乙.done()))
  设 值甲 为 等待 甲
  设 值乙 为 等待 乙
  设 串 为 ""
  遍历 项 之 轨迹:
    串 = 串 + 项 + ","
  打印("序=" + 串)
  打印("值=" + 转字符串(值甲) + 转字符串(值乙))

异步 运行 主流程()。
'''


@skip_without_clang
def test_1_并发子任务交错推进():
    _双腿(_源_并发交错, [
        '中途=假,假',
        '序=甲1,乙1,甲2,乙2,',
        '值=甲乙',
    ])


# ── ② accept 轮询循环 + 2 个慢连接任务 ─────────────────────────────────────
# 对齐 HTTP服务端.light 处理循环：每轮 等待 异步接受（此处 轮询一次）后 创建任务 慢连接，
# 并按 done() 裁剪活动任务表。轮询起始先 1ms 让出，保证双腿顺序一致（转译腿 await
# 协程是内联执行到首个挂起点，原生腿是入队后由调度器运行）。
_源_接受循环 = '''设 事件 为 []

异步 段落 轮询一次(编号):
  等待 异步睡眠(0.001)
  事件.追加("poll" + 转字符串(编号) + "-start")
  等待 异步睡眠(0.04)
  事件.追加("poll" + 转字符串(编号) + "-end")
  返回 1

异步 段落 连接任务(名, 秒):
  事件.追加(名 + ":start")
  等待 异步睡眠(秒)
  事件.追加(名 + ":end")
  返回 名

异步 段落 主流程():
  设 活动 为 []
  设 i 为 0
  当 i < 2:
    设 忽略 为 等待 轮询一次(i)
    i = i + 1
    设 名 为 "连接" + 转字符串(i)
    活动.追加(创建任务(连接任务(名, 0.6)))
    设 存活 为 []
    遍历 任 之 活动:
      如果 非 任.done():
        存活.追加(任)
    设 活动 为 存活
    事件.追加("alive=" + 转字符串(长(活动)))
  事件.追加("loop-exit")
  遍历 任 之 活动:
    等待 任
  事件.追加("all-done")
  设 串 为 ""
  遍历 项 之 事件:
    串 = 串 + 项 + ","
  打印("事件=" + 串)

异步 运行 主流程()。
'''


@skip_without_clang
def test_2_accept循环与慢连接交替推进():
    _双腿(_源_接受循环, [
        '事件=poll0-start,poll0-end,alive=1,连接1:start,poll1-start,poll1-end,'
        'alive=2,loop-exit,连接2:start,连接1:end,连接2:end,all-done,',
    ])


# ── ③ 任务.done() 完成前后 ─────────────────────────────────────────────────
# 任务1 0.05s 完成、任务2 0.5s 完成；父睡 0.15s 时观察：
#   创建后立即查：假,假；中途：真,假；等完任务2后：真,真；
#   已被 等待 取过结果的任务1句柄仍有效（再查 done() 为真、可重复等待取回结果）。
_源_done = '''异步 段落 短():
  等待 异步睡眠(0.05)
  返回 "短值"

异步 段落 慢():
  等待 异步睡眠(0.5)
  返回 "慢值"

异步 段落 主流程():
  设 任务1 为 创建任务(短())
  设 任务2 为 创建任务(慢())
  打印("前=" + 转字符串(任务1.done()) + "," + 转字符串(任务2.done()))
  等待 异步睡眠(0.15)
  打印("中=" + 转字符串(任务1.done()) + "," + 转字符串(任务2.done()))
  设 值2 为 等待 任务2
  打印("后=" + 转字符串(任务1.done()) + "," + 转字符串(任务2.done()))
  打印("值=" + 转字符串(值2))
  设 重取 为 等待 任务1
  打印("重取=" + 转字符串(重取) + "," + 转字符串(任务1.done()))

异步 运行 主流程()。
'''


@skip_without_clang
def test_3_任务done完成前后正确():
    _双腿(_源_done, [
        '前=假,假',
        '中=真,假',
        '后=真,真',
        '值=慢值',
        '重取=短值,真',
    ])


# ── ④ 子任务异常可观测 ──────────────────────────────────────────────────────
# 子任务抛异常：完成后 done() 为真、exception() 可读到该异常对象；
# 等待该任务时异常原样重抛到等待方（try/except 类型匹配），不静默吞。
_源_异常 = '''类 任务失败 继承 Exception:
  段落 构造(消息):
    父.构造(消息)

异步 段落 会炸():
  等待 异步睡眠(0.02)
  抛出 新建 任务失败("子任务炸了")

异步 段落 正常():
  等待 异步睡眠(0.02)
  返回 7

异步 段落 主流程():
  设 坏 为 创建任务(会炸())
  设 好 为 创建任务(正常())
  等待 异步睡眠(0.15)
  打印("坏done=" + 转字符串(坏.done()) + "," + 转字符串(好.done()))
  设 异 为 坏.exception()
  如果 异 != 空:
    打印("异常可观测=真")
  否则:
    打印("异常可观测=假")
  设 好值 为 等待 好
  打印("好值=" + 转字符串(好值))
  尝试:
    等待 坏
    打印("await捕获=否")
  捕获 异常 e:
    如果 类型(e) == 任务失败:
      打印("await捕获=是")
    否则:
      打印("await捕获=其它")
  打印("坏done后=" + 转字符串(坏.done()))

异步 运行 主流程()。
'''


@skip_without_clang
def test_4_子任务异常可观测不静默吞():
    _双腿(_源_异常, [
        '坏done=真,真',
        '异常可观测=真',
        '好值=7',
        'await捕获=是',
        '坏done后=真',
    ])


# ── ⑤ 既有单任务/睡眠/取消（超时收口）语义对拍不回归 ───────────────────────
# 直接 等待 子协程（不经 创建任务，R119-B 回收路径仍整块 free，不性能回退）、
# 单任务创建等待、100 轮短等待循环、协程库 选择睡眠 超时抛 协程超时异常。
_源_回归 = '''从 协程 导入 选择睡眠, 协程超时异常

异步 段落 子任务(数):
  等待 异步睡眠(0.001)
  返回 数 * 2

异步 段落 慢工人():
  等待 异步睡眠(0.3)
  返回 "迟到"

异步 段落 主流程():
  设 直接 为 等待 子任务(21)
  打印("直接=" + 转字符串(直接))
  设 任 为 创建任务(子任务(5))
  打印("单任务=" + 转字符串(等待 任))
  设 累计 为 0
  设 i 为 0
  当 i < 100:
    设 值 为 等待 子任务(i)
    累计 = 累计 + 值
    i = i + 1
  打印("循环=" + 转字符串(累计))
  尝试:
    设 结果 为 等待 选择睡眠(慢工人, 0.05)
    打印("超时=否")
  捕获 异常 e:
    如果 类型(e) == 协程超时异常:
      打印("超时=是")
    否则:
      打印("超时=其它")

异步 运行 主流程()。
'''


@skip_without_clang
def test_5_既有单任务睡眠与超时取消语义不回归():
    # 累计 = Σ(2*i, i=0..99) = 2*4950 = 9900
    _双腿(_源_回归, [
        '直接=42',
        '单任务=10',
        '循环=9900',
        '超时=是',
    ])