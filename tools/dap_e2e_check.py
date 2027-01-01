#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DAP 断点/单步/变量 3 例协议级端到端实测（2027 Q1 1.8 验收面）。

以子进程方式起 ``python debug-adapter/light_debug_adapter.py``，按 DAP 协议（Content-Length
分帧 JSON）走：initialize → launch（跑示例 .light）→ setBreakpoints → configurationDone →
wait stopped → stackTrace / scopes / variables → next → wait stopped（行号推进）→ continue →
wait terminated/exited。

3 个用例：
  1. 断点命中：stopped 事件到达且栈顶行 == 断点行；
  2. 单步 next 后行号推进：第二次 stopped 的栈顶行 > 第一次；
  3. 变量查看：variables 返回非空且含预期变量名。

不修改 ``debug-adapter/`` 实现与既有测试；若实现缺口导致失败，如实记入结果 JSON 与报告。

用法::

    python tools/dap_e2e_check.py           # 中文摘要
    python tools/dap_e2e_check.py --json    # 结构化 JSON
    python tools/dap_e2e_check.py --out r.json
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

SCHEMA = "light.dap_e2e_check/v1"

CASES = [
    {
        "name": "断点命中",
        "file": "examples/L0_core/02_设_变量.light",
        "breakpoint_line": 9,   # 印(名称)
        "expect_variable": "名称",
        "kind": "breakpoint",
    },
    {
        "name": "单步推进",
        "file": "examples/L1_baihua/02_计算.light",
        "breakpoint_line": 10,  # 打印 "甲 + 乙 = ", 甲 + 乙
        "expect_variable": "甲",
        "kind": "step",
    },
    {
        "name": "变量查看",
        "file": "examples/L1_baihua/02_计算.light",
        "breakpoint_line": 10,
        "expect_variable": "甲",
        "kind": "variables",
    },
]

BOUNDARIES = [
    "协议级 stdio 实测，不等于 VS Code GUI 人工验收；GUI 手工验收如需真做另记待执行",
    "T-1811 修复后复跑：协议级判定口径不变；最早启动需加载 stdlib 转译（约 10s），默认单步等待超时调到 60s",
]


def encode_message(obj) -> bytes:
    body = json.dumps(obj, ensure_ascii=True).encode("utf-8")
    return b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body


def parse_frames(data: bytes):
    """解析 DAP Content-Length 分帧（容忍 Windows 文本模式 \\r\\r\\n）。"""
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    text = text.replace("\r\r\n", "\n").replace("\r\n", "\n")
    out = []
    for m in re.finditer(r"Content-Length:\s*(\d+)\s*\n", text):
        start = m.end()
        while start < len(text) and text[start] in "\r\n":
            start += 1
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
            out.append(obj)
        except Exception:
            continue
    return out


# ---------------- 判定函数（可单测） ----------------
def judge_stopped(events):
    """检查事件序列是否收到 stopped 事件。"""
    for e in events or []:
        if isinstance(e, dict) and e.get("type") == "event" and e.get("event") == "stopped":
            return {"ok": True, "event": e, "reason": ""}
    return {"ok": False, "event": None, "reason": "未收到 stopped 事件"}


def judge_breakpoint_hit(events, stack_line, breakpoint_line):
    """断点命中：收到 stopped 且栈顶行 == 断点行。"""
    st = judge_stopped(events)
    if not st["ok"]:
        return {"ok": False, "reason": st["reason"]}
    if not isinstance(stack_line, int):
        return {"ok": False, "reason": "stackTrace 未返回有效行号"}
    if stack_line != breakpoint_line:
        return {"ok": False, "reason": f"停在行 {stack_line}，不是断点行 {breakpoint_line}"}
    return {"ok": True, "reason": ""}


def judge_line_advanced(before_line, after_line):
    """单步推进：next 之后行号严格增大。"""
    if not isinstance(before_line, int) or not isinstance(after_line, int):
        return {"ok": False, "reason": "缺少单步前后行号"}
    if after_line <= before_line:
        return {"ok": False, "reason": f"行号未推进（{before_line} → {after_line}）"}
    return {"ok": True, "reason": ""}


