#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-3C1（T-1862）测试：HTTP 明文本地回环原生路径与 src 对拍。

无外网依赖：测试内自建 127.0.0.1 HTTP 服务器；覆盖 GET/POST/chunked/错误码/
超时/连接复用/重定向/JSON/响应头，原生腿与 --backend src 逐行对拍；
另用 socket 门面测试真实回环 TCP 客户端/服务端原语。
"""
from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import native_runner as nr  # noqa: E402


class _LoopbackServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler):
        super().__init__(addr, handler)
        self.log = []
        self.lock = threading.Lock()

    def record(self, path, port):
        with self.lock:
            self.log.append((path, port))

    def handle_error(self, request, client_address):
        # 客户端有意中断(slow 超时 / 进程退出)导致的 BrokenPipe/Reset 不噪声化
        pass


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body: bytes, headers=None, chunked=False):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if chunked:
            self.wfile.write(body)
        elif body:
            self.wfile.write(body)
        self.wfile.flush()

    def _record(self):
        self.server.record(self.path, self.client_address[1])

    def do_GET(self):
        self._record()
        p = self.path
        if p == "/reuse1":
            return self._send(200, b"reuse-one")
        if p == "/reuse2":
            return self._send(200, b"reuse-two")
        if p == "/hello":
            return self._send(200, b"hello-light")
        if p == "/chunked":
            return self._send(200, b"5\r\nhello\r\n6\r\n-world\r\n0\r\n\r\n", chunked=True)
        if p == "/status404":
            return self._send(404, b"not-found")
        if p == "/slow":
            time.sleep(2.0)
            return self._send(200, b"slow")
        if p == "/redirect":
            return self._send(302, b"", {"Location": "/hello"})
        if p == "/json":
            return self._send(200, json.dumps({"a": 1, "s": "ok"}).encode(),
                              {"Content-Type": "application/json"})
        if p == "/header":
            return self._send(200, b"hdr", {"X-Test": "abc"})
        return self._send(200, b"root")

    def do_POST(self):
        self._record()
        n = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(n)
        if self.path == "/echo":
            return self._send(200, b"POST:" + body)
        if self.path == "/json-echo":
            try:
                data = json.loads(body.decode("utf-8"))
            except Exception:
                data = None
            out = json.dumps({"received": data}, ensure_ascii=False).encode("utf-8")
            return self._send(200, out, {"Content-Type": "application/json"})
        return self._send(200, b"ok:" + body)


@pytest.fixture()
def loopback():
    srv = _LoopbackServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield srv, port
    finally:
        srv.shutdown()
        srv.server_close()


def _program(port: int) -> str:
    return f'''从 网络请求 导入 获取 POST 响应状态码 响应文本 获取响应头
从 HTTP 导入 HTTP获取 HTTP获取JSON HTTPPost HTTP发送JSON HTTP检查状态码 HTTP解析URL HTTP构建查询参数
从 网络 导入 URL解析 URL编码 URL解码 IPv4地址检查 IP地址类型 端口检查

段落 主:
  # 同源串行 keep-alive：两条请求应复用同一 TCP 连接
  设 c1 为 获取("http://127.0.0.1:{port}/reuse1")
  打印(响应文本(c1))
  设 c2 为 获取("http://127.0.0.1:{port}/reuse2")
  打印(响应文本(c2))

  # GET / POST / 重定向 / chunked / 错误码 / 响应头
  设 r 为 获取("http://127.0.0.1:{port}/hello")
  打印(响应状态码(r))
  打印(响应文本(r))
  设 rd 为 获取("http://127.0.0.1:{port}/redirect")
  打印(响应状态码(rd))
  打印(响应文本(rd))
  设 p 为 POST("http://127.0.0.1:{port}/echo", "name=light&x=1")
  打印(响应状态码(p))
  打印(响应文本(p))
  设 ch 为 获取("http://127.0.0.1:{port}/chunked")
  打印(响应状态码(ch))
  打印(响应文本(ch))
  设 e 为 获取("http://127.0.0.1:{port}/status404")
  打印(响应状态码(e))
  打印(响应文本(e))
  设 h 为 获取("http://127.0.0.1:{port}/header", ["X-Test": "abc"])
  打印(获取响应头(h, "X-Test"))

  # 超时负例：原生返回状态码 0/错误，src 抛 TimeoutError；统一观测为 timeout
  尝试:
    设 s 为 获取("http://127.0.0.1:{port}/slow", 空, 1)
    如果 响应状态码(s) == 0:
      打印("timeout")
    否则:
      打印(响应状态码(s))
  捕获 异常 ex:
    打印("timeout")

  # HTTP 门面
  设 hr 为 HTTP获取("http://127.0.0.1:{port}/hello")
  打印(hr["状态码"])
  打印(hr["响应体"])
  设 j 为 HTTP获取JSON("http://127.0.0.1:{port}/json")
  打印(j["a"])
  打印(j["s"])
  设 hp 为 HTTPPost("http://127.0.0.1:{port}/echo", "x=1")
  打印(hp["响应体"])
  设 hj 为 HTTP发送JSON("http://127.0.0.1:{port}/json-echo", "POST", ["a": 2])
  打印(hj["received"]["a"])
  尝试:
    设 bad 为 HTTP获取("http://127.0.0.1:{port}/status404")
    打印(bad["状态码"])
  捕获 异常 ex2:
    打印("http-error")
  打印(HTTP检查状态码(404))
  设 hu 为 HTTP解析URL("http://example.com:8080/a?x=1#f")
  打印(hu["域名"])
  打印(hu["路径"])
  打印(hu["查询"])
  打印(HTTP构建查询参数(["a": "1", "b": "2"]))

  # 网络门面：URL/IP/端口检查（URL 编码/解码按 ASCII 对拍）
  打印(URL编码("a b"))
  打印(URL解码("a%20b"))
  打印(IPv4地址检查("127.0.0.1"))
  打印(IPv4地址检查("999.1.1.1") == 假)
  打印(IP地址类型("::1"))
  设 nu 为 URL解析("http://example.com:8080/a?x=1#f")
  打印(nu["主机"])
  打印(nu["端口"])
  打印(nu["路径"])
  打印(nu["查询"])
  打印(端口检查("127.0.0.1", {port}))
  打印("DONE")
'''


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_http_plain_src_native_parity_and_keepalive(tmp_path, loopback):
    srv, port = loopback
    prog = _write(tmp_path / "probe_http_3c1.light", _program(port))

    # 原生腿（本地回环，无外网）
    r = nr.run_native_file(str(prog), stdlib_dir=str(REPO / "stdlib"), timeout=300, optimize_level=0)
    assert r["rc"] == 0, (r.get("stderr") or "")[-3000:]
    native_out = r["stdout"]
    native_lines = native_out.strip().splitlines()
    assert native_lines[-1] == "DONE"
    assert "timeout" in native_lines
    assert "http-error" in native_lines
    assert "hello-light" in native_lines
    assert "hello-world" in native_lines

    # 连接复用判据：reuse1/reuse2 由同一 TCP 客户端端口发出
    native_log = list(srv.log)
    reuse_ports = [p for path, p in native_log if path in ("/reuse1", "/reuse2")]
    assert len(reuse_ports) == 2, native_log
    assert reuse_ports[0] == reuse_ports[1], f"连接未复用: {native_log}"

    # src 腿对拍（同一程序、同一本地服务器，换新连接不影响输出）
    srv.log.clear()
    env = os.environ.copy()
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    p = subprocess.run(
        [sys.executable, "cli/light.py", "run", "--backend", "src", str(prog)],
        cwd=str(REPO), capture_output=True, text=True, timeout=180, env=env,
    )
    assert p.returncode == 0, p.stderr
    src_lines = [ln.rstrip("\r") for ln in p.stdout.replace("\r\n", "\n").strip().splitlines()]
    assert src_lines == native_lines, (
        "原生与 src 输出不一致\nnative=" + repr(native_lines) + "\nsrc=" + repr(src_lines)
    )
    # 正向/负向/边界行均被实际断言覆盖
    assert native_lines.count("timeout") >= 1
    assert "未找到" in native_lines
    assert "abc" in native_lines
    assert "POST:name=light&x=1" in native_lines
    assert "a=1&b=2" in native_lines
    assert len(native_lines) >= 35


def test_socket_facade_loopback_native(tmp_path):
    # Python 回环 echo 服务端：验证原生 socket 客户端 connect/send/recv
    echo_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    echo_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    echo_srv.bind(("127.0.0.1", 0))
    echo_srv.listen(1)
    echo_port = echo_srv.getsockname()[1]

    def echo_server():
        conn, _ = echo_srv.accept()
        try:
            data = conn.recv(64)
            conn.sendall(data)
        finally:
            conn.close()
            echo_srv.close()

    th = threading.Thread(target=echo_server, daemon=True)
    th.start()

    # Python 客户端：验证原生 socket 服务端 bind/listen/accept/recv/send。
    # 先占一个空闲端口再关闭，避免与原生 bind 抢同一端口；客户端重试等待原生编译+启动。
    probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe_sock.bind(("127.0.0.1", 0))
    srv_port = probe_sock.getsockname()[1]
    probe_sock.close()
    client_result = {}

    def py_client():
        deadline = time.time() + 90
        c = None
        while time.time() < deadline:
            try:
                c = socket.create_connection(("127.0.0.1", srv_port), timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        if c is None:
            client_result["error"] = "connect timeout"
            return
        try:
            c.settimeout(5)
            c.sendall(b"hi")
            client_result["reply"] = c.recv(16)
        finally:
            c.close()

    th2 = threading.Thread(target=py_client, daemon=True)
    th2.start()

    program = f'''导入 socket
段落 主:
  打印(socket.AF_INET() == 2)
  打印(socket.SOCK_STREAM() == 1)
  设 c 为 socket.创建(2, 1)
  打印(socket.连接(c, "127.0.0.1", {echo_port}) == 0)
  打印(socket.发送(c, "ping") == 4)
  打印(socket.recv(c, 16) == "ping")
  socket.关闭(c)

  设 s 为 socket.socket(2, 1)
  socket.bind(s, "127.0.0.1", {srv_port})
  socket.listen(s, 1)
  设 fd 为 socket.accept(s)
  打印(fd >= 0)
  设 got 为 socket.recv(fd, 16)
  打印(got == "hi")
  socket.发送(fd, "ok")
  socket.关闭(fd)
  socket.关闭(s)
  打印("SOCK-DONE")
'''
    prog = _write(tmp_path / "probe_socket_3c1.light", program)
    r = nr.run_native_file(str(prog), stdlib_dir=str(REPO / "stdlib"), timeout=120, optimize_level=0)
    assert r["rc"] == 0, (r.get("stderr") or "")[-2000:]
    lines = r["stdout"].strip().splitlines()
    assert lines == ["真"] * 7 + ["SOCK-DONE"], lines
    th.join(timeout=5)
    th2.join(timeout=5)
    assert client_result.get("reply") == b"ok"


def test_http_3c1_static_boundaries():
    for name in ("HTTP.light", "网络请求.light", "网络.light", "socket.light", "HTTP服务端.light"):
        text = (REPO / "stdlib" / name).read_text(encoding="utf-8")
        code = "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
        for banned in ("import requests", "import urllib", "import asyncio", "导入 requests", "导入 urllib"):
            assert banned not in code, (name, banned)
        # Python/src 腿需要同名 .py 优先（HTTP/网络/网络请求），不得在前两行写纯光明魔数
        if name in ("HTTP.light", "网络.light", "网络请求.light"):
            head = "\n".join(text.splitlines()[:2])
            assert "纯光明实现" not in head, name
    # 连接复用与边界解析实现存在
    req = (REPO / "stdlib" / "网络请求.light").read_text(encoding="utf-8")
    for token in ("_连接池", "keep-alive", "_响应已完整", "_chunked结束位置", "Connection"):
        assert token in req, token
    net = (REPO / "stdlib" / "网络.light").read_text(encoding="utf-8")
    assert "主机名解析：原生门面不支持" in net
    assert "抛出 运行时错误" in net
