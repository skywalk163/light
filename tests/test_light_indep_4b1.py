#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADR-4B1（T-1875）测试：下载/校验/安全解包/离线缓存/安全负例与安装卸载闭环。"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

MAIN_SOURCE = '段落 主:\n  打印("hello-pkg")\n'


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(file_paths: list[str], contents: dict[str, str]) -> str:
    acc = ""
    for p in file_paths:
        acc += p + "\n" + sha256_text(contents[p]) + "\n"
    return sha256_text(acc)


def build_package(name: str = "演示包", main: str = MAIN_SOURCE,
                  extra_files: list[dict[str, str]] | None = None,
                  manifest_overrides: dict | None = None,
                  archive_overrides: dict | None = None) -> dict:
    files = [{"path": "main.light", "content": main}]
    files.extend(extra_files or [])
    paths = [f["path"] for f in files]
    contents = {f["path"]: f["content"] for f in files}
    manifest = {
        "format": "duanpub/1",
        "name": name,
        "version": "0.1.0",
        "description": "T-1875 测试包",
        "author": "light",
        "category": "test",
        "entry": "main.light",
        "source": "main.light",
        "source_sha256": sha256_text(main),
        "sha256": content_hash(paths, contents),
        "min_light_version": "0.4.4",
        "status": "available",
        "dependencies": [],
        "files": paths,
        "mirrors": [],
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    archive = {"format": "duanpub-archive/1", "manifest": manifest, "files": files}
    if archive_overrides:
        archive.update(archive_overrides)
    text = json.dumps(archive, ensure_ascii=False)
    return {"archive": archive, "text": text, "sha256": sha256_text(text)}


def run_probe(tmp_path: Path, code: str, home: Path, extra_env: dict | None = None,
              timeout: int = 120) -> subprocess.CompletedProcess:
    prog = tmp_path / "probe_4b1.light"
    prog.write_text(code, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env["LIGHT_HOME"] = str(home)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "cli/light.py", "run", "--backend", "src", str(prog)],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=timeout,
    )


def run_package_entry(entry: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "cli/light.py", "run", "--backend", "src", str(entry)],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )


def batch_install_cases(tmp_path: Path, home: Path, cases: list[tuple[Path, str]]) -> list[dict]:
    """一次光明进程内批量跑 安装包文件，返回每条结果（减少子进程启动开销）。"""
    items = ",".join(
        '{"file": %s, "sha": %s}' % (json.dumps(str(f), ensure_ascii=False), json.dumps(sha))
        for f, sha in cases
    )
    code = f'''从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 用例 为 [{items}]
  设 i 为 0
  当 i < 长(用例):
    设 项 为 用例[i]
    设 安装 为 安装包文件(项["file"], 项["sha"])
    打印(JSON.序列化JSON({{"idx": i, "ok": 安装["ok"], "installed": 安装["installed"],
      "wrote": 安装["wrote"], "errors": 安装["errors"], "dir": 安装["install_dir"]}}))
    设 i 为 i 加上 1
'''
    p = run_probe(tmp_path, code, home)
    assert p.returncode == 0, p.stderr
    return [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip()]


