# -*- coding: utf-8 -*-
"""T-1126：原生补齐 写入错误 + socket 常量/对象 API + 模块 getattr。

覆盖：
- codegen/runtime/socket.light/sys.light 结构断言 + LF；
- 原生真编译运行：getattr(模块, "名") 取常量与工厂、socket 对象式 API
  （TCP 回环、UDP recvfrom/sendto、setsockopt/getsockopt、settimeout/gettimeout、
  socketpair 跨端收发）、sys.platform 跨平台真值；
- 常量与宿主 Python socket 逐项对拍（缺失常量如 Windows AF_UNIX 应为 空）；
- 写入错误写 stderr + flush，不混入 stdout。
"""
from __future__ import annotations

import os
import socket as py_socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")
_SOCKET_LIGHT = os.path.join(_ROOT, "stdlib", "socket.light")
_SYS_LIGHT = os.path.join(_ROOT, "stdlib", "sys.light")


def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt" and not env.get("INCLUDE"):
        lc = env.get("LIGHT_CLANG", "")
        root = None
        if lc:
            p = Path(lc)
            if p.name.lower() in ("clang.exe", "clang", "clang++.exe", "clang++"):
                root = p.parent.parent
        if root is not None and (root / "include").is_dir():
            env.setdefault("LIGHT_CLANG", str(root / "bin" / "clang.exe"))
            env["INCLUDE"] = str(root / "include")
    return env


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _native_proc(src: Path, exe: Path, timeout=300):
    return subprocess.run(
        [sys.executable, _HELPER, str(src), str(exe)],
        capture_output=True, timeout=timeout + 60, env=_env(), cwd=_ROOT,
    )


def _out_dict(raw: bytes):
    out = {}
    for ln in raw.decode("utf-8", "replace").replace("\r", "").split("\n"):
        if "=" in ln:
            k, v = ln.split("=", 1)
            out[k.strip()] = v
    return out


@pytest.fixture
def ascii_tmp():
    with tempfile.TemporaryDirectory(prefix="_t1126_") as d:
        yield Path(d)


def test_structure_and_lf():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    sl = Path(_SOCKET_LIGHT).read_text(encoding="utf-8")
    sysl = Path(_SYS_LIGHT).read_text(encoding="utf-8")
    assert "declare void @dv_write_error(ptr)" in cg
    assert "if name in ('写入错误', 'write_error'):" in cg
    assert "if name in ('socket_常量', 'socket_const'):" in cg
    assert "if name in ('socket_create_pair', 'socketpair'):" in cg
    assert "if name in ('getsockopt',):" in cg
    assert "if name in ('gettimeout',):" in cg
    assert "if name in ('recvfrom',):" in cg
    assert "if name in ('sendto',):" in cg
    assert "declare i64 @dv_socket_const(ptr)" in cg
    assert "declare void @dv_sockobj_socketpair(ptr, ptr, ptr)" in cg
    assert "void dv_write_error(LightValue* v)" in rt
    assert "int64_t dv_socket_const(const char* name)" in rt
    assert "void dv_sockobj_getsockopt(" in rt
    assert "void dv_sockobj_gettimeout(" in rt
    assert "void dv_sockobj_recvfrom(" in rt
    assert "void dv_sockobj_sendto(" in rt
    assert "void dv_sockobj_socketpair(" in rt
    # socket.light 常量不再写死 POSIX 数字，改走运行期宏
    assert 'socket_常量("AF_INET")' in sl
    assert 'socket_常量("SO_RCVBUF")' in sl
    assert 'socket_常量("SO_SNDBUF")' in sl
    assert 'socket_常量("TCP_NODELAY")' in sl
    assert '导出 socket socketpair AF_INET AF_INET6 AF_UNIX' in sl
    # sys.platform 不再用连接路径分隔符反推（原生 Windows 会误判 posix）
    assert "poller后端()" in sysl
    assert '返回 "win32"' in sysl
    for path in (Path(_CODEGEN), Path(_RUNTIME), Path(_SOCKET_LIGHT), Path(_SYS_LIGHT), Path(__file__)):
        raw = path.read_bytes()
        if b"\r\n" in raw:
            rel = path.resolve().relative_to(Path(_ROOT).resolve()).as_posix()
            blob = subprocess.run(["git", "-C", _ROOT, "show", "HEAD:" + rel],
                                  capture_output=True).stdout
            assert blob and b"\r\n" not in blob, "仓库 blob 应为 LF: " + rel
        else:
            assert b"\r\n" not in raw