def judge_variables(variables_response, expected_name):
    """变量查看：variables 返回非空且含预期变量。"""
    body = variables_response.get("body") if isinstance(variables_response, dict) else None
    variables = body.get("variables") if isinstance(body, dict) else None
    if not isinstance(variables, list) or not variables:
        return {"ok": False, "count": 0, "names": [], "reason": "variables 返回空"}
    names = [v.get("name") for v in variables if isinstance(v, dict)]
    if expected_name not in names:
        return {"ok": False, "count": len(variables), "names": names[:20],
                "reason": f"variables 未包含预期变量 {expected_name!r}"}
    return {"ok": True, "count": len(variables), "names": names[:20], "reason": ""}


# ---------------- DAP 客户端 ----------------
class DapClient:
    def __init__(self, adapter: Path, cwd: Path, py_exe: str = None):
        self.proc = subprocess.Popen(
            [py_exe or sys.executable, str(adapter)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(cwd),
        )
        self.seq = 0
        self.events = []
        self.messages = []
        self._q = queue.Queue()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self):
        buf = b""
        while True:
            try:
                ch = self.proc.stdout.read(1)
            except Exception:
                break
            if not ch:
                break
            buf += ch
            while True:
                # 兼容标准 DAP 的 CRLF 帧头，以及历史 Windows 文本模式产生的 \r\r\n
                norm = buf.replace(b"\r\r\n", b"\n").replace(b"\r\n", b"\n")
                p = norm.find(b"Content-Length:")
                if p < 0:
                    break
                he = norm.find(b"\n\n", p)
                if he < 0:
                    break
                try:
                    length = int(norm[p + 15:he].split(b"\n")[0].strip())
                except Exception:
                    buf = norm[he + 2:]
                    continue
                body = norm[he + 2:]
                if len(body) < length:
                    break
                raw = body[:length]
                try:
                    msg = json.loads(raw.decode("utf-8", "replace"))
                    self._q.put(msg)
                except Exception:
                    pass
                buf = body[length:]

    def send(self, command, args=None):
        self.seq += 1
        msg = {"seq": self.seq, "type": "request", "command": command, "arguments": args or {}}
        try:
            self.proc.stdin.write(encode_message(msg))
            self.proc.stdin.flush()
        except Exception:
            return self.seq
        return self.seq

    def _drain(self, timeout=0.2):
        end = time.time() + timeout
        while time.time() < end:
            try:
                m = self._q.get(timeout=0.05)
            except queue.Empty:
                continue
            self.messages.append(m)
            if isinstance(m, dict) and m.get("type") == "event":
                self.events.append(m)

    def wait_response(self, req_seq, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            for m in self.messages:
                if isinstance(m, dict) and m.get("type") == "response" and m.get("request_seq") == req_seq:
                    return m
            self._drain(0.1)
        return None

    def wait_event(self, name, timeout=5.0, start=0):
        end = time.time() + timeout
        while time.time() < end:
            for e in self.events[start:]:
                if e.get("event") == name:
                    return e
            if self.proc.poll() is not None and self._q.empty():
                break
            self._drain(0.1)
        for e in self.events[start:]:
            if e.get("event") == name:
                return e
        return None

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=1.0)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            self._thread.join(timeout=1.0)
        except Exception:
            pass


def _send_and_wait(c: DapClient, command, args, timeout=4.0):
    seq = c.send(command, args)
    return seq, c.wait_response(seq, timeout=timeout)


def _top_frame_line(stack_resp):
    if not isinstance(stack_resp, dict):
        return None
    body = stack_resp.get("body") or {}
    frames = body.get("stackFrames") or []
    if frames and isinstance(frames[0], dict):
        return frames[0].get("line")
    return None