def test_local_package_flow_install_run_uninstall_and_cache(tmp_path):
    home = tmp_path / "home"
    pkg = build_package("演示包")
    pkg_file = tmp_path / "demo.pkg"
    pkg_file.write_text(pkg["text"], encoding="utf-8")

    # 1) 本地包 -> 期望哈希校验 -> 写入 LIGHT_HOME 缓存 -> 解包安装
    install_code = f'''从 包下载 导入 下载或取缓存 命中缓存 离线缓存路径
从 包校验 导入 校验包文件 默认安装根目录 默认缓存目录 检查相对路径
从 包解包 导入 安装包文件 入口路径 已安装清单 列出已安装 安装目录存在
导入 JSON。

段落 主:
  设 路径 为 默认安装根目录()
  设 缓存 为 下载或取缓存("{pkg_file}", "{pkg['sha256']}")
  打印(JSON.序列化JSON({{"step": "cache", "ok": 缓存["ok"], "hit": 缓存["hit"],
    "sha": 缓存["sha256"], "path": 缓存["cache_path"],
    "root": 路径, "cache_dir": 默认缓存目录()}}))
  设 安装 为 安装包文件(缓存["cache_path"], "{pkg['sha256']}")
  打印(JSON.序列化JSON({{"step": "install", "ok": 安装["ok"],
    "installed": 安装["installed"], "wrote": 安装["wrote"],
    "entry": 安装["entry_path"], "files": 安装["files"],
    "errors": 安装["errors"]}}))
  打印("ENTRY=" + 入口路径("演示包"))
  打印("LIST=" + 加入(列出已安装(), ","))
  打印("MANIFEST=" + 已安装清单("演示包")["version"])
  打印("DIR_EXISTS=" + 转字符串(安装目录存在("演示包")))
'''
    # 预先补充 加入 的本地辅助函数（避免依赖未导出列表工具）
    install_code = install_code.replace(
        "段落 主:",
        '''段落 加入(列表, 分隔):
  设 结果 为 ""
  设 i 为 0
  当 i < 长(列表):
    如果 i > 0:
      设 结果 为 结果 + 分隔
    设 结果 为 结果 + 列表[i]
    设 i 为 i + 1
  返回 结果

段落 主:''')
    p = run_probe(tmp_path, install_code, home)
    assert p.returncode == 0, p.stderr
    lines = p.stdout.splitlines()
    data0 = json.loads(lines[0])
    assert data0["ok"] is True and data0["hit"] is False
    assert data0["root"] == str(home / "packages")
    assert data0["cache_dir"] == str(home / "cache")
    cache_file = Path(data0["path"])
    assert cache_file.is_file()
    assert cache_file.parent == home / "cache"
    assert cache_file.name == pkg["sha256"] + ".pkg"
    assert cache_file.read_text(encoding="utf-8") == pkg["text"]

    data1 = json.loads(lines[1])
    assert data1["ok"] is True and data1["installed"] is True and data1["wrote"] is True
    assert data1["errors"] == [] and data1["files"] == 1
    install_dir = home / "packages" / "演示包"
    entry = Path(data1["entry"])
    assert entry == install_dir / "main.light"
    assert entry.read_text(encoding="utf-8") == MAIN_SOURCE
    assert (install_dir / "duanpub-manifest.json").is_file()
    assert "ENTRY=" + str(entry) in lines
    assert "LIST=演示包" in lines
    assert "MANIFEST=0.1.0" in lines
    assert "DIR_EXISTS=真" in lines
    # 安装目录不污染源码树
    assert not (REPO / "演示包").exists()
    assert not (REPO / "duanpub-manifest.json").exists()

    # 2) 运行安装后的包入口（CLI 子命令待 4C，此处用现有 light 运行入口执行已安装源码）
    r = run_package_entry(entry)
    assert r.returncode == 0, r.stderr
    assert "hello-pkg" in r.stdout

    # 3) 离线缓存：源包已删除且来源不存在，仍按期望哈希命中缓存
    pkg_file.unlink()
    offline_code = f'''从 包下载 导入 下载或取缓存 命中缓存
导入 JSON。
段落 主:
  设 命中 为 命中缓存("{pkg['sha256']}")
  打印(JSON.序列化JSON({{"hit": 命中["hit"], "ok": 命中["ok"],
    "sha": 命中["sha256"], "path": 命中["cache_path"]}}))
  设 离线 为 下载或取缓存("{tmp_path}/不存在.pkg", "{pkg['sha256']}")
  打印(JSON.序列化JSON({{"ok": 离线["ok"], "hit": 离线["hit"],
    "path": 离线["cache_path"], "sha": 离线["sha256"]}}))
'''
    p = run_probe(tmp_path, offline_code, home)
    assert p.returncode == 0, p.stderr
    off_lines = p.stdout.splitlines()
    hit = json.loads(off_lines[0])
    assert hit["ok"] is True and hit["hit"] is True
    assert hit["path"] == str(cache_file)
    offline = json.loads(off_lines[-1])
    assert offline["ok"] is True and offline["hit"] is True
    assert offline["sha"] == pkg["sha256"]

    # 4) 卸载：删除安装目录并确认列表为空
    uninstall_code = '''从 包解包 导入 卸载包 列出已安装 安装目录存在 入口路径
导入 JSON。
段落 主:
  设 卸载 为 卸载包("演示包")
  打印(JSON.序列化JSON({"ok": 卸载["ok"], "removed": 卸载["removed"],
    "dir": 卸载["install_dir"]}))
  打印("EXISTS=" + 转字符串(安装目录存在("演示包")))
  打印("COUNT=" + 转字符串(长(列出已安装())))
  打印("ENTRY=" + 入口路径("演示包"))
'''
    p = run_probe(tmp_path, uninstall_code, home)
    assert p.returncode == 0, p.stderr
    un = json.loads(p.stdout.splitlines()[0])
    assert un["ok"] is True and un["removed"] is True
    assert not install_dir.exists()
    assert "EXISTS=假" in p.stdout
    assert "COUNT=0" in p.stdout
    assert "ENTRY=" in p.stdout
    # 卸载不存在包：幂等成功且 removed=false
    p2 = run_probe(tmp_path, '''从 包解包 导入 卸载包
导入 JSON。
段落 主:
  设 卸载 为 卸载包("演示包")
  打印(JSON.序列化JSON({"ok": 卸载["ok"], "removed": 卸载["removed"]}))
''', home)
    assert p2.returncode == 0, p2.stderr
    assert json.loads(p2.stdout.strip()) == {"ok": True, "removed": False}


