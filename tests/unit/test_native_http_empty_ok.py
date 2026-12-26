# -*- coding: utf-8 -*-
"""T-1341 门禁（其二）：原生腿 HTTP/1.1 响应体完整性 + 「HTTP/1.1 空 OK」根因回归。

根因（T-1341 定位）：
  `src/llvm/codegen_typed.py` 的方法调用分派里，「`标识符.方法()`」只要标识符
  与某个类同名就无条件走 `类名.方法()` 静态入口（dv_call_class_method，无实例
  实参 → 静默返回空），没有像 `_gen_typed_identifier` 那样先看局部变量遮蔽。
  lightharness `stdlib/HTTP服务端.light` 的流式路径恰是
      `设 流发送器 为 新建 流发送器(连接)`（局部变量与类同名）
  之后 `流发送器.发(体)` 类调用全部静默返回空 → 响应头（直接 `连接.send`）已
  发出 `HTTP/1.1 200 OK`、body chunk 一个字节都没发，客户端看到的就是
  **「HTTP/1.1 空 OK」**（状态行 200 OK、响应体为空）。
  修复：`obj_name in self._classes and not self._ident_bound_as_value(obj_name)`，
  与标识符取值同一遮蔽优先级（局部/形参/全局已绑定时按实例方法 dv_call_method 走）。

判实方式（真编译 + 真运行；缺 clang 按仓内约定 skip）：
  A. `test_http_ok_response_bodies_intact`：自包含最小 HTTP/1.1 服务（stdlib socket，
     直接 send 状态行+头+体），覆盖普通（13B）/大响应体（66560B）/高频 120 连/4 并发，
     断言状态行 200 OK、Content-Length 与实际 body 长度一致、body 非空且内容完整。
  B. `test_empty_ok_shadowed_class_var_root_cause`：镜像 lightharness 流式路径
     （`类 流发送器` + `设 流发送器 为 新建 流发送器(连接)`，头直接发、体走
     `流发送器.发(体)`）。修复前实测：状态行 `HTTP/1.1 200 OK`、body_len=0
     （标准「空 OK」）；修复后 body_len=13 / 66560 且内容完整。
  历史对照（未纳入自动化）：A 组用例在修复前的 HEAD 也能通过（自包含最小服务不走
  同名遮蔽）；B 组才是复现根因的用例，回退 `_ident_bound_as_value` 判定即转红。
"""
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _native_helpers import 仓库根, skip_without_clang  # type: ignore[import]

_SRC = os.path.join(仓库根, 'src')
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

子进程口径 = dict(capture_output=True, text=True, encoding='utf-8', errors='replace')

_公共头 = '''段落 取值(候选):
  如果 类型(候选) == 类型(取值):
    返回 候选()
  返回 候选
导入 socket
导入 sys

设 AF_INET 为 取值(getattr(socket, "AF_INET", 空))
设 SOCK_STREAM 为 取值(getattr(socket, "SOCK_STREAM", 空))
设 SOL_SOCKET 为 取值(getattr(socket, "SOL_SOCKET", 空))
设 SO_REUSEADDR 为 取值(getattr(socket, "SO_REUSEADDR", 空))
设 造套接字 为 getattr(socket, "socket")

段落 大响应体():
  设 体 为 b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-+\\n"
  设 i 为 0
  当 i < 10:
    设 体 为 体 加上 体
    设 i 为 i 加上 1
  返回 体
'''

