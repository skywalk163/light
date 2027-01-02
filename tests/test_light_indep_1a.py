# -*- coding: utf-8 -*-
"""T-1850（ADR-1A）验收：独立编译器原生最小闭环。

覆盖：
  - 原生 `light` 驱动 / 私有工具链 / 1B 预编译 runtime+TLS bundle 构建与清单；
  - 客户干净机口径：PATH 只有记录型 Python shim（无 python/python3/py、无 clang），
    执行 `light compile --backend llvm-typed hello.light` 产出可执行并输出预期；
  - 编译器自身运行不触发 Python（shim 0 命中）、不依赖系统 clang（显式使用随包私有 clang）；
  - TLS 后端冒烟内建（POSIX mbedTLS / Windows Schannel）；
  - 未覆盖语法/内建显式报错并标 [1A未覆盖/2F]；
  - 阶段 0 静态契约基线未被破坏、`--backend src` 兼容路径仍在；
  - `src/llvm/compiler.py` 的 D9 接入：优先私有工具链 + 预编译运行时。
"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = REPO / "scripts" / "indep_build_compiler.py"
DRIVER_C = REPO / "src" / "indep" / "light_driver.c"

HELLO_SOURCE = """段落 问候 接收 名字：
    返回 "你好，" + 名字 + "！"

段落 加法 接收 甲, 乙：
    返回 甲 + 乙

