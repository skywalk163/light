#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-1B（T-1851）：POSIX mbedTLS 静态库构建 / 打包脚本。

把 mbedTLS（默认 3.6.7）从受控源码树（或已安装的开发包前缀）整理为随包
静态库 `libmbedtls.a` / `libmbedx509.a` / `libmbedcrypto.a` + 头文件 +
许可证 + 配置快照 + `tls_build.json`，并记录全部文件 SHA256。

环境缺失策略（硬约束）：
  - 找不到 mbedTLS 源码/开发包时以非 0 退出并打印安装步骤，**不 skip、不写通过**；
  - 缺库时由上层 manifest 如实标 `environment_missing`。

用法：
  python3 scripts/indep_build_tls_static.py build \
      --out-dir build/light_indep/tls/x86_64-apple-macosx
  python3 scripts/indep_build_tls_static.py check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCHEMA = "light.indep_tls_static/v1"
DEFAULT_VERSION = "3.6.7"
LIB_NAMES = ("libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a")

# 安装步骤文案：缺依赖时必须原样打印，便于构建机复现。
INSTALL_HINT = """\
未找到 mbedTLS 3.6.7 源码树或开发包（环境缺失，不是通过）。
构建机安装步骤（任选其一）：
  1) Debian/Ubuntu:  apt-get update && apt-get install -y libmbedtls-dev clang make
     （若发行版版本不是 3.6.7，改用源码方式固定版本）
  2) macOS (Homebrew): brew install mbedtls@3 clang make
     并把 LIGHT_MBEDTLS_PREFIX="$(brew --prefix mbedtls@3)" 传给本脚本/环境变量
  3) 受控源码（推荐固定版本；已验证可用的国内镜像）：
       mkdir -p ~/.cache/light_indep && cd ~/.cache/light_indep
       curl -fL -o mbedtls_3.6.7.orig.tar.bz2 \\
         https://mirrors.tuna.tsinghua.edu.cn/debian/pool/main/m/mbedtls/mbedtls_3.6.7.orig.tar.bz2
       tar xf mbedtls_3.6.7.orig.tar.bz2   # 解压出 mbedtls-3.6.7/
     也可用 --source-dir / LIGHT_MBEDTLS_SRC 指向任意 mbedtls 3.6.7 源码树。
"""


