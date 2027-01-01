# -*- coding: utf-8 -*-
"""T-1811 debug-adapter 协议级回归：seq / 单 CRLF 帧头 / 解耦 stdout / 递归反证。"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ADAPTER = REPO / "debug-adapter" / "light_debug_adapter.py"


def _load_adapter_module():
    spec = importlib.util.spec_from_file_location("light_debug_adapter_proto_test", ADAPTER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _encode(obj) -> bytes:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


class _ProtoClient:
    """严格按字节解析 DAP 帧，并保留原始字节流用于帧头断言。"""

    def __init__(self, cmd, cwd):
        self.proc = subprocess.Popen(
            cmd, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.raw = bytearray()
        self.buf = bytearray()
        self.q = queue.Queue()
        self.messages = []
        self._seq = 0
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        fd = self.proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except Exception:
                break
            if not chunk:
                break
            self.raw.extend(chunk)
            self.q.put(chunk)

    def send(self, command, args=None):
        self._seq += 1
        msg = {"seq": self._seq, "type": "request", "command": command, "arguments": args or {}}
        self.proc.stdin.write(_encode(msg))
        self.proc.stdin.flush()
        return self._seq

    def _pump(self, timeout):
        try:
            chunk = self.q.get(timeout=timeout)
        except queue.Empty:
            return False
        self.buf.extend(chunk)
        self._parse()
        return True

    def _parse(self):
        while True:
            he = self.buf.find(b"\r\n\r\n")
            if he < 0:
                return
            head = bytes(self.buf[:he]).decode("ascii", "replace")
            length = None
            for line in head.split("\r\n"):
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
            if length is None:
                del self.buf[: he + 4]
                continue
            end = he + 4 + length
            if len(self.buf) < end:
                return
            body = bytes(self.buf[he + 4:end])
            del self.buf[:end]
            try:
                self.messages.append(json.loads(body.decode("utf-8")))
            except Exception:
                pass

    def wait_for(self, pred, timeout=45.0):
        end = time.time() + timeout
        while time.time() < end:
            for m in self.messages:
                if pred(m):
                    return m
            self._pump(min(0.2, max(0.01, end - time.time())))
        for m in self.messages:
            if pred(m):
                return m
        return None

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=2)
        except Exception:
            pass


def test_send_message_decoupled_from_captured_stdout(monkeypatch):
    """反证：sys.stdout 被替换为会爆炸的捕获对象后，_send_message 仍只走原始协议通道。"""
    mod = _load_adapter_module()
    sink = io.BytesIO()
    monkeypatch.setattr(mod, "_PROTO_OUT", sink)

    class TrapStdout:
        def write(self, *a, **k):
            raise AssertionError("协议输出不得再经过 sys.stdout")

        def flush(self):
            raise AssertionError("协议输出不得再 flush 被捕获的 sys.stdout")

    monkeypatch.setattr(sys, "stdout", TrapStdout())
    adapter = mod.DebugAdapter()
    adapter.send_event("output", {"category": "stdout", "output": "你好\n"})
    adapter.send_event("stopped", {"reason": "breakpoint", "threadId": 1})

    raw = sink.getvalue()
    assert b"\r\r\n" not in raw
    assert raw.startswith(b"Content-Length: ")
    assert b"\r\n\r\n" in raw
    head, body = raw.split(b"\r\n\r\n", 1)
    length = int(head.split(b":", 1)[1].strip())
    first = json.loads(body[:length].decode("utf-8"))
    second = json.loads(body[length:].split(b"\r\n\r\n", 1)[1].decode("utf-8"))
    assert first["type"] == "event" and first["seq"] == 1
    assert second["seq"] == 2 > first["seq"]
    # Content-Length 按 UTF-8 字节长度计算
    assert length == len(body[:length])


def test_protocol_session_seq_crlf_launch_stopped_output(tmp_path):
    """起子进程走 initialize→launch→setBreakpoints→configurationDone，断言协议细节。"""
    if not ADAPTER.is_file():
        pytest.skip("环境缺少 debug-adapter/light_debug_adapter.py")
    prog = tmp_path / "mini.light"
    prog.write_text("设 甲 为 41\n印(甲)\n设 乙 为 1\n印(乙)\n", encoding="utf-8")

    c = _ProtoClient([sys.executable, str(ADAPTER)], REPO)
    try:
        req = c.send("initialize", {"clientID": "proto-test", "adapterID": "light"})
        init_resp = c.wait_for(lambda m: m.get("type") == "response" and m.get("request_seq") == req)
        assert init_resp and init_resp.get("success") is True

        req = c.send("launch", {"program": str(prog)})
        launch_resp = c.wait_for(lambda m: m.get("type") == "response" and m.get("request_seq") == req)
        assert launch_resp and launch_resp.get("success") is True

        req = c.send("setBreakpoints", {
            "source": {"path": str(prog)},
            "breakpoints": [{"line": 2}],
        })
        bp_resp = c.wait_for(lambda m: m.get("type") == "response" and m.get("request_seq") == req)
        assert bp_resp and bp_resp.get("success") is True

        req = c.send("configurationDone", {})
        cfg_resp = c.wait_for(lambda m: m.get("type") == "response" and m.get("request_seq") == req)
        assert cfg_resp and cfg_resp.get("success") is True

        stopped = c.wait_for(lambda m: m.get("type") == "event" and m.get("event") == "stopped", timeout=45.0)
        assert stopped is not None, "launch 后未收到 stopped 事件"

        req = c.send("stackTrace", {"threadId": 1})
        stack = c.wait_for(lambda m: m.get("type") == "response" and m.get("request_seq") == req)
        assert stack and stack.get("success") is True
        frames = ((stack.get("body") or {}).get("stackFrames") or [])
        assert frames and frames[0].get("line") == 2

        req = c.send("continue", {"threadId": 1})
        assert c.wait_for(lambda m: m.get("type") == "response" and m.get("request_seq") == req)

        term = c.wait_for(lambda m: m.get("type") == "event" and m.get("event") == "terminated", timeout=20.0)
        assert term is not None, "continue 后未收到 terminated 事件"

        # 输出事件存在（程序 print 被捕获后转发；不再是递归爆栈）
        outputs = [m for m in c.messages if m.get("type") == "event" and m.get("event") == "output"]
        combined = "".join((m.get("body") or {}).get("output", "") for m in outputs)
        assert "41" in combined

        # 每条 response/event 都有递增 seq
        seqs = [m.get("seq") for m in c.messages if m.get("type") in ("response", "event")]
        assert all(isinstance(s, int) for s in seqs), seqs
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), seqs

        # 严格帧头：只允许 CRLF，不允许 \r\r\n
        raw = bytes(c.raw)
        assert b"Content-Length:" in raw
        assert b"\r\r\n" not in raw
        assert b"\r\n\r\n" in raw
    finally:
        c.close()
    err = b""
    try:
        if c.proc.stderr:
            err = c.proc.stderr.read()
    except Exception:
        pass
    assert b"RecursionError" not in err
