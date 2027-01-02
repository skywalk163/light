#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-1B（T-1851）：纯光明标准库源码包 + 1B 发行包统筹脚本。

职责：
  1. 按 `reports/light_indep/0b_stdlib_inventory.csv` 的“纯光明实现”分类与
     `tools/ci/native_dep_guard.py::extract_imports_from_source` 计算依赖闭包，
     只打包自闭合的纯光明 `.light` 模块（严禁把 `.py` 实现伪装成纯光明源码）；
  2. 生成 `stdlib/lightpub` 与子目录策略、D8 lightharness 快照口径；
  3. 调用 `indep_build_tls_static.py` / `indep_build_runtime_libs.py` 产出
     POSIX 运行时预编译库 + mbedTLS 静态库；
  4. 组装发行包布局并生成确定性 tar.gz（成员顺序、mtime、uid/gid 固定）；
  5. 在仓库外临时目录离线解压，仅靠解压后的资产完成：
       - 文件 SHA256 / 布局校验
       - hello 编译运行（链接解压出的 runtime 静态库 + TLS 静态库）
       - 导入标准库模块 Base64 编译运行（stdlib 搜索路径只指向解压目录）
       - dv_tls_backend()/dv_runtime_abi_tag() 冒烟
       - 静态库无 Python 依赖检查
  6. 写出 `reports/light_indep/1b_manifest.json`（包内同时带确定性
     `package_manifest.json`）。

用法：
  python3 scripts/indep_pack_stdlib.py closure
  python3 scripts/indep_pack_stdlib.py build [--dist-dir ...] [--manifest ...]
  python3 scripts/indep_pack_stdlib.py pack --out-dir ...
"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import gzip
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from indep_build_runtime_libs import (  # noqa: E402
    POSIX_TLS_LINK_ARGS,
    REQUIRED_TLS_LIBS,
    WINDOWS_SCHANNEL_LIBS,
    build_runtime_libs,
    sha256_file,
    target_info,
)
from indep_build_tls_static import (  # noqa: E402
    INSTALL_HINT,
    EnvironmentMissing,
    build_tls_static,
    sha256_text,
)

SCHEMA = "light.indep_1b_manifest/v1"
PACKAGE_SCHEMA = "light.indep_1b_manifest/v1"
INVENTORY_CSV = Path("reports/light_indep/0b_stdlib_inventory.csv")
SUMMARY_MODULE = "Base64"
SUMMARY_SOURCE = '从 Base64 导入 Base64编码。\n输出(Base64编码("hi"))\n'
HELLO_SOURCE = '输出("hello 1b")\n'
EXPECTED_STDLIB_INCLUDED = 86

# D8：lightharness 快照口径（ADR-0B 盘点值；本卡不改 lightharness 仓）
D8_LIGHTHARNESS_ONLY = [
    "UTF8增量解码器",
    "事件循环",
    "代理运行时",
    "套接字",
    "流式TLS",
]
PYTHON_ECOSYSTEM_NAMES = {
    "asyncio", "codecs", "ctypes", "importlib", "json", "locale",
    "ssl", "struct", "urllib.parse",
}


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def repo_version(repo: Path) -> str:
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"),
                      re.M)
        if m:
            return m.group(1)
    return "0.0.0"