def test_http_download_and_offline_cache_roundtrip(tmp_path):
    home = tmp_path / "home"
    pkg = build_package("网络包")
    holder = {"pkg": pkg}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/net.pkg":
                body = holder["pkg"]["text"].encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        code = f'''从 包下载 导入 下载或取缓存
从 包解包 导入 安装包文件 卸载包
导入 JSON。
段落 主:
  设 取 为 下载或取缓存("http://127.0.0.1:{port}/net.pkg", "{pkg['sha256']}")
  打印(JSON.序列化JSON({{"ok": 取["ok"], "hit": 取["hit"], "sha": 取["sha256"],
    "path": 取["cache_path"], "errors": 取["errors"]}}))
  设 安装 为 安装包文件(取["cache_path"], "{pkg['sha256']}")
  打印(JSON.序列化JSON({{"ok": 安装["ok"], "name": 安装["name"]}}))
  设 卸载 为 卸载包("网络包")
  打印(JSON.序列化JSON({{"removed": 卸载["removed"]}}))
'''
        p = run_probe(tmp_path, code, home)
        assert p.returncode == 0, p.stderr
        lines = p.stdout.splitlines()
        get = json.loads(lines[0])
        assert get["ok"] is True and get["hit"] is False
        assert get["sha"] == pkg["sha256"]
        assert Path(get["path"]).is_file()
        assert json.loads(lines[1])["ok"] is True
        assert json.loads(lines[2])["removed"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_security_path_traversal_absolute_and_backslash(tmp_path):
    home = tmp_path / "home"
    outside_sentinel = tmp_path / "sentinel.txt"
    outside_sentinel.write_text("keep", encoding="utf-8")
    cases = []
    bad_paths = ("../escape.light", "/tmp/light_abs_escape.light", "a/../../escape.light",
                 "..\\escape.light", "sub//evil.light")
    for idx, bad_path in enumerate(bad_paths):
        pkg = build_package(extra_files=[{"path": bad_path, "content": "坏"}])
        pkg_file = tmp_path / f"bad_{idx}.pkg"
        pkg_file.write_text(pkg["text"], encoding="utf-8")
        cases.append((pkg_file, pkg["sha256"]))
    results = batch_install_cases(tmp_path, home, cases)
    assert len(results) == len(bad_paths)
    for res in results:
        assert res["ok"] is False and res["installed"] is False and res["wrote"] is False
        assert res["errors"], res
    assert not (home / "packages" / "演示包").exists()
    assert not (home / "packages" / "escape.light").exists()
    assert not (tmp_path / "escape.light").exists()
    assert not Path("/tmp/light_abs_escape.light").exists()
    assert not (home / "packages" / "a").exists()
    assert not (home / "packages" / ".staging-演示包").exists()
    # 卸载路径穿越拒绝且不删除外部文件
    code = '''从 包解包 导入 卸载包
导入 JSON。
段落 主:
  设 卸载 为 卸载包("../sentinel")
  打印(JSON.序列化JSON({"ok": 卸载["ok"], "removed": 卸载["removed"],
    "errors": 卸载["errors"]}))
'''
    p = run_probe(tmp_path, code, home)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout.strip())
    assert res["ok"] is False and res["removed"] is False
    assert outside_sentinel.read_text(encoding="utf-8") == "keep"
    assert not (home / "packages").exists()


