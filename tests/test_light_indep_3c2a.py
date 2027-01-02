#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-1867（ADR-3C2a）：POSIX mbedTLS 生产 TLS 接线验收。

覆盖：
- 生产 compiler.py：POSIX get_link_libs 带 mbedTLS 三库；runtime_typed.c 带
  -DLIGHT_TLS_MBEDTLS + mbedTLS include；缺库严格失败（不静默退回 stub/明文）。
- runtime_typed.c：POSIX dv_tls_backend()=mbedTLS / Windows Schannel 静态确认；
  默认证书校验开启、SNI/主机名校验、显式信任锚、可读校验错误、非阻塞握手事件循环。
- 本地自签 CA：HTTPS 正例 + 错证书（非受信 CA）/过期/主机名不匹配 + 明文服务端反例。
- 静态库随包元数据：版本/许可证/配置/包体；缺库反跑（不 skip）。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src.indep import native_runner as nr  # noqa: E402
from src.llvm import compiler  # noqa: E402


def _openssl() -> str:
    p = shutil.which("openssl")
    if not p:
        pytest.fail("缺少 openssl，无法生成本地自签 TLS 测试证书（ADR-3C2 要求本地正反例，不能 skip）")
    return p


def _run(cmd, *, cwd=None, check=True, timeout=120, env=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       timeout=timeout, env=env)
    if check and r.returncode != 0:
        raise AssertionError(f"命令失败 rc={r.returncode}: {cmd}\nSTDOUT:\n{r.stdout[-2000:]}\nSTDERR:\n{r.stderr[-2000:]}")
    return r


@pytest.fixture(scope="module")
def tls_fixture(tmp_path_factory):
    """构建随包 mbedTLS 静态库（缺环境直接红，不 skip）+ 生成本地证书。"""
    out = _run([sys.executable, str(REPO / "scripts" / "indep_build_tls_static.py"),
                "build", "--repo", str(REPO), "--force"], timeout=180)
    repo_tls = REPO / "build" / "light_indep" / "tls"
    dirs = [p for p in repo_tls.iterdir() if p.is_dir()] if repo_tls.is_dir() else []
    assert dirs, f"未产出 TLS 静态库目录: {out.stdout} {out.stderr}"
    tls_dir = dirs[0]
    meta = json.loads((tls_dir / "tls_build.json").read_text(encoding="utf-8"))
    assert meta["backend"] == "mbedTLS"
    assert meta["version"].startswith("3.")
    assert meta["license"] == "Apache-2.0"
    assert meta["compile_define"] == "-DLIGHT_TLS_MBEDTLS"
    assert (tls_dir / "include" / "mbedtls" / "ssl.h").is_file()
    assert (tls_dir / "LICENSE").is_file()
    for lib in ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a"):
        assert (tls_dir / lib).is_file(), lib
    assert meta["package_size_bytes"] == sum(f["size"] for f in meta["files"])
    assert meta["package_size_bytes"] > 1_000_000
    assert any("license_choice_note" == k for k in meta)

    cert_dir = tmp_path_factory.mktemp("tls_certs")
    ossl = _openssl()
    ca_key, ca_crt = cert_dir / "ca.key", cert_dir / "ca.crt"
    _run([ossl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
          "-keyout", str(ca_key), "-out", str(ca_crt),
          "-subj", "/CN=LightTestCA", "-days", "30"], cwd=cert_dir)
    # 第二 CA 用于非受信/错证书负例
    ca2_key, ca2_crt = cert_dir / "ca2.key", cert_dir / "ca2.crt"
    _run([ossl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
          "-keyout", str(ca2_key), "-out", str(ca2_crt),
          "-subj", "/CN=OtherCA", "-days", "30"], cwd=cert_dir)

    def issue(name, cn, san, days, ca, cakey):
        key, csr, crt = cert_dir / f"{name}.key", cert_dir / f"{name}.csr", cert_dir / f"{name}.crt"
        ext = cert_dir / f"{name}.ext"
        ext.write_text(f"subjectAltName={san}\n", encoding="utf-8")
        _run([ossl, "req", "-newkey", "rsa:2048", "-nodes",
              "-keyout", str(key), "-out", str(csr), "-subj", f"/CN={cn}"], cwd=cert_dir)
        _run([ossl, "x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(cakey),
              "-CAcreateserial", "-out", str(crt), "-days", str(days), "-extfile", str(ext)],
             cwd=cert_dir)
        return key, crt

    good_key, good_crt = issue("server", "localhost", "DNS:localhost,IP:127.0.0.1", 30, ca_crt, ca_key)
    badhost_key, badhost_crt = issue("badhost", "localhost", "DNS:other.example", 30, ca_crt, ca_key)
    expired_key, expired_crt = issue("expired", "localhost", "DNS:localhost,IP:127.0.0.1", -1, ca_crt, ca_key)
    untrusted_key, untrusted_crt = issue("untrusted", "localhost", "DNS:localhost,IP:127.0.0.1", 30, ca2_crt, ca2_key)

    return {
        "tls_dir": tls_dir, "meta": meta, "cert_dir": cert_dir,
        "ca_crt": ca_crt, "ca2_crt": ca2_crt,
        "good": (good_crt, good_key),
        "badhost": (badhost_crt, badhost_key),
        "expired": (expired_crt, expired_key),
        "untrusted": (untrusted_crt, untrusted_key),
    }


