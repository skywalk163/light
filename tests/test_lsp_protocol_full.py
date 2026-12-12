"""
测试光明 LSP 服务器 - 模拟真实 LSP 客户端消息

此文件为**脚本式**测试：模块顶层只有定义，所有用例集中在 ``main()`` 里，
导入它不会启动任何子进程，也不会改工作目录（T-0786）。

用法：
    python tests/test_lsp_protocol_full.py     # 手动跑四条 LSP 协议用例
    python -m pytest tests/test_lsp_protocol_full.py   # 只收集，不执行
"""
import json
import os
import subprocess
import sys

import pytest

# 跳过 pytest 里的**执行**（本文件不是 pytest 用例集，只有 main()）。
pytestmark = pytest.mark.skip(reason="脚本式测试，需手动运行: python tests/test_lsp_protocol_full.py")

# 用绝对路径定位，不在导入期 os.chdir：曾在模块顶层 chdir，
# 会污染同进程里其他测试的相对路径假设（T-0786）。
仓库根目录 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LSP_SERVER = os.path.join(仓库根目录, 'lsp', 'light_lsp_server.py')


def build_lsp_message(obj):
    """构建 LSP 格式消息（Content-Length header + JSON body）"""
    body = json.dumps(obj, ensure_ascii=False)
    header = f"Content-Length: {len(body)}\r\n\r\n"
    return header + body


def _文本(数据):
    """把 communicate() 的返回值归一成 str。

    `Popen.communicate()` 在超时/被杀/管道异常时可能给出 ``None``；
    旧代码直接 ``len(stdout)``，Windows 上就是这么炸成
    ``TypeError: object of type 'NoneType' has no len()`` 的（T-0786）。
    bytes / str 两种口径也在这里一次收口，调用方只见 str。
    """
    if 数据 is None:
        return ""
    if isinstance(数据, bytes):
        return 数据.decode("utf-8", errors="replace")
    return str(数据)


def parse_lsp_response(data):
    """解析 LSP 响应流为多个 JSON 对象（data 只接受 str）"""
    data = _文本(data)
    responses = []
    idx = 0
    while idx < len(data):
        # 兼容 Windows text mode：\r\n\r\n 可能变成 \n\n\n\n 或 \n\n
        cl_pos = data.find("Content-Length:", idx)
        if cl_pos < 0:
            break
        # 找到 Content-Length: 之后的数字
        crlf_pos = data.find("\n", cl_pos + 15)
        if crlf_pos < 0:
            break
        length_str = data[cl_pos + 15:crlf_pos].strip()
        try:
            length = int(length_str)
        except ValueError:
            idx = crlf_pos + 1
            continue
        # 跳过所有换行符（可能是 \n\n\n\n 或 \n\n 或 \r\n\r\n）
        body_start = crlf_pos
        while body_start < len(data) and data[body_start] in '\r\n':
            body_start += 1

        body = data[body_start:body_start + length]
        try:
            responses.append(json.loads(body))
        except json.JSONDecodeError as e:
            print(f"  [解析错误] {e}: {body!r}")
        idx = body_start + length
    return responses


