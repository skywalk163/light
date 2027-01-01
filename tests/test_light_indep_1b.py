# -*- coding: utf-8 -*-
"""T-1851（ADR-1B）验收：运行时预编译库、mbedTLS 静态库、纯光明标准库源码包。

验收覆盖：
  - manifest 字段完整（D9-6：package_version/target_triple/runtime_abi_tag/
    llvm_version/runtime_typed_sha256/toolchain_sha256/stdlib_snapshot_sha256）
  - 纯光明标准库闭包（86 个入包 / 15 个排除）、lightpub 与子目录策略、无 .py 伪装
  - 离线解压后仅凭包内资产可找到 runtime/TLS/stdlib，hello 与导入 Base64 可编译运行
  - dv_tls_backend() POSIX=mbedTLS / Windows=Schannel（冒烟，不做公网握手）
  - 静态库无 Python 符号依赖
  - 构建产物哈希可复现（同输入重建哈希与清单一致）
  - 缺 mbedTLS 时如实报“环境缺失”并给出安装步骤，不 skip 当通过
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO / "reports" / "light_indep" / "1b_manifest.json"
RUNTIME_C = REPO / "src" / "llvm" / "runtime_typed.c"
COMPILER_PY = REPO / "src" / "llvm" / "compiler.py"
TLS_SCRIPT = REPO / "scripts" / "indep_build_tls_static.py"
RUNTIME_SCRIPT = REPO / "scripts" / "indep_build_runtime_libs.py"
PACK_SCRIPT = REPO / "scripts" / "indep_pack_stdlib.py"
ADR = REPO / "docs" / "独立化" / "ADR-1B-运行时TLS与标准库包.md"

WINDOWS_LIBS = ["-lws2_32", "-lsecur32", "-lcrypt32", "-lshell32"]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    """调用打包脚本在临时目录重建一次（缓存命中时数秒），校验离线验收全绿。"""
    root = tmp_path_factory.mktemp("light_1b_build")
    dist = root / "dist"
    manifest = root / "manifest.json"
    r = subprocess.run(
        [sys.executable, str(PACK_SCRIPT), "build",
         "--dist-dir", str(dist), "--manifest", str(manifest)],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=600,
    )
    assert r.returncode == 0, f"打包失败 rc={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["offline_verify"]["ok"] is True, data["offline_verify"]["errors"]
    bundle = dist / data["bundle"]["file"]
    extracted = root / "extracted"
    extracted.mkdir()
    with tarfile.open(bundle, "r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            rel = Path(m.name)
            assert not rel.is_absolute() and ".." not in rel.parts
            dst = extracted / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            f = tf.extractfile(m)
            dst.write_bytes(f.read() if f else b"")
    return {
        "root": root,
        "dist": dist,
        "manifest_path": manifest,
        "manifest": data,
        "bundle": bundle,
        "extracted": extracted,
    }


# ── 1. manifest 字段与源码一致性 ──────────────────────────────────────────

def test_脚本与文档文件存在且可编译():
    for p in (TLS_SCRIPT, RUNTIME_SCRIPT, PACK_SCRIPT, RUNTIME_C, ADR):
        assert p.is_file(), f"缺少 {p.relative_to(REPO)}"
    for p in (TLS_SCRIPT, RUNTIME_SCRIPT, PACK_SCRIPT):
        r = subprocess.run([sys.executable, "-m", "py_compile", str(p)],
                           capture_output=True, text=True)
        assert r.returncode == 0, f"{p.name} 语法错误：{r.stderr}"
    src = RUNTIME_C.read_text(encoding="utf-8")
    assert '#define LIGHT_RUNTIME_ABI_TAG "light-runtime-typed-abi-v1"' in src
    assert "dv_runtime_abi_tag" in src
    assert "dv_tls_backend" in src


def test_manifest_关键字段完整且与源码一致():
    m = _manifest()
    for key in (
        "schema", "package_version", "target_triple", "runtime_abi_tag",
        "llvm_version", "runtime_typed_sha256", "toolchain_sha256",
        "stdlib_snapshot_sha256", "runtime", "tls", "stdlib_snapshot",
        "licenses", "linking", "bundle", "offline_verify", "files",
        "platform_matrix", "unverified", "remaining_risks",
    ):
        assert key in m, f"manifest 缺少 {key}"
    assert m["schema"] == "light.indep_1b_manifest/v1"
    assert m["target_triple"] == "x86_64-apple-macosx" or m["target_triple"].endswith(
        "-apple-macosx"
    )
    assert m["package_version"].endswith("-indep-1b")
    # D9-6 字段：1B 不随包工具链，必须如实写 null + 说明，不伪造哈希
    assert m["llvm_version"] is None and "1D" in m["llvm_version_note"]
    assert m["toolchain_sha256"] is None and "不伪造" in m["toolchain_status"]

    runtime_src = RUNTIME_C.read_text(encoding="utf-8")
    abi_m = re.search(r'#define\s+LIGHT_RUNTIME_ABI_TAG\s+"([^"]+)"', runtime_src)
    assert abi_m and m["runtime_abi_tag"] == abi_m.group(1)
    assert m["runtime"]["abi_tag"] == m["runtime_abi_tag"]
    assert m["runtime_typed_sha256"] == _sha256(RUNTIME_C)
    assert m["runtime"]["source_sha256"] == _sha256(RUNTIME_C)
    assert m["runtime"]["no_python_dependency"]["ok"] is True
    assert m["runtime"]["no_python_dependency"]["hits"] == []
    assert m["runtime"]["tls_smoke"]["ok"] is True
    assert m["runtime"]["tls_smoke"]["backend"] == "mbedTLS"
    assert m["runtime"]["tls_smoke"]["abi_tag"] == m["runtime_abi_tag"]


def test_mbedTLS_版本配置许可证与链接参数():
    m = _manifest()
    tls = m["tls"]
    assert tls["backend"] == "mbedTLS"
    assert tls["version"] == "3.6.7"
    assert tls["license"] == "Apache-2.0"
    assert tls["compile_define"] == "-DLIGHT_TLS_MBEDTLS"
    assert tls["link_args"] == [
        "-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm", "-pthread",
    ]
    cfg = tls["config"]
    assert cfg["tls1_2"] is True and cfg["tls1_3"] is True
    assert "MBEDTLS_ECP_DP_SECP256R1_ENABLED" in cfg["curves_enabled"]
    assert "MBEDTLS_ECP_DP_SECP384R1_ENABLED" in cfg["curves_enabled"]
    assert cfg["macro_count"] > 100 and cfg["macros_sha256"]
    assert len(cfg["sha256"]) == 64
    tls_cache = REPO / "build" / "light_indep" / "tls" / m["target_triple"]
    if (tls_cache / "mbedtls_config.h").is_file():
        assert _sha256(tls_cache / "mbedtls_config.h") == cfg["sha256"]
    names = {f["path"] for f in tls["files"]}
    assert "lib/tls/libmbedtls.a" in names
    assert "lib/tls/libmbedx509.a" in names
    assert "lib/tls/libmbedcrypto.a" in names
    assert "lib/tls/LICENSE" in names
    assert "lib/tls/mbedtls_config.h" in names
    assert "lib/tls/include/psa/crypto_legacy.h" in names
    for f in tls["files"]:
        assert len(f["sha256"]) == 64 and f["size"] > 0


def test_Windows_Schannel_链接参数与后端静态确认():
    m = _manifest()
    win = m["linking"]["windows"]
    assert win["tls_backend"] == "Schannel"
    assert win["link_args"] == WINDOWS_LIBS
    assert win["status"].startswith("未验证"), "Windows 未实机验证，不得写通过"
    check = win["static_check"]
    assert check["static_check_ok"] is True
    assert check["runtime_typed_schannel_branch_backend"] == "Schannel"
    assert check["runtime_typed_mbedtls_branch_backend"] == "mbedTLS"
    compiler_src = COMPILER_PY.read_text(encoding="utf-8")
    seg = compiler_src[compiler_src.index("def get_link_libs"):]
    seg = seg[:seg.index("return ['-lm', '-pthread']") + 30]
    assert "'-lws2_32', '-lsecur32', '-lcrypt32', '-lshell32'" in seg
    # 平台矩阵：本机 darwin 实测，Linux/Windows 如实标未验证
    pm = m["platform_matrix"]
    assert "已构建" in pm["darwin"]["status"]
    assert "未验证" in pm["linux"]["status"]
    assert "未验证" in pm["win32"]["status"]
    assert pm["win32"]["link_args"] == WINDOWS_LIBS


def test_POSIX_TLS_后端分支存在():
    src = RUNTIME_C.read_text(encoding="utf-8")
    assert '#if defined(LIGHT_TLS_MBEDTLS)' in src
    m = _manifest()
    win = m["linking"]["windows"]["static_check"]
    assert win["runtime_typed_mbedtls_branch_backend"] == "mbedTLS"
    # 本机实测的源文件编译与链接由脚本运行时冒烟覆盖（manifest offline_verify/tls_smoke）
    assert m["offline_verify"]["checks"]["tls_smoke"]["ok"] is True
    assert m["offline_verify"]["checks"]["tls_smoke"]["backend"] == "mbedTLS"


# ── 2. 纯光明标准库闭包与策略 ────────────────────────────────────────────

def test_纯光明标准库闭包数量与排除清单():
    m = _manifest()
    snap = m["stdlib_snapshot"]
    assert snap["file_count"] == 86
    assert snap["excluded_count"] == 15
    assert snap["file_count"] + snap["excluded_count"] == snap["file_count_source_pure"] == 101
    paths = {f["path"] for f in snap["files"]}
    assert "Base64.light" in paths
    assert "分布式/节点.light" in paths
    assert "分布式/节点核心.light" in paths
    assert "分布式/节点网络.light" in paths
    excluded = {e["module"] for e in snap["excluded"]}
    assert excluded == {
        "HTTP服务端", "JSONL", "主控", "代理工具集", "代理循环", "伪终端",
        "大模型客户端", "并发", "数学", "流式", "调度核心", "进程树",
        "选择器", "重试", "颜色处理",
    }
    for e in snap["excluded"]:
        assert e["blocking_imports"], f"{e['module']} 缺少排除原因"
        assert e["reason"]
    # 本地重算闭包应完全一致
    pack_mod = _load_module("indep_pack_stdlib_t", PACK_SCRIPT)
    recalculated = pack_mod.compute_stdlib_closure(REPO)
    assert recalculated["snapshot_sha256"] == snap["snapshot_sha256"] == m["stdlib_snapshot_sha256"]
    assert recalculated["file_count"] == 86
    # 包内每个文件哈希与仓库源文件一致、为 .light、含魔数、无 CRLF
    for f in snap["files"]:
        assert f["path"].endswith(".light") and not f["path"].endswith(".py")
        src = REPO / "stdlib" / f["path"]
        raw = src.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == f["sha256"]
        assert len(raw) == f["size"]
        assert "纯光明实现".encode("utf-8") in raw
        assert b"\r\n" not in raw


def test_lightpub_子目录策略与禁止_py_伪装():
    m = _manifest()
    pol = m["stdlib_snapshot"]["policy"]
    lp = pol["lightpub"]
    assert lp["packaged"] is False
    assert lp["light_files_in_source"] == 0
    assert lp["py_files_in_source"] > 0
    assert "不打包" in lp["strategy"]
    assert pol["pure_light_only"] is True
    assert "不打包任何 .py" in pol["exclude_python_impl"]
    sub = pol["subdirs"]
    assert "分布式" in sub["directories"]
    assert sorted(sub["files"]) == [
        "分布式/节点.light", "分布式/节点核心.light", "分布式/节点网络.light",
    ]
    assert all(not f["path"].endswith(".py") for f in m["stdlib_snapshot"]["files"])
    assert all("lightpub/" not in f["path"] for f in m["stdlib_snapshot"]["files"])
    d8 = m["stdlib_snapshot"]["d8"]
    assert "light-merge/stdlib" in d8["canonical_source"] or "light/stdlib" in d8["canonical_source"]
    assert "UTF8增量解码器" in d8["lightharness_alignment"]["lightharness_only_modules"]
    assert "3G2" in d8["policy"]


# ── 3. 离线解压：哈希、布局、hello、标准库导入、TLS 冒烟 ─────────────────

def test_离线解压文件哈希与布局完整(built):
    extracted = built["extracted"]
    pkg_manifest = json.loads((extracted / "package_manifest.json").read_text(encoding="utf-8"))
    for key in ("package_version", "target_triple", "runtime_abi_tag",
                "llvm_version", "toolchain_sha256", "files"):
        assert key in pkg_manifest
    assert pkg_manifest["package_version"] == built["manifest"]["package_version"]
    assert pkg_manifest["target_triple"] == built["manifest"]["target_triple"]
    assert pkg_manifest["runtime_abi_tag"] == built["manifest"]["runtime_abi_tag"]
    listed = {f["path"]: f for f in pkg_manifest["files"]}
    actual = sorted(
        p.relative_to(extracted).as_posix()
        for p in extracted.rglob("*")
        if p.is_file() and p.relative_to(extracted).as_posix() != "package_manifest.json"
    )
    assert actual == sorted(listed)
    for rel in actual:
        p = extracted / rel
        assert _sha256(p) == listed[rel]["sha256"], f"哈希不一致 {rel}"
        assert p.stat().st_size == listed[rel]["size"]
    for need in (
        "lib/runtime_typed.o", "lib/liblight_runtime_typed.a",
        "lib/liblight_runtime_typed.dylib" if sys.platform == "darwin"
        else "lib/liblight_runtime_typed.so",
        "lib/tls/libmbedtls.a", "lib/tls/libmbedx509.a", "lib/tls/libmbedcrypto.a",
        "lib/tls/include/mbedtls/ssl.h", "lib/tls/include/psa/crypto_legacy.h",
        "lib/tls/LICENSE", "lib/tls/mbedtls_config.h",
        "stdlib/Base64.light", "stdlib/分布式/节点.light",
        "LICENSES/light-LICENSE.txt", "LICENSES/mbedtls-LICENSE.txt",
    ):
        assert (extracted / need).is_file(), f"离线包缺少 {need}"
    # 标准库源码包不含任何 .py
    stdlib_files = [p.relative_to(extracted).as_posix()
                    for p in (extracted / "stdlib").rglob("*") if p.is_file()]
    assert stdlib_files and all(p.endswith(".light") for p in stdlib_files)
    assert "MIT License" in (extracted / "LICENSES" / "light-LICENSE.txt").read_text(
        encoding="utf-8", errors="replace"
    )
    assert "Apache License" in (extracted / "LICENSES" / "mbedtls-LICENSE.txt").read_text(
        encoding="utf-8", errors="replace"
    )
    # tar 包内也不含 .py
    with tarfile.open(built["bundle"], "r:gz") as tf:
        names = tf.getnames()
    assert not any(n.endswith(".py") for n in names)


def test_离线解压后_TLS_冒烟与无_Python_依赖(built):
    extracted = built["extracted"]
    clang = shutil.which("clang")
    assert clang, "构建机需要 clang"
    work = Path(tempfile.mkdtemp(prefix="light_1b_smoke_"))
    try:
        c = work / "smoke.c"
        c.write_text(
            "#include <stdio.h>\n"
            "const char* dv_tls_backend(void);\n"
            "const char* dv_runtime_abi_tag(void);\n"
            "int main(void) {\n"
            "  printf(\"%s\\n\", dv_tls_backend());\n"
            "  printf(\"%s\\n\", dv_runtime_abi_tag());\n"
            "  return 0;\n"
            "}\n", encoding="utf-8", newline="\n",
        )
        exe = work / "smoke"
        link = [clang, str(c), str(extracted / "lib" / "liblight_runtime_typed.a")]
        if sys.platform == "win32":
            link.extend(WINDOWS_LIBS)
            expected_backend = "Schannel"
        else:
            link.extend(str(extracted / "lib" / "tls" / n) for n in (
                "libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a"))
            link.extend(["-lm", "-pthread"])
            expected_backend = "mbedTLS"
        link.extend(["-o", str(exe)])
        r = subprocess.run(link, capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        assert r.returncode == 0, f"TLS 冒烟链接失败：{r.stderr}"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        run = subprocess.run([str(exe)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", env=env, timeout=30)
        assert run.returncode == 0
        lines = [x.strip() for x in run.stdout.splitlines() if x.strip()]
        assert lines == [expected_backend, built["manifest"]["runtime_abi_tag"]]

        # 静态库/动态库不含 Python 符号
        nm = shutil.which("nm")
        assert nm
        hits = []
        lib_paths = [extracted / "lib" / "liblight_runtime_typed.a"]
        for cand in ("lib/liblight_runtime_typed.dylib", "lib/liblight_runtime_typed.so"):
            if (extracted / cand).is_file():
                lib_paths.append(extracted / cand)
        for lib in lib_paths:
            rr = subprocess.run([nm, "-u" if lib.suffix == ".a" else "-g", str(lib)],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace")
            for line in rr.stdout.splitlines():
                if re.search(
                    r"(?<![A-Za-z0-9_])(_?Py[A-Z][A-Za-z0-9_]*|PyObject|Py_[A-Za-z0-9_]+)(?![A-Za-z0-9_])",
                    line,
                ) or re.search(r"\bpython[0-9.]*\b", line, re.I):
                    hits.append(f"{lib.name}: {line.strip()}")
        assert hits == [], f"运行时库含 Python 符号：{hits[:5]}"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_离线解压后_hello_与导入标准库模块可编译运行(built):
    extracted = built["extracted"]
    pack_mod = _load_module("indep_pack_stdlib_helper", PACK_SCRIPT)
    clang = shutil.which("clang")
    assert clang
    work = Path(tempfile.mkdtemp(prefix="light_1b_compile_"))
    try:
        # hello
        hello_ir = pack_mod._compiler_helper_call(
            REPO, "hello", '输出("hello 1b")\n', work_dir=work
        )
        assert hello_ir["ok"], hello_ir.get("stderr")
        hello = pack_mod._compile_ir_and_link(
            work, "hello", hello_ir["ir"], extracted, clang,
            tls_libs=True, tls_include=extracted / "lib" / "tls" / "include",
        )
        assert hello["ok"] is True, hello
        assert hello["stdout"] == "hello 1b"
        assert hello["returncode"] == 0
        # 至少一个导入纯光明标准库模块（Base64）能编译运行
        std_ir = pack_mod._compiler_helper_call(
            REPO, "stdlib", '从 Base64 导入 Base64编码。\n输出(Base64编码("hi"))\n',
            stdlib_dir=extracted / "stdlib", work_dir=work,
        )
        assert std_ir["ok"], std_ir.get("stderr")
        assert "Base64" in std_ir["modules"]
        std_run = pack_mod._compile_ir_and_link(
            work, "stdlib_probe", std_ir["ir"], extracted, clang,
            tls_libs=True, tls_include=extracted / "lib" / "tls" / "include",
        )
        assert std_run["ok"] is True, std_run
        assert std_run["stdout"] == "aGk="
        # 可执行文件不链接 Python 动态库
        if shutil.which("otool"):
            r = subprocess.run(["otool", "-L", str(work / "hello")],
                               capture_output=True, text=True)
            assert "python" not in (r.stdout or "").lower()
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ── 4. 可复现性与环境缺失诚实处理 ─────────────────────────────────────────

def test_构建产物哈希可复现且与清单一致(built):
    manifest = built["manifest"]
    committed = _manifest()
    # 两次构建（临时目录 vs 已提交清单）打包哈希一致
    assert manifest["bundle"]["sha256"] == committed["bundle"]["sha256"]
    assert manifest["bundle"]["sha256"] == _sha256(built["bundle"])
    assert manifest["bundle"]["size"] == built["bundle"].stat().st_size
    # 记录的核心哈希一致
    for key in ("runtime_typed_sha256", "stdlib_snapshot_sha256",
                "runtime_abi_tag", "package_version", "target_triple"):
        assert manifest[key] == committed[key], f"{key} 不一致"
    files_map = {f["path"]: f["sha256"] for f in manifest["files"]}
    committed_map = {f["path"]: f["sha256"] for f in committed["files"]}
    assert files_map == committed_map
    # 解压后的运行时产物哈希 = manifest 记录
    extracted = built["extracted"]
    for f in manifest["runtime"]["files"]:
        assert _sha256(extracted / f["path"]) == f["sha256"]
    # 同输入强制重建 runtime 产物，哈希与 manifest 记录一致
    rebuild_dir = built["root"] / "runtime_rebuild"
    r = subprocess.run(
        [sys.executable, str(RUNTIME_SCRIPT), "build",
         "--out-dir", str(rebuild_dir), "--force"],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300,
    )
    assert r.returncode == 0, f"runtime 重建失败：{r.stderr}"
    manifest_runtime = {Path(f["path"]).name: f["sha256"]
                        for f in manifest["runtime"]["files"]}
    for name in ("runtime_typed.o", "liblight_runtime_typed.a",
                 "liblight_runtime_typed.dylib"):
        rebuilt = rebuild_dir / name
        if rebuilt.is_file() and name in manifest_runtime:
            assert _sha256(rebuilt) == manifest_runtime[name], f"{name} 重建哈希不一致"
    # TLS 静态库记录哈希与原缓存产物一致
    tls_cache = REPO / "build" / "light_indep" / "tls" / manifest["target_triple"]
    for name in ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a"):
        if (tls_cache / name).is_file():
            recorded = next(
                f["sha256"] for f in manifest["tls"]["files"]
                if f["path"] == f"lib/tls/{name}"
            )
            assert _sha256(tls_cache / name) == recorded


def test_缺_mbedTLS_如实报环境缺失给安装步骤(tmp_path, monkeypatch):
    # TLS 脚本：指定一个空源码树 → rc=3，stderr 含“环境缺失”与安装步骤，不写成功
    empty = tmp_path / "no_mbedtls_here"
    empty.mkdir()
    out = tmp_path / "tls_out"
    r = subprocess.run(
        [sys.executable, str(TLS_SCRIPT), "build",
         "--out-dir", str(out), "--source-dir", str(empty)],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60,
    )
    assert r.returncode == 3
    assert "环境缺失" in r.stderr
    assert "安装" in r.stderr and "libmbedtls" in r.stderr
    assert "通过" in r.stderr or "未找到" in r.stderr
    assert not (out / "libmbedtls.a").exists()

    # 标准库打包统筹：TLS 构建抛 EnvironmentMissing → manifest 写 environment_missing
    pack_mod = _load_module("indep_pack_stdlib_envtest", PACK_SCRIPT)
    tls_mod = _load_module("indep_tls_envtest", TLS_SCRIPT)

    def _raise(*args, **kwargs):
        raise pack_mod.EnvironmentMissing("模拟：未找到 mbedTLS（环境缺失）")

    monkeypatch.setattr(pack_mod, "build_tls_static", _raise)
    manifest_out = tmp_path / "1b_manifest.json"
    with pytest.raises(pack_mod.EnvironmentMissing):
        pack_mod.build_dist(REPO, dist_dir=tmp_path / "dist",
                            manifest_path=manifest_out)
    data = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert data["status"] == "environment_missing"
    assert data["environment_missing"] is True
    assert "环境缺失" in data["error"]
    assert data["install_hint"]
    assert "offline_verify" not in data or "ok" not in data.get("offline_verify", {})
    assert "error" in data["error"] or "mbedTLS" in data["error"]


def test_TLS_脚本_check_可用且版本正确():
    r = subprocess.run(
        [sys.executable, str(TLS_SCRIPT), "check"],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=30,
    )
    # 本机已验证存在 mbedTLS 3.6.7 源码缓存；缺库时应 rc=3 如实报环境缺失（不 skip）
    assert r.returncode == 0, (
        f"本机 mbedTLS 环境缺失（rc={r.returncode}）：{r.stderr}\n"
        "请按脚本打印的安装步骤准备 mbedTLS 3.6.7 源码/开发包，不能跳过 TLS 验收"
    )
    data = json.loads(r.stdout)
    assert data["status"] == "ok"
    assert data["version"] == "3.6.7"
