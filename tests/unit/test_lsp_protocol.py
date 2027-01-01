# -*- coding: utf-8 -*-
"""T-1812 LSP stdio 协议级单测：按字节分帧 / 无双重包装 / 二进制输出 / 交互式读循环。

既有同名协议测试在 tests/test_lsp_protocol.py（覆盖 lsp_protocol.light 协议层）；
本文件覆盖 `lsp/light_lsp.py::main` 的 stdio 入口修复，重点回归非 ASCII 载荷。
"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LSP_MAIN = REPO / "lsp" / "light_lsp_main.py"


def _encode(obj) -> bytes:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


class _LspProc:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(LSP_MAIN), "--stdio"], cwd=str(REPO),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.buf = bytearray()
        self.raw = bytearray()
        self.frames = []

    def send(self, obj):
        self.proc.stdin.write(_encode(obj))
        self.proc.stdin.flush()

    def read_frame(self, timeout=20.0):
        fd = self.proc.stdout.fileno()
        end = time.time() + timeout
        while True:
            he = self.buf.find(b"\r\n\r\n")
            if he >= 0:
                head = bytes(self.buf[:he]).decode("ascii", "replace")
                length = None
                for line in head.splitlines():
                    if line.lower().startswith("content-length:"):
                        length = int(line.split(":", 1)[1].strip())
                if length is not None and len(self.buf) >= he + 4 + length:
                    body = bytes(self.buf[he + 4:he + 4 + length])
                    del self.buf[:he + 4 + length]
                    return json.loads(body.decode("utf-8"))
            remain = end - time.time()
            if remain <= 0:
                return None
            ready, _, _ = select.select([fd], [], [], min(remain, 0.2))
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    return None
                self.raw.extend(chunk)
                self.buf.extend(chunk)

    def request(self, obj, req_id, timeout=20.0):
        self.send(obj)
        end = time.time() + timeout
        while time.time() < end:
            msg = self.read_frame(max(0.1, end - time.time()))
            if msg is None:
                return None
            self.frames.append(msg)
            if isinstance(msg, dict) and msg.get("id") == req_id and ("result" in msg or "error" in msg):
                return msg
        return None

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=3)
        except Exception:
            pass


def test_lsp_interactive_initialize_raw_utf8_and_top_level_response():
    """交互式逐请求（不关 stdin）：initialize 立即响应；响应顶层 id/result 且 result.capabilities 存在。"""
    c = _LspProc()
    try:
        resp = c.request({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"processId": os.getpid(), "rootUri": "file:///x", "capabilities": {}}}, 1)
        assert resp is not None, "initialize 未及时响应（read(4096) 阻塞或服务端崩溃）"
        assert resp.get("jsonrpc") == "2.0" and resp.get("id") == 1
        assert isinstance(resp.get("result"), dict)
        assert isinstance(resp["result"].get("capabilities"), dict)
        # 不是双重包装：result 里不再嵌一个 jsonrpc/result 响应
        assert not (resp["result"].get("jsonrpc") == "2.0" and "result" in resp["result"])
        assert b"\r\r\n" not in bytes(c.raw)

        # 非 ASCII 原始载荷（raw UTF-8，不 ensure_ascii）可继续发后续请求
        text = '设 名字 为 "光明测试"\n印(名字)\n'
        uri = "file:///tmp/非ASCII_测试.light"
        c.send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        c.send({"jsonrpc": "2.0", "method": "textDocument/didOpen",
                "params": {"textDocument": {"uri": uri, "languageId": "light", "version": 1, "text": text}}})
        def_resp = c.request({"jsonrpc": "2.0", "id": 2, "method": "textDocument/definition",
                              "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 3}}}, 2)
        assert def_resp is not None and def_resp.get("id") == 2
        loc = def_resp.get("result")
        assert isinstance(loc, (dict, list)) and loc, def_resp
        shut = c.request({"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": None}, 3)
        assert shut and shut.get("result") is None
        c.send({"jsonrpc": "2.0", "method": "exit", "params": {}})
        c.proc.stdin.close()
        assert c.proc.wait(timeout=10) == 0
    finally:
        c.close()


def test_lsp_frame_header_binary_bytes_no_double_crlf():
    """帧头以字节写：单 CRLF，Content-Length 取 UTF-8 字节长度。"""
    c = _LspProc()
    try:
        resp = c.request({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"processId": os.getpid(), "rootUri": "file:///x", "capabilities": {}}}, 1)
        assert resp is not None
        raw = bytes(c.raw)
        assert raw.startswith(b"Content-Length: ")
        assert b"\r\n\r\n" in raw
        assert b"\r\r\n" not in raw
        head = raw.split(b"\r\n\r\n", 1)[0]
        n = int(head.split(b":", 1)[1].strip())
        # 原始字节中的正文长度与头一致（UTF-8 字节数）
        assert len(raw.split(b"\r\n\r\n", 1)[1]) >= n
    finally:
        c.close()