# A：自包含最小 HTTP 服务（普通 / 大 body / 高频 / 并发；总计 126 个连接）
_最小HTTP服务 = _公共头 + '''
段落 造响应(体):
  设 头 为 b"HTTP/1.1 200 OK\\r\\nContent-Type: text/plain\\r\\nContent-Length: "
  设 中 为 头 加上 转字符串(长度(体)).encode("utf-8") 加上 b"\\r\\nConnection: close\\r\\n\\r\\n"
  返回 中 加上 体

段落 主():
  设 监听 为 造套接字(AF_INET, SOCK_STREAM)
  监听.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
  监听.bind(("127.0.0.1", 0))
  监听.listen(64)
  设 地址 为 监听.getsockname()
  打印("PORT=" 加上 转字符串(地址[1]))
  sys.stdout.flush()
  设 计数 为 0
  当 计数 < 126:
    设 对 为 监听.accept()
    设 连接 为 对[0]
    设 缓冲 为 b""
    设 未完 为 真
    当 未完:
      设 块 为 连接.recv(4096)
      如果 长度(块) == 0:
        设 未完 为 假
      否则:
        设 缓冲 为 缓冲 加上 块
        如果 缓冲.查找(b"\\r\\n\\r\\n") >= 0:
          设 未完 为 假
    设 体 为 b"OK-OK"
    如果 缓冲.查找(b"/big") >= 0:
      设 体 为 大响应体()
    否则:
      如果 缓冲.查找(b"/hi") >= 0:
        设 体 为 b"OK-BODY-HELLO"
    设 数据 为 造响应(体)
    设 偏移 为 0
    设 总长 为 长度(数据)
    当 偏移 < 总长:
      设 已发 为 连接.send(数据[偏移:])
      如果 已发 <= 0:
        设 偏移 为 总长
      否则:
        设 偏移 为 偏移 加上 已发
    连接.close()
    设 计数 为 计数 加上 1
  监听.close()
  打印("SERVED=" 加上 转字符串(计数))
主()
'''

# B：镜像 lightharness 流式路径——局部变量与类同名 + 头直发体走 流发送器.发(体)
_空OK复现 = _公共头 + '''
类 流发送器:
  属性 连接 等于 空
  属性 已发字节 等于 0
  段落 构造(连接参数):
    设 己.连接 为 连接参数
    设 己.已发字节 为 0
  段落 发(数据):
    设 偏移 为 0
    设 总长 为 长度(数据)
    当 偏移 < 总长:
      设 已发 为 己.连接.send(数据[偏移:])
      如果 已发 <= 0:
        设 偏移 为 总长
      否则:
        设 偏移 为 偏移 加上 已发
        设 己.已发字节 为 己.已发字节 加上 已发
    返回 己.已发字节

段落 主():
  设 监听 为 造套接字(AF_INET, SOCK_STREAM)
  监听.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
  监听.bind(("127.0.0.1", 0))
  监听.listen(64)
  设 地址 为 监听.getsockname()
  打印("PORT=" 加上 转字符串(地址[1]))
  sys.stdout.flush()
  设 计数 为 0
  当 计数 < 2:
    设 对 为 监听.accept()
    设 连接 为 对[0]
    设 缓冲 为 b""
    设 未完 为 真
    当 未完:
      设 块 为 连接.recv(4096)
      如果 长度(块) == 0:
        设 未完 为 假
      否则:
        设 缓冲 为 缓冲 加上 块
        如果 缓冲.查找(b"\\r\\n\\r\\n") >= 0:
          设 未完 为 假
    设 体 为 b"OK-BODY-HELLO"
    如果 缓冲.查找(b"/big") >= 0:
      设 体 为 大响应体()
    设 头 为 b"HTTP/1.1 200 OK\\r\\nContent-Type: text/plain\\r\\nContent-Length: " 加上 转字符串(长度(体)).encode("utf-8") 加上 b"\\r\\nConnection: close\\r\\n\\r\\n"
    连接.send(头)
    设 流发送器 为 新建 流发送器(连接)
    设 已写 为 流发送器.发(体)
    打印("WROTE=" 加上 转字符串(已写))
    sys.stdout.flush()
    连接.close()
    设 计数 为 计数 加上 1
  监听.close()
  打印("SERVED=" 加上 转字符串(计数))
主()
'''


