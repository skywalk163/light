# -*- coding: utf-8 -*-
"""T-1852（ADR-1C）验收：安装/卸载脚本与 LIGHT_HOME。

覆盖：
  - 干净客户机（临时 HOME）从包目录安装 → 新开 sh 加载配置后 `light --version` 可运行；
  - 重复安装幂等（PATH 托管块唯一、文件哈希不变、清单不膨胀）；
  - 卸载后 `light` 不再可解析、安装文件清空，用户项目与 ~/.light/packages 包缓存保留；
  - --no-path 不改配置并打印手动配置说明；
  - --purge 显式删除包缓存；
  - LIGHT_HOME 环境变量覆盖默认安装目录；
  - 安装清单（行式键值）字段与 sha256 一致；
  - Windows PowerShell 脚本静态契约（本机无 pwsh/Windows 时实机执行显式 skip，不冒充通过）；
  - ADR-1C 文档覆盖用法与边界。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SH_INSTALL = REPO / "scripts" / "indep_install.sh"
SH_UNINSTALL = REPO / "scripts" / "indep_uninstall.sh"
PS_INSTALL = REPO / "scripts" / "indep_install.ps1"
PS_UNINSTALL = REPO / "scripts" / "indep_uninstall.ps1"
ADR_DOC = REPO / "docs" / "独立化" / "ADR-1C-安装卸载与LIGHT_HOME.md"
SCHEMA = "light.indep_install_manifest/v1"
MANIFEST_NAME = "install_manifest.txt"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _client_env(home: Path, **extra) -> dict:
    """模拟干净客户机：临时 HOME、最小 PATH（不含项目路径）。"""
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    env.update({k: str(v) for k, v in extra.items()})
    return env


def _make_package(root: Path) -> Path:
    pkg = root / "dist_pkg"
    (pkg / "bin").mkdir(parents=True)
    (pkg / "lib" / "nested").mkdir(parents=True)
    (pkg / "share").mkdir(parents=True)
    light = pkg / "bin" / "light"
    light.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then\n'
        '  echo "light 0.0.0-indep-test"\n'
        "  exit 0\n"
        "fi\n"
        'echo "fake light"\n',
        encoding="utf-8",
    )
    light.chmod(0o755)
    (pkg / "lib" / "hello.txt").write_text("hello indep\n", encoding="utf-8")
    (pkg / "lib" / "nested" / "data.bin").write_bytes(b"\x00\x01\x02indep")
    (pkg / "share" / "说明.txt").write_text("光明独立包\n", encoding="utf-8")
    return pkg


def _make_client(root: Path) -> Path:
    home = root / "client_home"
    home.mkdir(parents=True)
    # 用户项目：卸载绝不能删除
    project = home / "project"
    project.mkdir()
    (project / "main.light").write_text('打印("user project")\n', encoding="utf-8")
    # 包缓存：默认卸载必须保留（位于默认 LIGHT_HOME 下）
    cache = home / ".light" / "packages" / "示例包"
    cache.mkdir(parents=True)
    (cache / "pkg.toml").write_text("name = '示例包'\n", encoding="utf-8")
    return home


def _run(args, env, cwd=None):
    return subprocess.run(
        args, env=env, cwd=str(cwd) if cwd else None,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )


def _install(pkg: Path, home: Path, *opts, env_extra=None):
    env = _client_env(home, **(env_extra or {}))
    return _run(["/bin/sh", str(SH_INSTALL), "--package-dir", str(pkg), *opts], env)


def _uninstall(home: Path, *opts, env_extra=None):
    env = _client_env(home, **(env_extra or {}))
    return _run(["/bin/sh", str(SH_UNINSTALL), *opts], env)


def _parse_manifest(manifest: Path) -> dict:
    d = {"files": [], "dirs": []}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        if line.startswith("file="):
            rel, digest, size = line[len("file="):].split("|")
            d["files"].append({"path": rel, "sha256": digest, "size": int(size)})
        elif line.startswith("dir="):
            d["dirs"].append(line[len("dir="):])
        else:
            k, _, v = line.partition("=")
            d[k] = v
    return d


def test_安装_幂等_卸载_保留项目与缓存(tmp_path):
    pkg = _make_package(tmp_path)
    home = _make_client(tmp_path)
    light_home = home / ".light"
    rc = home / ".profile"

    # 安装前：light 不可解析
    r = _run(["/bin/sh", "-c", '. "$HOME/.profile" 2>/dev/null; command -v light'], _client_env(home))
    assert r.returncode != 0 and str(light_home / "bin") not in r.stdout

    # 1) 首次安装
    r = _install(pkg, home)
    assert r.returncode == 0, r.stderr
    assert "已安装到" in r.stdout

    # 文件落地且内容一致
    for rel in ("bin/light", "lib/hello.txt", "lib/nested/data.bin", "share/说明.txt"):
        assert (light_home / rel).is_file(), rel
        assert _sha256(light_home / rel) == _sha256(pkg / rel)
    assert os.access(light_home / "bin" / "light", os.X_OK)

    # 清单字段 + 哈希/大小和真实文件一致
    manifest = light_home / MANIFEST_NAME
    assert manifest.is_file()
    m = _parse_manifest(manifest)
    assert m["schema"] == SCHEMA
    assert m["light_home"] == str(light_home)
    assert m["path_applied"] == "true"
    assert m["rc_file"] == str(rc)
    assert m["rc_created"] == "true"
    paths = {f["path"]: f for f in m["files"]}
    assert set(paths) == {"bin/light", "lib/hello.txt", "lib/nested/data.bin", "share/说明.txt"}
    for rel, item in paths.items():
        assert item["sha256"] == _sha256(light_home / rel)
        assert item["size"] == (light_home / rel).stat().st_size

    # 新开 shell 加载 rc 后可运行 light --version
    rc_text_1 = rc.read_text(encoding="utf-8")
    assert rc_text_1.count("# >>> light >>>") == 1
    r = _run(
        ["/bin/sh", "-c", '. "$HOME/.profile"; command -v light; light --version'],
        _client_env(home),
    )
    assert r.returncode == 0, r.stderr
    assert str(light_home / "bin" / "light") in r.stdout
    assert "light 0.0.0-indep-test" in r.stdout

    # 2) 重复安装幂等：rc 不变（托管块唯一）、文件不重复、清单一致
    r = _install(pkg, home)
    assert r.returncode == 0, r.stderr
    rc_text_2 = rc.read_text(encoding="utf-8")
    assert rc_text_2 == rc_text_1
    assert rc_text_2.count("# >>> light >>>") == 1
    assert rc_text_2.count("# <<< light <<<") == 1
    m2 = _parse_manifest(manifest)
    assert len(m2["files"]) == len(m["files"]) == 4
    assert sorted(f["path"] for f in m2["files"]) == sorted(f["path"] for f in m["files"])
    for item in m2["files"]:
        assert item["sha256"] == _sha256(light_home / item["path"])

    # 3) 卸载：只删清单文件，清理 PATH 块
    r = _uninstall(home)
    assert r.returncode == 0, r.stderr
    assert "已移除 4 个清单文件" in r.stdout
    assert not (light_home / "bin" / "light").exists()
    assert not (light_home / "lib" / "hello.txt").exists()
    assert not (light_home / "share" / "说明.txt").exists()
    assert not manifest.exists()
    assert not (light_home / "bin").exists()
    assert not (light_home / "lib").exists()
    assert not (light_home / "share").exists()
    # PATH 托管块已移除，新 shell 中 light 不再可解析
    # 安装时新建的 rc 卸载后应为空文件 → 删除（或若仍存在，则不得残留任何 light 配置）
    assert not rc.exists()
    if rc.exists():
        text_after = rc.read_text(encoding="utf-8")
        assert "# >>> light >>>" not in text_after
        assert str(light_home / "bin") not in text_after
    r = _run(["/bin/sh", "-c", 'command -v light'], _client_env(home))
    assert r.returncode != 0

    # 用户项目与包缓存保留
    assert (home / "project" / "main.light").read_text(encoding="utf-8") == '打印("user project")\n'
    assert (light_home / "packages" / "示例包" / "pkg.toml").is_file()


def test_no_path_打印手动说明且不改配置(tmp_path):
    pkg = _make_package(tmp_path)
    home = _make_client(tmp_path)
    rc = home / ".profile"

    r = _install(pkg, home, "--no-path")
    assert r.returncode == 0, r.stderr
    assert not rc.exists(), "--no-path 不得创建/修改 shell 配置"
    assert "export LIGHT_HOME=" in r.stdout
    assert 'export PATH="$LIGHT_HOME/bin:$PATH"' in r.stdout
    m = _parse_manifest(home / ".light" / MANIFEST_NAME)
    assert m["path_applied"] == "false"
    assert m["rc_file"] == ""
    assert m["manual_hint"]

    # 未改 PATH：新 shell 中 light 不可解析（需要按说明手动加入 PATH）
    r2 = _run(["/bin/sh", "-c", "command -v light"], _client_env(home))
    assert r2.returncode != 0

    # --no-path 安装的卸载同样不碰配置，且正确清理文件
    r3 = _uninstall(home)
    assert r3.returncode == 0, r3.stderr
    assert not rc.exists()
    assert not (home / ".light" / "bin" / "light").exists()
    assert (home / ".light" / "packages" / "示例包" / "pkg.toml").is_file()
    assert (home / "project" / "main.light").is_file()


def test_卸载_purge_删除包缓存(tmp_path):
    pkg = _make_package(tmp_path)
    home = _make_client(tmp_path)
    r = _install(pkg, home)
    assert r.returncode == 0, r.stderr
    cache_dir = home / ".light" / "packages"
    assert cache_dir.is_dir()

    r = _uninstall(home, "--purge")
    assert r.returncode == 0, r.stderr
    assert "--purge" in r.stdout
    assert not cache_dir.exists()
    assert not (home / ".light").exists(), "安装目录清空且缓存被 purge 后应移除空目录"
    # 用户项目仍保留
    assert (home / "project" / "main.light").is_file()


def test_LIGHT_HOME_环境变量覆盖(tmp_path):
    pkg = _make_package(tmp_path)
    home = _make_client(tmp_path)
    custom = tmp_path / "custom_light_home"
    rc = home / ".profile"

    r = _install(pkg, home, "--shell-rc", str(rc), env_extra={"LIGHT_HOME": str(custom)})
    assert r.returncode == 0, r.stderr
    assert (custom / "bin" / "light").is_file()
    assert not (home / ".light" / "bin").exists(), "不得写默认 ~/.light"
    assert (custom / MANIFEST_NAME).is_file()
    m = _parse_manifest(custom / MANIFEST_NAME)
    assert m["light_home"] == str(custom)
    rc_text = rc.read_text(encoding="utf-8")
    assert f"export LIGHT_HOME='{custom}'" in rc_text
    assert "PATH=\"$LIGHT_HOME/bin:$PATH\"" in rc_text

    # 卸载也通过 LIGHT_HOME 环境变量定位
    r = _uninstall(home, env_extra={"LIGHT_HOME": str(custom)})
    assert r.returncode == 0, r.stderr
    assert not (custom / "bin" / "light").exists()
    assert not (custom / MANIFEST_NAME).exists()
    assert not rc.exists() or str(custom) not in rc.read_text(encoding="utf-8")


def test_已有配置文件安装后卸载恢复原内容(tmp_path):
    pkg = _make_package(tmp_path)
    home = _make_client(tmp_path)
    rc = home / ".profile"
    original = "export FOO=1\n"
    rc.write_text(original, encoding="utf-8")

    r = _install(pkg, home)
    assert r.returncode == 0, r.stderr
    assert original in rc.read_text(encoding="utf-8")
    assert "# >>> light >>>" in rc.read_text(encoding="utf-8")
    m = _parse_manifest(home / ".light" / MANIFEST_NAME)
    assert m["rc_created"] == "false"

    r = _uninstall(home)
    assert r.returncode == 0, r.stderr
    assert rc.is_file()
    assert rc.read_text(encoding="utf-8") == original


def test_卸载未安装不猜测不删除(tmp_path):
    home = _make_client(tmp_path)
    r = _uninstall(home)
    assert r.returncode == 2
    assert "找不到安装清单" in r.stderr
    # 包缓存与项目毫发无损
    assert (home / ".light" / "packages" / "示例包" / "pkg.toml").is_file()
    assert (home / "project" / "main.light").is_file()


def test_脚本不依赖解释器与包管理器():
    for script in (SH_INSTALL, SH_UNINSTALL, PS_INSTALL, PS_UNINSTALL):
        text = script.read_text(encoding="utf-8")
        assert not re.search(r"(?i)\b(python3?|pip3?)\b", text), f"{script.name} 出现解释器/包管理器依赖"
    for script in (SH_INSTALL, PS_INSTALL):
        text = script.read_text(encoding="utf-8").lower()
        assert "--no-path" in text or "-nopath" in text, script.name
    # 脚本带可执行位（sh 脚本）与 LF 行尾
    for script in (SH_INSTALL, SH_UNINSTALL):
        assert os.access(script, os.X_OK), f"{script.name} 缺少可执行位"
    for script in (SH_INSTALL, SH_UNINSTALL, PS_INSTALL, PS_UNINSTALL):
        assert b"\r\n" not in script.read_bytes(), f"{script.name} 含 CRLF"


def test_windows_ps1_静态契约():
    for script in (PS_INSTALL, PS_UNINSTALL):
        assert script.is_file()
        text = script.read_text(encoding="utf-8")
        assert "light.indep_install_manifest/v1" in text
        assert "install_manifest.txt" in text
        assert "USERPROFILE" in text
        assert "LIGHT_HOME" in text
        assert "ExecutionPolicy" in text or "PowerShell" in text
    inst = PS_INSTALL.read_text(encoding="utf-8")
    assert "bin\\light.exe" in inst and "bin\\light.cmd" in inst
    assert "SetEnvironmentVariable(\"Path\"" in inst
    assert "NoPath" in inst
    assert "Get-FileHash" in inst
    uninst = PS_UNINSTALL.read_text(encoding="utf-8")
    assert "Purge" in uninst and "packages" in uninst


def test_windows_ps1_实机执行或显式跳过(tmp_path):
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        pytest.skip("本机无 pwsh/PowerShell：Windows 脚本仅做静态契约校验，未实机验证（见 ADR-1C）")
    # 若环境有 pwsh：用临时目录走一遍安装→幂等→卸载（-RcFile 避免改真实注册表）
    pkg = tmp_path / "pkg"
    (pkg / "bin").mkdir(parents=True)
    (pkg / "bin" / "light.cmd").write_text("@echo off\r\necho light 0.0.0-indep-test\r\n", encoding="utf-8")
    (pkg / "lib").mkdir()
    (pkg / "lib" / "a.txt").write_text("a\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    rc = tmp_path / "profile.ps1"
    env = os.environ.copy()
    env.pop("LIGHT_HOME", None)
    r = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(PS_INSTALL), "-PackageDir", str(pkg), "-HomeDir", str(home), "-RcFile", str(rc)],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert (home / "bin" / "light.cmd").is_file()
    assert (home / MANIFEST_NAME).is_file()
    r = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(PS_INSTALL), "-PackageDir", str(pkg), "-HomeDir", str(home), "-RcFile", str(rc)],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert rc.read_text(encoding="utf-8-sig").count("# >>> light >>>") == 1
    r = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(PS_UNINSTALL), "-HomeDir", str(home)],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (home / "bin" / "light.cmd").exists()
    assert not (home / MANIFEST_NAME).exists()


def test_ADR_1C_文档覆盖用法边界与未验证项():
    assert ADR_DOC.is_file(), f"缺少 ADR 文档: {ADR_DOC}"
    doc = ADR_DOC.read_text(encoding="utf-8")
    for kw in (
        "ADR-1C", "LIGHT_HOME", "light.indep_install_manifest/v1",
        "indep_install.sh", "indep_uninstall.sh",
        "indep_install.ps1", "indep_uninstall.ps1",
        "--no-path", "--purge", "--shell-rc",
        "ExecutionPolicy", "未验证",
    ):
        assert kw in doc, f"ADR-1C 文档缺少关键内容: {kw}"
    # 明确三平台用法与边界
    assert "~/.profile" in doc or ".profile" in doc
    assert "管理员" in doc and "pip" in doc
