#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-1A（T-1850）：独立编译器（原生 `light` 驱动）构建与随包私有工具链准备。

职责：
  1. 复用 1B 产物（runtime_typed 预编译静态库 + mbedTLS 静态库 + 纯光明 stdlib），
     若缺失则调用 `scripts/indep_pack_stdlib.py build`（不覆盖 tracked manifest，
     写到 build/light_indep/1b_manifest.local.json）；
  2. 构建 `src/indep/light_driver.c` → 原生 `bin/light`（无 Python 依赖）；
  3. 按 D9（方案 B：随包私有 clang + lld/ld）准备 `toolchain/<triple>/`：
     - macOS：复制真实 clang + ld + @rpath 依赖库（libtapi/libswiftDemangle），
       记录 `sysroot.txt`（本机 SDK；未随包的部分在 ADR 如实标未验证）；
     - Linux：复制 clang + ld.lld（或系统 ld）并记录 link_flags；
     - Windows：复制 clang.exe + lld-link.exe（本机不可实测，静态准备，ADR 标未验证）；
  4. 组装自包含 bundle：`build/light_indep/compiler/<triple>/`
       bin/light
       toolchain/<triple>/{bin,lib,sysroot.txt,ir_flags.txt,link_flags.txt,...}
       lib/...（1B 预编译 runtime/TLS）
       stdlib/... LICENSES/...
     写出 `compiler_manifest.json`，打印 JSON 摘要（含哈希/路径/工具链信息）。

用法：
  python3 scripts/indep_build_compiler.py build [--force-1b] [--out-dir ...]
  python3 scripts/indep_build_compiler.py check
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from indep_build_runtime_libs import sha256_file, target_info  # noqa: E402

SCHEMA = "light.indep_compiler_manifest/v1"
TOOLCHAIN_SCHEMA = "light.indep_toolchain_manifest/v1"
COMPILER_VERSION = "0.4.6"


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 900,
         check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(
            f"命令失败（rc={r.returncode}）：{' '.join(cmd)}\n"
            f"stdout:\n{(r.stdout or '')[-2000:]}\nstderr:\n{(r.stderr or '')[-3000:]}"
        )
    return r


def _copy_file(src, dst) -> None:
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
        return
    # macOS APFS 上优先用 clonefile（cp -c），避免每次真实复制 200MB clang；失败回退普通复制
    if sys.platform == "darwin" and shutil.which("cp"):
        r = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True)
        if r.returncode == 0:
            shutil.copystat(src, dst, follow_symlinks=False)
            return
    shutil.copy2(src, dst)


