#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LSP 补全/跳转协议级端到端实测（2027 Q1 1.8 验收面）。

以子进程方式启动 ``python lsp/light_lsp_main.py --stdio``，按 LSP 协议（Content-Length
分帧 JSON-RPC）完成 initialize → initialized → textDocument/didOpen（读真实示例文件）→
textDocument/completion → textDocument/definition → shutdown → exit，并在 3 个真实示例上
断言：completion 返回非空项（item 含 label）；definition 返回定位（uri + range，行号落在该文件内）。

用法::

    python tools/lsp_e2e_check.py                 # 中文摘要（exit 0/1）
    python tools/lsp_e2e_check.py --json          # 结构化 JSON
    python tools/lsp_e2e_check.py --root PATH --out out.json

实现备注（不修改 lsp/ 实现，仅记录实测边界）：
* 服务端 ``_light_lsp.py::main`` 把 Content-Length 按字节数读取、却按解码后的字符切片，
  因此非 ASCII 文本直接发会导致后续帧 JSON "Extra data"；本脚本用 ``ensure_ascii=True``
  传输 JSON（同义 ASCII 转义），使字节数==字符数，协议语义不变。
* 服务端 handle_request 返回完整 JSON-RPC 响应，stdio 入口再包一层 result；本脚本
  ``unwrap_response`` 逐层拆到内层响应后取 result。
* 服务端 stdout 以 Windows 文本模式写出 ``\\r\\n`` 会被转成 ``\\r\\r\\n``；``parse_frames``
  先归一化行尾再按 Content-Length 正则解析。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCHEMA = "light.lsp_e2e_check/v1"

# 3 个真实示例：至少覆盖 L0_core / L1_baihua / 多文件示例目录 real_project
CASES = [
    {
        "name": "L0_core_设变量",
        "file": "examples/L0_core/02_设_变量.light",
        "completion": {"line": 4, "character": 5},
        "definition": {"line": 9, "word": "名称"},  # 使用处：印(名称)
    },
    {
        "name": "L1_baihua_计算",
        "file": "examples/L1_baihua/02_计算.light",
        "completion": {"line": 0, "character": 8},
        "definition": {"line": 8, "word": "甲"},  # 使用处：打印 "甲=15, 乙=4"
    },
    {
        "name": "real_project_主程序",
        "file": "examples/real_project/主程序.light",
        "completion": {"line": 0, "character": 53},
        "definition": {"line": 25, "word": "学生"},  # 使用处：遍 人 于 学生:
    },
]

BOUNDARIES = [
    "协议级 stdio 实测，不等于人工在 VS Code 界面点击验收（GUI 手工验收如需真做另记待执行）",
    "服务端 Content-Length 按字符切片：非 ASCII 文本须 ensure_ascii=True 传输（脚本已规避，lsp/ 实现未改）",
    "completion 为文件内单次请求的静态返回，不代表所有上下文补全质量",
]


def encode_message(obj) -> bytes:
    body = json.dumps(obj, ensure_ascii=True).encode("utf-8")
    return b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body


def parse_frames(data: bytes):
    """解析 LSP 分帧输出（容忍 Windows 文本模式的 \\r\\r\\n 与正文内双写换行）。"""
    if isinstance(data, bytes):
        text = data.decode("utf-8", "replace")
    else:
        text = data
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


def unwrap_response(msg):
    """拆开服务端双重 JSON-RPC 包装，返回带 id/result 的内层响应。"""
    r = msg
    while (isinstance(r, dict) and isinstance(r.get("result"), dict)
           and r["result"].get("jsonrpc") == "2.0" and "result" in r["result"]):
        r = r["result"]
    return r


def find_response(frames, req_id):
    for m in frames:
        if not isinstance(m, dict):
            continue
        u = unwrap_response(m)
        if isinstance(u, dict) and u.get("id") == req_id:
            return u
    return None


def _norm_uri(uri: str) -> str:
    return str(uri).replace("\\", "/").replace("file://", "").rstrip("/").lower()


