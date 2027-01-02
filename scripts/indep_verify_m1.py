#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-1D（T-1853）：独立包打包、客户干净镜像 M1 验收与 1d_m1_report.json 生成。

职责：
  1. 用新独立编译器重建产物（调用 `scripts/indep_build_compiler.py build --force-1b`，
     不复用 lightharness 2026-12-24 旧 built 哈希），组装当前平台发行包：
       - bin/light[.exe] + 私有工具链 + 1B runtime/TLS/stdlib + 安装/卸载脚本 + 许可证
       - VERSION + package_manifest.json（D9-6 字段齐备）
       - 确定性 tar.gz（POSIX）/ zip（Windows）与 .sha256 校验文件 / SHA256SUMS
  2. 客户干净镜像口径验收（当前平台）：
       - sanitized PATH：只含记录型 Python shim + 白名单 POSIX 基础工具；
         无真实 Python 解释器、无系统 clang（PATH 中 clang 不可解析）；
       - 全流程：安装 → `--version` → `light compile --backend llvm-typed hello.light`
         → 运行产物 → TLS 后端冒烟（`TLS后端()` + `ABI标签()`）→ 卸载；
       - 记录包体大小/SHA256、产物无 Python 动态库依赖（Windows PE 导入表解析、
         Linux ldd/file、macOS otool -L）、shim 0 命中证据。
  3. 输出 `reports/light_indep/1d_m1_report.json`（schema=light.indep_m1_report/v1）：
     按 windows/linux/macos 列出 M1a/M1b 判定、命令、证据、未验证项；
     缺平台（非当前宿主）只标“未验证”，不伪造实机结论。

用法：
  python3 scripts/indep_verify_m1.py verify [--repo ...] [--report ...]
  python3 scripts/indep_verify_m1.py package [--repo ...] [--release-dir ...]
  python3 scripts/indep_verify_m1.py --help
"""

from __future__ import annotations

import argparse
import datetime as _dt
import gzip
import hashlib
import io
import json
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

SCHEMA = "light.indep_m1_report/v1"
PACKAGE_MANIFEST_SCHEMA = "light.indep_package_manifest/v1"
PACKAGE_VERSION = "0.4.6-indep-1d"
D9_UNCOMPRESSED_LIMIT = 260 * 1024 * 1024
D9_ARCHIVE_LIMIT = 110 * 1024 * 1024
M1A_REQUIRED = ("windows", "linux")
ALL_PLATFORMS = ("windows", "linux", "macos")
TLS_EXPECTED = {"windows": "Schannel", "linux": "mbedTLS", "macos": "mbedTLS"}
RUNTIME_ABI_TAG = "light-runtime-typed-abi-v1"
HELLO_EXPECTED = "你好，世界！\n42\n"

POSIX_CLEAN_TOOLS = [
    "sh", "find", "sed", "awk", "cut", "sort", "tr", "wc", "cp", "mv", "rm",
    "mkdir", "rmdir", "dirname", "basename", "chmod", "grep", "cat", "tail",
    "head", "printf", "expr", "uname", "date", "shasum", "sha256sum", "openssl",
    "perl", "file", "otool", "ldd", "tar", "gzip", "env", "touch",
]
FORBIDDEN_CLEAN_NAMES = {"python", "python3", "py", "clang", "clang++", "cc", "gcc"}

HELLO_SOURCE = """段落 问候 接收 名字：
    返回 "你好，" + 名字 + "！"

段落 加法 接收 甲, 乙：
    返回 甲 + 乙

设 名字 为 "世界"
打印(问候(名字))
打印(加法(40, 2))
"""

TLS_SOURCE = """打印(TLS后端())
打印(ABI标签())
"""


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def target_triple(platform_key: str, arch: str | None = None) -> str:
    mach = (arch or platform.machine() or "x86_64").lower()
    if platform_key == "windows":
        return "aarch64-pc-windows-msvc" if mach in ("arm64", "aarch64") else "x86_64-pc-windows-msvc"
    if platform_key == "macos":
        return "arm64-apple-macosx" if mach in ("arm64", "aarch64") else "x86_64-apple-macosx"
    return "aarch64-unknown-linux-gnu" if mach in ("arm64", "aarch64") else "x86_64-unknown-linux-gnu"


def host_platform_key() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux"


def _copy_file_clone(src, dst) -> None:
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and shutil.which("cp"):
        r = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True)
        if r.returncode == 0:
            shutil.copystat(src, dst, follow_symlinks=False)
            return
    shutil.copy2(src, dst)


def _safe_truncate(text: str, limit: int = 4000) -> str:
    if text is None:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[截断，共 {len(text)} 字符]"


def run_cmd(cmd: list[str], env: dict | None = None, cwd: Path | None = None,
            timeout: int = 300) -> dict:
    t0 = time.time()
    try:
        r = subprocess.run(
            [str(x) for x in cmd], env=env, cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        return {
            "cmd": [str(x) for x in cmd],
            "rc": r.returncode,
            "ok": r.returncode == 0,
            "stdout": _safe_truncate(r.stdout or ""),
            "stderr": _safe_truncate(r.stderr or ""),
            "duration_s": round(time.time() - t0, 3),
        }
    except Exception as e:  # noqa: BLE001
        return {
            "cmd": [str(x) for x in cmd],
            "rc": None,
            "ok": False,
            "stdout": "",
            "stderr": f"{type(e).__name__}: {e}",
            "duration_s": round(time.time() - t0, 3),
        }


# ============================== 客户干净镜像工具链 ============================== #

def install_python_shim(shim_dir: Path, log_path: Path) -> dict:
    """写记录型 Python shim（python/python3/py），命中即记日志并 exit 97。"""
    shim_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists():
        log_path.write_text("", encoding="utf-8")
    posix_tpl = """#!/bin/sh