def test_security_hash_mismatch_invalid_manifest_hidden_duplicate(tmp_path):
    home = tmp_path / "home"
    valid = build_package("校验包")
    # 1) 哈希不匹配：期望哈希错误，不落盘/不建缓存
    wrong_sha = "0" * 64
    pkg_file = tmp_path / "valid.pkg"
    pkg_file.write_text(valid["text"], encoding="utf-8")
    code = f'''从 包下载 导入 下载或取缓存 命中缓存
从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 写缓存 为 下载或取缓存("{pkg_file}", "{wrong_sha}")
  打印(JSON.序列化JSON({{"step": "cache", "ok": 写缓存["ok"], "hit": 写缓存["hit"],
    "errors": 写缓存["errors"]}}))
  设 安装 为 安装包文件("{pkg_file}", "{wrong_sha}")
  打印(JSON.序列化JSON({{"step": "install", "ok": 安装["ok"],
    "installed": 安装["installed"], "errors": 安装["errors"]}}))
'''
    p = run_probe(tmp_path, code, home)
    assert p.returncode == 0, p.stderr
    lines = p.stdout.splitlines()
    cache = json.loads(lines[0])
    assert cache["ok"] is False and cache["errors"], "哈希不匹配应失败"
    assert not (home / "packages" / "校验包").exists()
    assert not list((home / "cache").glob("*.pkg")) if (home / "cache").exists() else True
    inst = json.loads(lines[1])
    assert inst["ok"] is False and inst["installed"] is False
    assert any("哈希不匹配" in e for e in inst["errors"])
    assert not (home / "packages" / "校验包").exists()

    # 2) 非法清单：缺字段 / 非法格式 / 入口不在 files / 状态非法
    bad_manifests = [
        {"format": "duanpub/99"},
        {"format": "duanpub/1", "name": "../evil"},
        {"format": "duanpub/1", "files": []},
    ]
    for idx, override in enumerate(bad_manifests):
        # 先构造基础归档再覆盖 manifest 字段，确保归档自身可解析
        base = build_package("坏清单包")
        base["archive"]["manifest"].update(override)
        if override.get("format") == "duanpub/99":
            base["archive"]["manifest"]["files"] = ["main.light"]
        bad_text = json.dumps(base["archive"], ensure_ascii=False)
        bad_sha = sha256_text(bad_text)
        bad_file = tmp_path / f"bad_manifest_{idx}.pkg"
        bad_file.write_text(bad_text, encoding="utf-8")
        code = f'''从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 安装 为 安装包文件("{bad_file}", "{bad_sha}")
  打印(JSON.序列化JSON({{"ok": 安装["ok"], "installed": 安装["installed"],
    "errors": 安装["errors"]}}))
'''
        p = run_probe(tmp_path, code, home)
        assert p.returncode == 0, p.stderr
        res = json.loads(p.stdout.strip())
        assert res["ok"] is False and res["installed"] is False and res["errors"], idx
        assert not (home / "packages" / "坏清单包").exists()
        assert not (home / "packages" / "evil").exists()

    # 3) 归档包含未登记文件 / 重复路径 / 入口不在归档
    base = build_package("隐藏包")
    base["archive"]["files"].append({"path": "隐藏.light", "content": "隐藏"})
    hidden_text = json.dumps(base["archive"], ensure_ascii=False)
    hidden_file = tmp_path / "hidden.pkg"
    hidden_file.write_text(hidden_text, encoding="utf-8")
    p = run_probe(tmp_path, f'''从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 安装 为 安装包文件("{hidden_file}", "{sha256_text(hidden_text)}")
  打印(JSON.序列化JSON({{"ok": 安装["ok"], "errors": 安装["errors"]}}))
''', home)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout.strip())
    assert res["ok"] is False
    assert any("未登记文件" in e for e in res["errors"])
    assert not (home / "packages" / "隐藏包").exists()

    base = build_package("重复包", extra_files=[{"path": "main.light", "content": "重复"}])
    dup_text = json.dumps(base["archive"], ensure_ascii=False)
    dup_file = tmp_path / "dup.pkg"
    dup_file.write_text(dup_text, encoding="utf-8")
    p = run_probe(tmp_path, f'''从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 安装 为 安装包文件("{dup_file}", "{sha256_text(dup_text)}")
  打印(JSON.序列化JSON({{"ok": 安装["ok"], "errors": 安装["errors"]}}))
''', home)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout.strip())
    assert res["ok"] is False and any("重复" in e for e in res["errors"])