def judge_completion(response, uri=None):
    """判定 completion 响应：非空项且 item 含非空 label。"""
    if not isinstance(response, dict):
        return {"ok": False, "items_count": 0, "labels_sample": [], "reason": "completion 响应缺失或非 JSON 对象"}
    res = response.get("result")
    items = None
    if isinstance(res, dict) and isinstance(res.get("items"), list):
        items = res["items"]
    elif isinstance(res, list):
        items = res
    if not isinstance(items, list):
        return {"ok": False, "items_count": 0, "labels_sample": [], "reason": "result 不含 items 列表"}
    labels = [it.get("label") for it in items if isinstance(it, dict) and isinstance(it.get("label"), str) and it["label"].strip()]
    ok = len(labels) > 0
    return {
        "ok": ok,
        "items_count": len(items),
        "labels_sample": labels[:8],
        "reason": "" if ok else "completion 返回 0 项或 item 缺少 label",
    }


def judge_definition(response, uri, line_count):
    """判定 definition 响应：uri + range 存在，且 range 行号落在该文件 [0, line_count) 内。"""
    if not isinstance(response, dict):
        return {"ok": False, "location": None, "reason": "definition 响应缺失或非 JSON 对象"}
    res = response.get("result")
    loc = None
    if isinstance(res, dict) and "uri" in res and "range" in res:
        loc = res
    elif isinstance(res, list) and res and isinstance(res[0], dict) and "uri" in res[0]:
        loc = res[0]
    if loc is None:
        return {"ok": False, "location": None, "reason": "definition 返回空（无 uri/range 定位）"}
    rng = loc.get("range") or {}
    start = (rng.get("start") or {}).get("line")
    end = (rng.get("end") or {}).get("line")
    if not isinstance(loc.get("uri"), str) or not loc["uri"]:
        return {"ok": False, "location": loc, "reason": "definition 缺少 uri"}
    if not isinstance(start, int) or not isinstance(end, int):
        return {"ok": False, "location": loc, "reason": "definition range 缺少 start/end 行号"}
    if start < 0 or end < 0 or start >= line_count or end >= line_count:
        return {"ok": False, "location": loc, "reason": f"definition 行号越界（文件行数 {line_count}，start={start} end={end}）"}
    if uri and _norm_uri(loc["uri"]) != _norm_uri(uri):
        return {"ok": False, "location": loc, "reason": "definition uri 与打开文件不一致"}
    return {"ok": True, "location": loc, "reason": ""}


def _resolve_pos(lines, spec):
    line = spec["line"]
    if "word" in spec:
        text = lines[line] if 0 <= line < len(lines) else ""
        idx = text.find(spec["word"])
        if idx < 0:
            raise ValueError(f"第 {line} 行找不到词 {spec['word']!r}")
        return line, idx + 1
    return line, spec["character"]


def run_case(root: Path, case: dict, lsp_main: Path, python_exe: str = None, timeout: int = 60):
    python_exe = python_exe or sys.executable
    path = root / case["file"]
    if not path.is_file():
        raise FileNotFoundError(f"示例文件不存在: {path}")
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    uri = "file:///" + path.resolve().as_posix()
    c_line, c_char = int(case["completion"]["line"]), int(case["completion"]["character"])
    d_line, d_char = _resolve_pos(lines, case["definition"])
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"processId": os.getpid(), "rootUri": "file:///" + root.as_posix(), "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "initialized", "params": {}},
        {"jsonrpc": "2.0", "method": "textDocument/didOpen",
         "params": {"textDocument": {"uri": uri, "languageId": "light", "version": 1, "text": text}}},
        {"jsonrpc": "2.0", "id": 2, "method": "textDocument/completion",
         "params": {"textDocument": {"uri": uri}, "position": {"line": c_line, "character": c_char}}},
        {"jsonrpc": "2.0", "id": 3, "method": "textDocument/definition",
         "params": {"textDocument": {"uri": uri}, "position": {"line": d_line, "character": d_char}}},
        {"jsonrpc": "2.0", "id": 4, "method": "shutdown", "params": None},
        {"jsonrpc": "2.0", "method": "exit", "params": {}},
    ]
    payload = b"".join(encode_message(m) for m in msgs)
    proc = subprocess.run(
        [python_exe, str(lsp_main), "--stdio"], input=payload, capture_output=True,
        cwd=str(root), timeout=timeout,
    )
    frames = parse_frames(proc.stdout)
    init_resp = find_response(frames, 1)
    comp_resp = find_response(frames, 2)
    def_resp = find_response(frames, 3)
    shut_resp = find_response(frames, 4)
    comp = judge_completion(comp_resp, uri)
    definition = judge_definition(def_resp, uri, len(lines))
    passed = bool(comp["ok"] and definition["ok"])
    return {
        "name": case["name"],
        "file": case["file"],
        "uri": uri,
        "completion_request": {"line": c_line, "character": c_char},
        "definition_request": {"line": d_line, "character": d_char, "line_text": lines[d_line] if 0 <= d_line < len(lines) else ""},
        "completion": comp,
        "definition": definition,
        "protocol": {
            "returncode": proc.returncode,
            "frames": len(frames),
            "initialize_ok": bool(init_resp and isinstance(init_resp.get("result"), dict)),
            "shutdown_seen": shut_resp is not None,
            "stderr_tail": proc.stderr.decode("utf-8", "replace")[-300:],
        },
        "passed": passed,
    }