设 名字 为 "世界"
打印(问候(名字))
打印(加法(40, 2))
"""


def _target_triple() -> str:
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        from indep_build_runtime_libs import target_info
        return target_info()["target_triple"]
    finally:
        sys.path.pop(0)


def _load(name: str, rel: str):
    path = REPO / rel
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="session")
def bundle():
    r = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "build"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200,
    )
    assert r.returncode == 0, f"构建独立编译器失败：\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    data = json.loads(r.stdout)
    assert data["status"] == "ok"
    return {
        "dir": Path(data["bundle_dir"]),
        "bin": Path(data["binary"]),
        "triple": data["target_triple"],
        "manifest": json.loads(Path(data["manifest"]).read_text(encoding="utf-8")),
        "build_stdout": r.stdout,
    }


@pytest.fixture()
def clean_machine(tmp_path):
    """客户干净机口径：PATH 仅含记录型 Python shim 目录（无 python/clang），空 HOME。"""
    shim_mod = _load("python_shim_1a", "tools/ci/python_shim.py")
    shim_dir = tmp_path / "shims"
    log = tmp_path / "shim_hits.log"
    info = shim_mod.install(shim_dir, log)
    assert info["hit_exit_code"] == 97
    for name in ("python", "python3", "py"):
        assert (shim_dir / name).is_file()
    assert shutil.which("clang", path=str(shim_dir)) is None
    assert shutil.which("python3", path=str(shim_dir)) is not None
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "PATH": str(shim_dir),
        "LIGHT_SHIM_LOG": str(log),
        "TMPDIR": str(tmp_path),
    }
    return {
        "env": env,
        "shim_dir": shim_dir,
        "log": log,
        "read_hits": lambda: shim_mod.read_hits(log),
    }


def _clean_run(cmd, cm: dict, cwd: Path | None = None):
    return subprocess.run(
        cmd, env=cm["env"], cwd=str(cwd) if cwd else None,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )


def test_bundle布局与清单一致(bundle):
    bdir = bundle["dir"]
    bin_path = bundle["bin"]
    assert bin_path.is_file() and os.access(bin_path, os.X_OK)
    assert DRIVER_C.is_file()
    assert bundle["triple"] == _target_triple()
    tc_dir = bdir / "toolchain" / bundle["triple"]
    clang_name = "clang.exe" if sys.platform == "win32" else "clang"
    assert (tc_dir / "bin" / clang_name).is_file()
    assert (bdir / "lib" / "liblight_runtime_typed.a").is_file()
    if sys.platform != "win32":
        for n in ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a"):
            assert (bdir / "lib" / "tls" / n).is_file()
    m = bundle["manifest"]
    assert m["schema"] == "light.indep_compiler_manifest/v1"
    assert m["target_triple"] == bundle["triple"]
    assert m["compiler"]["path"].startswith("bin/light")
    assert m["toolchain_sha256"]
    assert m["runtime_abi_tag"] == "light-runtime-typed-abi-v1"
    # 清单内文件哈希与磁盘一致（抽样核心文件 + 全量条数不为空）
    assert len(m["files"]) > 20
    listed = {f["path"]: f for f in m["files"]}
    import hashlib
    for rel in ("bin/" + bin_path.name, "lib/liblight_runtime_typed.a"):
        p = bdir / rel
        assert p.is_file() and rel in listed
        assert hashlib.sha256(p.read_bytes()).hexdigest() == listed[rel]["sha256"]
    assert (bdir / "compiler_manifest.json").is_file()
    # 未覆盖语法/内建清单非空，进入 2F 待办
    assert m["not_covered_2f"] and any("如果" in x for x in m["not_covered_2f"])


def test_版本输出无Python依赖(bundle, clean_machine):
    r = _clean_run([str(bundle["bin"]), "--version"], clean_machine)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "光明编译器" in out and "v0.4.6" in out and "light" in out
    assert bundle["triple"] in out
    assert clean_machine["read_hits"]() == []


def test_客户机镜像无Python无clang下hello编译运行(bundle, clean_machine, tmp_path):
    work = tmp_path / "hello_proj"
    work.mkdir()
    src = work / "hello.light"
    src.write_text(HELLO_SOURCE, encoding="utf-8", newline="\n")
    out = work / ("hello.exe" if sys.platform == "win32" else "hello")
    r = _clean_run(
        [str(bundle["bin"]), "compile", "--backend", "llvm-typed", str(src),
         "-o", str(out), "-v"],
        clean_machine, cwd=work,
    )
    log = r.stdout + r.stderr
    assert r.returncode == 0, log
    assert out.is_file()
    # 显式证明：链接/IR 编译用的是随包私有工具链 + 预编译 runtime，不是 PATH/系统 clang
    tc_clang = str((bundle["dir"] / "toolchain" / bundle["triple"] / "bin" /
                    ("clang.exe" if sys.platform == "win32" else "clang")))
    assert f"[light] clang={tc_clang}" in log
    assert f"[light] runtime={bundle['dir'] / 'lib' / 'liblight_runtime_typed.a'}" in log
    if sys.platform != "win32":
        assert "[light] tls_libs=3" in log
    assert "/usr/bin/clang" not in log
    assert clean_machine["read_hits"]() == []
    # 产物运行（同一干净环境）输出预期
    run = _clean_run([str(out)], clean_machine, cwd=work)
    assert run.returncode == 0, run.stderr
    assert run.stdout.replace("\r\n", "\n") == "你好，世界！\n42\n"
    assert clean_machine["read_hits"]() == []
    # 产物不依赖 Python 动态库（本机平台检查；其他平台在 1D 报告如实标未验证）
    if sys.platform == "darwin":
        ot = subprocess.run(["otool", "-L", str(out)], capture_output=True, text=True)
        assert ot.returncode == 0
        deps = [line.strip().split(" (", 1)[0] for line in ot.stdout.splitlines()[1:]]
        assert not any("python" in d.lower() for d in deps), deps
    elif sys.platform.startswith("linux"):
        ldd = subprocess.run(["ldd", str(out)], capture_output=True, text=True)
        assert ldd.returncode == 0
        assert "python" not in (ldd.stdout + ldd.stderr).lower()


def test_印别名与TLS后端冒烟(bundle, clean_machine, tmp_path):
    work = tmp_path / "tls_proj"
    work.mkdir()
    src = work / "tls_smoke.light"
    src.write_text('印("你好，世界")\n打印(TLS后端())\n打印(ABI标签())\n',
                   encoding="utf-8", newline="\n")
    out = work / ("tls_smoke.exe" if sys.platform == "win32" else "tls_smoke")
    r = _clean_run([str(bundle["bin"]), "compile", "--backend", "native",
                    str(src), "-o", str(out)], clean_machine, cwd=work)
    assert r.returncode == 0, r.stdout + r.stderr
    run = _clean_run([str(out)], clean_machine, cwd=work)
    assert run.returncode == 0, run.stderr
    expected_backend = "Schannel" if sys.platform == "win32" else "mbedTLS"
    assert run.stdout.replace("\r\n", "\n") == (
        f"你好，世界\n{expected_backend}\nlight-runtime-typed-abi-v1\n"
    )
    assert clean_machine["read_hits"]() == []


def test_移除PATH中的clang后仍可编译并输出预期(bundle, clean_machine, tmp_path):
    # PATH 只有 shim 目录：既无 clang/ld，也无 /usr/bin；编译仍成功且日志只出现私有 clang
    work = tmp_path / "no_clang_path"
    work.mkdir()
    src = work / "hello.light"
    src.write_text('打印("无 clang PATH 编译通过")\n打印(1 + 2 * 3)\n',
                   encoding="utf-8", newline="\n")
    out = work / ("hello.exe" if sys.platform == "win32" else "hello")
    assert shutil.which("clang", path=clean_machine["env"]["PATH"]) is None
    r = _clean_run([str(bundle["bin"]), "compile", "--backend", "llvm-typed",
                    str(src), "-o", str(out), "-v"], clean_machine, cwd=work)
    assert r.returncode == 0, r.stdout + r.stderr
    assert clean_machine["read_hits"]() == []
    run = _clean_run([str(out)], clean_machine, cwd=work)
    assert run.returncode == 0
    assert run.stdout.replace("\r\n", "\n") == "无 clang PATH 编译通过\n7\n"


def test_未覆盖语法显式报错不静默(bundle, clean_machine, tmp_path):
    work = tmp_path / "bad_proj"
    work.mkdir()
    src = work / "bad.light"
    src.write_text('如果 真：\n    打印("x")\n', encoding="utf-8", newline="\n")
    out = work / "bad"
    r = _clean_run([str(bundle["bin"]), "compile", "--backend", "llvm-typed",
                    str(src), "-o", str(out)], clean_machine, cwd=work)
    assert r.returncode != 0
    assert "1A未覆盖" in (r.stdout + r.stderr) and "2F" in (r.stdout + r.stderr)
    assert not out.exists()
    # 未定义函数/内建同样显式失败并入 2F
    src2 = work / "unknown_call.light"
    src2.write_text('打印(未知内建("x"))\n', encoding="utf-8", newline="\n")
    r2 = _clean_run([str(bundle["bin"]), "compile", "--backend", "llvm-typed",
                     str(src2), "-o", str(work / "u")], clean_machine, cwd=work)
    assert r2.returncode != 0
    assert "未在 1A 最小闭环覆盖" in (r2.stdout + r2.stderr)
    assert clean_machine["read_hits"]() == []


def test_阶段0静态契约基线未破坏():
    cf = _load("contract_freeze_1a", "tools/ci/contract_freeze.py")
    obs = cf.observe_surface(REPO)
    diffs = cf._compare_surface(obs, cf.CONTRACT_BASELINE)
    assert diffs == [], diffs
    assert obs["compile_backend_default"] == "src"
    assert obs["run_backend_choices"] == ["antlr", "src", "native", "llvm-typed"]
    assert obs["aliases"] == {"运行": "run", "检查": "check", "编译": "compile",
                              "测试": "test", "格式化": "fmt"}
    assert obs["entry_points"] == {"light": "cli.light:main", "lightc": "cli.lightc:main"}
    assert obs["l4_switch"]["cli_flags_present"] == []


def test_src后端兼容路径不变(bundle, tmp_path):
    src = tmp_path / "src_hello.light"
    src.write_text('设 消息 为 "hello" + " src"\n打印(消息)\n打印(40 + 2)\n',
                   encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src") + os.pathsep + str(REPO)
    r = subprocess.run(
        [sys.executable, "-m", "cli.light", "run", str(src)],
        cwd=str(REPO), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.replace("\r\n", "\n") == "hello src\n42\n"


def test_python编译器优先私有工具链与预编译运行时(bundle, tmp_path, monkeypatch):
    sys.path.insert(0, str(REPO / "src"))
    try:
        import llvm.compiler as lc
    finally:
        if str(REPO / "src") in sys.path:
            sys.path.remove(str(REPO / "src"))
    tc_dir = bundle["dir"] / "toolchain" / bundle["triple"]
    monkeypatch.delenv("LIGHT_CLANG", raising=False)
    monkeypatch.setenv("LIGHT_TOOLCHAIN_DIR", str(tc_dir))
    monkeypatch.setenv("LIGHT_PREBUILT_RUNTIME_DIR", str(bundle["dir"] / "lib"))
    clang = lc.find_clang()
    assert Path(clang).resolve() == (tc_dir / "bin" /
                                    ("clang.exe" if sys.platform == "win32" else "clang")).resolve()
    pre = lc.find_prebuilt_runtime_libs(clang)
    assert pre is not None
    assert Path(pre["runtime"]).resolve() == (
        bundle["dir"] / "lib" / "liblight_runtime_typed.a").resolve()
    if sys.platform != "win32":
        assert len(pre["tls"]) == 3
    # 通过 Python 编译器入口（D9 接入）编译最小 hello：应使用预编译 runtime 且输出可运行
    src = tmp_path / "py_hello.light"
    src.write_text('设 消息 为 "hello" + " 1a-py"\n打印(消息)\n打印(40 + 2)\n',
                   encoding="utf-8", newline="\n")
    out = tmp_path / "py_hello"
    exe = lc.compile_light_typed(str(src), str(out), verbose=False)
    assert Path(exe).is_file()
    assert not (tmp_path / "py_hello_runtime.o").exists()
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert run.stdout.replace("\r\n", "\n") == "hello 1a-py\n42\n"
    # 显式无效的 LIGHT_TOOLCHAIN_DIR 必须报错，不静默回落系统 clang
    monkeypatch.setenv("LIGHT_TOOLCHAIN_DIR", str(tmp_path / "no_such_toolchain"))
    with pytest.raises(RuntimeError):
        lc.find_clang()