def 跑一条用例(name, request, expected_methods=None):
    """起一次 LSP 子进程、发一条消息、解析响应。返回 (responses, 是否通过)。"""
    print(f"\n{'='*60}")
    print(f"▶ 测试: {name}")
    print(f"{'='*60}")

    # 二进制管道：stdin/stdout 都不做换行/编码转换，LSP 的
    # "Content-Length: N\r\n\r\n" 才不会被 Windows text mode 改写。
    proc = subprocess.Popen(
        [sys.executable, LSP_SERVER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=仓库根目录,
    )

    message = build_lsp_message(request)
    print(f"\n[发送] {request.get('method', 'unknown')} (id={request.get('id')})")
    print(f"       {json.dumps(request, ensure_ascii=False, indent=2)[:200]}...")

    try:
        # 一次 communicate 同时完成「写 stdin → 关 stdin → 读 stdout/stderr」，
        # 不再手工 proc.stdin.close() 后再 communicate ——
        # 那样在 Python 3.12+ 会抛 ValueError: I/O operation on closed file（T-0786）。
        stdout, stderr = proc.communicate(
            input=message.encode('utf-8'), timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        # 超时也走同一条归一化路径：None → ""、bytes → str
        stdout = _文本(stdout)
        stderr = _文本(stderr)
        print(f"  [超时] stdout={len(stdout)} 字节, stderr={len(stderr)} 字节")
        if stderr:
            print(f"  stderr: {stderr[:300]}")
        return [], False

    stdout = _文本(stdout)
    stderr = _文本(stderr)

    # stderr: 服务器的调试输出
    if stderr:
        print("\n[服务器输出 stderr]")
        for line in stderr.strip().splitlines()[:10]:
            print(f"  {line}")
        if len(stderr.splitlines()) > 10:
            print(f"  ... (共 {len(stderr.splitlines())} 行)")

    # stdout: LSP 响应
    print(f"\n[收到 stdout] 共 {len(stdout)} 字节")
    responses = parse_lsp_response(stdout)
    print(f"\n[解析到 {len(responses)} 个 LSP 响应]")
    for i, resp in enumerate(responses):
        print(f"\n  响应 #{i+1}:")
        print(f"    jsonrpc: {resp.get('jsonrpc')}")
        if 'id' in resp:
            print(f"    id:      {resp['id']}")
        if 'method' in resp:
            print(f"    method:  {resp['method']}")
        if 'result' in resp:
            result = resp['result']
            if isinstance(result, dict):
                print(f"    result keys: {list(result.keys())}")
                if 'capabilities' in result:
                    caps = result['capabilities']
                    print(f"      capabilities: {list(caps.keys())}")
                    if 'serverInfo' in result:
                        print(f"      serverInfo: {result['serverInfo']}")
            elif isinstance(result, list):
                print(f"    result: list with {len(result)} items")
                if result:
                    first = result[0]
                    if isinstance(first, dict):
                        print(f"      第一项: {list(first.keys())}")
                    else:
                        print(f"      第一项: {first!r}")
            else:
                print(f"    result: {result!r}")
        if 'params' in resp:
            params = resp['params']
            if isinstance(params, dict):
                print(f"    params keys: {list(params.keys())}")
                if 'diagnostics' in params:
                    diags = params['diagnostics']
                    print(f"      diagnostics count: {len(diags)}")
                    for d in diags[:3]:
                        print(f"        - {d.get('message', '')} (line={d.get('range', {}).get('start', {}).get('line')})")

    # 验证
    all_ok = True
    if expected_methods:
        methods_in_resp = [r.get('method', f"response:{r.get('id')}") for r in responses]
        print(f"\n[验证] 预期方法: {expected_methods}")
        print(f"       实际收到: {methods_in_resp}")
        for expected in expected_methods:
            found = any(
                r.get('method') == expected or (expected == 'response' and 'result' in r)
                for r in responses
            )
            if found:
                print(f"  ✓ {expected}")
            else:
                print(f"  ✗ 未找到: {expected}")
                all_ok = False
        print("\n✓ 测试通过" if all_ok else "\n✗ 测试失败")

    return responses, all_ok


# ============================================================
# 测试用例（只有 main() 会跑，导入本模块不执行）
# ============================================================
用例 = [
    # 测试 1: Initialize
    (
        "初始化 (initialize)",
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"processId": 1234, "rootPath": None}
        },
        ["response"],
    ),
    # 测试 2: 文本诊断
    (
        "文档打开时发送诊断 (didOpen)",
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {
                "textDocument": {
                    "uri": "file:///test.light",
                    "text": "段落 主():\n    设 x 为 42。\n    打印输出(x)。\n结束。"
                }
            }
        },
        ["textDocument/publishDiagnostics"],
    ),
    # 测试 3: 补全
    (
        "代码补全 (completion)",
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "textDocument/completion",
            "params": {
                "textDocument": {"uri": "file:///test.light"},
                "position": {"line": 1, "character": 10}
            }
        },
        ["response"],
    ),
    # 测试 4: Shutdown
    (
        "关闭 (shutdown)",
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "shutdown",
            "params": None
        },
        ["response"],
    ),
]


def main():
    """手动跑全部用例；全部通过返回 0。"""
    if not os.path.exists(LSP_SERVER):
        print(f"找不到 LSP 服务器: {LSP_SERVER}")
        return 2
    全部通过 = True
    for 名称, 请求, 预期 in 用例:
        全部通过 = 跑一条用例(名称, 请求, 预期)[1] and 全部通过
    print(f"\n{'='*60}")
    print("✓ 所有测试完成" if 全部通过 else "✗ 有用例失败")
    print(f"{'='*60}")
    return 0 if 全部通过 else 1


if __name__ == "__main__":
    sys.exit(main())