def run_all(root: Path, lsp_main: Path = None, timeout: int = 60):
    root = root.resolve()
    lsp_main = Path(lsp_main) if lsp_main else root / "lsp" / "light_lsp_main.py"
    cases = [run_case(root, c, lsp_main, timeout=timeout) for c in CASES]
    passed = sum(1 for c in cases if c["passed"])
    return {
        "schema": SCHEMA,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(root),
        "lsp_main": str(lsp_main),
        "cases": cases,
        "summary": {"total": len(cases), "passed": passed, "failed": len(cases) - passed, "ok": passed == len(cases)},
        "boundaries": BOUNDARIES,
    }


def print_summary(result: dict):
    print(f"[LSP 实测] 入口: {result['lsp_main']}")
    for c in result["cases"]:
        mark = "PASS" if c["passed"] else "FAIL"
        comp = c["completion"]
        definition = c["definition"]
        loc = definition.get("location") or {}
        rng = loc.get("range") or {}
        st = rng.get("start") or {}
        en = rng.get("end") or {}
        print(f"  [{mark}] {c['name']}  文件={c['file']}")
        print(f"       completion@{c['completion_request']['line']}:{c['completion_request']['character']} -> 返回 {comp['items_count']} 条，样本 {comp['labels_sample'][:4]}")
        if definition.get("ok"):
            print(f"       definition@{c['definition_request']['line']}:{c['definition_request']['character']} -> {os.path.basename(str(loc.get('uri','')))} "
                  f"L{st.get('line')}:{st.get('character')}-L{en.get('line')}:{en.get('character')}")
        else:
            print(f"       definition -> 失败: {definition.get('reason')}")
        if not c["passed"]:
            if not comp["ok"]:
                print(f"       completion 失败: {comp['reason']}")
    s = result["summary"]
    print(f"[LSP 实测] 结论: {s['passed']}/{s['total']} 通过（{'PASS' if s['ok'] else 'FAIL'}）")
    print("[LSP 实测] 诚实边界: 协议级 stdio 实测，不等于 VS Code GUI 人工验收；lsp/ 实现未改动。")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LSP 补全/跳转 3 例协议级实测")
    ap.add_argument("--root", default=None, help="light 仓根（默认本脚本上两级）")
    ap.add_argument("--json", action="store_true", help="输出结构化 JSON")
    ap.add_argument("--out", default=None, help="把 JSON 结果另存到文件")
    ap.add_argument("--timeout", type=int, default=60)
    args = ap.parse_args(argv)
    try:
        root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[1]
        result = run_all(root, timeout=args.timeout)
    except Exception as e:  # noqa: BLE001
        if args.json:
            print(json.dumps({"schema": SCHEMA, "ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        else:
            print(f"[LSP 实测] 错误: {e}")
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
