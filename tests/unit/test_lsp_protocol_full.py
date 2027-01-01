# -*- coding: utf-8 -*-
"""T-1812 LSP 全协议回归：initialize/completion/definition/shutdown + 非 ASCII 中文内容。"""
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


def _enc(obj):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


def test_lsp_full_session_with_chinese_payload():
    proc = subprocess.Popen(
        [sys.executable, str(LSP_MAIN), "--stdio"], cwd=str(REPO),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    buf = bytearray()
    raw = bytearray()

    def read_frame(timeout=20.0):
        fd = proc.stdout.fileno()
        end = time.time() + timeout
        while True:
            he = buf.find(b"\r\n\r\n")
            if he >= 0:
                head = bytes(buf[:he]).decode("ascii", "replace")
                n = None
                for line in head.splitlines():
                    if line.lower().startswith("content-length:"):
                        n = int(line.split(":", 1)[1].strip())
                if n is not None and len(buf) >= he + 4 + n:
                    body = bytes(buf[he + 4:he + 4 + n])
                    del buf[:he + 4 + n]
                    return json.loads(body.decode("utf-8"))
            remain = end - time.time()
            if remain <= 0:
                return None
            r, _, _ = select.select([fd], [], [], min(remain, 0.2))
            if r:
                ch = os.read(fd, 65536)
                if not ch:
                    return None
                raw.extend(ch)
                buf.extend(ch)

    def send(obj):
        proc.stdin.write(_enc(obj))
        proc.stdin.flush()

    def req(obj, rid):
        send(obj)
        end = time.time() + 20
        while time.time() < end:
            m = read_frame(max(0.1, end - time.time()))
            if m is None:
                return None
            if isinstance(m, dict) and m.get("id") == rid:
                return m
        return None

    try:
        init = req({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"processId": os.getpid(), "capabilities": {}}}, 1)
        assert init and init.get("result", {}).get("capabilities")
        uri = "file:///tmp/协议全量_中文.light"
        text = '设 甲 为 15\n设 乙 为 4\n印(甲 + 乙)\n'
        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        send({"jsonrpc": "2.0", "method": "textDocument/didOpen",
              "params": {"textDocument": {"uri": uri, "languageId": "light", "version": 1, "text": text}}})
        comp = req({"jsonrpc": "2.0", "id": 2, "method": "textDocument/completion",
                    "params": {"textDocument": {"uri": uri}, "position": {"line": 0, "character": 5}}}, 2)
        assert comp is not None
        res = comp.get("result")
        items = res.get("items") if isinstance(res, dict) else res
        assert isinstance(items, list) and items
        d = req({"jsonrpc": "2.0", "id": 3, "method": "textDocument/definition",
                 "params": {"textDocument": {"uri": uri}, "position": {"line": 2, "character": 3}}}, 3)
        assert d is not None and isinstance(d.get("result"), (dict, list))
        shut = req({"jsonrpc": "2.0", "id": 4, "method": "shutdown", "params": None}, 4)
        assert shut and shut.get("result") is None
        send({"jsonrpc": "2.0", "method": "exit", "params": {}})
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
        raw_bytes = bytes(raw)
        assert b"\r\r\n" not in raw_bytes
        assert b"\r\n\r\n" in raw_bytes
    finally:
        if proc.poll() is None:
            proc.kill()