# light-python-shim (1D clean-machine recorder)：命中即记账并失败，退出码 97
log="${{LIGHT_SHIM_LOG:-{default_log}}}"
printf '%s\\t%s\\t%s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo unknown)" "$0" "$*" >> "$log" 2>/dev/null || true
printf 'light-python-shim: 检测到对 Python 的调用: %s %s（客户机镜像不允许运行期 Python，命中即失败）\\n' "$0" "$*" >&2
exit 97
"""
    cmd_tpl = (
        "@echo off\r\n"
        "rem light-python-shim (1D clean-machine recorder)\r\n"
        "setlocal\r\n"
        "set \"LOG=%LIGHT_SHIM_LOG%\"\r\n"
        "if \"%LOG%\"==\"\" set \"LOG={default_log}\"\r\n"
        "echo %DATE% %TIME%\t%~f0\t%*>>\"%LOG%\"\r\n"
        "echo light-python-shim: 检测到对 Python 的调用: %~f0 %* 1>&2\r\n"
        "exit /b 97\r\n"
    )
    files = []
    for name in ("python", "python3", "py"):
        p = shim_dir / name
        p.write_text(posix_tpl.format(default_log=str(log_path)), encoding="utf-8",
                     newline="\n")
        os.chmod(p, 0o755)
        files.append(str(p))
        w = shim_dir / f"{name}.cmd"
        w.write_text(cmd_tpl.format(default_log=str(log_path)), encoding="utf-8",
                     newline="\r\n")
        files.append(str(w))
    return {"shim_dir": str(shim_dir), "log": str(log_path), "files": files,
            "names": ["python", "python3", "py"], "hit_exit_code": 97}


def read_shim_hits(log_path: Path) -> list[str]:
    if not Path(log_path).is_file():
        return []
    return [ln for ln in Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()]


def build_clean_tool_dir(clean_bin: Path) -> dict:
    """构造只含白名单基础工具的 sanitized bin 目录（排除 python/clang 等）。

    客户干净镜像不是“没有操作系统工具”，而是“没有 Python 解释器、没有系统 clang、
    没有 PyPI/pip”。安装脚本需要的 POSIX 基础工具（sh/find/sed/awk/sha256 等）以
    绝对路径符号链接到该目录；绝不把 /usr/bin、/bin 整体放进 PATH（macOS 的
    /usr/bin 下有 clang/python3 stub）。
    """
    clean_bin.mkdir(parents=True, exist_ok=True)
    host_path = os.environ.get("PATH", "")
    linked = []
    skipped = []
    if sys.platform == "win32":
        # Windows：尽量用 System32 中非 python/clang 的工具目录，避免系统 PATH 中
        # 的开发工具泄漏；真实 Windows 实机验收由 Windows 构建机执行（本机未验证）。
        winroot = os.environ.get("SystemRoot", r"C:\Windows")
        for d in (os.path.join(winroot, "System32"),
                  os.path.join(winroot, "System32", "WindowsPowerShell", "v1.0"),
                  winroot):
            if os.path.isdir(d):
                for entry in os.listdir(d):
                    low = entry.lower()
                    if any(b in low for b in ("python", "clang", "lld")):
                        continue
                    src = Path(d) / entry
                    dst = clean_bin / entry
                    if src.is_file() and not dst.exists():
                        try:
                            os.symlink(str(src), str(dst))
                        except OSError:
                            pass
        return {"clean_bin": str(clean_bin), "tools": sorted(os.listdir(clean_bin)),
                "host_path_used": False, "forbidden_present": []}

    # macOS 没有 sha256sum；/usr/bin/shasum 是 Perl 脚本，符号链接到临时目录会被
    # Perl 多版本包装器拒绝（"perl can't run .../shasum"）。在干净镜像中用
    # openssl 生成一个等价的最小 sha256sum 工具（仍是白名单基础工具，非 Python/clang）。
    host_sha256sum = shutil.which("sha256sum", path=host_path)
    if host_sha256sum:
        try:
            os.symlink(host_sha256sum, str(clean_bin / "sha256sum"))
            linked.append("sha256sum")
        except OSError:
            pass
    else:
        openssl = shutil.which("openssl", path=host_path) or "/usr/bin/openssl"
        awk = shutil.which("awk", path=host_path) or "/usr/bin/awk"
        wrapper = clean_bin / "sha256sum"
        wrapper.write_text(
            "#!/bin/sh\n"
            "# 1D clean-machine minimal sha256sum (openssl backend, no Python/clang)\n"
            "set -eu\n"
            "for f in \"$@\"; do\n"
            f"  h=$({openssl} dgst -sha256 -r \"$f\" | {awk} '{{print $1}}')\n"
            "  printf '%s  %s\\n' \"$h\" \"$f\"\n"
            "done\n",
            encoding="utf-8", newline="\n",
        )
        os.chmod(wrapper, 0o755)
        linked.append("sha256sum")

    for name in POSIX_CLEAN_TOOLS:
        if name in FORBIDDEN_CLEAN_NAMES or "clang" in name or "python" in name:
            skipped.append(name)
            continue
        if name in ("sha256sum", "shasum"):
            # 已由上面的 sha256sum 处理；macOS shasum 经符号链接不可靠，直接跳过
            if name == "shasum":
                skipped.append(name)
            continue
        found = shutil.which(name, path=host_path)
        if not found:
            skipped.append(name)
            continue
        real_base = Path(found).name.lower()
        if real_base in FORBIDDEN_CLEAN_NAMES or "clang" in real_base or "python" in real_base:
            skipped.append(name)
            continue
        dst = clean_bin / name
        if dst.exists():
            linked.append(name)
            continue
        try:
            os.symlink(found, str(dst))
            linked.append(name)
        except OSError:
            try:
                shutil.copy2(found, dst)
                linked.append(name)
            except OSError:
                skipped.append(name)
    present = sorted(p.name for p in clean_bin.iterdir())
    forbidden_present = [n for n in present
                         if n.lower() in FORBIDDEN_CLEAN_NAMES or "clang" in n.lower()
                         or "python" in n.lower()]
    return {
        "clean_bin": str(clean_bin),
        "tools": sorted(linked),
        "skipped": skipped,
        "forbidden_present": forbidden_present,
        "host_path_used": False,
    }


def audit_clean_path(clean_path: str, shim_dir: Path) -> dict:
    """审计干净 PATH：无系统 clang；python 名称只能是记录型 shim（不是真实解释器）。"""
    path_dirs = [p for p in clean_path.split(os.pathsep) if p]
    clang = shutil.which("clang", path=clean_path)
    clangxx = shutil.which("clang++", path=clean_path)
    python_entries = {}
    real_python_found = []
    shim_resolved = False
    for name in ("python", "python3", "py"):
        hit = shutil.which(name, path=clean_path)
        python_entries[name] = hit
        if hit:
            try:
                hit_path = Path(hit)
                is_shim = hit_path.parent.resolve() == shim_dir.resolve()
            except Exception:
                is_shim = False
            if is_shim:
                shim_resolved = True
            else:
                real_python_found.append(hit)
    # 逐个 PATH 目录扫描，确认除 shim_dir 外没有 python/python3/py 可执行文件
    leaked = []
    for d in path_dirs:
        dp = Path(d)
        if not dp.is_dir():
            continue
        if dp.resolve() == shim_dir.resolve():
            continue
        for name in ("python", "python3", "py"):
            for cand in (dp / name, dp / (name + ".exe"), dp / (name + ".cmd")):
                if cand.is_file() and os.access(cand, os.X_OK):
                    leaked.append(str(cand))
    return {
        "path": clean_path,
        "path_dirs": path_dirs,
        "system_dirs_in_path": [d for d in path_dirs
                                if Path(d).resolve() in (Path("/usr/bin").resolve(),
                                                         Path("/bin").resolve())],
        "clang_resolved": clang,
        "clangxx_resolved": clangxx,
        "no_system_clang": clang is None and clangxx is None,
        "python_resolved": python_entries,
        "python_shim_resolved": shim_resolved,
        "real_python_found": real_python_found,
        "python_names_outside_shim": leaked,
        "no_real_python": not real_python_found and not leaked,
    }


# ============================== 动态库依赖检查 ============================== #

def parse_pe_imports(exe_path: Path) -> list[str]:
    """纯 Python 解析 PE32/PE32+ 导入表 DLL 名（Windows 产物无 Python DLL 检查）。"""
    data = Path(exe_path).read_bytes()

    def u16(off):
        return struct.unpack_from("<H", data, off)[0]

    def u32(off):
        return struct.unpack_from("<I", data, off)[0]

    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError("不是 PE 文件（缺少 MZ）")
    pe = u32(0x3C)
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("不是 PE 文件（缺少 PE\\0\\0）")
    coff = pe + 4
    nsec = u16(coff + 2)
    opt_size = u16(coff + 16)
    opt = coff + 20
    magic = u16(opt)
    if magic == 0x10B:  # PE32
        dd_off = opt + 96
    elif magic == 0x20B:  # PE32+
        dd_off = opt + 112
    else:
        raise ValueError(f"未知 PE optional magic: 0x{magic:x}")
    imp_rva = u32(dd_off + 8)
    imp_size = u32(dd_off + 12)
    if imp_rva == 0:
        return []
    sec_off = opt + opt_size
    sections = []
    for i in range(nsec):
        so = sec_off + i * 40
        vsize = u32(so + 8)
        va = u32(so + 12)
        rsize = u32(so + 16)
        raw = u32(so + 20)
        sections.append((va, max(vsize, rsize), raw))

    def rva_to_off(rva: int) -> int | None:
        for va, size, raw in sections:
            if va <= rva < va + size:
                return raw + (rva - va)
        return None

    def read_cstr(off: int) -> str:
        end = data.find(b"\0", off)
        if end < 0:
            end = len(data)
        return data[off:end].decode("ascii", errors="replace")

    imports = []
    desc_off = rva_to_off(imp_rva)
    if desc_off is None:
        return []
    # 每个 IMAGE_IMPORT_DESCRIPTOR 20 字节；以全零描述符结束
    max_desc = 4096
    for i in range(max_desc):
        o = desc_off + i * 20
        if o + 20 > len(data):
            break
        fields = struct.unpack_from("<IIIII", data, o)
        if not any(fields):
            break
        name_rva = fields[3]
        if name_rva == 0:
            continue
        noff = rva_to_off(name_rva)
        if noff is not None:
            imports.append(read_cstr(noff))
    return [x for x in imports if x]


def check_no_python_dynamic_deps(exe_path: Path, platform_key: str) -> dict:
    """检查产物无 Python 动态库依赖（POSIX: ldd/file 或 otool -L；Win: PE 导入表）。"""
    exe_path = Path(exe_path)
    res = {
        "path": str(exe_path),
        "platform": platform_key,
        "exists": exe_path.is_file(),
        "method": None,
        "dependencies": [],
        "file_info": "",
        "python_dependency_found": None,
        "ok": False,
        "error": "",
    }
    if not exe_path.is_file():
        res["error"] = "文件不存在"
        return res
    if platform_key == "macos":
        otool = shutil.which("otool") or "/usr/bin/otool"
        r = run_cmd([otool, "-L", str(exe_path)], timeout=60)
        res["method"] = "otool -L"
        if not r["ok"]:
            res["error"] = r["stderr"] or r["stdout"] or "otool 失败"
            return res
        deps = []
        for line in r["stdout"].splitlines()[1:]:
            name = line.strip().split(" (", 1)[0].strip()
            if name:
                deps.append(name)
        res["dependencies"] = deps
        res["python_dependency_found"] = any(
            "python" in Path(d).name.lower() or "python" in d.lower().split("/")[-1]
            for d in deps
        )
        fres = run_cmd([shutil.which("file") or "/usr/bin/file", str(exe_path)], timeout=60)
        res["file_info"] = (fres.get("stdout") or "").strip()
    elif platform_key == "linux":
        ldd = shutil.which("ldd") or "/usr/bin/ldd"
        r = run_cmd([ldd, str(exe_path)], timeout=60)
        res["method"] = "ldd + file"
        if r["rc"] not in (0, None):
            res["error"] = r["stderr"] or r["stdout"] or "ldd 失败"
            return res
        text = (r.get("stdout") or "") + "\n" + (r.get("stderr") or "")
        deps = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if "=>" in line:
                left = line.split("=>", 1)[0].strip()
                target = line.split("=>", 1)[1].strip().split(" ", 1)[0]
                deps.append(target if target != "not" else left)
            else:
                deps.append(line.split(" ", 1)[0])
        res["dependencies"] = deps
        res["python_dependency_found"] = "python" in text.lower()
        fres = run_cmd([shutil.which("file") or "/usr/bin/file", str(exe_path)], timeout=60)
        res["file_info"] = (fres.get("stdout") or "").strip()
    elif platform_key == "windows":
        res["method"] = "PE import table (纯 Python 解析 IMAGE_IMPORT_DESCRIPTOR)"
        try:
            deps = parse_pe_imports(exe_path)
        except Exception as e:  # noqa: BLE001
            res["error"] = f"{type(e).__name__}: {e}"
            return res
        res["dependencies"] = deps
        res["python_dependency_found"] = any("python" in d.lower() for d in deps)
    else:
        res["error"] = f"未知平台: {platform_key}"
        return res
    res["ok"] = (res["python_dependency_found"] is False)
    return res


# ============================== 打包 ============================== #

def _tar_add_tree(tar: tarfile.TarFile, root: Path, arc_prefix: str = "light") -> None:
    files = sorted(p for p in root.rglob("*") if p.is_file())
    dirs = sorted({p.parent for p in files})
    for d in dirs:
        rel = d.relative_to(root).as_posix()
        ti = tarfile.TarInfo(name=f"{arc_prefix}/{rel}")
        ti.type = tarfile.DIRTYPE
        ti.mode = 0o755
        ti.mtime = 0
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = "root"
        tar.addfile(ti)
    ti_root = tarfile.TarInfo(name=arc_prefix)
    ti_root.type = tarfile.DIRTYPE
    ti_root.mode = 0o755
    ti_root.mtime = 0
    ti_root.uid = ti_root.gid = 0
    ti_root.uname = ti_root.gname = "root"
    tar.addfile(ti_root)
    for p in files:
        rel = p.relative_to(root).as_posix()
        ti = tarfile.TarInfo(name=f"{arc_prefix}/{rel}")
        ti.size = p.stat().st_size
        ti.mtime = 0
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = "root"
        mode = p.stat().st_mode & 0o777
        if os.access(p, os.X_OK) or rel == "bin/light":
            mode |= 0o755
        ti.mode = mode or 0o644
        with open(p, "rb") as f:
            tar.addfile(ti, f)


def _create_posix_archive(stage_root: Path, archive_path: Path) -> None:
    tmp = archive_path.with_suffix(archive_path.suffix + ".tmp")
    with open(tmp, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                _tar_add_tree(tar, stage_root, "light")
    os.replace(tmp, archive_path)


def _create_zip_archive(stage_root: Path, archive_path: Path) -> None:
    tmp = archive_path.with_suffix(archive_path.suffix + ".tmp")
    files = sorted(p for p in stage_root.rglob("*") if p.is_file())
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in files:
            rel = p.relative_to(stage_root).as_posix()
            arc = f"light/{rel}"
            zi = zipfile.ZipInfo(arc, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o755 if (os.access(p, os.X_OK) or rel == "bin/light")
                                else 0o644) << 16
            with open(p, "rb") as f:
                zf.writestr(zi, f.read())
    os.replace(tmp, archive_path)


def _install_scripts_for_host(repo: Path, stage_root: Path) -> list[str]:
    dst = stage_root / "scripts"
    dst.mkdir(parents=True, exist_ok=True)
    copied = []
    if sys.platform == "win32":
        names = ["indep_install.ps1", "indep_uninstall.ps1"]
    else:
        names = ["indep_install.sh", "indep_uninstall.sh"]
    for n in names:
        src = repo / "scripts" / n
        if not src.is_file():
            raise RuntimeError(f"缺少安装/卸载脚本: {src}")
        _copy_file_clone(src, dst / n)
        copied.append(f"scripts/{n}")
    return copied


def build_package(repo: Path, release_dir: Path | None = None,
                  force_rebuild: bool = True, verbose: bool = False) -> dict:
    """重建并打包当前宿主平台发行包；返回包信息（含 archive/sha256/checksum/manifest）。"""
    repo = repo.resolve()
    build_script = repo / "scripts" / "indep_build_compiler.py"
    if not build_script.is_file():
        raise RuntimeError(f"缺少依赖脚本 {build_script}（T-1850 产物未合入当前基线？）")
    cmd = [sys.executable, str(build_script), "build"]
    if force_rebuild:
        cmd.append("--force-1b")
    if verbose:
        cmd.append("--verbose")
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"独立编译器重建失败：\nstdout:\n{r.stdout[-3000:]}\nstderr:\n{r.stderr[-3000:]}")
    build_info = json.loads(r.stdout)
    bundle_dir = Path(build_info["bundle_dir"])
    triple = build_info["target_triple"]
    hpk = host_platform_key()
    release_dir = Path(release_dir).resolve() if release_dir else (
        repo / "build" / "light_indep" / "release"
    )
    release_dir.mkdir(parents=True, exist_ok=True)
    stage_root = release_dir / "stage" / triple / "light"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    shutil.copytree(bundle_dir, stage_root, copy_function=_copy_file_clone)
    # 包内删除 1A 的临时 1B 原始清单名保留为 package_manifest_1b.json 已由 build_compiler 处理
    copied_scripts = _install_scripts_for_host(repo, stage_root)

    compiler_manifest = json.loads(
        (stage_root / "compiler_manifest.json").read_text(encoding="utf-8"))
    m1b_manifest_path = stage_root / "package_manifest_1b.json"
    m1b = json.loads(m1b_manifest_path.read_text(encoding="utf-8")) if m1b_manifest_path.is_file() else {}
    version = compiler_manifest.get("package_version", "0.4.6-indep-1a")
    version_file = stage_root / "VERSION"
    version_file.write_text(
        f"light {PACKAGE_VERSION}\n"
        f"target_triple {triple}\n"
        f"platform {hpk}\n"
        f"runtime_abi_tag {compiler_manifest.get('runtime_abi_tag', RUNTIME_ABI_TAG)}\n"
        f"compiler_sha256 {compiler_manifest.get('compiler', {}).get('sha256', '')}\n",
        encoding="utf-8", newline="\n",
    )
    pkg_json = stage_root / "package_info.json"
    pkg_json.write_text(json.dumps({
        "package_version": PACKAGE_VERSION,
        "target_triple": triple,
        "platform": hpk,
        "runtime_abi_tag": compiler_manifest.get("runtime_abi_tag", RUNTIME_ABI_TAG),
        "compiler_sha256": compiler_manifest.get("compiler", {}).get("sha256"),
        "toolchain_sha256": compiler_manifest.get("toolchain_sha256"),
        "install_scripts": copied_scripts,
        "install_doc": (
            "POSIX: sh scripts/indep_install.sh --package-dir <解压后的 light 目录> [--home <LIGHT_HOME>]"
            if sys.platform != "win32" else
            "Windows: powershell -ExecutionPolicy Bypass -File scripts\\indep_install.ps1 -PackageDir <解压后的 light 目录>"
        ),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    # 写 package_manifest.json（D9-6 字段 + 全文件哈希，清单自身除外）
    runtime_typed_sha = (m1b.get("runtime_typed_sha256")
                         or m1b.get("runtime", {}).get("source_sha256") or "")
    stdlib_sha = m1b.get("stdlib_snapshot_sha256") or ""
    manifest_files = []
    files_for_size = sorted(p for p in stage_root.rglob("*") if p.is_file()
                            and p.name != "package_manifest.json")
    for p in files_for_sorted(files_for_size):
        manifest_files.append({
            "path": p.relative_to(stage_root).as_posix(),
            "sha256": sha256_file(p),
            "size": p.stat().st_size,
        })
    package_manifest = {
        "schema": PACKAGE_MANIFEST_SCHEMA,
        "package_version": PACKAGE_VERSION,
        "target_triple": triple,
        "platform": hpk,
        "arch": compiler_manifest.get("arch") or platform.machine(),
        "runtime_abi_tag": compiler_manifest.get("runtime_abi_tag", RUNTIME_ABI_TAG),
        "llvm_version": compiler_manifest.get("llvm_version"),
        "compiler_sha256": compiler_manifest.get("compiler", {}).get("sha256"),
        "toolchain_sha256": compiler_manifest.get("toolchain_sha256"),
        "runtime_typed_sha256": runtime_typed_sha,
        "stdlib_snapshot_sha256": stdlib_sha,
        "fresh_rebuild": bool(force_rebuild),
        "reused_old_lightharness_built_hash": False,
        "rebuild_note": (
            "由 scripts/indep_verify_m1.py 调用 scripts/indep_build_compiler.py build"
            + (" --force-1b" if force_rebuild else "")
            + " 重新构建当前独立编译器与 1B runtime/TLS/stdlib；未读取/复用 lightharness "
              "2026-12-24 旧 built 哈希。"
        ),
        "generated_at": _now_iso(),
        "files": manifest_files,
    }
    (stage_root / "package_manifest.json").write_text(
        json.dumps(package_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    uncompressed_size = sum(f["size"] for f in manifest_files) + (
        stage_root / "package_manifest.json").stat().st_size

    # 归档 + 校验文件（三平台命名统一；当前宿主只产出自己平台，其余不伪造）
    if hpk == "windows":
        archive_name = f"light_indep_{triple}.zip"
    else:
        archive_name = f"light_indep_{triple}.tar.gz"
    archive_path = release_dir / archive_name
    if hpk == "windows":
        _create_zip_archive(stage_root, archive_path)
    else:
        _create_posix_archive(stage_root, archive_path)
    archive_sha = sha256_file(archive_path)
    archive_size = archive_path.stat().st_size
    checksum_path = release_dir / (archive_name + ".sha256")
    checksum_content = f"{archive_sha}  {archive_name}\n"
    checksum_path.write_text(checksum_content, encoding="utf-8", newline="\n")
    sums_path = release_dir / "SHA256SUMS"
    lines = []
    if sums_path.is_file():
        lines = [ln for ln in sums_path.read_text(encoding="utf-8").splitlines()
                 if ln.strip() and ln.split()[-1] != archive_name]
    lines.append(f"{archive_sha}  {archive_name}")
    sums_path.write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8", newline="\n")

    return {
        "status": "built",
        "platform": hpk,
        "target_triple": triple,
        "package_version": PACKAGE_VERSION,
        "archive_name": archive_name,
        "archive_path": str(archive_path),
        "archive_sha256": archive_sha,
        "archive_size_bytes": archive_size,
        "uncompressed_size_bytes": uncompressed_size,
        "checksum_path": str(checksum_path),
        "checksum_content": checksum_content,
        "sha256sums_path": str(sums_path),
        "release_dir": str(release_dir),
        "stage_dir": str(stage_root),
        "package_dir_after_extract": "light",
        "file_count": len(manifest_files) + 1,
        "package_manifest": {
            "path": str(stage_root / "package_manifest.json"),
            "sha256": sha256_file(stage_root / "package_manifest.json"),
        },
        "compiler_sha256": compiler_manifest.get("compiler", {}).get("sha256"),
        "toolchain_sha256": compiler_manifest.get("toolchain_sha256"),
        "runtime_typed_sha256": runtime_typed_sha,
        "stdlib_snapshot_sha256": stdlib_sha,
        "llvm_version": compiler_manifest.get("llvm_version"),
        "fresh_rebuild": bool(force_rebuild),
        "build_compiler_stdout": build_info,
        "within_d9_uncompressed_limit": uncompressed_size <= D9_UNCOMPRESSED_LIMIT,
        "within_d9_archive_limit": archive_size <= D9_ARCHIVE_LIMIT,
        "d9_uncompressed_limit_bytes": D9_UNCOMPRESSED_LIMIT,
        "d9_archive_limit_bytes": D9_ARCHIVE_LIMIT,
    }


def files_for_sorted(files):
    return sorted(files, key=lambda p: p.as_posix())


def extract_archive(archive_path: Path, dest_dir: Path) -> dict:
    dest_dir.mkdir(parents=True, exist_ok=True)
    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path) as zf:
            zf.extractall(dest_dir)
    else:
        with tarfile.open(archive_path, "r:gz") as tf:
            tf.extractall(dest_dir)
    pkg_dir = dest_dir / "light"
    return {
        "extracted_dir": str(dest_dir),
        "package_dir": str(pkg_dir),
        "package_dir_exists": pkg_dir.is_dir(),
        "bin_exists": (pkg_dir / ("bin/light.exe" if sys.platform == "win32"
                                  else "bin/light")).is_file(),
    }


# ============================== 干净镜像全流程验收 ============================== #

def verify_current_platform(repo: Path, package: dict, keep_tmp: bool = False) -> dict:
    """在当前宿主平台按客户干净镜像口径执行安装→编译→运行→TLS→卸载全流程。"""
    repo = repo.resolve()
    hpk = host_platform_key()
    triple = package["target_triple"]
    work = Path(tempfile.mkdtemp(prefix="light_indep_m1_"))
    commands = []
    evidence = {}
    checks = {}
    unverified = []
    if hpk == "macos":
        unverified.append(
            "macOS SDK 未随包：本机从 toolchain/<triple>/sysroot.txt 读取 CommandLineTools SDK；"
            "无 Xcode/SDK 的干净 macOS 机器未验证"
        )
    if hpk != "windows":
        unverified.append("Windows 全流程/Schannel 未在本机验证（需要 Windows 构建机复跑）")
    if hpk != "linux":
        unverified.append("Linux 全流程/ldd 检查未在本机验证（需要 Linux 构建机复跑）")
    if hpk != "macos":
        unverified.append("macOS 全流程/otool 检查未在本机验证（需要 macOS 构建机复跑）")
    unverified.append("公网 TLS 握手未验证（仅做 dv_tls_backend() 后端名冒烟）")

    try:
        # 1) 解压发行包
        extract_dir = work / "extract"
        ex = extract_archive(Path(package["archive_path"]), extract_dir)
        package_dir = Path(ex["package_dir"])
        checks["extract_ok"] = bool(ex["package_dir_exists"] and ex["bin_exists"])
        evidence["extract"] = ex
        if not checks["extract_ok"]:
            raise RuntimeError("解压后缺少 light/bin/light")

        # 2) 构造客户干净镜像 PATH
        shim_dir = work / "shims"
        shim_log = work / "shim_hits.log"
        shim_info = install_python_shim(shim_dir, shim_log)
        clean_bin = work / "clean_bin"
        clean_tools = build_clean_tool_dir(clean_bin)
        checks["clean_tools_sanitized"] = (not clean_tools.get("forbidden_present"))
        home_dir = work / "home"
        home_dir.mkdir()
        light_home = work / "light_home"
        light_home.mkdir()
        project_dir = work / "project"
        project_dir.mkdir()
        tmp_dir = work / "tmp"
        tmp_dir.mkdir()
        clean_path_pre = os.pathsep.join([str(shim_dir), str(clean_bin)])
        clean_path_post = os.pathsep.join([str(shim_dir), str(light_home / "bin"),
                                           str(clean_bin)])
        clean_env = {
            "HOME": str(home_dir),
            "PATH": clean_path_pre,
            "LIGHT_SHIM_LOG": str(shim_log),
            "TMPDIR": str(tmp_dir),
            "LC_ALL": "C",
        }
        clean_env_post = dict(clean_env, PATH=clean_path_post)
        audit_pre = audit_clean_path(clean_path_pre, shim_dir)
        audit_post = audit_clean_path(clean_path_post, shim_dir)
        checks["clean_machine_no_system_clang"] = bool(
            audit_pre["no_system_clang"] and audit_post["no_system_clang"])
        checks["clean_machine_no_real_python"] = bool(
            audit_pre["no_real_python"] and audit_post["no_real_python"])
        checks["clean_machine_sanitized"] = bool(
            checks["clean_tools_sanitized"] and audit_pre["no_system_clang"]
            and not audit_pre["system_dirs_in_path"])
        evidence["clean_machine"] = {
            "shim": shim_info,
            "clean_tools": clean_tools,
            "audit_pre_install": audit_pre,
            "audit_post_install": audit_post,
            "python_shim_hits": [],
        }

        # 3) 安装（--no-path 避免修改 rc；随后把 LIGHT_HOME/bin 加进干净 PATH 模拟安装后 PATH）
        install_script = package_dir / ("scripts/indep_install.ps1"
                                        if hpk == "windows" else "scripts/indep_install.sh")
        uninstall_script = package_dir / ("scripts/indep_uninstall.ps1"
                                          if hpk == "windows" else "scripts/indep_uninstall.sh")
        if hpk == "windows":
            ps = shutil.which("powershell") or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            install_cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-File", str(install_script), "-PackageDir", str(package_dir),
                           "-HomeDir", str(light_home), "-NoPath"]
        else:
            sh = shutil.which("sh", path=clean_path_pre) or "/bin/sh"
            install_cmd = [sh, str(install_script), "--package-dir", str(package_dir),
                           "--home", str(light_home), "--no-path"]
        r_install = run_cmd(install_cmd, env=clean_env, cwd=work, timeout=600)
        commands.append({"name": "install", **r_install})
        installed_bin = light_home / "bin" / ("light.exe" if hpk == "windows" else "light")
        manifest_txt = light_home / "install_manifest.txt"
        checks["install_ok"] = bool(
            r_install["ok"] and installed_bin.is_file()
            and manifest_txt.is_file()
            and "schema=light.indep_install_manifest/v1" in
            manifest_txt.read_text(encoding="utf-8", errors="replace"))
        evidence["install"] = {
            "installed_bin": str(installed_bin),
            "installed_bin_exists": installed_bin.is_file(),
            "install_manifest_exists": manifest_txt.is_file(),
            "install_manifest_schema_line": next(
                (ln for ln in manifest_txt.read_text(encoding="utf-8", errors="replace").splitlines()
                 if ln.startswith("schema=")), "") if manifest_txt.is_file() else "",
            "src_tree_preserved": (package_dir / "bin").is_dir(),
        }

        # 4) --version（通过 PATH 上的 light 命令，干净环境）
        r_ver = run_cmd(["light", "--version"], env=clean_env_post, cwd=work, timeout=120)
        commands.append({"name": "version", **r_ver})
        ver_ok = (r_ver["ok"] and "光明编译器" in r_ver["stdout"]
                  and "v0.4.6" in r_ver["stdout"] and triple in r_ver["stdout"])
        checks["version_ok"] = bool(ver_ok)
        evidence["version"] = {"stdout": r_ver["stdout"].strip(), "rc": r_ver["rc"]}

        # 5) hello 编译（客户命令：light compile --backend llvm-typed hello.light）
        hello_src = project_dir / "hello.light"
        hello_src.write_text(HELLO_SOURCE, encoding="utf-8", newline="\n")
        hello_exe = project_dir / ("hello.exe" if hpk == "windows" else "hello")
        r_comp = run_cmd(["light", "compile", "--backend", "llvm-typed", "hello.light",
                          "-o", hello_exe.name, "-v"],
                         env=clean_env_post, cwd=project_dir, timeout=180)
        commands.append({"name": "compile_hello", **r_comp})
        comp_log = (r_comp.get("stdout") or "") + (r_comp.get("stderr") or "")
        private_clang = light_home / "toolchain" / triple / "bin" / (
            "clang.exe" if hpk == "windows" else "clang")
        private_clang_used = (
            f"[light] clang={private_clang}" in comp_log
            or str(private_clang) in comp_log
        )
        used_system_clang = "/usr/bin/clang" in comp_log or "C:\\Program Files\\LLVM" in comp_log
        checks["compile_hello_ok"] = bool(r_comp["ok"] and hello_exe.is_file())
        checks["compile_used_private_clang"] = bool(private_clang_used)
        checks["compile_without_system_clang"] = bool(
            r_comp["ok"] and private_clang_used and not used_system_clang
            and checks.get("clean_machine_no_system_clang"))
        evidence["compile"] = {
            "private_clang_expected": str(private_clang),
            "private_clang_in_log": private_clang_used,
            "system_clang_in_log": used_system_clang,
            "compiled_binary": str(hello_exe),
            "verbose_log_excerpt": _safe_truncate(comp_log, 3500),
        }

        # 6) 运行 hello 产物
        r_run = run_cmd([str(hello_exe)], env=clean_env_post, cwd=project_dir, timeout=60)
        commands.append({"name": "run_hello", **r_run})
        normalized = (r_run.get("stdout") or "").replace("\r\n", "\n")
        checks["run_hello_ok"] = bool(r_run["ok"] and normalized == HELLO_EXPECTED)
        evidence["run_hello"] = {"stdout": normalized, "expected": HELLO_EXPECTED,
                                 "rc": r_run["rc"]}

        # 7) TLS 后端冒烟（编译 light 源并运行 dv_tls_backend/dv_runtime_abi_tag）
        tls_src = project_dir / "tls_smoke.light"
        tls_src.write_text(TLS_SOURCE, encoding="utf-8", newline="\n")
        tls_exe = project_dir / ("tls_smoke.exe" if hpk == "windows" else "tls_smoke")
        r_tcomp = run_cmd(["light", "compile", "--backend", "llvm-typed", "tls_smoke.light",
                           "-o", tls_exe.name], env=clean_env_post, cwd=project_dir,
                          timeout=180)
        commands.append({"name": "compile_tls_smoke", **r_tcomp})
        r_trun = run_cmd([str(tls_exe)], env=clean_env_post, cwd=project_dir, timeout=60) \
            if r_tcomp["ok"] and tls_exe.is_file() else {
                "cmd": [str(tls_exe)], "rc": None, "ok": False, "stdout": "", "stderr": "compile failed",
                "duration_s": 0,
            }
        commands.append({"name": "run_tls_smoke", **r_trun})
        tls_lines = (r_trun.get("stdout") or "").replace("\r\n", "\n").splitlines()
        expected_backend = TLS_EXPECTED[hpk]
        observed_backend = tls_lines[0].strip() if tls_lines else ""
        observed_abi = tls_lines[1].strip() if len(tls_lines) > 1 else ""
        checks["tls_smoke_ok"] = bool(r_tcomp["ok"] and r_trun["ok"])
        checks["tls_backend_correct"] = (observed_backend == expected_backend)
        checks["tls_abi_correct"] = (observed_abi == RUNTIME_ABI_TAG)
        evidence["tls_smoke"] = {
            "expected_backend": expected_backend,
            "observed_backend": observed_backend,
            "expected_abi": RUNTIME_ABI_TAG,
            "observed_abi": observed_abi,
            "compile_rc": r_tcomp["rc"], "run_rc": r_trun["rc"],
            "stdout": (r_trun.get("stdout") or "").replace("\r\n", "\n"),
        }

        # 8) 产物无 Python 动态库依赖（产物 + 编译器本体都检查）
        dep_hello = check_no_python_dynamic_deps(hello_exe, hpk)
        dep_tls = check_no_python_dynamic_deps(tls_exe, hpk)
        dep_compiler = check_no_python_dynamic_deps(installed_bin, hpk)
        deps_all_ok = bool(dep_hello["ok"] and dep_tls["ok"] and dep_compiler["ok"])
        checks["no_python_dynamic_dependency"] = deps_all_ok
        checks["artifact_dynamic_dep_ok"] = bool(dep_hello["ok"])
        evidence["dynamic_dependencies"] = {
            "product_hello": dep_hello,
            "product_tls": dep_tls,
            "compiler_light": dep_compiler,
        }

        # 9) 卸载（只删清单内安装文件；保留用户项目）
        if hpk == "windows":
            uninstall_cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass",
                             "-File", str(uninstall_script), "-HomeDir", str(light_home)]
        else:
            uninstall_cmd = [sh, str(uninstall_script), "--home", str(light_home)]
        r_uninst = run_cmd(uninstall_cmd, env=clean_env_post, cwd=work, timeout=300)
        commands.append({"name": "uninstall", **r_uninst})
        checks["uninstall_ok"] = bool(
            r_uninst["ok"] and not installed_bin.exists()
            and not manifest_txt.exists()
            and hello_src.is_file() and hello_exe.is_file())
        evidence["uninstall"] = {
            "installed_bin_removed": not installed_bin.exists(),
            "install_manifest_removed": not manifest_txt.exists(),
            "user_project_preserved": hello_src.is_file() and hello_exe.is_file(),
        }

        # 10) shim 命中与最终审计
        hits = read_shim_hits(shim_log)
        checks["shim_zero_hits"] = (len(hits) == 0)
        checks["clean_machine_no_system_clang_final"] = audit_clean_path(
            clean_path_post, shim_dir)["no_system_clang"]
        evidence["clean_machine"]["python_shim_hits"] = hits
        evidence["shim_hits_count"] = len(hits)
        evidence["clean_machine_final_audit"] = audit_clean_path(clean_path_post, shim_dir)

        flow_keys = ("install_ok", "version_ok", "compile_hello_ok",
                     "compile_used_private_clang", "compile_without_system_clang",
                     "run_hello_ok", "tls_smoke_ok", "tls_backend_correct",
                     "tls_abi_correct", "no_python_dynamic_dependency",
                     "uninstall_ok", "shim_zero_hits", "clean_machine_no_system_clang",
                     "clean_machine_no_real_python")
        full_ok = all(bool(checks.get(k)) for k in flow_keys)
        return {
            "platform": hpk,
            "target_triple": triple,
            "host_is_platform": True,
            "status": "verified",
            "full_flow_passed": full_ok,
            "compile_without_system_clang": bool(checks.get("compile_without_system_clang")),
            "clean_machine_no_system_clang": bool(checks.get("clean_machine_no_system_clang")),
            "clean_machine_no_real_python": bool(checks.get("clean_machine_no_real_python")),
            "shim_hits": len(hits),
            "shim_hits_list": hits,
            "no_python_dynamic_dependency": deps_all_ok,
            "tls_backend_expected": expected_backend,
            "tls_backend_observed": observed_backend,
            "tls_backend_correct": bool(observed_backend == expected_backend),
            "commands": commands,
            "evidence": evidence,
            "checks": checks,
            "package": package,
            "unverified": unverified,
            "work_dir": str(work) if keep_tmp else None,
        }
    finally:
        if not keep_tmp:
            shutil.rmtree(work, ignore_errors=True)


# ============================== M1 判定与报告 ============================== #

def _unverified_platform(platform_key: str, host: str) -> dict:
    triples = {"windows": "x86_64-pc-windows-msvc",
               "linux": "x86_64-unknown-linux-gnu",
               "macos": "x86_64-apple-macosx"}
    reason = (
        f"当前宿主为 {host}，本机无 {platform_key} 实机/容器 runner；"
        f"未执行安装/编译/运行/TLS/卸载全流程，结论如实标“未验证”，不伪造成功。"
        f"需在 {platform_key} 构建机执行 `python3 scripts/indep_verify_m1.py verify` 生成该平台证据。"
    )
    return {
        "platform": platform_key,
        "target_triple": None,
        "target_triple_expected": triples[platform_key],
        "host_is_platform": False,
        "status": "未验证",
        "full_flow_passed": None,
        "compile_without_system_clang": None,
        "clean_machine_no_system_clang": None,
        "clean_machine_no_real_python": None,
        "shim_hits": None,
        "no_python_dynamic_dependency": None,
        "tls_backend_expected": TLS_EXPECTED[platform_key],
        "tls_backend_observed": None,
        "tls_backend_correct": None,
        "commands": [],
        "evidence": {"reason": reason},
        "checks": {
            "install_ok": None, "version_ok": None, "compile_hello_ok": None,
            "run_hello_ok": None, "tls_smoke_ok": None, "tls_backend_correct": None,
            "no_python_dynamic_dependency": None, "uninstall_ok": None,
            "shim_zero_hits": None, "clean_machine_no_system_clang": None,
        },
        "package": {
            "status": "未验证",
            "archive_name": None,
            "archive_path": None,
            "archive_sha256": None,
            "archive_size_bytes": None,
            "uncompressed_size_bytes": None,
            "note": f"需在 {platform_key} 构建机由 indep_verify_m1.py 重建并打包；不在 {host} 上伪造产物或哈希",
        },
        "m1a": {"status": "未验证", "required_for_overall_m1a": platform_key in M1A_REQUIRED,
                "reason": reason},
        "m1b": {"status": "未验证", "criteria": {
            "full_flow_passed": None, "no_python_dynamic_dependency": None,
            "tls_backend_correct": None}, "reason": reason},
        "unverified": [reason],
    }


def _platform_m1a_pass(p: dict | None) -> bool | None:
    if not p or p.get("status") != "verified":
        return None
    return bool(
        p.get("full_flow_passed")
        and p.get("shim_hits") == 0
        and p.get("compile_without_system_clang")
        and p.get("clean_machine_no_system_clang")
        and p.get("clean_machine_no_real_python")
    )


def _platform_m1b_pass(p: dict | None, key: str) -> bool | None:
    if not p or p.get("status") != "verified":
        return None
    return bool(
        _platform_m1a_pass(p)
        and p.get("no_python_dynamic_dependency")
        and p.get("tls_backend_correct")
        and p.get("tls_backend_observed") == TLS_EXPECTED[key]
    )


def judge_m1(platforms: dict) -> tuple[dict, dict]:
    """按 ADR-1D 口径计算 M1a / M1b 判定（纯函数，供报告生成与测试）。"""
    m1b_platforms = {}
    for key in ALL_PLATFORMS:
        p = platforms.get(key)
        passed = _platform_m1b_pass(p, key)
        if passed is None:
            m1b_platforms[key] = {
                "status": "未验证",
                "passed": None,
                "criteria": {
                    "full_flow_passed": None,
                    "no_python_dynamic_dependency": None,
                    "tls_backend_correct": None,
                    "tls_backend_expected": TLS_EXPECTED[key],
                },
                "reason": "该平台无实机验收数据（未验证）",
            }
        else:
            m1b_platforms[key] = {
                "status": "passed" if passed else "failed",
                "passed": passed,
                "criteria": {
                    "full_flow_passed": bool(p.get("full_flow_passed")),
                    "no_python_dynamic_dependency": bool(p.get("no_python_dynamic_dependency")),
                    "tls_backend_correct": bool(p.get("tls_backend_correct")),
                    "tls_backend_expected": TLS_EXPECTED[key],
                    "tls_backend_observed": p.get("tls_backend_observed"),
                    "shim_hits": p.get("shim_hits"),
                },
                "unverified": list(p.get("unverified") or []),
            }
        # 写回平台对象（引用同一 dict）
        if p is not None:
            p["m1a"] = dict(p.get("m1a") or {})
            p["m1b"] = dict(p.get("m1b") or {})
            if passed is not None:
                p["m1a"].update({
                    "status": "passed" if _platform_m1a_pass(p) else "failed",
                    "required_for_overall_m1a": key in M1A_REQUIRED,
                    "criteria": {
                        "full_flow_passed": bool(p.get("full_flow_passed")),
                        "shim_hits": p.get("shim_hits"),
                        "compile_without_system_clang": bool(p.get("compile_without_system_clang")),
                        "clean_machine_no_system_clang": bool(p.get("clean_machine_no_system_clang")),
                    },
                })
                p["m1b"].update({
                    "status": "passed" if passed else "failed",
                    "criteria": m1b_platforms[key]["criteria"],
                })

    req_results = {k: _platform_m1a_pass(platforms.get(k)) for k in M1A_REQUIRED}
    missing = [k for k in M1A_REQUIRED if req_results[k] is None]
    failed = [k for k in M1A_REQUIRED if req_results[k] is False]
    if failed:
        m1a_status = "failed"
        m1a_reason = "M1a 必需平台失败: " + ", ".join(failed)
    elif missing:
        m1a_status = "未验证"
        m1a_reason = (
            "M1a 要求 Windows + Linux 全流程通过；缺少实机验证平台: "
            + ", ".join(missing) + "（缺平台只标未验证，不伪造通过；macOS 实测不等于 M1a 通过）"
        )
    else:
        m1a_status = "passed"
        m1a_reason = "Windows + Linux 全流程通过、shim 0 命中、客户镜像无 clang 仍可编译"
    m1a = {
        "status": m1a_status,
        "passed": m1a_status == "passed",
        "required_platforms": list(M1A_REQUIRED),
        "platform_results": {
            k: ({"status": "未验证", "passed": None, "missing": True}
                if req_results[k] is None else
                {"status": "passed" if req_results[k] else "failed",
                 "passed": bool(req_results[k]), "missing": False})
            for k in M1A_REQUIRED
        },
        "missing_platforms": missing,
        "failed_platforms": failed,
        "criteria": "Win + Linux 全流程通过、shim 0 命中、客户镜像无 clang 仍可编译",
        "reason": m1a_reason,
        "stage2_development_release_allowed": m1a_status == "passed",
        "macos_not_required": True,
    }

    m1b_failed = [k for k, v in m1b_platforms.items() if v["status"] == "failed"]
    m1b_missing = [k for k, v in m1b_platforms.items() if v["status"] == "未验证"]
    if m1b_failed:
        m1b_all_status = "failed"
    elif m1b_missing:
        m1b_all_status = "未验证"
    else:
        m1b_all_status = "passed"
    m1b = {
        "all_platforms_status": m1b_all_status,
        "all_platforms_passed": m1b_all_status == "passed",
        "platforms": m1b_platforms,
        "criteria": "该平台全流程通过 + 产物无 Python 动态库依赖 + TLS 后端名正确（POSIX mbedTLS / Windows Schannel）",
        "release_policy": {
            "per_platform_release_allowed": {
                k: bool(m1b_platforms[k]["status"] == "passed") for k in ALL_PLATFORMS
            },
            "per_platform_default_switch_allowed": {
                k: bool(m1b_platforms[k]["status"] == "passed") for k in ALL_PLATFORMS
            },
            "complete_cross_platform_claim_allowed": m1b_all_status == "passed",
            "rule": "该平台未过 M1b 前不得在该平台对外发布独立包/切默认；三平台全绿才可对外声明完整跨平台支持",
        },
        "missing_platforms": m1b_missing,
        "failed_platforms": m1b_failed,
    }
    return m1a, m1b


def make_report(repo: Path, force_rebuild: bool = True,
                release_dir: Path | None = None) -> dict:
    repo = repo.resolve()
    host = host_platform_key()
    package = build_package(repo, release_dir=release_dir, force_rebuild=force_rebuild)
    host_result = verify_current_platform(repo, package)
    platforms = {}
    for key in ALL_PLATFORMS:
        if key == host:
            platforms[key] = host_result
        else:
            platforms[key] = _unverified_platform(key, host)
    m1a, m1b = judge_m1(platforms)
    all_unverified = []
    for key in ALL_PLATFORMS:
        for u in platforms[key].get("unverified") or []:
            all_unverified.append(f"{key}: {u}")

    archive = {
        "platform": host,
        "target_triple": package["target_triple"],
        "package_version": package["package_version"],
        "archive_name": package["archive_name"],
        "archive_path": package["archive_path"],
        "archive_sha256": package["archive_sha256"],
        "archive_size_bytes": package["archive_size_bytes"],
        "uncompressed_size_bytes": package["uncompressed_size_bytes"],
        "checksum_path": package["checksum_path"],
        "checksum_content": package["checksum_content"],
        "sha256sums_path": package["sha256sums_path"],
        "package_manifest": package["package_manifest"],
        "compiler_sha256": package["compiler_sha256"],
        "toolchain_sha256": package["toolchain_sha256"],
        "runtime_typed_sha256": package["runtime_typed_sha256"],
        "stdlib_snapshot_sha256": package["stdlib_snapshot_sha256"],
        "llvm_version": package["llvm_version"],
        "file_count": package["file_count"],
        "fresh_rebuild": package["fresh_rebuild"],
        "within_d9_uncompressed_limit": package["within_d9_uncompressed_limit"],
        "within_d9_archive_limit": package["within_d9_archive_limit"],
        "d9_uncompressed_limit_bytes": package["d9_uncompressed_limit_bytes"],
        "d9_archive_limit_bytes": package["d9_archive_limit_bytes"],
    }
    planned_assets = {
        "windows": {
            "status": "未验证",
            "planned_archive_name": "light_indep_<triple>.zip",
            "triple_examples": ["x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc"],
            "note": "需在 Windows 构建机运行 indep_verify_m1.py verify 生成真实 zip/校验文件；本报告不伪造哈希",
        },
        "linux": {
            "status": "未验证",
            "planned_archive_name": "light_indep_<triple>.tar.gz",
            "triple_examples": ["x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"],
            "note": "需在 Linux 构建机运行 indep_verify_m1.py verify 生成真实 tar.gz/校验文件；本报告不伪造哈希",
        },
        "macos": {
            "status": "built_and_verified" if host == "macos" else "未验证",
            "planned_archive_name": "light_indep_<triple>.tar.gz",
            "triple_examples": ["x86_64-apple-macosx", "arm64-apple-macosx"],
            "note": "当前宿主构建产物见 artifacts.built；无 SDK 的干净 macOS 未验证",
        },
    }
    report = {
        "schema": SCHEMA,
        "generated_at": _now_iso(),
        "host": {
            "platform": host,
            "os": sys.platform,
            "machine": platform.machine(),
            "target_triple": package["target_triple"],
            "python": platform.python_version(),
            "build_host_clang_version": package.get("llvm_version"),
        },
        "package_version": package["package_version"],
        "fresh_rebuild": bool(force_rebuild),
        "rebuild_policy": {
            "rebuilt_with_new_independent_compiler": True,
            "force_1b_rebuild": bool(force_rebuild),
            "reused_old_lightharness_2026_12_24_built_hash": False,
            "note": "每次 verify/package 调用 scripts/indep_build_compiler.py build"
                    + (" --force-1b" if force_rebuild else "")
                    + " 重建独立编译器并重新打包；不读取、不复用 lightharness 2026-12-24 旧 built 哈希。",
        },
        "artifacts": {
            "built": [archive],
            "checksum_files": [{
                "path": package["checksum_path"],
                "content": package["checksum_content"],
                "sha256sums_path": package["sha256sums_path"],
            }],
            "planned_platforms": planned_assets,
        },
        "platforms": platforms,
        "m1a": m1a,
        "m1b": m1b,
        "unverified": all_unverified + [
            "完整跨平台支持声明未验证：当前只有 "
            + host + f" 宿主实测，Windows/Linux 未验证",
            "lightharness/agent-loop 业务代码未改动、未做业务端到端验收（任务卡禁止改其业务代码）",
        ],
        "release_assets": [
            {
                "name": package["archive_name"],
                "sha256": package["archive_sha256"],
                "size_bytes": package["archive_size_bytes"],
                "checksum_file": package["checksum_path"],
                "status": "built",
            },
            {
                "name": "SHA256SUMS",
                "path": package["sha256sums_path"],
                "status": "built",
            },
        ],
    }
    return report


def validate_report(report: dict) -> list[str]:
    """校验报告结构与证据字段（返回错误列表，空为通过）。"""
    errs = []
    if report.get("schema") != SCHEMA:
        errs.append("schema 不匹配")
    for key in ("generated_at", "host", "platforms", "m1a", "m1b",
                "artifacts", "unverified", "fresh_rebuild", "rebuild_policy"):
        if key not in report:
            errs.append(f"缺少顶层字段 {key}")
    platforms = report.get("platforms") or {}
    for key in ALL_PLATFORMS:
        p = platforms.get(key)
        if not isinstance(p, dict):
            errs.append(f"缺少平台 {key}")
            continue
        for f in ("m1a", "m1b", "commands", "evidence", "checks", "unverified"):
            if f not in p:
                errs.append(f"{key} 缺少字段 {f}")
        if p.get("status") == "未验证":
            if not p.get("unverified"):
                errs.append(f"{key} 未验证但缺少原因")
            if (p.get("package") or {}).get("archive_sha256"):
                errs.append(f"{key} 未验证却出现伪造 archive_sha256")
            if p.get("m1b", {}).get("status") != "未验证":
                errs.append(f"{key} 未验证但 m1b 不是未验证")
    host = report.get("host", {}).get("platform")
    hp = platforms.get(host) or {}
    if hp.get("status") == "verified":
        ev = hp.get("evidence") or {}
        checks = hp.get("checks") or {}
        for k in ("install_ok", "version_ok", "compile_hello_ok", "run_hello_ok",
                  "tls_smoke_ok", "no_python_dynamic_dependency", "uninstall_ok",
                  "shim_zero_hits", "clean_machine_no_system_clang"):
            if k not in checks:
                errs.append(f"{host} checks 缺少 {k}")
        for k in ("clean_machine", "install", "version", "compile", "run_hello",
                  "tls_smoke", "dynamic_dependencies", "uninstall"):
            if k not in ev:
                errs.append(f"{host} evidence 缺少 {k}")
        if hp.get("shim_hits") != 0:
            errs.append(f"{host} shim_hits 必须为 0")
        if hp.get("tls_backend_observed") != hp.get("tls_backend_expected"):
            errs.append(f"{host} TLS 后端观测与期望不一致")
        pkg = hp.get("package") or {}
        if not re.fullmatch(r"[0-9a-f]{64}", str(pkg.get("archive_sha256") or "")):
            errs.append(f"{host} archive_sha256 非 64 位 hex")
        if not pkg.get("archive_size_bytes") or not pkg.get("uncompressed_size_bytes"):
            errs.append(f"{host} 缺少包体大小")
        if not pkg.get("checksum_content") or pkg.get("checksum_content", "").split()[0] != pkg.get("archive_sha256"):
            errs.append(f"{host} checksum 内容与 archive_sha256 不一致")
        if len(hp.get("commands") or []) < 6:
            errs.append(f"{host} commands 证据不足")
        for cmd in hp.get("commands") or []:
            if "cmd" not in cmd or "rc" not in cmd:
                errs.append(f"{host} commands 条目缺 cmd/rc")
                break
    # M1 判定一致性
    m1a = report.get("m1a") or {}
    if m1a.get("status") == "passed":
        for k in ("windows", "linux"):
            if not (m1a.get("platform_results", {}).get(k) or {}).get("passed"):
                errs.append(f"M1a=passed 但 {k} 未通过")
    else:
        if m1a.get("passed") is True:
            errs.append("M1a status 非 passed 但 passed=true")
        if m1a.get("stage2_development_release_allowed") is True:
            errs.append("M1a 未通过却允许阶段 2 开发放行")
    m1b = report.get("m1b") or {}
    for k in ALL_PLATFORMS:
        st = (m1b.get("platforms", {}).get(k) or {}).get("status")
        allowed = (m1b.get("release_policy", {}).get("per_platform_release_allowed", {}) or {}).get(k)
        if st != "passed" and allowed:
            errs.append(f"{k} 未过 M1b 却允许发布/切默认")
    if report.get("fresh_rebuild") is not True:
        errs.append("fresh_rebuild 必须为 true（用新独立编译器重建产物）")
    if report.get("rebuild_policy", {}).get("reused_old_lightharness_2026_12_24_built_hash") is not False:
        errs.append("必须明确未复用 lightharness 旧 built 哈希")
    if not report.get("unverified"):
        errs.append("缺少未验证项记录")
    return errs


# ============================== CLI ============================== #

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="ADR-1D：独立包打包与客户干净镜像 M1a/M1b 验收")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("verify", "package"):
        p = sub.add_parser(name)
        p.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
        p.add_argument("--release-dir", default=None)
        p.add_argument("--report", default=None)
        p.add_argument("--no-force-rebuild", action="store_true",
                       help="复用已有 1B 缓存（默认 --force-1b 全新重建）")
        p.add_argument("--verbose", action="store_true")
    c = sub.add_parser("check-report")
    c.add_argument("--report", default=str(
        Path(__file__).resolve().parents[1] / "reports" / "light_indep" / "1d_m1_report.json"))
    args = ap.parse_args(argv)
    repo = Path(getattr(args, "repo", Path(__file__).resolve().parents[1])).resolve()
    try:
        if args.cmd == "check-report":
            report = json.loads(Path(args.report).read_text(encoding="utf-8"))
            errs = validate_report(report)
            print(json.dumps({"ok": not errs, "errors": errs}, ensure_ascii=False, indent=2))
            return 0 if not errs else 1
        if args.cmd == "package":
            pkg = build_package(
                repo,
                release_dir=Path(args.release_dir).resolve() if args.release_dir else None,
                force_rebuild=not args.no_force_rebuild,
                verbose=getattr(args, "verbose", False),
            )
            print(json.dumps({
                "status": pkg["status"],
                "archive_path": pkg["archive_path"],
                "archive_sha256": pkg["archive_sha256"],
                "archive_size_bytes": pkg["archive_size_bytes"],
                "uncompressed_size_bytes": pkg["uncompressed_size_bytes"],
                "checksum_path": pkg["checksum_path"],
                "file_count": pkg["file_count"],
                "within_d9_uncompressed_limit": pkg["within_d9_uncompressed_limit"],
                "within_d9_archive_limit": pkg["within_d9_archive_limit"],
            }, ensure_ascii=False, indent=2))
            return 0
        # 默认 verify（含打包 + 干净镜像全流程 + 写报告）
        report = make_report(
            repo,
            force_rebuild=not getattr(args, "no_force_rebuild", False),
            release_dir=Path(args.release_dir).resolve() if getattr(args, "release_dir", None) else None,
        )
        errs = validate_report(report)
        report["validation"] = {"ok": not errs, "errors": errs}
        report_path = (Path(args.report).resolve() if getattr(args, "report", None)
                       else repo / "reports" / "light_indep" / "1d_m1_report.json")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8", newline="\n")
        host = report["host"]["platform"]
        hp = report["platforms"][host]
        print(json.dumps({
            "status": "ok" if not errs else "validation_failed",
            "report": str(report_path),
            "host": host,
            "host_full_flow_passed": hp.get("full_flow_passed"),
            "host_shim_hits": hp.get("shim_hits"),
            "host_tls_backend": hp.get("tls_backend_observed"),
            "host_m1b": report["m1b"]["platforms"][host]["status"],
            "m1a_status": report["m1a"]["status"],
            "m1b_all_platforms_status": report["m1b"]["all_platforms_status"],
            "missing_for_m1a": report["m1a"]["missing_platforms"],
            "validation_errors": errs,
        }, ensure_ascii=False, indent=2))
        return 0 if not errs else 1
    except Exception as e:  # noqa: BLE001
        print(f"[indep_verify_m1] 失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