def run_case(adapter: Path, root: Path, case: dict, timeout: float = 60.0):
    path = root / case["file"]
    result = {
        "name": case["name"],
        "file": case["file"],
        "breakpoint_line": case["breakpoint_line"],
        "sequence": [],
        "events": [],
        "responses": {},
        "stopped": None,
        "line_before": None,
        "line_after": None,
        "variables": None,
        "checks": {},
        "failure_reasons": [],
        "passed": False,
    }
    if not path.is_file():
        result["failure_reasons"].append(f"示例文件不存在: {path}")
        return result
    c = DapClient(adapter, root)
    try:
        # 1. initialize
        req, resp = _send_and_wait(c, "initialize", {"clientID": "light-e2e", "adapterID": "light"}, timeout)
        result["sequence"].append("initialize")
        result["responses"]["initialize"] = bool(resp and resp.get("success"))
        # 2. launch
        req, resp = _send_and_wait(c, "launch", {"program": str(path)}, timeout)
        result["sequence"].append("launch")
        result["responses"]["launch"] = bool(resp and resp.get("success"))
        # 3. setBreakpoints
        req, resp = _send_and_wait(c, "setBreakpoints", {
            "source": {"path": str(path)},
            "breakpoints": [{"line": case["breakpoint_line"]}],
        }, timeout=2.0 if not c.alive() else timeout)
        result["sequence"].append("setBreakpoints")
        result["responses"]["setBreakpoints"] = bool(resp and resp.get("success"))
        # 4. configurationDone
        req, resp = _send_and_wait(c, "configurationDone", {}, timeout=2.0 if not c.alive() else timeout)
        result["sequence"].append("configurationDone")
        result["responses"]["configurationDone"] = bool(resp and resp.get("success"))

        ev_start = 0
        stopped = c.wait_event("stopped", timeout=0.5 if not c.alive() else timeout, start=ev_start)
        result["stopped"] = stopped

        if stopped is not None:
            ev_start = len(c.events)
            req, stack1 = _send_and_wait(c, "stackTrace", {"threadId": 1}, timeout)
            result["responses"]["stackTrace_1"] = bool(stack1 and stack1.get("success"))
            line1 = _top_frame_line(stack1)
            result["line_before"] = line1
            frames = ((stack1 or {}).get("body") or {}).get("stackFrames") or []
            if frames:
                fid = frames[0].get("id")
                req, scopes = _send_and_wait(c, "scopes", {"frameId": fid}, timeout)
                result["responses"]["scopes"] = bool(scopes and scopes.get("success"))
                scope_list = ((scopes or {}).get("body") or {}).get("scopes") or []
                if scope_list:
                    vref = scope_list[0].get("variablesReference")
                    req, variables = _send_and_wait(c, "variables", {"variablesReference": vref}, timeout)
                    result["responses"]["variables"] = bool(variables and variables.get("success"))
                    result["variables"] = variables
            # next
            req, _ = _send_and_wait(c, "next", {"threadId": 1}, timeout)
            result["responses"]["next"] = _ is not None
            stopped2 = c.wait_event("stopped", timeout=timeout, start=ev_start)
            if stopped2 is not None:
                ev_start = len(c.events)
                req, stack2 = _send_and_wait(c, "stackTrace", {"threadId": 1}, timeout)
                result["responses"]["stackTrace_2"] = bool(stack2 and stack2.get("success"))
                result["line_after"] = _top_frame_line(stack2)
            else:
                result["failure_reasons"].append("next 后未收到第二次 stopped 事件")
            # continue
            req, _ = _send_and_wait(c, "continue", {"threadId": 1}, timeout)
            result["responses"]["continue"] = _ is not None
            term = c.wait_event("terminated", timeout=2.0, start=ev_start)
            if term is None:
                term = c.wait_event("exited", timeout=0.5, start=ev_start)
            result["terminated_seen"] = term is not None

        result["events"] = [e.get("event") for e in c.events]
        result["adapter_alive_at_end"] = c.alive()
    finally:
        c.close()
    try:
        if c.proc.stderr:
            stderr = c.proc.stderr.read().decode("utf-8", "replace")
        else:
            stderr = ""
    except Exception:
        stderr = ""
    result["adapter_exit_code"] = c.proc.poll()
    result["stderr_tail"] = stderr[-1200:]

    # 判定
    kind = case["kind"]
    stopped_judge = judge_stopped(c.events)
    result["checks"]["stopped_seen"] = stopped_judge
    if not stopped_judge["ok"]:
        result["failure_reasons"].append(stopped_judge["reason"])
    if not result["responses"].get("launch"):
        result["failure_reasons"].append("launch 请求未收到成功响应（适配器可能已崩溃）")

    line_for_bp = result["line_before"]
    hit = judge_breakpoint_hit(c.events, line_for_bp, case["breakpoint_line"])
    result["checks"]["breakpoint_hit"] = hit
    advance = judge_line_advanced(result["line_before"], result["line_after"])
    result["checks"]["line_advanced"] = advance
    var = judge_variables(result["variables"], case["expect_variable"])
    result["checks"]["variables_expect"] = var

    if kind == "breakpoint":
        result["passed"] = bool(hit["ok"])
        if not hit["ok"] and hit["reason"] not in result["failure_reasons"]:
            result["failure_reasons"].append(hit["reason"])
    elif kind == "step":
        result["passed"] = bool(hit["ok"] and advance["ok"])
        if not advance["ok"]:
            result["failure_reasons"].append(advance["reason"])
    elif kind == "variables":
        result["passed"] = bool(hit["ok"] and var["ok"])
        if not var["ok"]:
            result["failure_reasons"].append(var["reason"])
    result["failure_reasons"] = list(dict.fromkeys(result["failure_reasons"]))
    return result