class _TLSServer:
    def __init__(self, cert: Path, key: Path, body: bytes = b"hello-tls"):
        self.body = body
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(str(cert), str(key))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                break
            try:
                c.settimeout(5)
                tc = self.ctx.wrap_socket(c, server_side=True)
                tc.recv(4096)
                resp = (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                        b"Content-Length: " + str(len(self.body)).encode() +
                        b"\r\nConnection: close\r\n\r\n" + self.body)
                tc.sendall(resp)
                tc.close()
            except Exception:
                try:
                    c.close()
                except OSError:
                    pass

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=2)


class _PlainServer:
    """明文 HTTP 服务端：HTTPS 客户端不得静默降级成明文拿到 200。"""
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                break
            try:
                c.settimeout(1)
                try:
                    c.recv(4096)
                except OSError:
                    pass
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\nPLAIN!!")
                c.close()
            except OSError:
                try:
                    c.close()
                except OSError:
                    pass

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def test_production_wiring_and_missing_lib_behavior(tls_fixture, tmp_path, monkeypatch):
    comp = (REPO / "src" / "llvm" / "compiler.py").read_text(encoding="utf-8")
    rt = (REPO / "src" / "llvm" / "runtime_typed.c").read_text(encoding="utf-8")
    assert "-DLIGHT_TLS_MBEDTLS" in comp
    assert "resolve_posix_tls_assets" in comp
    assert comp.count("-DLIGHT_TLS_MBEDTLS") >= 2, "单模块与多模块生产路径都必须启用 TLS 宏"
    libs = compiler.get_link_libs()
    for x in ("-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm", "-pthread"):
        assert x in libs, libs
    else_branch = comp[comp.find("def get_link_libs"):comp.find("def _posix_tls_triples")]
    assert "-lmbedtls" in else_branch and "-lws2_32" in else_branch
    assert "拒绝静默" in comp and "libmbedtls.a" in comp

    # runtime：POSIX mbedTLS 后端 / Windows Schannel 静态确认 / 默认校验开启 / SNI / 信任锚 / 可读错误
    assert 'return "mbedTLS"' in rt
    assert '#if defined(LIGHT_TLS_MBEDTLS)' in rt
    assert 'return "Schannel"' in rt
    assert "g_tls_verify_default = 1" in rt
    assert "mbedtls_ssl_set_hostname" in rt
    assert "mbedtls_ssl_conf_authmode" in rt
    assert "MBEDTLS_SSL_VERIFY_REQUIRED" in rt
    assert "dv_tls_add_trusted_cert_file" in rt
    assert "mbedtls_x509_crt_verify_info" in rt
    assert "TLS 握手失败" in rt
    assert "LIGHT_TLS_MBEDTLS" in rt and "dv_tls_unsupported" in rt

    # 缺库严格失败（env 指向不完整目录 → RuntimeError；不回落 stub）
    empty = tmp_path / "empty_tls"
    empty.mkdir()
    monkeypatch.setenv("LIGHT_TLS_STATIC_DIR", str(empty))
    with pytest.raises(RuntimeError) as ei:
        compiler.resolve_posix_tls_assets()
    msg = str(ei.value)
    assert "mbedTLS" in msg and "LIGHT_TLS_STATIC_DIR" in msg

    # POSIX 后端实测：用生产 flags 链接 runtime_typed.c，调用 dv_tls_backend()
    tls_dir = tls_fixture["tls_dir"]
    probe_c = tmp_path / "backend_probe.c"
    probe_c.write_text(
        '#include <stdio.h>\nextern const char* dv_tls_backend(void);\n'
        'int main(void){ printf("%s\\n", dv_tls_backend()); return 0; }\n',
        encoding="utf-8",
    )
    exe = tmp_path / "backend_probe"
    _run([
        "clang", "-O0", "-DLIGHT_TLS_MBEDTLS", "-I", str(tls_dir / "include"),
        str(probe_c), str(REPO / "src" / "llvm" / "runtime_typed.c"),
        "-L", str(tls_dir), "-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm", "-pthread",
        "-o", str(exe),
    ], timeout=120)
    r = _run([str(exe)], timeout=10)
    assert r.stdout.strip() == "mbedTLS", r.stdout


