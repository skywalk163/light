# -*- coding: utf-8 -*-
"""T-1863（3D 并发）独立化验收：stdlib 并发/线程/协程/选择器/信号 原生门面。

覆盖：
  1. 静态边界：纯光明声明、无 asyncio/ssl/errno 依赖、未支持能力响亮抛错；
  2. 双腿对拍（native vs --backend src）：信号量/速率/滑动窗口/有界队列背压与竞态负例、
     互斥锁/可重入锁/事件/线程创建与等待、任务池并发上限与顺序、先到先得、信号编号查询、
     选择器注册/等待/超时/就绪/注销（socketpair 真 fd）、信号边界；
  3. 超时与协作取消：两腿均响亮失败且消息可读（1s 内收口，不挂起）。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STDLIB = REPO / "stdlib"

PARITY_PROGRAM = r'''从 并发 导入 异步信号量, 信号量获取, 信号量释放, 速率限制, 等待令牌, 任务池, 先到先得, 有界队列类, 滑动窗口类
从 线程 导入 互斥锁, 可重入锁, 事件, 信号量, 创建线程, 线程休眠, 活跃线程数, 当前线程名称
从 信号 导入 信号名称, 信号编号, 可用信号, 恢复信号处理器, 取消超时信号, 忽略信号, 发送信号, 设置超时信号
导入 选择器
导入 socket
从 选择器 导入 新建选择器, 注册, 注销, 等待, 等待就绪, 探测就绪, 关闭选择器, 是否愿等读, 是否可恢复接受错误

设 _测试计数 为 [0, 0]

异步 段落 计数任务():
  全局 _测试计数
  设 当前 为 _测试计数[0] + 1
  设 _测试计数[0] 为 当前
  如果 当前 > _测试计数[1]:
    设 _测试计数[1] 为 当前
  等待 异步睡眠(0.03)
  设 _测试计数[0] 为 _测试计数[0] - 1
  返回 1

异步 段落 慢干():
  等待 异步睡眠(0.15)
  返回 "慢"

异步 段落 快干():
  等待 异步睡眠(0.01)
  返回 "快"

段落 空干活():
  线程休眠(0.02)
  返回 真


段落 是原生():
  尝试:
    设 后端 为 poller后端()
    返回 真
  捕获 异常 e:
    返回 假

异步 段落 主():
  设 s 为 异步信号量(2)
  等待 信号量获取(s)
  打印("sem=" + 转字符串(s.当前))
  信号量释放(s)
  尝试:
    信号量释放(s)
  捕获 异常 e:
    打印("sem-underflow=caught")
  尝试:
    设 x 为 速率限制(0)
  捕获 异常 e:
    打印("rate0=caught")
  设 限 为 速率限制(100)
  等待 等待令牌(限)
  打印("rate=" + 转字符串(限["速率"]))
  设 窗 为 新建 滑动窗口类(2, 0.2)
  设 t0 为 单调时钟()
  窗.记录(t0)
  窗.记录(t0 + 0.01)
  打印("win=" + 转字符串(窗.数量(t0 + 0.02)) + "," + 转字符串(窗.是否放行(t0 + 0.02)))
  打印("win2=" + 转字符串(窗.数量(t0 + 0.25)))
  设 q 为 新建 有界队列类(2)
  q.试着入队("a")
  q.试着入队("b")
  打印("qfull=" + 转字符串(q.是否满()) + ",size=" + 转字符串(q.大小()))
  尝试:
    q.试着入队("c")
  捕获 异常 e:
    打印("qfull=caught")
  设 q1 为 等待 q.出队()
  设 q2 为 等待 q.出队()
  打印("qout=" + q1 + q2 + "," + 转字符串(q.是否空()))
  设 lk 为 新建 互斥锁()
  打印("lk0=" + 转字符串(lk.已锁定()))
  设 ok 为 lk.加锁()
  打印("lk1=" + 转字符串(ok) + "," + 转字符串(lk.已锁定()))
  lk.释放()
  打印("lk2=" + 转字符串(lk.已锁定()))
  设 rlk 为 可重入锁()
  rlk.加锁()
  rlk.加锁()
  rlk.释放()
  rlk.释放()
  打印("rlk=" + 转字符串(rlk.已锁定()))
  设 ev 为 新建 事件()
  打印("ev0=" + 转字符串(ev.是否设置()))
  如果 是原生():
    ev.设置()
  否则:
    ev._事件.set()
  打印("ev1=" + 转字符串(ev.是否设置()))
  ev.清除()
  打印("ev2=" + 转字符串(ev.是否设置()))
  线程休眠(0.01)
  打印("threads=" + 转字符串(活跃线程数() >= 1))
  设 th 为 创建线程(空干活)
  th.等待()
  打印("thread-done=" + 转字符串(th.是否完成()))
  打印("sig=" + 信号名称(15) + "," + 转字符串(信号编号("SIGTERM")) + "," + 转字符串(可用信号()["SIGTERM"]))
  忽略信号(15)
  恢复信号处理器(15)
  取消超时信号()
  设 sig_blocked 为 假
  如果 是原生():
    尝试:
      发送信号(1, 15)
    捕获 异常 e:
      sig_blocked = 真
    尝试:
      设置超时信号(1)
    捕获 异常 e:
      sig_blocked = sig_blocked 且 真
  否则:
    sig_blocked = 真
  打印("sig-blocked=" + 转字符串(sig_blocked))
  设 sel0 为 新建选择器()
  打印("sel-empty=" + 转字符串(长(选择器.等待(sel0, 0.01))))
  关闭选择器(sel0)
  设 对 为 socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
  设 fd0 为 0
  设 fd1 为 0
  如果 是原生():
    fd0 = 对[0]
    fd1 = 对[1]
  否则:
    fd0 = 对[0].fileno()
    fd1 = 对[1].fileno()
  设 sel 为 新建选择器()
  设 rdy0 为 等待就绪(sel, fd0, "读", 0.02)
  如果 是原生():
    socket.发送(fd0, "x")
  否则:
    对[0].send(b"x")
  设 rdy1 为 等待就绪(sel, fd1, "读", 0.3)
  打印("sel-unready=" + 转字符串(rdy0) + ",ready=" + 转字符串(rdy1))
  打印("sel-probe=" + 转字符串(探测就绪(sel, fd1, "读")))
  打印("sel-unreg=" + 转字符串(注销(sel, fd1)))
  关闭选择器(sel)
  打印("sel-err=" + 转字符串(是否愿等读("x")) + "," + 转字符串(是否可恢复接受错误("x")))
  如果 是原生():
    低级关闭(fd0)
    低级关闭(fd1)
  否则:
    对[0].close()
    对[1].close()
  设 t1 为 单调时钟()
  设 r 为 等待 任务池([计数任务, 计数任务, 计数任务, 计数任务], 2)
  设 dt 为 单调时钟() - t1
  打印("pool=" + 转字符串(r) + ",peak=" + 转字符串(_测试计数[1]) + ",slow=" + 转字符串(dt >= 0.05))
  设 快 为 等待 先到先得([慢干(), 快干()])
  打印("race=" + 快)

异步 运行 主()
'''

TIMEOUT_PROGRAM = r'''从 并发 导入 超时运行
异步 段落 慢活():
  等待 异步睡眠(0.2)
  返回 "慢"
异步 段落 主():
  打印("timeout-before")
  设 r 为 等待 超时运行(慢活(), 0.03)
  打印("timeout-after=" + 转字符串(r))
异步 运行 主()
'''

CANCEL_PROGRAM = r'''从 并发 导入 超时运行
从 中止 导入 新建令牌
异步 段落 慢活():
  等待 异步睡眠(0.5)
  返回 "慢"
异步 段落 主():
  设 令牌 为 新建令牌()
  令牌.触发("测试取消")
  打印("cancel-before")
  设 r 为 等待 超时运行(慢活(), 2.0, 令牌)
  打印("cancel-after=" + 转字符串(r))
异步 运行 主()
'''


def _run_src(tmp_path: Path, name: str, source: str) -> subprocess.CompletedProcess:
    p = tmp_path / name
    p.write_text(source, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(REPO / "cli" / "light.py"), "run", "--backend", "src", str(p)],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )


def _run_native(tmp_path: Path, name: str, source: str) -> dict:
    sys.path.insert(0, str(REPO))
    from src.indep import native_runner as nr
    p = tmp_path / name
    p.write_text(source, encoding="utf-8")
    return nr.run_native_file(p, stdlib_dir=str(STDLIB), timeout=240)


def test_static_boundaries():
    conc = (STDLIB / "并发.light").read_text(encoding="utf-8")
    sel = (STDLIB / "选择器.light").read_text(encoding="utf-8")
    sig = (STDLIB / "信号.light").read_text(encoding="utf-8")
    thr = (STDLIB / "线程.light").read_text(encoding="utf-8")
    coro = (STDLIB / "协程.light").read_text(encoding="utf-8")

    assert conc.lstrip().startswith("# 纯光明实现")
    conc_lines = [ln.strip() for ln in conc.splitlines()]
    assert not any(ln.startswith("导入 asyncio") or ln.startswith("导入 time") for ln in conc_lines if not ln.startswith("#"))
    assert "创建任务" in conc and "并发等待" in conc
    assert sel.lstrip().startswith("# 纯光明实现")
    sel_lines = [ln.strip() for ln in sel.splitlines()]
    assert not any(ln in ("导入 ssl", "导入 errno", "导入 time") for ln in sel_lines)
    assert sig.lstrip().startswith("# 纯光明实现")
    assert "未在原生腿降级范围（ADR-3D）" in sig
    assert "文件监控线程" in thr and "等待线程" in thr
    assert "纯光明实现" in coro


def test_src_native_parity(tmp_path: Path):
    src = _run_src(tmp_path, "parity3d.light", PARITY_PROGRAM)
    assert src.returncode == 0, f"src 腿失败: {src.stdout[-1500:]}\n{src.stderr[-1000:]}"
    nat = _run_native(tmp_path, "parity3d.light", PARITY_PROGRAM)
    assert nat["rc"] == 0, f"native 腿失败: {nat['stdout'][-1500:]}\n{nat['stderr'][-1000:]}"
    assert nat["stdout"] == src.stdout, (
        "两腿输出不一致:\n-- native --\n" + nat["stdout"] + "\n-- src --\n" + src.stdout
    )
    out = src.stdout
    for must in (
        "sem=1", "sem-underflow=caught", "rate0=caught", "rate=100",
        "win=2,假", "win2=0", "qfull=真,size=2", "qfull=caught", "qout=ab,真",
        "lk0=假", "lk1=真,真", "lk2=假", "rlk=假", "ev0=假", "ev1=真", "ev2=假",
        "thread-done=真", "sig=SIGTERM,15,15", "sig-blocked=真",
        "sel-empty=0", "sel-unready=假,ready=真", "sel-probe=真", "sel-unreg=真",
        "pool=[1, 1, 1, 1],peak=2", "race=快",
    ):
        assert must in out, f"缺少断言行 {must!r}"
    assert "miss" not in out and "未捕获" not in out and "错误:" not in out
    assert len(out.strip().splitlines()) >= 26


def test_timeout_fail_loud_both_legs(tmp_path: Path):
    src = _run_src(tmp_path, "timeout3d.light", TIMEOUT_PROGRAM)
    assert src.returncode != 0
    src_out = (src.stdout or "") + (src.stderr or "")
    assert "timeout-before" in src_out and "超时运行" in src_out

    nat = _run_native(tmp_path, "timeout3d.light", TIMEOUT_PROGRAM)
    assert nat["rc"] != 0
    nat_out = (nat["stdout"] or "") + (nat["stderr"] or "")
    assert "timeout-before" in nat_out and "超时运行" in nat_out
    assert nat["run_seconds"] < 1.0, f"超时应立即收口，实际 {nat['run_seconds']:.3f}s"


def test_cancel_token_fail_loud_both_legs(tmp_path: Path):
    src = _run_src(tmp_path, "cancel3d.light", CANCEL_PROGRAM)
    assert src.returncode != 0
    src_out = (src.stdout or "") + (src.stderr or "")
    assert "cancel-before" in src_out and "测试取消" in src_out

    nat = _run_native(tmp_path, "cancel3d.light", CANCEL_PROGRAM)
    assert nat["rc"] != 0
    nat_out = (nat["stdout"] or "") + (nat["stderr"] or "")
    assert "cancel-before" in nat_out and "测试取消" in nat_out
    assert nat["run_seconds"] < 1.0, f"中止令牌应立即收口，实际 {nat['run_seconds']:.3f}s"
