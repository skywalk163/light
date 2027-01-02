"""ADR-2D（T-1857）：默认后端切换与 CLI 兼容验收测试。

覆盖 D7 默认矩阵、M1b 平台门禁、默认路径走 X/Y 且不隐式启动 Python、
--backend src 永久保留（含缺 Python 诊断）、--stdlib-dir 原生契约、
中文别名、lightc 旧契约与文档/静态契约。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from cli import light as light_cli  # noqa: E402
import src.indep.native_runner as native_runner  # noqa: E402

CLI = REPO / "cli" / "light.py"
LIGHTC = REPO / "cli" / "lightc.py"
HELLO_TEXT = '打印("你好，世界")\n'
SWITCH_ALLOWED = light_cli.m1b_default_switch_allowed()


def _skip_unless_switched() -> None:
    if not SWITCH_ALLOWED:
        pytest.skip("该平台 M1b 未通过/未验证，按 D7 未启用默认切换（默认保持 src）")


def _write_hello(tmp: Path) -> Path:
    f = tmp / "hello.light"
    f.write_text(HELLO_TEXT, encoding="utf-8")
    return f


def _run_cli(args, cwd=None, env=None, timeout=180):
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _write_shims(shim_dir: Path, hits_log: Path) -> None:
    shim_dir.mkdir(parents=True, exist_ok=True)
    for name in ("python", "python3", "py"):
        p = shim_dir / name
        p.write_text(
            "#!/bin/sh\n"
            f'printf "%s %s\\n" "$0" "$*" >> "{hits_log}"\n'
            "exit 127\n",
            encoding="utf-8",
        )
        p.chmod(0o755)


def test_d7_matrix_reads_m1b_report_and_fallback(tmp_path: Path):
    def report(allowed):
        p = tmp_path / ("report_" + "_".join(f"{k}{int(v)}" for k, v in allowed.items()) + ".json")
        p.write_text(json.dumps({
            "m1b": {"release_policy": {"per_platform_default_switch_allowed": allowed}}
        }), encoding="utf-8")
        return p

    yes = report({"macos": True, "windows": False, "linux": False})
    assert light_cli.default_backend_for("run", "macos", yes) == "llvm-typed"
    assert light_cli.default_backend_for("compile", "macos", yes) == "llvm-typed"
    assert light_cli.default_backend_for("run", "windows", yes) == "src"
    assert light_cli.default_backend_for("compile", "linux", yes) == "src"
    # 非 run/compile 子命令不在 D7 切换范围
    assert light_cli.default_backend_for("check", "macos", yes) == "src"

    no = report({"macos": False, "windows": False, "linux": False})
    assert light_cli.default_backend_for("run", "macos", no) == "src"
    assert light_cli.default_backend_for("compile", "macos", no) == "src"

    # 报告缺失时回退到已验证平台常数（仅 macOS true）
    missing = tmp_path / "does_not_exist.json"
    assert light_cli.default_backend_for("run", "macos", missing) == "llvm-typed"
    assert light_cli.default_backend_for("run", "windows", missing) == "src"
    assert light_cli.default_backend_for("compile", "linux", missing) == "src"

    # 权威报告必须显式给出各平台策略；当前宿主行为与门禁一致
    actual = REPO / "reports" / "light_indep" / "1d_m1_report.json"
    if actual.is_file():
        data = json.loads(actual.read_text(encoding="utf-8"))
        policy = data["m1b"]["release_policy"]["per_platform_default_switch_allowed"]
        cur = light_cli._current_platform_name()
        assert bool(policy.get(cur, False)) == SWITCH_ALLOWED
    assert light_cli.DEFAULT_RUN_BACKEND == light_cli.default_backend_for("run")
    assert light_cli.DEFAULT_COMPILE_BACKEND == light_cli.default_backend_for("compile")


def test_unswitched_platform_default_stays_src(tmp_path: Path):
    """模拟 M1b 未通过平台：默认后端保持 src，不执行切换。"""
    p = tmp_path / "m1b_false.json"
    p.write_text(json.dumps({
        "m1b": {"release_policy": {
            "per_platform_default_switch_allowed": {
                "macos": False, "windows": False, "linux": False
            }
        }}
    }), encoding="utf-8")
    assert light_cli.m1b_default_switch_allowed("macos", p) is False
    assert light_cli.default_backend_for("run", "macos", p) == "src"
    assert light_cli.default_backend_for("compile", "macos", p) == "src"
    text = CLI.read_text(encoding="utf-8")
    assert "M1b 未通过/未验证平台默认 src" in text
    if not SWITCH_ALLOWED:
        assert light_cli.DEFAULT_RUN_BACKEND == "src"
        assert light_cli.DEFAULT_COMPILE_BACKEND == "src"


def test_default_run_targets_native_x_and_chinese_alias(tmp_path: Path, monkeypatch):
    _skip_unless_switched()
    src_file = _write_hello(tmp_path)
    calls = []
    monkeypatch.setattr(
        native_runner,
        "run_native_args",
        lambda args, capture=False: (calls.append((args.backend, args.file, capture)), 0)[1],
    )
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(sys, "argv", ["light", "run", str(src_file)])
    try:
        light_cli.main()
    except SystemExit as e:
        assert e.code in (None, 0)
    assert calls and calls[-1][0] == "llvm-typed"
    assert calls[-1][1] == str(src_file)
    assert calls[-1][2] is False

    # 中文别名「运行」与英文 run 等价（默认后端同样切换为 X）
    calls.clear()
    monkeypatch.setattr(sys, "argv", ["light", "运行", str(src_file)])
    try:
        light_cli.main()
    except SystemExit as e:
        assert e.code in (None, 0)
    assert calls and calls[-1][0] == "llvm-typed"


def test_default_compile_targets_native_y_and_chinese_alias(tmp_path: Path, monkeypatch):
    _skip_unless_switched()
    src_file = _write_hello(tmp_path)
    import src.llvm.compiler as llvm_compiler

    calls = []
    monkeypatch.setattr(llvm_compiler, "get_exe_extension", lambda: ".exe")
    monkeypatch.setattr(
        llvm_compiler,
        "compile_light_typed",
        lambda file_path, output, **kw: calls.append((file_path, output, kw)),
    )
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(sys, "argv", ["light", "compile", str(src_file)])
    try:
        light_cli.main()
    except SystemExit as e:
        assert e.code in (None, 0)
    assert len(calls) == 1
    assert str(calls[0][1]).endswith("hello.exe")
    assert not str(calls[0][1]).endswith(".py")

    calls.clear()
    monkeypatch.setattr(sys, "argv", ["light", "编译", str(src_file)])
    try:
        light_cli.main()
    except SystemExit as e:
        assert e.code in (None, 0)
    assert len(calls) == 1
    assert str(calls[0][1]).endswith("hello.exe")


def test_default_run_and_compile_shim_zero_hits_without_python(tmp_path: Path):
    _skip_unless_switched()
    work = tmp_path / "work"
    work.mkdir()
    _write_hello(work)
    shim = tmp_path / "shim"
    hits = tmp_path / "hits.log"
    _write_shims(shim, hits)

    env = os.environ.copy()
    env["PATH"] = str(shim)
    env["HOME"] = str(tmp_path)
    env["LIGHT_NO_PYTHON"] = "1"

    r = _run_cli(["run", "hello.light"], cwd=work, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "你好，世界"
    assert not hits.exists(), hits.read_text(encoding="utf-8")

    r2 = _run_cli(["compile", "hello.light"], cwd=work, env=env)
    assert r2.returncode == 0, r2.stderr
    exe = work / ("hello.exe" if os.name == "nt" else "hello")
    assert exe.is_file(), f"默认 compile 应产出原生可执行文件: {sorted(p.name for p in work.iterdir())}"
    assert not (work / "hello.py").exists(), "默认 compile 不应再生成 .py"
    assert not hits.exists(), hits.read_text(encoding="utf-8")

    r3 = subprocess.run([str(exe)], cwd=str(work), env=env, capture_output=True, text=True, timeout=60)
    assert r3.returncode == 0, r3.stderr
    assert r3.stdout.strip() == "你好，世界"
    assert not hits.exists(), hits.read_text(encoding="utf-8")


def test_explicit_src_old_contract_and_missing_python_error(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    _write_hello(work)

    r = _run_cli(["run", "--backend", "src", "hello.light"], cwd=work)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "你好，世界"

    out_py = tmp_path / "out.py"
    r2 = _run_cli(["compile", "hello.light", "--backend", "src", "-o", str(out_py)], cwd=work)
    assert r2.returncode == 0, r2.stderr
    assert out_py.is_file()

    env = os.environ.copy()
    env["LIGHT_NO_PYTHON"] = "1"
    r3 = _run_cli(["run", "--backend", "src", "hello.light"], cwd=work, env=env)
    assert r3.returncode == 1, (r3.returncode, r3.stdout, r3.stderr)
    assert "--backend src" in r3.stderr
    assert "需要 Python" in r3.stderr
    assert "缺依赖" in r3.stderr

    out_py2 = tmp_path / "should_not_exist.py"
    r4 = _run_cli(["compile", "--backend", "src", "hello.light", "-o", str(out_py2)], cwd=work, env=env)
    assert r4.returncode == 1, (r4.returncode, r4.stdout, r4.stderr)
    assert "--backend src" in r4.stderr
    assert "需要 Python" in r4.stderr
    assert not out_py2.exists()


def test_native_stdlib_dir_contract_priority_fallback_and_scope(tmp_path: Path):
    lib = tmp_path / "lib"
    work = tmp_path / "work"
    lib.mkdir()
    work.mkdir()
    (lib / "辅助.light").write_text(
        '导出 值\n段落 值():\n    返回 "来自显式目录"\n', encoding="utf-8"
    )
    (work / "辅助.light").write_text(
        '导出 值\n段落 值():\n    返回 "来自脚本目录"\n', encoding="utf-8"
    )
    (work / "main.light").write_text(
        "从 辅助 导入 值\n打印(值())\n", encoding="utf-8"
    )
    backend_args = [] if SWITCH_ALLOWED else ["--backend", "llvm-typed"]

    r = _run_cli(["run", "--stdlib-dir", str(lib), *backend_args, "main.light"], cwd=work)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "来自显式目录", r.stdout

    r2 = _run_cli(["run", "--stdlib-dir", str(tmp_path / "nope"), *backend_args, "main.light"], cwd=work)
    assert r2.returncode == 0, r2.stderr
    assert r2.stdout.strip() == "来自脚本目录", r2.stdout

    r3 = _run_cli(["check", "--stdlib-dir", str(lib), "main.light"], cwd=work)
    assert r3.returncode == 2, (r3.returncode, r3.stdout, r3.stderr)


def test_lightc_legacy_contract_frozen(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    _write_hello(work)

    r = subprocess.run(
        [sys.executable, str(LIGHTC), "--version"],
        cwd=str(work), capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, r.stderr

    r2 = subprocess.run(
        [sys.executable, str(LIGHTC), "hello.light"],
        cwd=str(work), capture_output=True, text=True, timeout=120,
    )
    assert r2.returncode == 0, r2.stderr
    assert (work / "hello.py").is_file(), "lightc 旧契约默认应编译为同名 .py"
    assert not (work / ("hello.exe" if os.name == "nt" else "hello")).exists()

    r3 = subprocess.run(
        [sys.executable, str(LIGHTC), "hello.light", "--run"],
        cwd=str(work), capture_output=True, text=True, timeout=120,
    )
    assert r3.returncode == 0, r3.stderr
    assert "你好，世界" in r3.stdout

    r4 = subprocess.run(
        [sys.executable, str(LIGHTC), "--stdlib-dir", str(work), "hello.light"],
        cwd=str(work), capture_output=True, text=True, timeout=60,
    )
    assert r4.returncode == 2, "lightc 帮助面冻结，不应引入 --stdlib-dir"


def test_help_docs_changelog_and_static_default_literal():
    adr = (REPO / "docs" / "独立化" / "ADR-2D-默认切换与CLI兼容.md").read_text(encoding="utf-8")
    for needle in (
        "per_platform_default_switch_allowed", "M1b", "--backend src",
        "需要 Python", "--stdlib-dir", "lightc", "Windows", "Linux", "未验证",
    ):
        assert needle in adr, f"ADR-2D 缺少 {needle}"

    mig = (REPO / "docs" / "迁移指南-默认后端切换.md").read_text(encoding="utf-8")
    for needle in ("--backend src", "--stdlib-dir", "lightc", "Windows", "Linux", "未验证", "llvm-typed"):
        assert needle in mig, f"迁移指南缺少 {needle}"

    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    for needle in ("ADR-2D", "T-1857", "默认后端切换", "--backend src"):
        assert needle in changelog, f"CHANGELOG 缺少 {needle}"

    # 0E 静态门禁字面量保留（阶段 0 契约除默认值语义外不新增红）
    cli_text = CLI.read_text(encoding="utf-8")
    assert cli_text.count("choices=['antlr', 'src', 'native', 'llvm-typed'], default='src'") >= 2

    r = _run_cli(["--help"])
    assert r.returncode == 0, r.stderr
    assert "原生编译执行" in r.stdout and "--backend src" in r.stdout

    rr = _run_cli(["run", "--help"])
    assert rr.returncode == 0, rr.stderr
    assert "--stdlib-dir" in rr.stdout and "显式指定光明 stdlib 目录" in rr.stdout
    assert "--backend src" in rr.stdout and "需要 Python" in rr.stdout
    assert "llvm-typed" in rr.stdout and "M1b" in rr.stdout

    rc = _run_cli(["compile", "--help"])
    assert rc.returncode == 0, rc.stderr
    assert "原生" in rc.stdout and "--backend src" in rc.stdout and "需要 Python" in rc.stdout