def test_security_compression_bomb_and_tamper(tmp_path):
    home = tmp_path / "home"
    # 1) 声明解压大小/文件数压缩炸弹
    for field, value in (("uncompressed_size", 999999999), ("file_count", 9999)):
        pkg = build_package("炸弹包" + field)
        pkg["archive"][field] = value
        text = json.dumps(pkg["archive"], ensure_ascii=False)
        f = tmp_path / f"bomb_{field}.pkg"
        f.write_text(text, encoding="utf-8")
        p = run_probe(tmp_path, f'''从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 安装 为 安装包文件("{f}", "{sha256_text(text)}")
  打印(JSON.序列化JSON({{"ok": 安装["ok"], "errors": 安装["errors"]}}))
''', home)
        assert p.returncode == 0, p.stderr
        res = json.loads(p.stdout.strip())
        assert res["ok"] is False
        assert any("压缩炸弹" in e for e in res["errors"]), res["errors"]
        assert not (home / "packages" / pkg["archive"]["manifest"]["name"]).exists()
        assert not list(home.rglob("*.light")) if home.exists() else True

    # 2) 实际单文件超限（200001 字符 > 200000）
    big = build_package("超限包", extra_files=[{"path": "big.txt", "content": "A" * 200001}])
    f = tmp_path / "big.pkg"
    f.write_text(big["text"], encoding="utf-8")
    p = run_probe(tmp_path, f'''从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 安装 为 安装包文件("{f}", "{big['sha256']}")
  打印(JSON.序列化JSON({{"ok": 安装["ok"], "errors": 安装["errors"]}}))
''', home)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout.strip())
    assert res["ok"] is False and any("压缩炸弹" in e for e in res["errors"])
    assert not (home / "packages" / "超限包").exists()

    # 3) 篡改包：内容和文件哈希同步改但归档内部哈希未更新 -> 拒绝
    tampered = build_package("篡改包")
    tampered["archive"]["files"][0]["content"] = MAIN_SOURCE.replace("hello-pkg", "pwned")
    tampered_text = json.dumps(tampered["archive"], ensure_ascii=False)
    tampered_sha = sha256_text(tampered_text)
    tf = tmp_path / "tampered.pkg"
    tf.write_text(tampered_text, encoding="utf-8")
    p = run_probe(tmp_path, f'''从 包下载 导入 下载或取缓存
从 包解包 导入 安装包文件
导入 JSON。
段落 主:
  设 取 为 下载或取缓存("{tf}", "{tampered_sha}")
  打印(JSON.序列化JSON({{"step": "cache", "ok": 取["ok"], "errors": 取["errors"]}}))
  设 安装 为 安装包文件("{tf}", "{tampered_sha}")
  打印(JSON.序列化JSON({{"step": "install", "ok": 安装["ok"],
    "installed": 安装["installed"], "errors": 安装["errors"]}}))
''', home)
    assert p.returncode == 0, p.stderr
    lines = p.stdout.splitlines()
    cache = json.loads(lines[0])
    assert cache["ok"] is False and any("哈希不匹配" in e for e in cache["errors"])
    inst = json.loads(lines[1])
    assert inst["ok"] is False and inst["installed"] is False
    assert any("哈希不匹配" in e for e in inst["errors"])
    assert not (home / "packages" / "篡改包").exists()
    assert not list(home.rglob("*.light")) if home.exists() else True

    # 4) 缓存被篡改：命中失败，不把坏缓存当可用
    good = build_package("缓存包")
    good_file = tmp_path / "good.pkg"
    good_file.write_text(good["text"], encoding="utf-8")
    p = run_probe(tmp_path, f'''从 包下载 导入 下载或取缓存
导入 JSON。
段落 主:
  设 取 为 下载或取缓存("{good_file}", "{good['sha256']}")
  打印(JSON.序列化JSON({{"ok": 取["ok"], "hit": 取["hit"], "path": 取["cache_path"]}}))
''', home)
    assert p.returncode == 0, p.stderr
    first = json.loads(p.stdout.strip())
    assert first["ok"] is True
    cache_path = Path(first["path"])
    cache_path.write_text("被篡改的内容", encoding="utf-8")
    p = run_probe(tmp_path, f'''从 包下载 导入 命中缓存 下载或取缓存
导入 JSON。
段落 主:
  设 命中 为 命中缓存("{good['sha256']}")
  打印(JSON.序列化JSON({{"step": "hit", "ok": 命中["ok"], "hit": 命中["hit"],
    "errors": 命中["errors"]}}))
  设 重取 为 下载或取缓存("{good_file}", "{good['sha256']}")
  打印(JSON.序列化JSON({{"step": "redownload", "ok": 重取["ok"], "hit": 重取["hit"],
    "sha": 重取["sha256"]}}))
''', home)
    assert p.returncode == 0, p.stderr
    lines = p.stdout.splitlines()
    hit = json.loads(lines[0])
    assert hit["ok"] is False and hit["hit"] is False
    again = json.loads(lines[1])
    assert again["ok"] is True and again["hit"] is False
    assert cache_path.read_text(encoding="utf-8") == good["text"]