class EnvironmentMissing(RuntimeError):
    """构建机缺少 mbedTLS 源码/开发包。"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sanitize_ar(path: Path) -> None:
    """把 BSD ar 归档的元数据（mtime/uid/gid/mode）归一化，保证同输入产物哈希可复现。

    只改 60 字节成员头的元数据字段，不改成员名、顺序、内容与大小；
    `__.SYMDEF SORTED` 中的成员偏移因此保持有效。
    """
    p = Path(path)
    if not p.is_file():
        return
    data = p.read_bytes()
    if not data.startswith(b"!<arch>\n"):
        return
    out = bytearray(b"!<arch>\n")
    off = 8
    while off + 60 <= len(data):
        hdr = data[off:off + 60]
        if hdr[58:60] != b"`\n":
            break
        try:
            size = int(hdr[48:58].strip() or b"0")
        except ValueError:
            break
        if off + 60 + size > len(data):
            break
        name = hdr[:16]
        size_field = hdr[48:58]
        new_hdr = (
            name
            + b"0".ljust(12)
            + b"0".ljust(6)
            + b"0".ljust(6)
            + b"100644  "
            + size_field
            + b"`\n"
        )
        out.extend(new_hdr)
        out.extend(data[off + 60:off + 60 + size])
        if size % 2 == 1:
            out.extend(data[off + 60 + size:off + 60 + size + 1] or b"\n")
        off += 60 + size + (size % 2)
    p.write_bytes(bytes(out))


def target_triple(platform_name: str | None = None, arch: str | None = None) -> str:
    plat = sys.platform if not platform_name or platform_name == "host" else platform_name
    mach = (arch or platform.machine()).lower()
    if plat == "darwin":
        return "arm64-apple-macosx" if mach in ("arm64", "aarch64") else "x86_64-apple-macosx"
    if plat == "win32":
        return "aarch64-pc-windows-msvc" if mach in ("arm64", "aarch64") else "x86_64-pc-windows-msvc"
    return "aarch64-unknown-linux-gnu" if mach in ("arm64", "aarch64") else "x86_64-unknown-linux-gnu"


def _read_version(src: Path) -> str:
    for rel in ("include/mbedtls/build_info.h", "include/mbedtls/version.h"):
        p = src / rel
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'#define\s+MBEDTLS_VERSION_STRING\s+"([^"]+)"', text)
            if m:
                return m.group(1)
            m = re.search(r'#define\s+MBEDTLS_VERSION_STRING_FULL\s+"Mbed TLS\s+([^"]+)"', text)
            if m:
                return m.group(1)
    return "unknown"


def find_source(explicit: str | None = None) -> tuple[str, Path] | None:
    """返回 (kind, path)；kind ∈ {'source','prefix'}；找不到返回 None。"""
    candidates: list[Path] = []
    if explicit:
        # 显式指定路径时严格只认该路径，不静默回退到缓存，便于复现“环境缺失”诊断
        cand = Path(explicit).expanduser().resolve()
        if (cand / "library" / "Makefile").is_file() and (
            cand / "include" / "mbedtls" / "build_info.h"
        ).is_file():
            return ("source", cand)
        return None
    env_src = os.environ.get("LIGHT_MBEDTLS_SRC")
    if env_src:
        candidates.append(Path(env_src).expanduser())
    cache_root = Path.home() / ".cache" / "light_indep"
    candidates.append(cache_root / f"mbedtls-{DEFAULT_VERSION}")
    if cache_root.is_dir():
        for p in sorted(cache_root.glob("mbedtls-*"), reverse=True):
            candidates.append(p)
    for cand in candidates:
        if (cand / "library" / "Makefile").is_file() and (
            cand / "include" / "mbedtls" / "build_info.h"
        ).is_file():
            return ("source", cand.resolve())

    prefixes: list[Path] = []
    env_prefix = os.environ.get("LIGHT_MBEDTLS_PREFIX")
    if env_prefix:
        prefixes.append(Path(env_prefix).expanduser())
    prefixes.extend(
        [
            Path("/usr/local/opt/mbedtls@3"),
            Path("/opt/homebrew/opt/mbedtls@3"),
            Path("/usr/local/opt/mbedtls"),
            Path("/opt/homebrew/opt/mbedtls"),
            Path("/usr/local"),
            Path("/usr"),
        ]
    )
    for pref in prefixes:
        inc = pref / "include" / "mbedtls"
        lib_dirs = [pref / "lib", pref / "lib64"]
        if not inc.is_dir():
            continue
        if not any((ld / name).is_file() or (ld / name.replace(".a", ".dylib")).is_file()
                   or (ld / name.replace(".a", ".so")).is_file()
                   for ld in lib_dirs for name in LIB_NAMES):
            continue
        return ("prefix", pref.resolve())
    return None


def _run(cmd: list[str], cwd: Path | None = None, env: dict | None = None,
         timeout: int = 900) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(
            f"命令失败（rc={r.returncode}）：{' '.join(cmd)}\n"
            f"stdout:\n{(r.stdout or '')[-1500:]}\nstderr:\n{(r.stderr or '')[-2000:]}"
        )
    return r


def _config_summary(config_path: Path) -> dict:
    text = config_path.read_text(encoding="utf-8", errors="replace")
    defines: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^#define\s+(MBEDTLS_[A-Za-z0-9_]+)\b", line)
        if m:
            defines.append(m.group(1))
    define_set = set(defines)

    def enabled(name: str) -> bool:
        return name in define_set

    curves = sorted(
        d for d in defines
        if d.startswith("MBEDTLS_ECP_DP_") and d.endswith("_ENABLED")
    )
    key_exchanges = sorted(
        d for d in defines
        if d.startswith("MBEDTLS_KEY_EXCHANGE_") and d.endswith("_ENABLED")
    )
    key_macros = {
        name: enabled(name)
        for name in (
            "MBEDTLS_AES_C",
            "MBEDTLS_GCM_C",
            "MBEDTLS_CHACHA20_C",
            "MBEDTLS_CHACHAPOLY_C",
            "MBEDTLS_POLY1305_C",
            "MBEDTLS_SHA256_C",
            "MBEDTLS_SHA384_C",
            "MBEDTLS_SHA512_C",
            "MBEDTLS_RSA_C",
            "MBEDTLS_ECDSA_C",
            "MBEDTLS_SSL_CLI_C",
            "MBEDTLS_SSL_SRV_C",
            "MBEDTLS_X509_USE_C",
            "MBEDTLS_X509_CRT_PARSE_C",
            "MBEDTLS_PEM_PARSE_C",
        )
    }
    return {
        "file": "mbedtls_config.h",
        "sha256": sha256_file(config_path),
        "baseline": "mbedTLS 3.6.7 默认 include/mbedtls/mbedtls_config.h（未做自定义裁剪）",
        "tls1_2": enabled("MBEDTLS_SSL_PROTO_TLS1_2"),
        "tls1_3": enabled("MBEDTLS_SSL_PROTO_TLS1_3"),
        "curves_enabled": curves,
        "key_exchanges_enabled": key_exchanges,
        "key_macros": key_macros,
        "macro_count": len(defines),
        "macros_sha256": sha256_text("\n".join(sorted(defines)) + "\n"),
    }


def _compiler_version(cc: str) -> str:
    try:
        r = subprocess.run([cc, "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
        return (r.stdout or r.stderr).splitlines()[0].strip()
    except Exception:
        return "unknown"


def build_tls_static(repo: Path, out_dir: Path, source_dir: str | None = None,
                     prefix: str | None = None, work_dir: Path | None = None,
                     force: bool = False, verbose: bool = False) -> dict:
    """构建/整理 mbedTLS 静态库到 out_dir，返回元数据 dict。

    缺 mbedTLS 时抛 EnvironmentMissing（附安装步骤），绝不返回伪成功。
    """
    out_dir = Path(out_dir).resolve()
    repo = Path(repo).resolve()
    plat = sys.platform
    triple = target_triple()
    meta_path = out_dir / "tls_build.json"

    located = None
    if prefix:
        p = Path(prefix).expanduser().resolve()
        if not (p / "include" / "mbedtls").is_dir():
            raise EnvironmentMissing(f"--prefix 下没有 include/mbedtls：{p}\n{INSTALL_HINT}")
        located = ("prefix", p)
    else:
        located = find_source(source_dir)
    if located is None:
        raise EnvironmentMissing(INSTALL_HINT.strip())

    kind, src_root = located
    version = _read_version(src_root)
    config_src = src_root / "include" / "mbedtls" / "mbedtls_config.h"
    if not config_src.is_file():
        # 已安装前缀可能只有构建期配置头；退而使用 build_info.h 与默认配置说明
        config_src = None
    config_sha = sha256_file(config_src) if config_src else ""

    # 缓存命中：元数据一致且产物齐全则直接复用（幂等，避免每次 verify 重编 22s）
    if not force and meta_path.is_file():
        try:
            old = json.loads(meta_path.read_text(encoding="utf-8"))
            if (old.get("version") == version
                    and old.get("target_triple") == triple
                    and old.get("config", {}).get("sha256") == config_sha
                    and all((out_dir / f["path"]).is_file() for f in old.get("files", []))):
                return old
        except Exception:
            pass

    if out_dir.exists():
        # 清掉旧产物（保留目录本身）
        for child in out_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 许可证与版本文件
    license_src = None
    for cand in (src_root / "LICENSE", src_root / "LICENSE.txt",
                 src_root / "share" / "doc" / "libmbedtls-dev" / "copyright"):
        if cand.is_file():
            license_src = cand
            break
    if license_src is None:
        raise EnvironmentMissing(
            f"mbedTLS 源码/开发包缺少 LICENSE，无法记录许可证清单：{src_root}\n{INSTALL_HINT}"
        )
    shutil.copy2(license_src, out_dir / "LICENSE")

    # 头文件（随包供 -DLIGHT_TLS_MBEDTLS 编译使用；含 psa/ 子目录）
    shutil.copytree(src_root / "include", out_dir / "include")

    if config_src is not None:
        shutil.copy2(config_src, out_dir / "mbedtls_config.h")
        config = _config_summary(out_dir / "mbedtls_config.h")
        config["baseline"] = (
            "mbedTLS 3.6.7 默认 mbedtls_config.h（未做自定义裁剪）"
            if kind == "source" else
            "已安装开发包前缀的 mbedtls_config.h 快照（构建机安装包默认配置）"
        )
    else:
        # 有些发行版只安装生成后的配置；从 build_info.h 的宏记录能力边界并如实标注
        config = {
            "file": None,
            "sha256": config_sha,
            "baseline": "已安装开发包未提供 mbedtls_config.h 源码配置头；仅记录版本",
            "tls1_2": None,
            "tls1_3": None,
            "curves_enabled": [],
            "key_exchanges_enabled": [],
            "key_macros": {},
            "macro_count": 0,
            "macros_sha256": "",
        }

    cc = shutil.which("clang") or os.environ.get("CC") or "cc"
    build_desc = {
        "compiler": cc,
        "compiler_version": _compiler_version(cc),
        "make_target": "static",
        "flags": "mbedTLS Makefile CFLAGS?=-O2 + LOCAL_CFLAGS=-fPIC -fpic",
    }

    if kind == "source":
        work_root = Path(work_dir).resolve() if work_dir else (
            repo / "build" / "light_indep" / "_mbedtls_work"
        )
        work_root.mkdir(parents=True, exist_ok=True)
        work_src = work_root / f"mbedtls-{version}"
        if not (work_src / "library" / "Makefile").is_file():
            if work_src.exists():
                shutil.rmtree(work_src)
            if verbose:
                print(f"[tls] 复制 mbedTLS {version} 源码到构建缓存：{work_src}")
            shutil.copytree(src_root, work_src, symlinks=True)
        # 增量 make：源码树内已有产物时几乎瞬时；首次约 22s
        if verbose:
            print(f"[tls] make -C library static（{cc}）")
        make_env = dict(os.environ)
        make_env["ZERO_AR_DATE"] = "1"
        _run(["make", "-C", str(work_src / "library"), f"CC={cc}", "-j8", "static"],
             env=make_env, timeout=900)
        for name in LIB_NAMES:
            built = work_src / "library" / name
            if not built.is_file():
                raise RuntimeError(f"mbedTLS 构建后缺少产物：{built}")
            shutil.copy2(built, out_dir / name)
            sanitize_ar(out_dir / name)
    else:
        # prefix 模式：拷贝开发包静态库（若只有动态库则如实失败，不伪装静态）
        for name in LIB_NAMES:
            found = None
            for ld in (src_root / "lib", src_root / "lib64"):
                if (ld / name).is_file():
                    found = ld / name
                    break
            if found is None:
                raise EnvironmentMissing(
                    f"开发包前缀 {src_root} 缺少静态库 {name}；请安装静态开发包"
                    f"（Debian/Ubuntu 的 libmbedtls-dev 含 .a）或改用受控源码。\n{INSTALL_HINT}"
                )
            shutil.copy2(found, out_dir / name)
            sanitize_ar(out_dir / name)

    # 组装文件清单（包内相对路径 + SHA256 + 字节数）
    files: list[dict] = []
    for p in sorted(out_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(out_dir).as_posix()
        if rel == "tls_build.json":
            continue
        files.append({"path": rel, "sha256": sha256_file(p), "size": p.stat().st_size})

    metadata = {
        "schema": SCHEMA,
        "backend": "mbedTLS",
        "version": version,
        "license": "Apache-2.0",
        "license_choice_note": (
            "mbedTLS 3.x 为 Apache-2.0 OR GPL-2.0-or-later 双许可，本随包选 Apache-2.0；"
            "LICENSE 原文随包（LICENSE）。"
        ),
        "source_kind": kind,
        "target_triple": triple,
        "config": config,
        "build": build_desc,
        "link_args": ["-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm", "-pthread"],
        "compile_define": "-DLIGHT_TLS_MBEDTLS",
        "link_lib_files": ["libmbedtls.a", "libmbedx509.a", "libmbedcrypto.a"],
        "trim_config": "仅保留 TLS 客户端/证书链所需 mbedTLS 3.x 默认配置静态库+公共头+LICENSE，未打包 tests/programs/docs；体积口径见 package_size_bytes",
        "package_size_bytes": sum(f["size"] for f in files),
        "files": files,
        "unverified": [
            "仅 POSIX 使用 mbedTLS；Windows 走系统 Schannel（不使用/不打包 mbedTLS）",
            "未做公网 TLS 握手；本地自签正反例由 T-1867 生产链路验收覆盖",
        ],
    }
    meta_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return metadata


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ADR-1B mbedTLS 静态库构建/检查")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build")
    b.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    b.add_argument("--out-dir", default=None)
    b.add_argument("--source-dir", default=None)
    b.add_argument("--prefix", default=None)
    b.add_argument("--work-dir", default=None)
    b.add_argument("--json-out", default=None)
    b.add_argument("--force", action="store_true")
    b.add_argument("--verbose", action="store_true")
    c = sub.add_parser("check")
    c.add_argument("--source-dir", default=None)
    args = ap.parse_args(argv)

    repo = Path(getattr(args, "repo", Path(__file__).resolve().parents[1])).resolve()
    if args.cmd in (None, "build"):
        out_dir = Path(args.out_dir).resolve() if getattr(args, "out_dir", None) else (
            repo / "build" / "light_indep" / "tls" / target_triple()
        )
        try:
            meta = build_tls_static(
                repo, out_dir,
                source_dir=getattr(args, "source_dir", None),
                prefix=getattr(args, "prefix", None),
                work_dir=getattr(args, "work_dir", None),
                force=getattr(args, "force", False),
                verbose=getattr(args, "verbose", False),
            )
        except EnvironmentMissing as e:
            err = {"status": "environment_missing", "error": str(e)}
            if getattr(args, "json_out", None):
                Path(args.json_out).write_text(
                    json.dumps(err, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            print(f"[tls] 环境缺失：\n{e}", file=sys.stderr)
            return 3
        if getattr(args, "json_out", None):
            Path(args.json_out).write_text(
                json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        print(json.dumps({
            "status": "ok",
            "out_dir": str(out_dir),
            "version": meta["version"],
            "target_triple": meta["target_triple"],
            "libs": [f["path"] for f in meta["files"] if f["path"].endswith(".a")],
            "files": len(meta["files"]),
        }, ensure_ascii=False))
        return 0
    if args.cmd == "check":
        found = find_source(args.source_dir)
        if found is None:
            print(f"[tls] 环境缺失：\n{INSTALL_HINT}", file=sys.stderr)
            return 3
        kind, root = found
        print(json.dumps({
            "status": "ok", "kind": kind, "path": str(root),
            "version": _read_version(root), "target_triple": target_triple(),
        }, ensure_ascii=False))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