def compute_stdlib_closure(repo: Path) -> dict:
    """计算纯光明标准库闭包（确定性，不依赖时间/绝对路径）。"""
    repo = Path(repo).resolve()
    sys.path.insert(0, str(repo / "tools" / "ci"))
    try:
        from native_dep_guard import extract_imports_from_source  # noqa: WPS433
    finally:
        sys.path.pop(0)

    csv_path = repo / INVENTORY_CSV
    if not csv_path.is_file():
        raise RuntimeError(f"缺少 0B 盘点表：{csv_path}")
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    classification: dict[str, str] = {}
    pure: dict[str, Path] = {}
    all_light: dict[str, Path] = {}
    for r in rows:
        mod = r["模块"]
        rel = r["路径"]
        # 子目录模块的盘点“模块”名不带前缀（如 节点），路径才是权威
        path = repo / rel
        if path.suffix != ".light":
            continue
        all_light[path.stem] = path
        classification[path.stem] = r["分类"]
        if r["分类"] == "纯光明实现":
            if path.stem in pure:
                raise RuntimeError(f"纯光明模块同名冲突：{path.stem}")
            pure[path.stem] = path

    imports: dict[str, list[str]] = {}
    import_lines: dict[str, list[tuple[str, int, str]]] = {}
    for mod, path in pure.items():
        src = path.read_text(encoding="utf-8")
        imps = extract_imports_from_source(src)
        import_lines[mod] = imps
        imports[mod] = [name for name, _lineno, _line in imps]

    # 最小不动点：模块合法 ⇔ 自己属于纯光明分类且所有导入都合法
    valid = {mod: True for mod in pure}
    while True:
        changed = False
        for mod in pure:
            if not valid[mod]:
                continue
            if any(dep not in pure or not valid[dep] for dep in imports[mod]):
                valid[mod] = False
                changed = True
        if not changed:
            break

    included_mods = sorted(mod for mod in pure if valid[mod])
    excluded_mods = sorted(mod for mod in pure if not valid[mod])
    included_paths = sorted(pure[m].relative_to(repo / "stdlib").as_posix()
                            for m in included_mods)
    if len(included_mods) != EXPECTED_STDLIB_INCLUDED:
        raise RuntimeError(
            f"纯光明闭包数量漂移：期望 {EXPECTED_STDLIB_INCLUDED}，实际 {len(included_mods)}；"
            "若 stdlib 变更请更新本卡预期与 ADR 记录，不要静默改口径。"
        )

    # 打包前校验：全部是 .light、含纯光明魔数、LF 行尾、无同名 .py 伪装
    files: list[dict] = []
    for rel in included_paths:
        path = repo / "stdlib" / rel
        raw = path.read_bytes()
        if path.suffix != ".light":
            raise RuntimeError(f"闭包内混入非 .light 文件：{rel}")
        if "纯光明实现".encode("utf-8") not in raw:
            raise RuntimeError(f"闭包模块缺少“纯光明实现”魔数：{rel}")
        if b"\r\n" in raw:
            raise RuntimeError(f"闭包模块不是 LF 行尾：{rel}")
        files.append({
            "path": rel,
            "module": path.stem,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
        })

    excluded: list[dict] = []
    for mod in excluded_mods:
        blocking = []
        for dep in imports[mod]:
            if dep in pure and valid[dep]:
                continue
            if dep in pure:
                reason = "依赖已排除的纯光明模块（间接依赖 Python 生态/非纯模块）"
                category = "纯光明实现（但依赖链被阻断）"
            elif dep in PYTHON_ECOSYSTEM_NAMES:
                reason = "导入 Python 生态模块（原生腿不加载 .py/Python）"
                category = "Python 生态"
            elif dep in classification:
                reason = f"导入非纯光明分类模块（分类={classification[dep]}）"
                category = classification[dep]
            else:
                reason = "导入未知/外部模块"
                category = "未知/外部"
            blocking.append({
                "import": dep,
                "category": category,
                "reason": reason,
            })
        excluded.append({
            "module": mod,
            "path": pure[mod].relative_to(repo / "stdlib").as_posix(),
            "blocking_imports": blocking,
            "reason": "；".join(
                f"{b['import']}：{b['reason']}" for b in blocking
            ),
        })

    subdirs = sorted({
        Path(rel).parent.as_posix()
        for rel in included_paths
        if Path(rel).parent.as_posix() != "."
    })
    subdir_files = [rel for rel in included_paths if "/" in rel]

    lightpub_dir = repo / "stdlib" / "lightpub"
    lightpub_py = sorted(p.relative_to(lightpub_dir).as_posix()
                         for p in lightpub_dir.rglob("*.py")) if lightpub_dir.is_dir() else []
    lightpub_light = sorted(p.relative_to(lightpub_dir).as_posix()
                            for p in lightpub_dir.rglob("*.light")) if lightpub_dir.is_dir() else []
    # 纯光明源码包不打包任何 .py（含 lightpub）
    for rel in included_paths:
        if rel.startswith("lightpub/") and not rel.endswith(".light"):
            raise RuntimeError(f"禁止把 .py/非 .light 打入纯光明源码包：{rel}")
    if any(rel.endswith(".py") for rel in included_paths):
        raise RuntimeError("纯光明源码包混入 .py 路径")

    snapshot_sha = sha256_text(
        "".join(f"{f['path']}\0{f['sha256']}\n" for f in files)
    )
    total_bytes = sum(f["size"] for f in files)

    policy = {
        "pure_light_only": True,
        "include_globs": ["stdlib/**/*.light（仅 0B 分类=纯光明实现 且依赖闭包自闭合）"],
        "exclude_python_impl": (
            "不打包任何 .py 实现；严禁把同名 .py 改名/改扩展伪装成 .light。"
            "每个模块必须是仓库内已有 .light 源文件且含“纯光明实现”魔数。"
        ),
        "magic_check": "闭包内每个 .light 文件正文均含“纯光明实现”字样（与 0B 盘点口径一致）",
        "line_endings": "LF（校验无 CRLF）",
        "module_resolution": "包内按 stdlib/<模块>.light 平铺；分布式子目录保留相对路径",
        "subdirs": {
            "strategy": "保留 stdlib/ 下子目录相对路径，不扁平化；模块名按文件名 stem 解析",
            "directories": subdirs,
            "files": subdir_files,
        },
        "lightpub": {
            "source_dir": "stdlib/lightpub",
            "packaged": False,
            "py_files_in_source": len(lightpub_py),
            "light_files_in_source": len(lightpub_light),
            "strategy": (
                "stdlib/lightpub 当前只有 .py 实现（0 个 .light），按纯光明源码包底线"
                "不打包 .py；若后续补齐纯光明 .light 模块，按同一魔数+依赖闭包规则纳入。"
            ),
            "py_names_sample": lightpub_py[:8],
        },
    }

    d8 = {
        "canonical_source": "light/stdlib（light-merge/stdlib 为 canonical）",
        "policy": (
            "D8：按 canonical light/stdlib 生成纯光明闭包快照并记录源文件 SHA256，"
            "可作为 lightharness/stdlib 快照对齐源；lightharness 独有模块归 3G2 处理，"
            "本卡不改 lightharness 仓。"
        ),
        "lightharness_alignment": {
            "source": "reports/light_indep/0b_lh_stdlib_inventory.csv（ADR-0B 盘点）",
            "overlap_modules": 87,
            "lightharness_only_modules": D8_LIGHTHARNESS_ONLY,
            "note": "本构建机工作树未检出 lightharness 仓，未重新生成其快照；只固化口径与对齐基线。",
        },
    }

    return {
        "canonical_source": "stdlib",
        "snapshot_formula": "sha256(concat(sorted(relpath + '\\0' + file_sha256 + '\\n')))",
        "snapshot_sha256": snapshot_sha,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "file_count_source_pure": len(pure),
        "excluded_count": len(excluded),
        "excluded": excluded,
        "policy": policy,
        "d8": d8,
        "files": files,
    }


