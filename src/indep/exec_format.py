#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-2A（T-1854）：光明原生执行形态规范参考实现与编解码器。

ADR-0E / D3 已选定 X = 原生 runner/编译执行（等价 `--backend llvm-typed`），
Y = 原生 llvm-typed/native；不是轻量 VM 字节码。因此本文件定义的是：

  * 原生执行产物（可执行文件 / LLVM IR / 预编译 runtime 静态链接）的
    **执行描述信封** `LRN1`（Light RunNative Format v1.0）：魔数、版本号、
    目标三元组、runtime ABI、入口符号、模块/导入、字符串常量池、调试行号；
  * 参考编码器/解码器（确定性 UTF-8 JSON + 二进制头 + SHA-256 校验）与
    版本兼容策略（主版本严格一致、次版本向后兼容降级、未来版本显式拒绝）；
  * 从 `.light` 源构建描述符的编译入口骨架 `build_manifest_from_source`；
  * 运行期兼容性检查（目标平台 / runtime ABI 不匹配给出可读诊断）。

不包含 VM 字节码指令集：原生执行产物本身是平台原生可执行文件，`LRN1`
描述符只做元数据/兼容性校验与调试行号映射，不包裹、也不替代可执行文件。
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAGIC = b"LRN1"
FORMAT_MAJOR = 1
FORMAT_MINOR = 0
FORMAT_VERSION = f"{FORMAT_MAJOR}.{FORMAT_MINOR}"
DESCRIPTOR_SCHEMA = "light.indep.native_exec_descriptor/v1"
SUPPORTED_MAJOR = FORMAT_MAJOR
MAX_SUPPORTED_MINOR = FORMAT_MINOR

# 二进制头：magic(4) + major(u16) + minor(u16) + flags(u32) + payload_len(u32)
#           + payload_sha256(32) = 48 字节；随后是 canonical UTF-8 JSON payload。
_HEADER = struct.Struct("<4sHHII32s")
HEADER_SIZE = _HEADER.size
assert HEADER_SIZE == 48

FLAG_HAS_NATIVE_PAYLOAD = 0x1
FLAG_HAS_DEBUG_LINES = 0x2

VALUE_SEMANTICS = {
    "abi": "light-runtime-typed-abi-v1",
    "value_types": ["空", "布尔", "整数", "浮点", "字符串", "列表", "字典", "函数"],
    "string_encoding": "utf-8",
    "string_unicode": "按 Unicode 码点/UTF-8 字节，保留中文与多字节字符原样",
    "exceptions": "运行时错误抛出并传播到进程，退出码非 0；默认不吞异常",
    "modules": "stdlib 搜索根：显式 --stdlib-dir > 脚本目录/stdlib > ../stdlib > cwd/stdlib > ../../stdlib；导入按拓扑展开",
    "builtins": "打印/输出/印 等运行时导出函数；未覆盖内建必须显式诊断，不静默回退 Python",
    "entry": "原生可执行文件以自身进程入口运行；argv[0] 为产物路径，用户参数从 argv[1:] 透传；退出码原样返回",
    "execution_kind": "native-compile-execute (X=原生 runner/编译执行，见 ADR-0E D3/D7)",
}

DEFAULT_BUILTINS = [
    "打印", "输出", "印", "读取文件", "写入文件", "追加文件", "打开文件",
    "长度", "类型", "转字符串", "转整数", "转浮点", "范围", "运行时错误",
    "TLS后端", "ABI标签",
]


class FormatError(ValueError):
    """LRN1 信封格式错误（魔数/长度/校验/JSON 结构）。"""


class IncompatibleFormatVersion(FormatError):
    """不兼容的 LRN1 格式版本；诊断必须说明当前版本与支持范围。"""

    def __init__(self, major: int, minor: int, *, reason: str = "") -> None:
        self.major = major
        self.minor = minor
        self.supported_major = SUPPORTED_MAJOR
        self.max_supported_minor = MAX_SUPPORTED_MINOR
        detail = reason or "主版本必须一致；次版本不高于当前实现；旧次版本按缺省字段降级读取"
        super().__init__(
            f"不兼容的 Light 原生执行格式版本 {major}.{minor}："
            f"当前运行时支持 {SUPPORTED_MAJOR}.x（<= {SUPPORTED_MAJOR}.{MAX_SUPPORTED_MINOR}）；"
            f"{detail}"
        )


class IncompatibleTargetError(FormatError):
    """目标平台或 runtime ABI 与当前宿主不兼容。"""