def _tool_version(cc: Path) -> str:
    try:
        r = subprocess.run([str(cc), "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
        text = (r.stdout or "") + (r.stderr or "")
        return (text.splitlines() or ["unknown"])[0].strip()
    except Exception:
        return "unknown"


def _clang_major(version_text: str) -> int | None:
    m = re.search(r"(?:Apple clang version|clang version)\s+(\d+)", version_text)
    return int(m.group(1)) if m else None


def _xcrun_find(tool: str) -> Path | None:
    if sys.platform != "darwin" or not shutil.which("xcrun"):
        return None
    r = subprocess.run(["xcrun", "--find", tool], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30)
    if r.returncode == 0:
        p = Path(r.stdout.strip())
        if p.is_file():
            return p
    return None


def _host_clang_for_build() -> Path:
    """构建编译器自身使用（可用 xcrun stub；带 SDK 解析头文件）。"""
    if sys.platform == "darwin":
        real = _xcrun_find("clang")
        if real:
            return real
        return Path("/usr/bin/clang")
    cc = shutil.which("clang")
    if cc:
        return Path(cc)
    raise RuntimeError("构建独立编译器需要构建机 clang（仅构建期使用，客户机不需要）")


def _sdk_path_darwin() -> str | None:
    r = subprocess.run(["xcrun", "--show-sdk-path"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30)
    if r.returncode == 0 and r.stdout.strip():
        p = Path(r.stdout.strip())
        if p.is_dir():
            return str(p)
    for cand in (
        "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk",
        "/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk",
    ):
        if Path(cand).is_dir():
            return cand
    return None


def _otool_rpath_deps(binary: Path) -> list[str]:
    r = subprocess.run(["otool", "-L", str(binary)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30)
    if r.returncode != 0:
        return []
    deps = []
    for line in r.stdout.splitlines()[1:]:
        name = line.strip().split(" (", 1)[0].strip()
        if name.startswith("@rpath/"):
            deps.append(name[len("@rpath/"):])
    return deps


def _stage_toolchain_macos(repo: Path, tc_dir: Path) -> dict:
    clang_real = _xcrun_find("clang")
    if not clang_real:
        cand = Path("/Library/Developer/CommandLineTools/usr/bin/clang")
        if cand.is_file() and cand.stat().st_size > 1_000_000:
            clang_real = cand
    if not clang_real:
        raise RuntimeError("未找到真实 clang（xcrun --find clang 失败）；无法准备私有工具链")
    ld_real = _xcrun_find("ld")
    if not ld_real:
        cand = clang_real.parent / "ld"
        if cand.is_file():
            ld_real = cand
    if not ld_real:
        raise RuntimeError("未找到链接器 ld；无法准备私有工具链")

    bin_dir = tc_dir / "bin"
    lib_dir = tc_dir / "lib"
    bin_dir.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)
    sl_clang = bin_dir / "clang"
    sl_ld = bin_dir / "ld"
    _copy_file(clang_real, sl_clang)
    _copy_file(ld_real, sl_ld)
    os.chmod(sl_clang, 0o755)
    os.chmod(sl_ld, 0o755)

    copied_libs = []
    search_libs = {
        (ld_real.parent.parent / "lib"),
        (clang_real.parent.parent / "lib"),
    }
    seen = set()
    queue = list(_otool_rpath_deps(ld_real))
    while queue:
        name = queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        src = next((d / name for d in search_libs if (d / name).is_file()), None)
        if not src:
            raise RuntimeError(f"缺少随包链接器依赖库 {name}（在 {sorted(map(str, search_libs))} 未找到）")
        dst = lib_dir / name
        _copy_file(src, dst)
        copied_libs.append(name)
        for dep in _otool_rpath_deps(src):
            if dep not in seen:
                queue.append(dep)

    sdk = _sdk_path_darwin()
    if sdk:
        (tc_dir / "sysroot.txt").write_text(sdk + "\n", encoding="utf-8", newline="\n")
    else:
        (tc_dir / "sysroot.txt").write_text("", encoding="utf-8", newline="\n")

    version = _tool_version(sl_clang)
    major = _clang_major(version)
    ir_flags = []
    if major is not None and major < 15:
        ir_flags.extend(["-mllvm", "-opaque-pointers"])
    # 目标三元组与驱动 IR 的 triple 可能只有 major 差异，避免无关警告污染 stderr
    ir_flags.append("-Wno-override-module")
    (tc_dir / "ir_flags.txt").write_text(" ".join(ir_flags) + "\n", encoding="utf-8", newline="\n")
    (tc_dir / "link_flags.txt").write_text("\n", encoding="utf-8", newline="\n")

    return {
        "platform": "darwin",
        "clang_source": str(clang_real),
        "clang_version": version,
        "linker_source": str(ld_real),
        "linker": "ld",
        "rpath_libs": copied_libs,
        "sysroot": sdk,
        "sysroot_bundled": False,
        "ir_flags": ir_flags,
        "link_flags": [],
        "notes": [
            "私有 clang 随包；ld 随包（含 libtapi/libswiftDemangle）",
            "macOS SDK/sysroot 未随包，仅记录本机 SDK 路径；无 Xcode/SDK 的干净 macOS 客户机未验证",
        ],
    }


def _stage_toolchain_linux(repo: Path, tc_dir: Path) -> dict:
    cc = shutil.which("clang") or "/usr/bin/clang"
    if not Path(cc).is_file():
        raise RuntimeError("未找到构建机 clang；无法准备 Linux 私有工具链")
    clang_real = Path(cc).resolve()
    bin_dir = tc_dir / "bin"
    lib_dir = tc_dir / "lib"
    bin_dir.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)
    sl_clang = bin_dir / "clang"
    _copy_file(clang_real, sl_clang)
    os.chmod(sl_clang, 0o755)

    lld = shutil.which("ld.lld") or shutil.which("lld")
    link_flags = []
    linker_name = None
    if lld:
        dst = bin_dir / "ld.lld"
        _copy_file(Path(lld).resolve(), dst)
        os.chmod(dst, 0o755)
        linker_name = str(lld)
        link_flags = ["-fuse-ld=lld"]
    else:
        ld = shutil.which("ld") or ("/usr/bin/ld" if Path("/usr/bin/ld").is_file() else None)
        if ld:
            dst = bin_dir / "ld"
            _copy_file(Path(ld).resolve(), dst)
            os.chmod(dst, 0o755)
            linker_name = str(ld)
        else:
            raise RuntimeError("未找到 ld.lld/lld/ld；无法准备 Linux 私有链接器")

    version = _tool_version(sl_clang)
    major = _clang_major(version)
    ir_flags = []
    if major is not None and major < 15:
        ir_flags.extend(["-mllvm", "-opaque-pointers"])
    ir_flags.append("-Wno-override-module")
    (tc_dir / "ir_flags.txt").write_text(" ".join(ir_flags) + "\n", encoding="utf-8", newline="\n")
    (tc_dir / "link_flags.txt").write_text(" ".join(link_flags) + "\n", encoding="utf-8", newline="\n")
    (tc_dir / "sysroot.txt").write_text("\n", encoding="utf-8", newline="\n")
    return {
        "platform": "linux",
        "clang_source": str(clang_real),
        "clang_version": version,
        "linker_source": linker_name,
        "linker": "ld.lld" if lld else "ld",
        "rpath_libs": [],
        "sysroot": None,
        "sysroot_bundled": False,
        "ir_flags": ir_flags,
        "link_flags": link_flags,
        "notes": [
            "私有 clang + lld（或系统 ld 副本）随包；glibc/crt 等系统运行库未随包",
            "Linux 实机未验证（本机为 macOS）；需在 Linux 构建机复跑构建并做 M1 验收",
        ],
    }


def _stage_toolchain_windows(repo: Path, tc_dir: Path) -> dict:
    cc = shutil.which("clang")
    if not cc:
        cand = Path("C:/Program Files/LLVM/bin/clang.exe")
        cc = str(cand) if cand.is_file() else None
    if not cc or not Path(cc).is_file():
        raise RuntimeError("未找到构建机 clang.exe；无法准备 Windows 私有工具链")
    clang_real = Path(cc).resolve()
    bin_dir = tc_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    sl_clang = bin_dir / "clang.exe"
    _copy_file(clang_real, sl_clang)
    lld_link = shutil.which("lld-link")
    if not lld_link:
        cand = clang_real.parent / "lld-link.exe"
        lld_link = str(cand) if cand.is_file() else None
    if not lld_link or not Path(lld_link).is_file():
        raise RuntimeError("未找到 lld-link.exe；无法准备 Windows 私有链接器")
    sl_lld = bin_dir / "lld-link.exe"
    _copy_file(Path(lld_link).resolve(), sl_lld)
    version = _tool_version(sl_clang)
    major = _clang_major(version)
    ir_flags = []
    if major is not None and major < 15:
        ir_flags.extend(["-mllvm", "-opaque-pointers"])
    ir_flags.append("-Wno-override-module")
    link_flags = ["-fuse-ld=lld"]
    (tc_dir / "ir_flags.txt").write_text(" ".join(ir_flags) + "\n", encoding="utf-8", newline="\n")
    (tc_dir / "link_flags.txt").write_text(" ".join(link_flags) + "\n", encoding="utf-8", newline="\n")
    (tc_dir / "sysroot.txt").write_text("\n", encoding="utf-8", newline="\n")
    return {
        "platform": "win32",
        "clang_source": str(clang_real),
        "clang_version": version,
        "linker_source": str(lld_link),
        "linker": "lld-link",
        "rpath_libs": [],
        "sysroot": None,
        "sysroot_bundled": False,
        "ir_flags": ir_flags,
        "link_flags": link_flags,
        "notes": [
            "私有 clang.exe + lld-link.exe 随包；Windows SDK/CRT 未随包",
            "Windows 实机未验证；需在 Windows 构建机复跑构建并做 M1 验收",
        ],
    }


def _tree_fingerprint(files: list[Path], base: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(files, key=lambda p: p.relative_to(base).as_posix()):
        rel = f.relative_to(base).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(sha256_file(f).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def stage_toolchain(repo: Path, build_root: Path, triple: str, platform_name: str,
                    force: bool = False) -> dict:
    tc_dir = build_root / "toolchain" / triple
    manifest_path = tc_dir / "toolchain_manifest.json"
    if not force and manifest_path.is_file():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (old.get("target_triple") == triple and
                    (tc_dir / "bin" / ("clang.exe" if platform_name == "win32" else "clang")).is_file()):
                return old
        except Exception:
            pass
    if tc_dir.exists():
        shutil.rmtree(tc_dir)
    tc_dir.mkdir(parents=True, exist_ok=True)
    if platform_name == "darwin":
        info = _stage_toolchain_macos(repo, tc_dir)
    elif platform_name == "win32":
        info = _stage_toolchain_windows(repo, tc_dir)
    else:
        info = _stage_toolchain_linux(repo, tc_dir)

    files = sorted(p for p in tc_dir.rglob("*") if p.is_file())
    info.update({
        "schema": TOOLCHAIN_SCHEMA,
        "target_triple": triple,
        "generated_at": _now_iso(),
        "files": [
            {"path": p.relative_to(tc_dir).as_posix(), "sha256": sha256_file(p),
             "size": p.stat().st_size}
            for p in files
        ],
        "toolchain_sha256": _tree_fingerprint(files, tc_dir),
        "status": "staged",
        "unverified": (
            ["macOS 无 Xcode/SDK 的干净客户机未验证（SDK 未随包）"] if platform_name == "darwin"
            else ["本机非该平台，工具链未实机验证"] if platform_name != "win32" or sys.platform != "win32"
            else []
        ),
    })
    manifest_path.write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8", newline="\n")
    return info


def ensure_1b_stage(repo: Path, build_root: Path, triple: str, force: bool = False) -> Path:
    dist_root = build_root / "dist"
    stage = dist_root / triple
    required = [
        stage / "lib" / "liblight_runtime_typed.a",
        stage / "lib" / "tls" / "libmbedtls.a",
        stage / "stdlib",
    ]
    if not force and all(p.exists() for p in required):
        return stage
    manifest_local = build_root / "1b_manifest.local.json"
    cmd = [
        sys.executable,
        str(repo / "scripts" / "indep_pack_stdlib.py"),
        "build",
        "--repo", str(repo),
        "--dist-dir", str(dist_root),
        "--manifest", str(manifest_local),
    ]
    if force:
        cmd.append("--force")
    r = _run(cmd, timeout=1200)
    if not all(p.exists() for p in required):
        raise RuntimeError(f"1B 资产构建后仍缺少必要文件：{r.stdout}\n{r.stderr}")
    return stage


def build_compiler(repo: Path, out_root: Path | None = None, force_1b: bool = False,
                   force_toolchain: bool = False, verbose: bool = False) -> dict:
    repo = repo.resolve()
    info = target_info()
    triple = info["target_triple"]
    platform_name = info["platform"]
    build_root = (repo / "build" / "light_indep").resolve()
    build_root.mkdir(parents=True, exist_ok=True)
    out_root = Path(out_root).resolve() if out_root else (build_root / "compiler")
    bundle = out_root / triple
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)

    # 1) 1B 预编译 runtime/TLS/stdlib
    stage_1b = ensure_1b_stage(repo, build_root, triple, force=force_1b)
    for item in sorted(stage_1b.iterdir()):
        dst = bundle / item.name
        if item.is_dir():
            shutil.copytree(item, dst, copy_function=_copy_file)
        else:
            _copy_file(item, dst)
    # 1B 的 package_manifest 未含 1A 编译器/工具链；另写 compiler_manifest，
    # 保留 1B package_manifest 不篡改，1D 合包时重新生成最终 package_manifest。
    if (bundle / "package_manifest.json").exists():
        shutil.move(str(bundle / "package_manifest.json"),
                    str(bundle / "package_manifest_1b.json"))

    # 2) 原生 light 驱动
    bin_dir = bundle / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    cc = _host_clang_for_build()
    out_bin = bin_dir / ("light.exe" if platform_name == "win32" else "light")
    src_c = repo / "src" / "indep" / "light_driver.c"
    cflags = [
        str(cc), "-std=c11", "-O2", "-Wall", "-Wextra",
        f'-DLIGHT_TARGET_TRIPLE="{triple}"',
        f'-DLIGHT_COMPILER_VERSION="{COMPILER_VERSION}"',
    ]
    if platform_name == "darwin":
        sdk = _sdk_path_darwin()
        if sdk:
            cflags.extend(["-isysroot", sdk])
    cflags.extend([str(src_c), "-o", str(out_bin)])
    if verbose:
        print("[build_compiler] 编译驱动：", " ".join(cflags), file=sys.stderr)
    _run(cflags, timeout=300)
    os.chmod(out_bin, 0o755)

    # 3) 私有工具链
    tc_info = stage_toolchain(repo, build_root, triple, platform_name,
                              force=force_toolchain)
    shutil.copytree(build_root / "toolchain" / triple, bundle / "toolchain" / triple,
                    copy_function=_copy_file)

    # 4) 编译器 bundle 清单
    files = sorted(p for p in bundle.rglob("*") if p.is_file())
    manifest = {
        "schema": SCHEMA,
        "package_version": f"{COMPILER_VERSION}-indep-1a",
        "target_triple": triple,
        "platform": platform_name,
        "arch": info["arch"],
        "generated_at": _now_iso(),
        "compiler": {
            "path": f"bin/{out_bin.name}",
            "sha256": sha256_file(out_bin),
            "size": out_bin.stat().st_size,
            "version": COMPILER_VERSION,
            "source": "src/indep/light_driver.c",
            "source_sha256": sha256_file(src_c),
            "runtime_dependency": "none (native C executable; no Python)",
        },
        "runtime_abi_tag": "light-runtime-typed-abi-v1",
        "llvm_version": tc_info.get("clang_version"),
        "toolchain_sha256": tc_info.get("toolchain_sha256"),
        "toolchain": {
            "path": f"toolchain/{triple}",
            "clang_version": tc_info.get("clang_version"),
            "linker": tc_info.get("linker"),
            "sysroot": tc_info.get("sysroot"),
            "sysroot_bundled": tc_info.get("sysroot_bundled"),
            "ir_flags": tc_info.get("ir_flags", []),
            "link_flags": tc_info.get("link_flags", []),
            "status": "staged",
            "unverified": tc_info.get("unverified", []),
        },
        "runtime_lib": {
            "path": "lib/liblight_runtime_typed.a",
            "sha256": sha256_file(bundle / "lib" / "liblight_runtime_typed.a"),
        },
        "tls_libs": [
            {"path": f"lib/tls/{n}", "sha256": sha256_file(bundle / "lib" / "tls" / n)}
            for n in ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a")
            if (bundle / "lib" / "tls" / n).is_file()
        ],
        "files": [
            {"path": p.relative_to(bundle).as_posix(), "sha256": sha256_file(p),
             "size": p.stat().st_size}
            for p in files if p.name != "compiler_manifest.json"
        ],
        "bundle_sha256": _tree_fingerprint(files, bundle),
        "supported_subset": [
            "段落 函数 接收 参数：/ 返回",
            "设 变量 为 表达式",
            "打印/输出/印(表达式)",
            "字符串字面量、整数、布尔、变量、函数调用、+ - * / %、比较、括号",
            "TLS后端()/ABI标签() 冒烟内建（1D 验收用）",
        ],
        "not_covered_2f": [
            "如果/否则/当/遍历/对于 控制流",
            "类/对象/列表/字典/浮点/元组",
            "多模块 导入/从…导入 与标准库模块加载",
            "异常处理/闭包/一等函数/装饰器/并发/IO 内建",
            "完整标准库内建与类方法调用",
        ],
    }
    (bundle / "compiler_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    manifest["bundle_dir"] = str(bundle)
    manifest["binary"] = str(out_bin)
    manifest["manifest_path"] = str(bundle / "compiler_manifest.json")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ADR-1A 独立编译器构建脚本")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build", help="构建原生 light 驱动与自包含 bundle")
    b.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    b.add_argument("--out-dir", default=None)
    b.add_argument("--force-1b", action="store_true")
    b.add_argument("--force-toolchain", action="store_true")
    b.add_argument("--verbose", action="store_true")
    c = sub.add_parser("check", help="检查 bundle 是否就绪")
    c.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    args = ap.parse_args(argv)
    repo = Path(getattr(args, "repo", Path(__file__).resolve().parents[1])).resolve()
    try:
        if args.cmd == "check":
            info = target_info()
            bundle = repo / "build" / "light_indep" / "compiler" / info["target_triple"]
            ok = (bundle / "bin" / "light").is_file() and (
                bundle / "compiler_manifest.json").is_file()
            print(json.dumps({"status": "ok" if ok else "missing",
                              "bundle_dir": str(bundle)}, ensure_ascii=False, indent=2))
            return 0 if ok else 1
        # 默认按 build 处理
        res = build_compiler(
            repo,
            out_root=Path(args.out_dir).resolve() if getattr(args, "out_dir", None) else None,
            force_1b=getattr(args, "force_1b", False),
            force_toolchain=getattr(args, "force_toolchain", False),
            verbose=getattr(args, "verbose", False),
        )
        print(json.dumps({
            "status": "ok",
            "target_triple": res["target_triple"],
            "platform": res["platform"],
            "arch": res["arch"],
            "bundle_dir": res["bundle_dir"],
            "binary": res["binary"],
            "manifest": res["manifest_path"],
            "compiler_sha256": res["compiler"]["sha256"],
            "toolchain_sha256": res["toolchain_sha256"],
            "clang_version": res["toolchain"]["clang_version"],
        }, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:
        print(f"[build_compiler] 失败：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
