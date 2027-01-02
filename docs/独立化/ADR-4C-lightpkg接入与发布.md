# ADR-4C light pkg 接入纯光明包命令与发布（T-1877）

## 背景

阶段 4C 要求 `light pkg` 的 `search / info / install / update / publish / list` 接入纯光明包能力：
业务逻辑落在 `stdlib/包命令.light`，`cli/light.py` 只保留参数解析和输出薄入口；旧
`src/lightpkg.py` / `package_installer.py` 路径保留兼容开关，不删除旧函数。

本卡基线（`4274daa4`）已含 T-1867/T-1872，但 4A（T-1874）、4B1（T-1875）、4B2（T-1876）
尚在各自 `task/T-*` 分支 pending 未合入 main，因此 `stdlib/duanpub.light`、`包校验/包下载/包解包`、
`包版本/包依赖/包锁文件` 在当前分支不可直接导入。为满足“不绕过 4A/4B1/4B2 另写格式”，
`stdlib/包命令.light` 自包含实现同字段口径：

- 清单：`duanpub/1`（`format/name/version/description/author/category/entry/source/
  source_sha256/sha256/min_light_version/status/dependencies/files`，可带 `keywords/mirrors`）；
- 归档：`duanpub-archive/1`（`manifest + files[{path,content}]`，可选 `uncompressed_size/file_count`）；
- 哈希口径：`source_sha256 = SHA256(source 内容)`；`sha256`（以及 registry 条目
  `archive_sha256`）= 按 `manifest.files` 顺序拼接 `path + "\n" + SHA256(content) + "\n"` 后整体 SHA256；
- 安全校验：路径安全（拒绝绝对路径、`..`、反斜杠、盘符/冒号）、重复路径、隐藏外文件、
  压缩炸弹上限（64 文件 / 单文件 200000 / 总 500000 / 声明 1000000 / 64）、
  `source_sha256` 与内容 `sha256` 双重核对；安装到 `<LIGHT_HOME>/packages/<包名>`
  （未设 `LIGHT_HOME` 时 `~/.light/packages/<包名>`），先写 `.staging-<名>` 再原子替换。

4A/4B 合入 main 后可将本文件内部同名逻辑替换为直接导入 `duanpub`/`包校验`/`包解包`/
`包版本` 等模块；本卡不改 4A/4B 文件。

## 决策

1. **纯光明业务核心**：`stdlib/包命令.light` 导出 `执行命令行(参数列表)`，返回统一 map：
   `{"ok", "exit_code", "command", "output": [...], "data": {...}, "error"}`。
   覆盖子命令：
   - `search <关键词> [--registry 路径]`
   - `info <包名> [--registry 路径]`
   - `list [--installed|--available] [--registry 路径]`
   - `install <包名|归档路径|file://> [--registry 路径] [--sha256 哈希] [--sign-key 键] [--version 范围] [--root 根]`
   - `update [包名|--all] [--check] [--registry 路径]`
   - `publish <目录|归档> --registry <registry.json> [--sign-key 键] [--remote]`
   - `uninstall <包名>`（别名 `remove`）
   退出码约定：`0` 成功；`1` 操作/校验失败（未找到、哈希/签名失败、安装失败等）；
   `2` 用法/参数/非法包名；`3` 显式请求远端发布但远端未实现（本地发布已通过、远端待补）。

2. **CLI 薄入口**：`cli/light.py` 新增 `_pkg_light_argv()` / `_cmd_pkg_light()`：
   - 默认把 `pkg search/info/list/install/update/publish/uninstall/remove` 转发给纯光明
     `stdlib/包命令.light`，通过 `_run_src` 在临时驱动文件（非 stdlib 目录，避免误内联）
     中调用 `执行命令行(参数列表())` 并解析其 JSON map；
   - `--json` 输出完整 map，文本模式成功写 stdout、失败写 stderr 并使用对应退出码；
   - 新路径不导入 `src.lightpkg` / `src.package_installer`。

3. **兼容开关**：旧路径保留不删。`--legacy`、`LIGHT_PKG_BACKEND=legacy|python|lightpkg`
   或 `LIGHT_PKG_LEGACY=1` 时：
   - `search/info/list/update/publish` 回到旧 `cmd_pkg_search/info/list/update/publish`；
   - `install` 回到 `src/lightpkg.cmd_install`；
   - `uninstall/remove` 回到 `src/lightpkg.cmd_remove`。
   `src/lightpkg.py` 增加 `legacy_backend_enabled(args=None)` 作为统一开关判定，
   旧函数与 `main()` 均原样保留。

4. **发布与签名**：
   - 本地发布：读取目录（要求 `main.light`，可选 `duanpub.json`/`duanpub-manifest.json`
     提供元数据）或已校验归档，写入 `<registry 同目录>/packages/<名>-<版本>.pkg`，并更新
     本地 registry schema 2（保留既有 `packages` 条目，字段含 `archive`/`archive_sha256`/
     `source_sha256`/`sha256`/`version`/`status=available` 等）。
   - 本地签名：提供 `--sign-key` 或 `LIGHT_PKG_SIGN_KEY` 时生成
     `HMAC-SHA256(key, archive_text)` 写入 registry 条目 `signature/signature_alg`；
     安装时如条目带 `signature`，必须提供验签密钥且常量时间语义等价比较通过，否则拒绝。
   - 远端发布：本卡不实现真实远端/远端签名服务，`publish` 输出与 map 明确标记
     `local_publish=ok`、`remote_publish=pending`、`remote_verified=false`；若显式
     `--remote` 或 registry 为远端 URL，返回退出码 `3` 并保留“本地发布通过、远端待补（未验证）”。

5. **离线 registry 安装闭环**：
   发布产物与 registry.json 可离线携带；`install <包名> --registry <本地路径或 file://>` 按
   条目解析 `archive` 相对路径读取归档（不触网），校验签名/归档哈希后安装；
   `light run --backend src <安装目录>/main.light` 可直接运行；`update` 经 `compare-semver`
   （本模块最小实现）比较安装清单版本与 registry 版本；`uninstall` 删除安装目录并可选列出。

## 验证与边界

- 契约测试：`tests/test_light_indep_4c.py`（verify：`python -m pytest -q tests/test_light_indep_4c.py`），
  覆盖 map 契约、离线 registry 发布→安装→运行→更新→卸载、错签名/哈希不匹配/篡改归档/
  路径穿越/非法包名/远端待补，以及独立路径静态边界与 legacy 开关。
- 兼容回归：`tests/unit/test_R137_install_publish.py::test_05_pkg_search_命中`（默认新路径命中
  `模板`）与 `tests/test_package_publish_e2e.py`（旧 `cmd_pkg_publish` 接线未被破坏）已跑通。
- 未验证/边界（如实记录，不冒充闭环）：
  - 远端下载与远端发布、远端 registry 签名验证：**未实现/未验证**（离线环境，无真实远端，
    已用 `remote_publish=pending`/退出码 `3` 明确暴露）。
  - HTTPS/真实网络安装：依赖 3C2/T-1867 网络链路，本卡只做本地路径与 `file://` 离线场景，
    远端 HTTP(S) 分支返回明确错误，不宣称通过。
  - 4A/4B 模块合入 main 后需复核本文件自包含实现与合入模块逐字段一致性（本卡已按同格式
    实现并保留待对接说明，不修改 4A/4B 文件）。
  - 原生编译腿（无 Python 实机）未验证；本卡测试均在 `python3 cli/light.py` 宿主下完成。