def test_library_boundaries_and_source_hygiene(tmp_path):
    home = tmp_path / "home"
    # 环境变量 LIGHT_HOME 覆盖默认安装/缓存根目录
    p = run_probe(tmp_path, '''从 包校验 导入 光明根目录 默认安装根目录 默认缓存目录
段落 主:
  打印(光明根目录())
  打印(默认安装根目录())
  打印(默认缓存目录())
''', home)
    assert p.returncode == 0, p.stderr
    out = p.stdout.splitlines()
    assert out == [str(home), str(home / "packages"), str(home / "cache")]

    # 纯光明模块边界：无 Python import/open/pip/subprocess 等
    for name in ("包下载.light", "包校验.light", "包解包.light"):
        text = (REPO / "stdlib" / name).read_text(encoding="utf-8")
        assert "纯光明实现" in text.splitlines()[0], name
        code = "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
        for bad in ("import json", "import sys", "import os", "open(", "subprocess",
                    "pip ", "pypi", "导入 json", "导入 os"):
            assert bad not in code, f"{name}: {bad}"
        assert "\r\n" not in text, f"{name}: CRLF"
    adr = (REPO / "docs/独立化/ADR-4B1-下载校验解包.md").read_text(encoding="utf-8")
    assert "未验证" in adr and "T-1867" in adr
    # 源码树未被测试写入包文件/临时目录
    assert not list(REPO.glob("*.pkg"))
    assert not (REPO / "packages").exists()