def run_all(root: Path, adapter: Path = None, timeout: float = 60.0):
    root = root.resolve()
    adapter = Path(adapter) if adapter else root / "debug-adapter" / "light_debug_adapter.py"
    cases = [run_case(adapter, root, c, timeout=timeout) for c in CASES]
    passed = sum(1 for c in cases if c["passed"])
    return {
        "schema": SCHEMA,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(root),
        "adapter": str(adapter),
        "cases": cases,
        "summary": {"total": len(cases), "passed": passed, "failed": len(cases) - passed, "ok": passed == len(cases)},
        "boundaries": BOUNDARIES,
    }


def print_summary(result: dict):
    print(f"[DAP 实测] 适配器: {result['adapter']}")
    for c in result["cases"]:
        mark = "PASS" if c["passed"] else "FAIL"
        print(f"  [{mark}] {c['name']}  脚本={c['file']}  断点行={c['breakpoint_line']}")
        print(f"       事件序列={c['events']}  responses={c['responses']}")
        print(f"       行号变化: {c['line_before']} -> {c['line_after']}  variables={'有' if c['variables'] else '无'}")
        for r in c["failure_reasons"]:
            print(f"       ✗ {r}")
    s = result["summary"]
    print(f"[DAP 实测] 结论: {s['passed']}/{s['total']} 通过（{'PASS' if s['ok'] else 'FAIL'}）")
    print("[DAP 实测] 诚实边界: 协议级 stdio 实测，不等于 VS Code GUI 人工验收；失败项见报告。")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="DAP 断点/单步/变量 3 例协议级实测")
    ap.add_argument("--root", default=None, help="light 仓根（默认本脚本上一级）")
    ap.add_argument("--json", action="store_true", help="输出结构化 JSON")
    ap.add_argument("--out", default=None, help="把 JSON 结果另存到文件")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args(argv)
    try:
        root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[1]
        result = run_all(root, timeout=args.timeout)
    except Exception as e:  # noqa: BLE001
        if args.json:
            print(json.dumps({"schema": SCHEMA, "ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        else:
            print(f"[DAP 实测] 错误: {e}")
        return 2
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_summary(result)
    return 0 if result["summary"]["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