def test_https_local_ca_positive_and_negative_cases(tls_fixture, tmp_path):
    good = _TLSServer(*tls_fixture["good"])
    badhost = _TLSServer(*tls_fixture["badhost"])
    expired = _TLSServer(*tls_fixture["expired"])
    untrusted = _TLSServer(*tls_fixture["untrusted"])
    plain = _PlainServer()
    servers = [good, badhost, expired, untrusted, plain]
    try:
        src = f'''从 网络请求 导入 获取, 响应状态码, 响应文本
段落 主:
  设 r0 为 获取("https://localhost:{good.port}/hello")
  打印("GOOD@@" 加上 转字符串(响应状态码(r0)) 加上 "@@" 加上 r0["错误"] 加上 "@@" 加上 响应文本(r0))
  设 r1 为 获取("https://localhost:{badhost.port}/hello")
  打印("BADHOST@@" 加上 转字符串(响应状态码(r1)) 加上 "@@" 加上 r1["错误"] 加上 "@@" 加上 响应文本(r1))
  设 r2 为 获取("https://localhost:{expired.port}/hello")
  打印("EXPIRED@@" 加上 转字符串(响应状态码(r2)) 加上 "@@" 加上 r2["错误"] 加上 "@@" 加上 响应文本(r2))
  设 r3 为 获取("https://localhost:{untrusted.port}/hello")
  打印("UNTRUSTED@@" 加上 转字符串(响应状态码(r3)) 加上 "@@" 加上 r3["错误"] 加上 "@@" 加上 响应文本(r3))
  设 r4 为 获取("https://localhost:{plain.port}/hello")
  打印("PLAIN@@" 加上 转字符串(响应状态码(r4)) 加上 "@@" 加上 r4["错误"] 加上 "@@" 加上 响应文本(r4))
'''
        prog = tmp_path / "https_probe.light"
        prog.write_text(src, encoding="utf-8", newline="\n")
        env = dict(os.environ)
        env["SSL_CERT_FILE"] = str(tls_fixture["ca_crt"])
        r = nr.run_native_file(str(prog), stdlib_dir=str(REPO / "stdlib"),
                               timeout=90, optimize_level=0, env=env)
        assert r["rc"] == 0, r.get("stderr")
        lines = {ln.split("@@", 1)[0]: ln.split("@@", 1)[1].split("@@") for ln in r["stdout"].splitlines() if ln}
        assert lines["GOOD"][0] == "200", lines
        assert lines["GOOD"][1] == "", lines
        assert lines["GOOD"][2] == "hello-tls", lines
        for key, needle in (("BADHOST", "CN"), ("EXPIRED", "expired"),
                            ("UNTRUSTED", "not correctly signed"), ("PLAIN", "TLS")):
            assert lines[key][0] == "0", (key, lines[key])
            assert lines[key][1].startswith("TLS 握手失败"), (key, lines[key])
            assert needle in lines[key][1], (key, lines[key])
            assert lines[key][2] == "", (key, lines[key])
            assert "PLAIN!!" not in r["stdout"]
    finally:
        for s in servers:
            s.close()