def test_native_socket_constants_and_runtime(ascii_tmp):
    probe = '''段落 取值(候选):
  如果 类型(候选) == 类型(取值):
    返回 候选()
  返回 候选
导入 socket
导入 sys
设 AF_INET 为 取值(getattr(socket, "AF_INET", 空))
设 AF_INET6 为 取值(getattr(socket, "AF_INET6", 空))
设 AF_UNIX 为 取值(getattr(socket, "AF_UNIX", 空))
设 SOCK_STREAM 为 取值(getattr(socket, "SOCK_STREAM", 空))
设 SOCK_DGRAM 为 取值(getattr(socket, "SOCK_DGRAM", 空))
设 SOL_SOCKET 为 取值(getattr(socket, "SOL_SOCKET", 空))
设 SO_REUSEADDR 为 取值(getattr(socket, "SO_REUSEADDR", 空))
设 SO_REUSEPORT 为 取值(getattr(socket, "SO_REUSEPORT", 空))
设 SO_RCVBUF 为 取值(getattr(socket, "SO_RCVBUF", 空))
设 SO_SNDBUF 为 取值(getattr(socket, "SO_SNDBUF", 空))
设 TCP_NODELAY 为 取值(getattr(socket, "TCP_NODELAY", 空))
设 IPPROTO_TCP 为 取值(getattr(socket, "IPPROTO_TCP", 空))
设 造套接字 为 getattr(socket, "socket")
设 造对 为 getattr(socket, "socketpair")
设 平台 为 转字符串(getattr(sys, "platform", ""))
段落 主:
  打印("PLAT=" + 平台)
  打印("AF_INET=" + 转字符串(AF_INET))
  打印("AF_INET6=" + 转字符串(AF_INET6))
  打印("AF_UNIX=" + 转字符串(AF_UNIX))
  打印("SOCK_STREAM=" + 转字符串(SOCK_STREAM))
  打印("SOCK_DGRAM=" + 转字符串(SOCK_DGRAM))
  打印("SOL_SOCKET=" + 转字符串(SOL_SOCKET))
  打印("SO_REUSEADDR=" + 转字符串(SO_REUSEADDR))
  打印("SO_REUSEPORT=" + 转字符串(SO_REUSEPORT))
  打印("SO_RCVBUF=" + 转字符串(SO_RCVBUF))
  打印("SO_SNDBUF=" + 转字符串(SO_SNDBUF))
  打印("TCP_NODELAY=" + 转字符串(TCP_NODELAY))
  打印("IPPROTO_TCP=" + 转字符串(IPPROTO_TCP))
  设 s 为 造套接字(AF_INET, SOCK_STREAM)
  s.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
  打印("REUSE_OK=" + 转字符串(s.getsockopt(SOL_SOCKET, SO_REUSEADDR) > 0))
  s.setsockopt(SOL_SOCKET, SO_RCVBUF, 65536)
  打印("RCVBUF_OK=" + 转字符串(s.getsockopt(SOL_SOCKET, SO_RCVBUF) > 0))
  s.setsockopt(SOL_SOCKET, SO_SNDBUF, 65536)
  打印("SNDBUF_OK=" + 转字符串(s.getsockopt(SOL_SOCKET, SO_SNDBUF) > 0))
  s.settimeout(2.0)
  打印("TO_SET=" + 转字符串(s.gettimeout() == 2.0))
  s.setblocking(假)
  打印("TO_NONBLOCK=" + 转字符串(s.gettimeout() == 0.0))
  s.setblocking(真)
  打印("TO_NONE=" + 转字符串(s.gettimeout() == 空))
  s.bind(("127.0.0.1", 0))
  s.listen(1)
  设 地址 为 s.getsockname()
  设 c 为 造套接字(AF_INET, SOCK_STREAM)
  c.connect(地址)
  设 对 为 s.accept()
  设 srv 为 对[0]
  c.send("hi")
  设 got 为 srv.recv(2)
  打印("TCP=" + 转字符串(got))
  c.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
  # Darwin 的 TCP_NODELAY 回读是内核标志位（本机实测 4），Python 腿
  # getsockopt 同样返回 4；跨平台判据只能是「非零=已开启」。
  打印("NODELAY_OK=" + 转字符串(c.getsockopt(IPPROTO_TCP, TCP_NODELAY) != 0))
  设 u1 为 造套接字(AF_INET, SOCK_DGRAM)
  u1.bind(("127.0.0.1", 0))
  设 u2 为 造套接字(AF_INET, SOCK_DGRAM)
  u2.sendto("abc", u1.getsockname())
  设 rf 为 u1.recvfrom(10)
  打印("UDP=" + 转字符串(rf[0]) + "|" + 转字符串(rf[1][0]) + "|" + 转字符串(rf[1][1] == u2.getsockname()[1]))
  设 用族 为 AF_INET
  如果 平台 != "win32":
    设 用族 为 AF_UNIX
  设 p 为 造对(用族, SOCK_STREAM)
  设 p0 为 p[0]
  设 p1 为 p[1]
  p0.send("xy")
  打印("PAIR=" + 转字符串(p1.recv(2)))
  写入错误("ERR_T1126_中文")
'''
    src_file = _write_probe(ascii_tmp, "sock_probe.light", probe)
    proc = _native_proc(src_file, ascii_tmp / "sock_probe.exe")
    assert proc.returncode == 0, (
        "原生探针失败 rc=%d\nSTDOUT:\n%s\nSTDERR:\n%s"
        % (proc.returncode, proc.stdout.decode("utf-8", "replace")[:2000],
           proc.stderr.decode("utf-8", "replace")[:3000])
    )
    out = _out_dict(proc.stdout)
    # 常量与宿主 Python socket 对拍（缺失项对齐 空）
    expected = {
        "AF_INET": py_socket.AF_INET,
        "AF_INET6": getattr(py_socket, "AF_INET6", None),
        "AF_UNIX": getattr(py_socket, "AF_UNIX", None),
        "SOCK_STREAM": py_socket.SOCK_STREAM,
        "SOCK_DGRAM": py_socket.SOCK_DGRAM,
        "SOL_SOCKET": py_socket.SOL_SOCKET,
        "SO_REUSEADDR": py_socket.SO_REUSEADDR,
        "SO_REUSEPORT": getattr(py_socket, "SO_REUSEPORT", None),
        "SO_RCVBUF": py_socket.SO_RCVBUF,
        "SO_SNDBUF": py_socket.SO_SNDBUF,
        "TCP_NODELAY": py_socket.TCP_NODELAY,
        "IPPROTO_TCP": py_socket.IPPROTO_TCP,
    }
    for key, val in expected.items():
        got = out.get(key)
        assert got is not None, f"缺 {key}: {out}"
        if val is None:
            assert got == "空", f"{key} 无平台常量应返回 空，实得 {got!r}"
        else:
            assert int(got) == int(val), f"{key}: 原生 {got} != Py {val} ({out})"
    assert out.get("PLAT") == ("win32" if os.name == "nt" else "posix"), out
    for flag in ("REUSE_OK", "RCVBUF_OK", "SNDBUF_OK", "TO_SET", "TO_NONBLOCK", "TO_NONE", "NODELAY_OK"):
        assert out.get(flag) in ("真", "True"), f"{flag} 应为真: {out}"
    assert out.get("TCP") == "b'hi'", out
    assert out.get("UDP") == "b'abc'|127.0.0.1|真", out
    assert out.get("PAIR") == "b'xy'", out
    # 写入错误：stderr 收到 UTF-8，stdout 不混入
    stderr_text = proc.stderr.decode("utf-8", "replace")
    assert "ERR_T1126_中文" in stderr_text, stderr_text
    assert "ERR_T1126_中文" not in proc.stdout.decode("utf-8", "replace")