def canonical_json_bytes(obj: Any) -> bytes:
    """确定性 UTF-8 JSON：键排序、紧凑分隔、中文不转义。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _check_version(major: int, minor: int) -> None:
    if major != SUPPORTED_MAJOR:
        raise IncompatibleFormatVersion(
            major, minor,
            reason="产物主版本与当前运行时不同，请使用对应主版本的 light 或重新编译",
        )
    if minor > MAX_SUPPORTED_MINOR:
        raise IncompatibleFormatVersion(
            major, minor,
            reason="产物由更新次版本的 light 生成，请升级当前 light 运行时",
        )


def parse_version(version: str) -> tuple[int, int]:
    """解析 "主.次" 格式版本；非法格式抛 FormatError。"""
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+", version.strip()):
        raise FormatError(f"非法格式版本字符串: {version!r}（期望 '主.次'，如 '1.0'）")
    major_s, minor_s = version.strip().split(".", 1)
    return int(major_s), int(minor_s)


def _validate_descriptor(desc: dict) -> None:
    if not isinstance(desc, dict):
        raise FormatError("描述符必须是 JSON 对象")
    if desc.get("schema") != DESCRIPTOR_SCHEMA:
        raise FormatError(
            f"描述符 schema 不匹配: {desc.get('schema')!r}（期望 {DESCRIPTOR_SCHEMA}）"
        )
    for key in ("format_version", "kind", "target_triple", "runtime_abi_tag",
                "entry_symbol", "module"):
        if key not in desc:
            raise FormatError(f"描述符缺少必填字段: {key}")
    if desc.get("kind") not in ("native-executable", "native-ir"):
        raise FormatError(f"不支持的执行产物 kind: {desc.get('kind')!r}")
    minor = parse_version(str(desc["format_version"]))[1]
    if minor < MAX_SUPPORTED_MINOR:
        # 向后兼容策略：旧次版本缺省字段在读取时补默认值（不丢原数据）
        desc.setdefault("debug_lines", [])
        desc.setdefault("constants", {"strings": []})
        desc.setdefault("semantics", dict(VALUE_SEMANTICS))
        desc.setdefault("imports", [])


def encode_descriptor(descriptor: dict, *, flags: int | None = None) -> bytes:
    """编码原生执行描述符为 LRN1 二进制信封。"""
    desc = json.loads(json.dumps(descriptor, ensure_ascii=False))
    _validate_descriptor(desc)
    major, minor = parse_version(str(desc["format_version"]))
    _check_version(major, minor)
    payload = canonical_json_bytes(desc)
    digest = hashlib.sha256(payload).digest()
    if flags is None:
        flags = FLAG_HAS_DEBUG_LINES if desc.get("debug_lines") else 0
        if desc.get("kind") == "native-executable":
            flags |= FLAG_HAS_NATIVE_PAYLOAD
    header = _HEADER.pack(MAGIC, major, minor, flags, len(payload), digest)
    return header + payload


def decode_descriptor(data: bytes) -> dict:
    """解码 LRN1 信封；不兼容版本/坏校验/截断都抛带诊断的 FormatError。"""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise FormatError("输入必须是 bytes")
    raw = bytes(data)
    if len(raw) < HEADER_SIZE:
        raise FormatError(
            f"截断的 LRN1 信封：仅 {len(raw)} 字节，至少需要 {HEADER_SIZE} 字节头")
    magic, major, minor, flags, payload_len, digest = _HEADER.unpack_from(raw, 0)
    if magic != MAGIC:
        raise FormatError(f"魔数不匹配: {magic!r}（期望 {MAGIC!r}，不是 Light 原生执行信封）")
    # 版本检查优先于校验和，确保未来/未知版本给出版本诊断而非泛化校验错误
    _check_version(major, minor)
    expected_len = HEADER_SIZE + payload_len
    if len(raw) != expected_len:
        raise FormatError(
            f"LRN1 长度不匹配：头部声明 payload {payload_len} 字节（总 {expected_len}），"
            f"实际 {len(raw)} 字节")
    payload = raw[HEADER_SIZE:]
    if hashlib.sha256(payload).digest() != digest:
        raise FormatError("LRN1 payload SHA-256 校验失败（文件损坏或被篡改）")
    try:
        desc = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise FormatError(f"LRN1 payload 不是合法 UTF-8 JSON: {e}") from e
    _validate_descriptor(desc)
    payload_major, payload_minor = parse_version(str(desc["format_version"]))
    if (payload_major, payload_minor) != (major, minor):
        raise FormatError(
            f"LRN1 头部版本 {major}.{minor} 与 payload format_version "
            f"{desc['format_version']!r} 不一致")
    desc["_envelope"] = {
        "magic": magic.decode("ascii"),
        "major": major,
        "minor": minor,
        "flags": flags,
        "payload_len": payload_len,
        "payload_sha256": digest.hex(),
    }
    return desc


def write_descriptor(path: str | Path, descriptor: dict, *, flags: int | None = None) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(encode_descriptor(descriptor, flags=flags))
    return p


def read_descriptor(path: str | Path) -> dict:
    return decode_descriptor(Path(path).read_bytes())


def check_compatibility(descriptor: dict, host_triple: str,
                        runtime_abi_tag: str | None = None) -> dict:
    """校验描述符与当前宿主/运行时是否兼容；不兼容抛可读异常。"""
    major, minor = parse_version(str(descriptor.get("format_version", "")))
    _check_version(major, minor)
    target = str(descriptor.get("target_triple", ""))
    if target != host_triple:
        raise IncompatibleTargetError(
            f"不兼容的目标平台：产物 target_triple={target!r}，当前宿主为 {host_triple!r}；"
            f"请在目标平台重新编译或使用对应平台包")
    abi = str(descriptor.get("runtime_abi_tag", ""))
    if runtime_abi_tag is not None and abi != runtime_abi_tag:
        raise IncompatibleTargetError(
            f"不兼容的 runtime ABI：产物为 {abi!r}，当前运行时为 {runtime_abi_tag!r}")
    if abi != VALUE_SEMANTICS["abi"]:
        raise IncompatibleTargetError(
            f"未知 runtime ABI: {abi!r}（ADR-2A 规范 ABI 为 {VALUE_SEMANTICS['abi']!r}）")
    return {"compatible": True, "format_version": f"{major}.{minor}",
            "target_triple": target, "runtime_abi_tag": abi}


def version_policy() -> dict:
    return {
        "magic": MAGIC.decode("ascii"),
        "current_major": FORMAT_MAJOR,
        "current_minor": FORMAT_MINOR,
        "policy": "major_must_match_minor_backward_compatible",
        "rules": [
            "主版本必须与运行时一致（1.x）；未知主版本显式拒绝并诊断",
            "次版本 <= 当前实现：允许读取，缺失字段按缺省值降级（不静默丢弃原字段）",
            "次版本 > 当前实现：拒绝并提示升级 light（IncompatibleFormatVersion）",
            "校验失败/截断/魔数错误显式报错，不尝试猜测执行",
        ],
        "supported_range": f"{SUPPORTED_MAJOR}.0..{SUPPORTED_MAJOR}.{MAX_SUPPORTED_MINOR}",
    }


_RE_IMPORT_FROM = re.compile(r"^\s*从\s+([^\s,，。]+)\s+导入\s+([^\n。]+)", re.MULTILINE)
_RE_IMPORT_BARE = re.compile(r"^\s*导入\s+([^\s,，。]+)", re.MULTILINE)
_RE_STRING_LITERAL = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'')


def _decode_basic_escapes(text: str) -> str:
    # 光明字符串字面量转义口径有限；这里只做参考描述符中的常用还原，不抛错
    def repl(m: re.Match) -> str:
        esc = m.group(1)
        return {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}.get(esc, "\\" + esc)
    return re.sub(r"\\(.)", repl, text)


def extract_imports(source: str) -> list[dict]:
    imports: list[dict] = []
    seen = set()
    for m in _RE_IMPORT_FROM.finditer(source):
        mod = m.group(1).strip()
        raw = m.group(2).strip().rstrip("。.;；")
        symbols = [s.strip() for s in re.split(r"[,，]", raw) if s.strip()]
        key = (mod, tuple(symbols))
        if key not in seen:
            seen.add(key)
            imports.append({"module": mod, "symbols": symbols, "kind": "from-import",
                            "stdlib": False})
    for m in _RE_IMPORT_BARE.finditer(source):
        mod = m.group(1).strip()
        key = (mod, ())
        if key not in seen:
            seen.add(key)
            imports.append({"module": mod, "symbols": [], "kind": "import", "stdlib": False})
    return imports


def extract_string_constants(source: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for m in _RE_STRING_LITERAL.finditer(source):
        raw = m.group(1) if m.group(1) is not None else (m.group(2) or "")
        value = _decode_basic_escapes(raw)
        if value in seen:
            continue
        seen.add(value)
        out.append({
            "index": len(out),
            "value": value,
            "utf8_bytes": len(value.encode("utf-8")),
            "encoding": "utf-8",
        })
    return out


def extract_builtins(source: str, candidates: list[str] | None = None) -> list[str]:
    found = []
    for name in candidates or DEFAULT_BUILTINS:
        if re.search(re.escape(name) + r"\s*[\(（]", source):
            found.append(name)
    return found


def build_debug_lines(source: str) -> list[dict]:
    """源码级调试行号表：1-based 行号 + UTF-8 字节起止偏移 + 文本摘要。"""
    lines = []
    raw_bytes = source.encode("utf-8")
    offset = 0
    for idx, line in enumerate(source.splitlines(keepends=True), start=1):
        line_bytes = line.encode("utf-8")
        text = line.rstrip("\r\n")
        lines.append({
            "line": idx,
            "start_byte": offset,
            "end_byte": offset + len(line_bytes),
            "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            "non_empty": bool(text.strip()),
            "indent": len(text) - len(text.lstrip(" ")),
        })
        offset += len(line_bytes)
    if offset != len(raw_bytes):
        # 极端情况（孤立 \r 等 splitlines 差异）：以整体字节长度为准
        lines.append({"line": len(lines) + 1, "start_byte": offset,
                      "end_byte": len(raw_bytes), "text_sha256": "", "non_empty": False,
                      "indent": 0})
    return lines


def build_manifest_from_source(source_path: str | Path, *,
                               target_triple: str,
                               runtime_abi_tag: str = VALUE_SEMANTICS["abi"],
                               compiler_version: str = "0.4.6",
                               entry_symbol: str = "_light_main",
                               kind: str = "native-executable",
                               stdlib_dir: str | None = None) -> dict:
    """编译入口骨架：从 `.light` 源生成原生执行描述符（LRN1 payload）。"""
    p = Path(source_path)
    source = p.read_text(encoding="utf-8")
    module_name = p.stem
    imports = extract_imports(source)
    return {
        "schema": DESCRIPTOR_SCHEMA,
        "format_version": FORMAT_VERSION,
        "kind": kind,
        "target_triple": target_triple,
        "runtime_abi_tag": runtime_abi_tag,
        "compiler_version": compiler_version,
        "entry_symbol": entry_symbol,
        "module": {
            "name": module_name,
            "source_name": p.name,
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "source_bytes": len(source.encode("utf-8")),
            "line_count": len(source.splitlines()),
            "imports": imports,
            "stdlib_dir": stdlib_dir,
        },
        "imports": imports,
        "builtins": extract_builtins(source),
        "constants": {"strings": extract_string_constants(source)},
        "debug_lines": build_debug_lines(source),
        "semantics": dict(VALUE_SEMANTICS),
        "native_contract": {
            "execution_kind": "native-compile-execute",
            "compile_entry": "src.llvm.compiler.compile_light_typed",
            "runtime_abi": runtime_abi_tag,
            "runtime_libs": ["liblight_runtime_typed.a", "libmbedtls.a",
                             "libmbedx509.a", "libmbedcrypto.a"],
            "argv": "argv[0]=产物路径；用户实参原样传递；退出码透传",
            "temp_build_dir": "run 模式编译产物只写临时目录，不写源码树",
            "no_implicit_python": True,
        },
        "created_by": "ADR-2A/T-1854 src/indep/exec_format.py",
    }


@dataclass
class CodecReport:
    ok: bool
    format_version: str
    payload_bytes: int
    payload_sha256: str
    diagnostics: list[str]

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "format_version": self.format_version,
            "payload_bytes": self.payload_bytes,
            "payload_sha256": self.payload_sha256,
            "diagnostics": list(self.diagnostics),
        }


def audit_descriptor(descriptor: dict) -> CodecReport:
    """对已解码描述符生成审计报告（用于测试/诊断，不执行产物）。"""
    try:
        major, minor = parse_version(str(descriptor.get("format_version", "")))
        _check_version(major, minor)
        desc = dict(descriptor)
        desc.pop("_envelope", None)
        data = encode_descriptor(desc)
        decoded = decode_descriptor(data)
        return CodecReport(
            ok=bool(decoded.get("entry_symbol")),
            format_version=f"{major}.{minor}",
            payload_bytes=len(data) - HEADER_SIZE,
            payload_sha256=decoded["_envelope"]["payload_sha256"],
            diagnostics=[],
        )
    except FormatError as e:
        return CodecReport(False, str(descriptor.get("format_version", "")), 0, "", [str(e)])