def pack_stdlib(repo: Path, out_dir: Path) -> dict:
    """把纯光明闭包原样（字节不变）写入 out_dir，返回 snapshot 元数据。"""
    repo = Path(repo).resolve()
    out_dir = Path(out_dir).resolve()
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    snapshot = compute_stdlib_closure(repo)
    for f in snapshot["files"]:
        src = repo / "stdlib" / f["path"]
        dst = out_dir / f["path"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
    # 防御性复核：包内不得出现 .py
    py_hits = [p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*.py")]
    if py_hits:
        raise RuntimeError(f"标准库包含 .py 文件（禁止）：{py_hits}")
    return snapshot


def _windows_static_confirmation(repo: Path) -> dict:
    """静态确认 Windows Schannel 分支与链接参数（不实机验证，不伪称通过）。"""
    compiler_src = (repo / "src" / "llvm" / "compiler.py").read_text(
        encoding="utf-8", errors="replace"
    )
    m = re.search(r"def get_link_libs\(\).*?return\s*\[([^\]]*)\]", compiler_src, re.S)
    posix_ret = None
    returns = re.findall(r"return\s*\[([^\]]*)\]", m.group(0)) if m else []
    if len(returns) >= 2:
        posix_ret = [x.strip().strip("'\"") for x in returns[-1].split(",") if x.strip()]
    runtime_src = (repo / "src" / "llvm" / "runtime_typed.c").read_text(
        encoding="utf-8", errors="replace"
    )
    win_branch = re.search(
        r"#ifdef _WIN32.*?dv_tls_backend\(void\)\s*\{\s*return\s+\"([^\"]+)\"",
        runtime_src, re.S,
    )
    win_backend = win_branch.group(1) if win_branch else ""
    posix_branch = re.search(
        r"#if defined\(LIGHT_TLS_MBEDTLS\).*?dv_tls_backend\(void\)\s*\{\s*return\s+\"([^\"]+)\"",
        runtime_src, re.S,
    )
    posix_backend = ""
    if posix_branch:
        posix_backend = posix_branch.group(1)
    else:
        # 分支段落在文件中段（非文件首），用范围搜索
        seg = runtime_src[runtime_src.find("#if defined(LIGHT_TLS_MBEDTLS)"):]
        mm = re.search(r"dv_tls_backend\(void\)\s*\{\s*return\s+\"([^\"]+)\"", seg)
        posix_backend = mm.group(1) if mm else ""
    has_expected_windows = all(
        f"'{lib}'" in compiler_src or f'"{lib}"' in compiler_src
        for lib in WINDOWS_SCHANNEL_LIBS
    )
    return {
        "status": "未验证（本机非 Windows，仅静态确认）",
        "expected_windows_link_libs": WINDOWS_SCHANNEL_LIBS,
        "compiler_get_link_libs_contains_expected": has_expected_windows,
        "compiler_get_link_libs_posix": posix_ret,
        "runtime_typed_schannel_branch_backend": win_backend,
        "runtime_typed_mbedtls_branch_backend": posix_backend,
        "static_check_ok": bool(
            has_expected_windows
            and win_backend == "Schannel"
            and posix_backend == "mbedTLS"
        ),
    }


def _run(cmd: list[str], cwd: Path | None = None, env: dict | None = None,
         timeout: int = 300, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, env=env,
        input=input_text,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


def _write_deterministic_tar(stage_dir: Path, tar_path: Path, top_entries: list[str]) -> None:
    """把 stage_dir 下所有文件写成确定性 tar.gz（mtime=0/uid=0/gid=0/排序固定）。"""
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    entries: list[tuple[str, Path]] = []
    for p in sorted(stage_dir.rglob("*")):
        if p.is_file():
            entries.append((p.relative_to(stage_dir).as_posix(), p))
    entries.sort(key=lambda x: x[0])
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0, filename="") as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for rel, p in entries:
                data = p.read_bytes()
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mtime = 0
                info.mode = 0o755 if os.access(p, os.X_OK) else 0o644
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.pax_headers = {}
                tf.addfile(info, io.BytesIO(data))
    tar_path.write_bytes(raw.getvalue())


def _extract_tar(tar_path: Path, dest: Path) -> None:
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            rel = Path(member.name)
            if rel.is_absolute() or ".." in rel.parts:
                raise RuntimeError(f"tar 包内非法路径：{member.name}")
            dst = dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            f = tf.extractfile(member)
            dst.write_bytes(f.read() if f else b"")


_COMPILER_HELPER = r"""
import json
import sys
from pathlib import Path

from llvm import compiler

mode = sys.argv[1]
source = sys.stdin.read()

if mode == "hello":
    sys.stdout.write(compiler.compile_source_typed(source))
    sys.exit(0)

if mode == "stdlib":
    stdlib_dir = sys.argv[2]
    work_dir = sys.argv[3]
    sources = {}
    candidate_dirs = compiler._native_candidate_dirs(
        compiler._native_effective_search_paths([stdlib_dir], str(work_dir)),
        str(work_dir),
    )
    cache = {}

    def collect(src, mod_name):
        if mod_name in sources:
            return
        sources[mod_name] = src
        parser = compiler.LightParser()
        v3_mod = parser.parse(src)
        if v3_mod is None:
            raise RuntimeError(f"模块 {mod_name} 解析失败")
        module = compiler.AstAdapter().convert_module(v3_mod)
        for imp in (getattr(module, "imports", None) or []):
            dep_name = imp.module if hasattr(imp, "module") else None
            if not dep_name or dep_name in sources:
                continue
            dep_path = compiler._resolve_native_module(dep_name, candidate_dirs, cache)
            if dep_path is None:
                raise RuntimeError(
                    f"标准库模块未找到：{dep_name}（搜索路径 {stdlib_dir}）"
                )
            if dep_path.suffix != ".light":
                raise RuntimeError(
                    f"标准库解析到非 .light 文件：{dep_path}"
                )
            collect(dep_path.read_text(encoding="utf-8"), dep_name)

    collect(source, "main")
    ir = compiler.compile_modules_typed(
        sources, main_module="main", opt_level="O2"
    )
    sys.stderr.write("__MODULES__=" + json.dumps(list(sources.keys()), ensure_ascii=False) + "\n")
    sys.stdout.write(ir)
    sys.exit(0)

raise SystemExit(f"unknown mode: {mode}")
"""


def _clang_ir_compat_flags(clang: str) -> list[str]:
    """Apple clang 14（LLVM<15）解析 opaque ptr IR 需要 -mllvm -opaque-pointers。"""
    try:
        r = subprocess.run([clang, "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20)
        text = (r.stdout or "") + (r.stderr or "")
        m = re.search(r"(?:Apple clang version|clang version)\s+(\d+)", text)
        if m and int(m.group(1)) < 15:
            return ["-mllvm", "-opaque-pointers"]
    except Exception:
        pass
    return []


def _compile_ir_and_link(work: Path, name: str, ir_text: str, extracted: Path,
                         clang: str, tls_libs: bool = True,
                         tls_include: Path | None = None, extra_cflags: list[str] | None = None,
                         extra_link_flags: list[str] | None = None) -> dict:
    ll = work / f"{name}.ll"
    obj = work / f"{name}.o"
    exe = work / name
    ll.write_text(ir_text, encoding="utf-8", newline="\n")
    cflags = ["-c", "-O2", *_clang_ir_compat_flags(clang), *(extra_cflags or [])]
    if tls_include is not None:
        cflags.extend(["-I", str(tls_include)])
    r1 = _run([clang, *cflags, str(ll), "-o", str(obj)])
    if r1.returncode != 0:
        return {"ok": False, "stage": "compile_ir", "stderr": (r1.stderr or "")[-1200:]}
    link_cmd = [clang, str(obj), str(extracted / "lib" / "liblight_runtime_typed.a")]
    if tls_libs:
        for n in REQUIRED_TLS_LIBS:
            link_cmd.append(str(extracted / "lib" / "tls" / n))
        link_cmd.extend(["-lm", "-pthread"])
    link_cmd.extend(extra_link_flags or [])
    link_cmd.extend(["-o", str(exe)])
    r2 = _run(link_cmd)
    if r2.returncode != 0:
        return {"ok": False, "stage": "link", "stderr": (r2.stderr or "")[-1200:]}
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    clean_env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    r3 = _run([str(exe)], cwd=work, env=clean_env, timeout=60)
    return {
        "ok": r3.returncode == 0,
        "returncode": r3.returncode,
        "stdout": (r3.stdout or "").strip(),
        "stderr": (r3.stderr or "")[-800:],
    }


def _compiler_helper_call(repo: Path, mode: str, source_text: str,
                          stdlib_dir: Path | None = None,
                          work_dir: Path | None = None) -> dict:
    work = work_dir or Path(tempfile.mkdtemp(prefix="light_1b_cc_"))
    helper = work / "_cc_helper.py"
    helper.write_text(_COMPILER_HELPER, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo / "src")
    env.pop("LIGHT_PATH", None)
    cmd = [sys.executable, str(helper), mode]
    if mode == "stdlib":
        cmd.extend([str(stdlib_dir), str(work)])
    r = _run(cmd, cwd=work, env=env, input_text=source_text, timeout=300)
    if r.returncode != 0:
        return {"ok": False, "stderr": (r.stderr or "")[-2000:], "work_dir": work}
    modules = []
    for line in (r.stderr or "").splitlines():
        if line.startswith("__MODULES__="):
            try:
                modules = json.loads(line.split("=", 1)[1])
            except Exception:
                pass
    return {"ok": True, "ir": r.stdout, "modules": modules, "stderr": (r.stderr or "")[-500:]}


def offline_verify(bundle: Path, manifest: dict, repo: Path, clang: str | None = None) -> dict:
    """把 bundle 解压到仓库外临时目录，仅凭解压资产做离线验收。"""
    repo = Path(repo).resolve()
    clang = clang or os.environ.get("LIGHT_CLANG") or shutil.which("clang")
    errors: list[str] = []
    checks: dict = {}
    tmp = Path(tempfile.mkdtemp(prefix="light_1b_offline_"))
    extracted = tmp / "pkg"
    extracted.mkdir()
    try:
        _extract_tar(bundle, extracted)
        work = tmp / "work"
        work.mkdir()

        # 1) 内嵌 package_manifest.json 与解压文件 SHA256 校验
        pkg_manifest_path = extracted / "package_manifest.json"
        if not pkg_manifest_path.is_file():
            errors.append("解压后缺少 package_manifest.json")
            pkg_manifest = {}
        else:
            pkg_manifest = json.loads(pkg_manifest_path.read_text(encoding="utf-8"))
        checks["manifest_found"] = bool(pkg_manifest)
        listed = {f["path"]: f for f in pkg_manifest.get("files", [])}
        actual = sorted(
            p.relative_to(extracted).as_posix()
            for p in extracted.rglob("*")
            if p.is_file() and p.relative_to(extracted).as_posix() != "package_manifest.json"
        )
        hash_mismatch = []
        for rel in actual:
            p = extracted / rel
            if rel not in listed:
                hash_mismatch.append(f"未列入清单: {rel}")
                continue
            if sha256_file(p) != listed[rel]["sha256"] or p.stat().st_size != listed[rel]["size"]:
                hash_mismatch.append(f"哈希/大小不一致: {rel}")
        for rel in listed:
            if not (extracted / rel).is_file():
                hash_mismatch.append(f"清单列出但缺失: {rel}")
        if hash_mismatch:
            errors.append("文件校验失败: " + "; ".join(hash_mismatch[:5]))
        checks["files_sha256_match"] = not hash_mismatch

        # 2) 布局检查（离线解压后可直接定位 runtime / TLS / stdlib）
        required_paths = [
            "lib/runtime_typed.o",
            "lib/liblight_runtime_typed.a",
            "lib/runtime_build.json",
            "lib/tls/libmbedtls.a",
            "lib/tls/libmbedx509.a",
            "lib/tls/libmbedcrypto.a",
            "lib/tls/LICENSE",
            "lib/tls/mbedtls_config.h",
            "lib/tls/tls_build.json",
            "lib/tls/include/mbedtls/ssl.h",
            "lib/tls/include/psa/crypto_legacy.h",
            "stdlib/Base64.light",
            "LICENSES/light-LICENSE.txt",
            "LICENSES/mbedtls-LICENSE.txt",
        ]
        if sys.platform == "darwin":
            required_paths.append("lib/liblight_runtime_typed.dylib")
        elif sys.platform.startswith("linux"):
            required_paths.append("lib/liblight_runtime_typed.so")
        missing = [p for p in required_paths if not (extracted / p).is_file()]
        if missing:
            errors.append("离线布局缺少: " + ", ".join(missing))
        checks["layout_ok"] = not missing
        checks["offline_extract_used_repo"] = str(extracted.parent).startswith(str(repo))

        # 3) 标准库文件全为 .light、无 .py；快照哈希复算
        stdlib_root = extracted / "stdlib"
        stdlib_files = sorted(p.relative_to(stdlib_root).as_posix()
                              for p in stdlib_root.rglob("*") if p.is_file())
        py_hits = [p for p in stdlib_files if p.endswith(".py")]
        non_light = [p for p in stdlib_files if not p.endswith(".light")]
        checks["no_py_in_stdlib"] = not py_hits and not non_light
        if py_hits or non_light:
            errors.append(f"标准库包含非法文件: py={py_hits[:3]} non_light={non_light[:3]}")
        recomputed_snapshot = sha256_text("".join(
            f"{rel}\0{sha256_file(stdlib_root / rel)}\n" for rel in stdlib_files
        ))
        checks["stdlib_snapshot_sha256_match"] = (
            recomputed_snapshot == manifest.get("stdlib_snapshot_sha256")
            and recomputed_snapshot == pkg_manifest.get("stdlib_snapshot_sha256")
        )
        if not checks["stdlib_snapshot_sha256_match"]:
            errors.append("stdlib_snapshot_sha256 复算不一致")

        # 4) hello：编译 IR（编译器入口来自 src），链接解压出的 runtime/TLS 静态库
        hello_src = _compiler_helper_call(repo, "hello", HELLO_SOURCE, work_dir=work)
        if not hello_src.get("ok"):
            errors.append("hello IR 生成失败: " + str(hello_src.get("stderr"))[-400:])
            checks["hello"] = {"ok": False, "error": "ir_generation_failed"}
        else:
            hello_res = _compile_ir_and_link(
                work, "hello", hello_src["ir"], extracted, clang,
                tls_libs=True, tls_include=extracted / "lib" / "tls" / "include",
            )
            hello_res["expected_stdout"] = "hello 1b"
            hello_res["used_extracted_runtime"] = True
            if hello_res.get("ok") and hello_res.get("stdout") == "hello 1b":
                checks["hello"] = hello_res
            else:
                hello_res["ok"] = False
                errors.append(f"hello 离线编译运行失败: {hello_res}")
                checks["hello"] = hello_res

        # 5) 导入标准库模块 Base64：搜索路径只给解压出的 stdlib/
        std_src = _compiler_helper_call(
            repo, "stdlib", SUMMARY_SOURCE,
            stdlib_dir=extracted / "stdlib", work_dir=work,
        )
        if not std_src.get("ok"):
            errors.append("标准库导入 IR 生成失败: " + str(std_src.get("stderr"))[-600:])
            checks["stdlib_import"] = {"ok": False, "error": "ir_generation_failed"}
        else:
            std_res = _compile_ir_and_link(
                work, "stdlib_probe", std_src["ir"], extracted, clang,
                tls_libs=True, tls_include=extracted / "lib" / "tls" / "include",
            )
            std_res["module"] = SUMMARY_MODULE
            std_res["source"] = SUMMARY_SOURCE.strip()
            std_res["modules_resolved"] = std_src.get("modules", [])
            std_res["expected_stdout"] = "aGk="
            std_res["search_paths"] = ["<extracted>/stdlib"]
            if std_res.get("ok") and std_res.get("stdout") == "aGk=":
                checks["stdlib_import"] = std_res
            else:
                std_res["ok"] = False
                errors.append(f"标准库模块离线编译运行失败: {std_res}")
                checks["stdlib_import"] = std_res

        # 6) TLS 后端冒烟：链接解压出的 runtime 静态库 + mbedTLS 三静态库
        smoke_c = work / "tls_smoke.c"
        smoke_c.write_text(
            "#include <stdio.h>\n"
            "const char* dv_tls_backend(void);\n"
            "const char* dv_runtime_abi_tag(void);\n"
            "int main(void) {\n"
            "  printf(\"backend=%s\\n\", dv_tls_backend());\n"
            "  printf(\"abi=%s\\n\", dv_runtime_abi_tag());\n"
            "  return 0;\n"
            "}\n", encoding="utf-8", newline="\n",
        )
        smoke_exe = work / "tls_smoke"
        link = [clang, str(smoke_c), str(extracted / "lib" / "liblight_runtime_typed.a")]
        if sys.platform == "win32":
            link.extend(WINDOWS_SCHANNEL_LIBS)
            expected_backend = "Schannel"
        else:
            link.extend(str(extracted / "lib" / "tls" / n) for n in REQUIRED_TLS_LIBS)
            link.extend(["-lm", "-pthread"])
            expected_backend = "mbedTLS"
        link.extend(["-o", str(smoke_exe)])
        r_link = _run(link)
        if r_link.returncode != 0:
            checks["tls_smoke"] = {"ok": False, "stderr": (r_link.stderr or "")[-800:]}
            errors.append("TLS 冒烟链接失败")
        else:
            clean_env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
            clean_env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
            r_run = _run([str(smoke_exe)], cwd=work, env=clean_env, timeout=30)
            out = (r_run.stdout or "").strip()
            parsed = dict(
                line.split("=", 1) for line in out.splitlines() if "=" in line
            )
            ok = (
                r_run.returncode == 0
                and parsed.get("backend") == expected_backend
                and parsed.get("abi") == manifest.get("runtime_abi_tag")
            )
            checks["tls_smoke"] = {
                "ok": ok,
                "backend": parsed.get("backend", ""),
                "expected_backend": expected_backend,
                "abi_tag": parsed.get("abi", ""),
                "stdout": out,
                "returncode": r_run.returncode,
            }
            if not ok:
                errors.append(f"TLS 后端冒烟结果不符: {checks['tls_smoke']}")

        # 7) 静态库不含 Python 依赖（nm 扫描解压出的静态库/动态库）
        scan_paths = [extracted / "lib" / "liblight_runtime_typed.a"]
        for cand in ("lib/liblight_runtime_typed.dylib", "lib/liblight_runtime_typed.so"):
            if (extracted / cand).is_file():
                scan_paths.append(extracted / cand)
        py_hits_sym: list[str] = []
        sym_scanned = 0
        for libp in scan_paths:
            cmd = ["nm", "-u", str(libp)] if libp.suffix == ".a" else ["nm", "-g", str(libp)]
            r_nm = _run(cmd)
            for line in (r_nm.stdout or "").splitlines():
                if " U " in line or line.startswith("                 U"):
                    sym_scanned += 1
                if re.search(
                    r"(?<![A-Za-z0-9_])(_?Py[A-Z][A-Za-z0-9_]*|PyObject|Py_[A-Za-z0-9_]+)(?![A-Za-z0-9_])",
                    line,
                ) or re.search(r"\bpython[0-9.]*\b", line, re.I):
                    py_hits_sym.append(f"{libp.name}: {line.strip()}")
        checks["no_python_dependency"] = {
            "ok": not py_hits_sym,
            "symbols_scanned": sym_scanned,
            "hits": py_hits_sym,
            "method": "nm 扫描解压后的 liblight_runtime_typed 静态/动态库符号",
        }
        if py_hits_sym:
            errors.append("运行时静态库命中 Python 符号: " + str(py_hits_sym[:3]))

        # 8) 最终可执行不依赖 Python 动态库（otool/ldd）
        if (work / "hello").is_file() and shutil.which("otool"):
            r_otool = _run(["otool", "-L", str(work / "hello")])
            text = r_otool.stdout or ""
            no_py_dylib = not re.search(r"python", text, re.I)
            checks["hello_binary_no_python_dylib"] = {
                "ok": no_py_dylib, "linked": text.strip().splitlines()[1:],
            }
            if not no_py_dylib:
                errors.append("hello 链接了 Python 动态库")

        all_ok = not errors and all(
            bool(v.get("ok")) if isinstance(v, dict) and "ok" in v else True
            for v in checks.values()
        )
        return {
            "ok": bool(all_ok and not errors),
            "check_count": len(checks),
            "checks": checks,
            "errors": errors,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build_dist(repo: Path, dist_dir: Path | None = None, manifest_path: Path | None = None,
               force: bool = False, verbose: bool = False) -> dict:
    repo = Path(repo).resolve()
    info = target_info()
    triple = info["target_triple"]
    version = repo_version(repo)
    package_version = f"{version}-indep-1b"
    dist_dir = Path(dist_dir).resolve() if dist_dir else (
        repo / "build" / "light_indep" / "dist"
    )
    manifest_path = Path(manifest_path).resolve() if manifest_path else (
        repo / "reports" / "light_indep" / "1b_manifest.json"
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)

    tls_cache = repo / "build" / "light_indep" / "tls" / triple
    runtime_cache = repo / "build" / "light_indep" / "runtime" / triple

    try:
        tls_meta = build_tls_static(repo, tls_cache, force=force, verbose=verbose)
    except EnvironmentMissing as e:
        manifest = {
            "schema": SCHEMA,
            "status": "environment_missing",
            "environment_missing": True,
            "error": str(e),
            "package_version": package_version,
            "target_triple": triple,
            "generated_at": _now_iso(),
            "install_hint": INSTALL_HINT,
            "note": "缺 mbedTLS 导致无法构建；未写任何“通过”字段。",
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n",
        )
        raise

    runtime_meta = build_runtime_libs(
        repo, runtime_cache, tls_dir=tls_cache, tls_meta=tls_meta,
        platform_name="host", force=force, verbose=verbose,
    )

    stage = dist_dir / triple
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    (stage / "lib").mkdir()
    (stage / "lib" / "tls").mkdir()
    (stage / "LICENSES").mkdir()

    # runtime 产物
    for p in sorted(runtime_cache.iterdir()):
        if p.is_file():
            shutil.copy2(p, stage / "lib" / p.name)
    # TLS 产物（libs/include/LICENSE/config/tls_build.json）
    shutil.copytree(tls_cache, stage / "lib" / "tls", dirs_exist_ok=True)
    # 标准库纯光明闭包
    stdlib_snapshot = pack_stdlib(repo, stage / "stdlib")
    # 许可证
    shutil.copy2(repo / "LICENSE", stage / "LICENSES" / "light-LICENSE.txt")
    shutil.copy2(tls_cache / "LICENSE", stage / "LICENSES" / "mbedtls-LICENSE.txt")

    # stage 全文件哈希（除 package_manifest.json）
    def _file_entries():
        out = []
        for p in sorted(stage.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(stage).as_posix()
            if rel == "package_manifest.json":
                continue
            out.append({"path": rel, "sha256": sha256_file(p), "size": p.stat().st_size})
        return out

    files_all = _file_entries()
    by_path = {f["path"]: f for f in files_all}

    runtime_file_paths = [
        "lib/runtime_typed.o",
        "lib/liblight_runtime_typed.a",
        "lib/runtime_build.json",
    ]
    for extra in ("lib/liblight_runtime_typed.dylib", "lib/liblight_runtime_typed.so"):
        if extra in by_path:
            runtime_file_paths.append(extra)
    tls_file_paths = sorted(
        p for p in by_path if p.startswith("lib/tls/")
    )
    stdlib_files = [
        {"path": f["path"], "sha256": f["sha256"], "size": f["size"]}
        for f in stdlib_snapshot["files"]
    ]

    licenses = [
        {
            "component": "light（标准库源码 + 运行时库源码）",
            "license": "MIT",
            "path": "LICENSES/light-LICENSE.txt",
            "sha256": by_path["LICENSES/light-LICENSE.txt"]["sha256"],
            "size": by_path["LICENSES/light-LICENSE.txt"]["size"],
        },
        {
            "component": f"mbedTLS {tls_meta['version']}（POSIX TLS 静态库）",
            "license": "Apache-2.0",
            "path": "LICENSES/mbedtls-LICENSE.txt",
            "sha256": by_path["LICENSES/mbedtls-LICENSE.txt"]["sha256"],
            "size": by_path["LICENSES/mbedtls-LICENSE.txt"]["size"],
            "note": "mbedTLS 3.x 双许可 Apache-2.0 OR GPL-2.0-or-later，本包选 Apache-2.0",
        },
        {
            "component": "LLVM/clang（仅构建机使用，不随包）",
            "license": "Apache-2.0 WITH LLVM-exception",
            "path": None,
            "bundled": False,
        },
        {
            "component": "Windows Schannel / ws2_32 / secur32 / crypt32 / shell32",
            "license": "操作系统组件，不随包再分发，仅链接调用",
            "path": None,
            "bundled": False,
        },
    ]

    win_check = _windows_static_confirmation(repo)
    compiler_version = runtime_meta["compile"]["compiler_version"]

    core = {
        "schema": SCHEMA,
        "package_schema": PACKAGE_SCHEMA,
        "package_version": package_version,
        "target_triple": triple,
        "platform": info["platform"],
        "arch": info["arch"],
        "runtime_abi_tag": runtime_meta["abi_tag"],
        # D9-6 必需字段：1B 不随包工具链（1D 负责），如实记 null + 说明，不伪造哈希
        "llvm_version": None,
        "llvm_version_note": (
            "1B 不随包 LLVM 工具链（1D 负责私有 clang/lld，ADR-0F 目标 22.1.8）；"
            f"构建机 clang：{compiler_version}"
        ),
        "toolchain_sha256": None,
        "toolchain_status": "未随包（1D 负责）；不伪造 toolchain_sha256",
        "build_host_clang_version": compiler_version,
        "runtime_typed_sha256": runtime_meta["source_sha256"],
        "stdlib_snapshot_sha256": stdlib_snapshot["snapshot_sha256"],
        "runtime": {
            "source": runtime_meta["source"],
            "source_sha256": runtime_meta["source_sha256"],
            "abi_tag": runtime_meta["abi_tag"],
            "tls_backend_expected": runtime_meta["tls_backend_expected"],
            "compile": runtime_meta["compile"],
            "link_args": runtime_meta["link_args"],
            "tls_libs": runtime_meta["tls_libs"],
            "tls_version": runtime_meta["tls_version"],
            "files": [by_path[p] for p in runtime_file_paths],
            "tls_smoke": runtime_meta["tls_smoke"],
            "no_python_dependency": runtime_meta["no_python_dependency"],
            "unverified": runtime_meta["unverified"],
        },
        "tls": {
            "backend": tls_meta["backend"],
            "version": tls_meta["version"],
            "license": tls_meta["license"],
            "license_choice_note": tls_meta["license_choice_note"],
            "source_kind": tls_meta["source_kind"],
            "target_triple": tls_meta["target_triple"],
            "compile_define": tls_meta["compile_define"],
            "config": tls_meta["config"],
            "build": tls_meta["build"],
            "link_args": tls_meta["link_args"],
            "files": [by_path[p] for p in tls_file_paths],
            "unverified": tls_meta["unverified"],
        },
        "stdlib_snapshot": {
            **stdlib_snapshot,
            "files": stdlib_files,
        },
        "licenses": licenses,
        "linking": {
            "posix": {
                "tls_backend": "mbedTLS",
                "compile_define": "-DLIGHT_TLS_MBEDTLS",
                "compile_include": "lib/tls/include",
                "runtime_static": "lib/liblight_runtime_typed.a",
                "runtime_object": "lib/runtime_typed.o",
                "link_lib_dirs": ["lib/tls"],
                "link_args": POSIX_TLS_LINK_ARGS,
                "status": "已在本机（macOS POSIX）实测编译/离线链接/冒烟",
            },
            "windows": {
                "tls_backend": "Schannel",
                "compile_define": None,
                "runtime_static": "lib/light_runtime_typed.lib",
                "link_args": WINDOWS_SCHANNEL_LIBS,
                "status": win_check["status"],
                "static_check": win_check,
            },
        },
        "platform_matrix": {
            "darwin": {
                "status": "已构建并实测（host）" if info["platform"] == "darwin" else "未验证",
                "target_triple": "x86_64-apple-macosx" if platform.machine().lower() == "x86_64"
                else "arm64-apple-macosx",
            },
            "linux": {
                "status": "未验证",
                "reason": "构建机为 macOS，无 Linux 实机/交叉工具链；需 Linux 构建机复跑本脚本",
                "target_triple": "x86_64-unknown-linux-gnu",
            },
            "win32": {
                "status": "未验证",
                "reason": (
                    "构建机为 macOS，无法实机编译 Windows 运行时库/验证 Schannel；"
                    "Windows 链接参数与 runtime_typed.c Schannel 分支已静态确认"
                ),
                "target_triple": "x86_64-pc-windows-msvc",
                "link_args": WINDOWS_SCHANNEL_LIBS,
                "tls_backend": "Schannel",
                "static_check": win_check,
            },
        },
        "files": files_all,
    }

    package_manifest = dict(core)
    package_manifest["schema"] = PACKAGE_SCHEMA
    (stage / "package_manifest.json").write_text(
        json.dumps(package_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )

    bundle_name = f"light_indep_1b_{triple}.tar.gz"
    bundle_path = dist_dir / bundle_name
    _write_deterministic_tar(stage, bundle_path, [])

    verify = offline_verify(bundle_path, core, repo)

    final_manifest = dict(core)
    final_manifest.update({
        "generated_at": _now_iso(),
        "host": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "build_host_clang": compiler_version,
        },
        "bundle": {
            "file": bundle_name,
            "path_hint": "build/light_indep/dist/" + bundle_name,
            "sha256": sha256_file(bundle_path),
            "size": bundle_path.stat().st_size,
            "target_triple": triple,
            "deterministic_tar": {
                "mtime": 0,
                "uid": 0,
                "gid": 0,
                "gzip_mtime": 0,
                "member_order": "sorted_relative_path",
                "format": "PAX",
            },
            "package_manifest_sha256": sha256_file(stage / "package_manifest.json"),
        },
        "offline_verify": verify,
        "unverified": [
            "Linux 构建与运行未验证（无 Linux 实机）",
            "Windows 构建与运行未验证（无 Windows 实机；仅静态确认 Schannel 链接参数）",
            "公网 TLS 握手未验证（任务卡只要求 dv_tls_backend() 冒烟，不要求公网握手）",
            "独立编译器二进制/生产接线未完成（1A/3C2 负责；本卡离线验证仍以仓库 Python 编译器入口生成 IR，"
            "但运行时库、TLS 静态库、标准库源码均来自解压包）",
            "stdlib/lightpub 仅有 .py 实现（0 个 .light），未打包入纯光明源码包",
        ],
        "remaining_risks": [
            "toolchain_sha256/llvm_version 为 null：私有 LLVM 工具链由 1D 产出后回填",
            "编译链接参数需 3C2 接入 src/llvm/compiler.py 生产路径（本卡未改 compiler.py）",
            "mbedTLS 使用 3.6.7 默认配置未自定义裁剪；体积/许可需在发行总包复核",
            "不同平台（Linux/Windows）需各自构建机复跑生成对应三元组产物与 manifest",
        ],
    })
    manifest_path.write_text(
        json.dumps(final_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    return {
        "manifest": final_manifest,
        "manifest_path": str(manifest_path),
        "bundle_path": str(bundle_path),
        "bundle_sha256": sha256_file(bundle_path),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ADR-1B 标准库源码包/1B 发行包统筹")
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("closure")
    c.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    p = sub.add_parser("pack")
    p.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    p.add_argument("--out-dir", required=True)
    b = sub.add_parser("build")
    b.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    b.add_argument("--dist-dir", default=None)
    b.add_argument("--manifest", default=None)
    b.add_argument("--force", action="store_true")
    b.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    repo = Path(getattr(args, "repo", Path(__file__).resolve().parents[1])).resolve()

    if args.cmd == "closure":
        snap = compute_stdlib_closure(repo)
        print(json.dumps({
            "file_count": snap["file_count"],
            "excluded_count": snap["excluded_count"],
            "total_bytes": snap["total_bytes"],
            "snapshot_sha256": snap["snapshot_sha256"],
            "subdirs": snap["policy"]["subdirs"]["directories"],
            "lightpub": snap["policy"]["lightpub"],
            "excluded": [e["module"] for e in snap["excluded"]],
        }, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "pack":
        snap = pack_stdlib(repo, Path(args.out_dir))
        print(json.dumps({
            "out_dir": str(Path(args.out_dir).resolve()),
            "file_count": snap["file_count"],
            "snapshot_sha256": snap["snapshot_sha256"],
        }, ensure_ascii=False))
        return 0
    if args.cmd in (None, "build"):
        try:
            res = build_dist(
                repo,
                dist_dir=Path(args.dist_dir).resolve() if getattr(args, "dist_dir", None) else None,
                manifest_path=Path(args.manifest).resolve() if getattr(args, "manifest", None) else None,
                force=getattr(args, "force", False),
                verbose=getattr(args, "verbose", False),
            )
        except EnvironmentMissing as e:
            print(f"[pack] 环境缺失：\n{e}", file=sys.stderr)
            return 3
        m = res["manifest"]
        print(json.dumps({
            "status": "ok" if m["offline_verify"]["ok"] else "offline_verify_failed",
            "manifest": res["manifest_path"],
            "bundle": res["bundle_path"],
            "bundle_sha256": res["bundle_sha256"],
            "target_triple": m["target_triple"],
            "offline_verify_ok": m["offline_verify"]["ok"],
            "offline_errors": m["offline_verify"]["errors"],
        }, ensure_ascii=False, indent=2))
        return 0 if m["offline_verify"]["ok"] else 5
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