def _写文件(目录, 名, 内容):
    os.makedirs(目录, exist_ok=True)
    路径 = os.path.join(目录, 名)
    with open(路径, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(内容)
    return 路径


def _编译起服务(tmp_path, 名, 源):
    from llvm.compiler import compile_light_typed  # type: ignore[import]
    目录 = str(tmp_path / 名)
    主文件 = _写文件(目录, 名 + '.light', 源)
    exe = compile_light_typed(主文件, os.path.join(目录, '产物'), optimize_level=2)
    proc = subprocess.Popen([exe], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding='utf-8', errors='replace', cwd=目录)
    端口行 = proc.stdout.readline().strip()
    if not 端口行.startswith('PORT='):
        proc.kill()
        out, err = proc.communicate(timeout=5)
        pytest.fail('服务未输出 PORT= 行：%r stderr=%s' % (端口行, err[:500]))
    return proc, int(端口行.split('=', 1)[1])


def _请求(端口, 路径, 超时=8.0):
    s = socket.create_connection(('127.0.0.1', 端口), timeout=超时)
    try:
        s.sendall(('GET %s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n' % 路径).encode())
        块 = []
        while True:
            d = s.recv(65536)
            if not d:
                break
            块.append(d)
    finally:
        s.close()
    return b''.join(块)


def _断言200完整(原始字节, 期望长度):
    头, 分隔, 体 = 原始字节.partition(b'\r\n\r\n')
    assert 分隔, '无响应头分隔：%r' % 原始字节[:120]
    行 = 头.decode('utf-8', 'replace').split('\r\n')
    assert 行[0] == 'HTTP/1.1 200 OK', '状态行不符：%r' % 行[0]
    头字典 = {}
    for 项 in 行[1:]:
        if ': ' in 项:
            k, v = 项.split(': ', 1)
            头字典[k.strip().lower()] = v.strip()
    assert int(头字典.get('content-length', '-1')) == 期望长度, 'Content-Length 不符：%s' % 头字典
    assert len(体) == 期望长度, '响应体长度不符：got=%d want=%d（是否空 OK？body=%r）' % (
        len(体), 期望长度, 体[:40])
    return 体


@skip_without_clang
def test_http_ok_response_bodies_intact(tmp_path):
    """A：200 OK 普通/大 body/高频 120 连/4 并发下响应体非空且完整。"""
    proc, 端口 = _编译起服务(tmp_path, '最小HTTP服务', _最小HTTP服务)
    try:
        体 = _断言200完整(_请求(端口, '/hi'), 13)
        assert 体 == b'OK-BODY-HELLO'
        体 = _断言200完整(_请求(端口, '/big'), 66560)
        assert 体[:10] == b'0123456789' and 体[-10:] == b'tuvwxyz-+\n'
        for _ in range(120):
            assert _断言200完整(_请求(端口, '/ok'), 5) == b'OK-OK'
        错误 = []

        def 工人(i):
            try:
                if i % 2:
                    _断言200完整(_请求(端口, '/big'), 66560)
                else:
                    assert _断言200完整(_请求(端口, '/hi'), 13) == b'OK-BODY-HELLO'
            except Exception as e:  # noqa: BLE001
                错误.append('%s: %r' % (i, e))

        线程 = [threading.Thread(target=工人, args=(i,)) for i in range(4)]
        for t in 线程:
            t.start()
        for t in 线程:
            t.join(timeout=30)
        assert not 错误, '并发请求失败：%s' % 错误
        out, err = proc.communicate(timeout=20)
        assert proc.returncode == 0, '服务退出码=%s stderr=%s' % (proc.returncode, err[:500])
        assert 'SERVED=126' in out, '服务端统计不符：%r' % out
    finally:
        if proc.poll() is None:
            proc.kill()


@skip_without_clang
def test_empty_ok_shadowed_class_var_root_cause(tmp_path):
    """B：同名变量遮蔽类名的流式发送路径——修复后 200 OK 带完整 body（修复前 body_len=0）。"""
    proc, 端口 = _编译起服务(tmp_path, '空OK复现', _空OK复现)
    try:
        体 = _断言200完整(_请求(端口, '/hi'), 13)
        assert 体 == b'OK-BODY-HELLO'
        体 = _断言200完整(_请求(端口, '/big'), 66560)
        assert len(体) == 66560 and 体[:10] == b'0123456789'
        out, err = proc.communicate(timeout=20)
        assert proc.returncode == 0, '服务退出码=%s stderr=%s' % (proc.returncode, err[:500])
        # 修复前：WROTE=空（类静态调用无实例实参静默返回空）→ 客户端 200 OK + 空体
        assert 'WROTE=13' in out and 'WROTE=66560' in out, '流发送器.发 返回值不符：%r' % out
        assert 'SERVED=2' in out, out
    finally:
        if proc.poll() is None:
            proc.kill()