# -*- coding: utf-8 -*-
"""T-1129：light 原生编译器三缺陷回归（真实原生编译执行）。

1) `.连接(a, b)` 方法名碰撞：双参数调用必须走对象方法（socket/自定义类），
   仅单实参字符串 `.连接(x)` 走 dv_concat；覆盖真实 TCP 回环连接+发送。
2) 嵌套路径内建：`绝对路径(连接路径(...))` 多层嵌套结果正确。
3) 原生 dict 下标取值的字符串直传内建：路径内建与用户段落收到 REF 时必须
   先解引用，连接路径/绝对路径/目录名/文件名不再误返回空/当前目录。
"""
from __future__ import annotations

import os
import socket as py_socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t6b_native_helper.py")
_CODEGEN = os.path.join(_ROOT, "src", "llvm", "codegen_typed.py")
_RUNTIME = os.path.join(_ROOT, "src", "llvm", "runtime_typed.c")


def _env(extra=None):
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
    if extra:
        env.update(extra)
    return env


def _write_probe(d: Path, name: str, text: str) -> Path:
    p = d / name
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _native_proc(src: Path, exe: Path, timeout=300, extra_env=None):
    return subprocess.run(
        [sys.executable, _HELPER, str(src), str(exe)],
        capture_output=True,
        timeout=timeout + 60,
        env=_env(extra_env),
        cwd=_ROOT,
    )


def _out_dict(raw: bytes):
    out = {}
    for ln in raw.decode("utf-8", "replace").replace("\r", "").split("\n"):
        if "=" in ln:
            k, v = ln.split("=", 1)
            out[k.strip()] = v
    return out


@pytest.fixture
def tmpdir():
    with tempfile.TemporaryDirectory(prefix="_t1129_") as d:
        yield Path(d)


def test_source_guards():
    cg = Path(_CODEGEN).read_text(encoding="utf-8")
    rt = Path(_RUNTIME).read_text(encoding="utf-8")
    assert "if name == '连接' and len(args) == 2:" in cg
    assert "void dv_path_join" in rt and "a = dv_deref(a);" in rt
    assert "void dv_abspath" in rt


def test_connect_collision_nested_path_and_dict_ref(tmpdir):
    probe = '''类 连线:
  段落 连接(甲, 乙):
    打印("CLASS_CONN=" + 甲 + ":" + 乙)

段落 造连线():
  返回 新建 连线()

段落 取串(文本):
  返回 文本 + ""

段落 拼路径(基, 段):
  返回 连接路径(基, 段)

段落 主:
  设 连线对象 为 造连线()
  连线对象.连接("a", "b")
  打印("STR_JOIN=" + "x".连接("y"))
  设 当前 为 绝对路径(".")
  设 盒 为 ["值": "子目录"]
  设 嵌套盒 为 ["内": ["值": "深层"]]
  设 变 为 盒["值"]
  打印("CWD=" + 当前)
  打印("DIRECT=" + 连接路径(当前, 盒["值"]))
  打印("VAR=" + 连接路径(当前, 变))
  打印("NEST=" + 绝对路径(连接路径(当前, 盒["值"])))
  打印("NEST_LIT=" + 绝对路径(连接路径(当前, "嵌套")))
  打印("NEST_MULTI=" + 连接路径(连接路径(当前, "a"), "b"))
  打印("NEST_MULTI_ABS=" + 绝对路径(连接路径(连接路径(当前, "a"), "b")))
  打印("ABS_REF=" + 绝对路径(盒["值"]))
  打印("DEEP=" + 连接路径(当前, 嵌套盒["内"]["值"]))
  打印("USER_FUNC=" + 拼路径(当前, 盒["值"]))
  打印("USER_STR=" + 取串(盒["值"]))
  设 路径盒 为 ["路径": "/a/b/c.txt"]
  打印("DIRNAME=" + 目录名(路径盒["路径"]))
  打印("BASENAME=" + 文件名(路径盒["路径"]))
'''
    src = _write_probe(tmpdir, "probe_conn_path_dict.light", probe)
    exe = tmpdir / "probe_conn_path_dict.exe"
    r = _native_proc(src, exe)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-4000:]
    got = _out_dict(r.stdout)
    cwd = got["CWD"]
    assert "\\" not in cwd  # 原生 dv_normpath 统一输出 /
    assert got["CLASS_CONN"] == "a:b"
    assert got["STR_JOIN"] == "xy"
    assert got["DIRECT"] == cwd + "/子目录"
    assert got["VAR"] == cwd + "/子目录"
    assert got["NEST"] == cwd + "/子目录"
    assert got["NEST_LIT"] == cwd + "/嵌套"
    assert got["NEST_MULTI"] == cwd + "/a/b"
    assert got["NEST_MULTI_ABS"] == cwd + "/a/b"
    assert got["ABS_REF"] == cwd + "/子目录"
    assert got["DEEP"] == cwd + "/深层"
    assert got["USER_FUNC"] == cwd + "/子目录"
    assert got["USER_STR"] == "子目录"
    assert got["DIRNAME"] == "/a/b"
    assert got["BASENAME"] == "c.txt"


def test_connect_collision_real_socket_roundtrip(tmpdir):
    """真实 TCP 回环：工厂返回的 socket 包装对象调用 `.连接(主机, 端口)` 必须真连接并发送。"""
    srv = py_socket.socket(py_socket.AF_INET, py_socket.SOCK_STREAM)
    srv.setsockopt(py_socket.SOL_SOCKET, py_socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.settimeout(30)
    port = srv.getsockname()[1]
    received = []
    errors = []

    def serve():
        try:
            conn, _ = srv.accept()
            conn.settimeout(10)
            data = b""
            while len(data) < len(b"ping-t1129"):
                chunk = conn.recv(64)
                if not chunk:
                    break
                data += chunk
            received.append(data)
            conn.close()
        except Exception as e:  # pragma: no cover - 失败时把异常带进断言
            errors.append(repr(e))
        finally:
            try:
                srv.close()
            except Exception:
                pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()

    probe = '''类 套接字:
  设 原始 等于 0

  段落 构造(原始值):
    己.原始 为 原始值

  段落 连接(主机, 端口):
    返回 socket_connect(己.原始, 主机, 端口)

  段落 发送(数据):
    返回 socket_send(己.原始, 数据)

  段落 关闭():
    返回 socket_close(己.原始)

段落 新建TCP():
  设 域 为 socket_const("AF_INET")
  设 类 为 socket_const("SOCK_STREAM")
  返回 新建 套接字(socket_create(域, 类))

段落 主:
  设 客 为 新建TCP()
  设 端口 为 转整数(环境变量("T1129_PORT"))
  设 码 为 客.连接("127.0.0.1", 端口)
  打印("CONNECT_RC=" + 转字符串(码))
  如果 码 == 0:
    设 发 为 客.发送("ping-t1129")
    打印("SENT=" + 转字符串(发))
  客.关闭()
'''
    src = _write_probe(tmpdir, "probe_socket_conn.light", probe)
    exe = tmpdir / "probe_socket_conn.exe"
    r = _native_proc(src, exe, extra_env={"T1129_PORT": str(port)})
    t.join(timeout=15)
    if r.returncode != 0:
        pytest.fail(r.stderr.decode("utf-8", "replace")[-4000:])
    got = _out_dict(r.stdout)
    assert got.get("CONNECT_RC") == "0", got
    assert int(got.get("SENT", "-1")) == len(b"ping-t1129"), got
    assert not errors, errors
    assert received and received[0] == b"ping-t1129", received