def test_explicit_trust_anchor_and_nonblocking_event_loop(tls_fixture, tmp_path):
    good = _TLSServer(*tls_fixture["good"])
    try:
        src = f'''段落 主:
  设 r0 为 信任证书tls("{tls_fixture['ca_crt']}")
  打印("trust=" 加上 转字符串(r0))
  设 fd 为 socket_create(2, 1)
  设 cc 为 socket_connect(fd, "127.0.0.1", {good.port})
  socket_set_nonblocking(fd, 1)
  设 p 为 poller_create()
  poller_register(p, fd, 1)
  设 t 为 tls_wrap(fd, "localhost")
  设 hs 为 -1
  设 步 为 0
  当 步 < 100:
    设 r 为 tls_handshake(t)
    如果 r == 0:
      设 hs 为 0
      跳出
    如果 r < 0:
      打印("hsfail=" 加上 tls_last_error())
      跳出
    poller_wait(p, 2000)
    设 步 为 步 加上 1
  如果 hs == 0:
    打印("手握手OK")
    设 snt 为 tls_send(t, "GET /hello HTTP/1.1\\r\\nHost: localhost\\r\\nConnection: close\\r\\n\\r\\n")
    打印("sent=" 加上 转字符串(snt))
    设 k 为 0
    当 k < 100:
      设 f 为 tls_flush(t)
      如果 f == 0:
        跳出
      poller_wait(p, 2000)
      设 k 为 k 加上 1
    设 body 为 ""
    设 k2 为 0
    当 k2 < 100:
      设 块 为 tls_recv(t, 4096)
      设 st 为 tls_recv_status(t)
      如果 长(块) > 0:
        设 body 为 body 加上 块
      如果 st == -2:
        跳出
      如果 st == -1:
        打印("recvfail=" 加上 tls_last_error())
        跳出
      poller_wait(p, 2000)
      设 k2 为 k2 加上 1
    打印(body)
    tls_free(t)
  socket_close(fd)
  poller_destroy(p)
'''
        prog = tmp_path / "nonblocking_tls.light"
        prog.write_text(src, encoding="utf-8", newline="\n")
        r = nr.run_native_file(str(prog), stdlib_dir=str(REPO / "stdlib"),
                               timeout=60, optimize_level=0)
        assert r["rc"] == 0, r.get("stderr")
        assert "trust=0" in r["stdout"], r["stdout"]
        assert "手握手OK" in r["stdout"], r["stdout"]
        assert "hello-tls" in r["stdout"], r["stdout"]
        assert "hsfail=" not in r["stdout"] and "recvfail=" not in r["stdout"], r["stdout"]
    finally:
        good.close()


def test_report_and_adr_are_committed_and_honest():
    report_path = REPO / "reports" / "light_indep" / "3c2_tls_report.json"
    adr_path = REPO / "docs" / "独立化" / "ADR-3C2-TLS生产接线.md"
    assert report_path.is_file() and adr_path.is_file()
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    assert rep["task"] == "T-1867"
    assert rep["backend"]["posix"] == "mbedTLS"
    assert rep["backend"]["windows"] == "Schannel"
    assert rep["license"] == "Apache-2.0"
    assert rep["mbedtls_version"].startswith("3.")
    assert rep["package_size_bytes"] > 1_000_000
    assert rep["checks"]["local_ca_positive"]["status"] == "passed"
    assert rep["checks"]["wrong_cert_negative"]["status"] == "passed"
    assert rep["checks"]["expired_negative"]["status"] == "passed"
    assert rep["checks"]["hostname_mismatch_negative"]["status"] == "passed"
    assert rep["checks"]["plaintext_downgrade_refused"]["status"] == "passed"
    assert rep["checks"]["nonblocking_handshake_event_loop"]["status"] == "passed"
    assert rep["checks"]["missing_lib_fails_loud"]["status"] == "passed"
    assert rep["checks"]["windows_schannel"]["status"].startswith("未验证")
    adr = adr_path.read_text(encoding="utf-8")
    for kw in ("T-1867", "mbedTLS", "Schannel", "verify", "SNI", "LIGHT_TLS_MBEDTLS", "未验证"):
        assert kw in adr, kw
