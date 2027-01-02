# light pkg 迁移指南（独立纯光明包命令，4C）

本指南说明如何从旧的 Python 包管理路径（`src/lightpkg.py` / `src/package_installer.py`）
迁移到默认的纯光明独立包命令（`stdlib/包命令.light` + `cli/light.py` 薄入口）。

## 1. 默认行为变化

| 子命令 | 旧路径（legacy） | 新默认路径（纯光明） |
| --- | --- | --- |
| `light pkg search <关键词>` | `stdlib/lightpub` 静态索引 | 读取 `--registry` / 默认 `registry/registry.json` 本地索引，按名称/描述/关键字子串搜索 |
| `light pkg info <包名>` | 静态索引详情 | 本地 registry 条目详情 |
| `light pkg list` | 静态索引分类列表 | 已安装包列表；`--available` 列出 registry 可用包 |
| `light pkg install <来源>` | `src/lightpkg.py cmd_install` | 纯光明安装：包名（走 registry）、本地 `.pkg` 归档、`file://` |
| `light pkg update [包名]` | `package_installer.run_update` | 对比安装清单版本与 registry 版本并升级 |
| `light pkg publish <目录\|归档>` | `package_installer.run_publish` | 本地发布到 registry（写 `.pkg` + schema2 条目 + 可选 HMAC-SHA256 签名）；远端标待补 |
| `light pkg uninstall <包名>`（`remove` 别名） | `light remove` / 旧卸载 | 删除 `<LIGHT_HOME>/packages/<包名>` |

默认新路径不导入 `src/lightpkg.py` / `src/package_installer.py`；旧函数全部保留。

## 2. 常用命令

```bash
# 搜索 / 查看 / 列出可用包（本地离线 registry）
light pkg search 模板 --registry registry/registry.json
light pkg info 模板 --registry registry/registry.json
light pkg list --available --registry registry/registry.json

# 本地发布目录（需含 main.light；可选 duanpub.json 提供元数据）
light pkg publish ./my_pkg --registry /tmp/registry/registry.json \
  --name 示例包 --version 0.1.0 --sign-key my-secret

# 安装（本地或 file:// 离线 registry）、查看已安装、运行入口
light pkg install 示例包 --registry /tmp/registry/registry.json --sign-key my-secret
light pkg list
light run --backend src ~/.light/packages/示例包/main.light

# 更新（检查 / 实际升级）
light pkg update 示例包 --check --registry /tmp/registry/registry.json
light pkg update 示例包 --registry /tmp/registry/registry.json --sign-key my-secret

# 直接安装本地归档（带期望哈希）
light pkg install /tmp/registry/packages/示例包-0.1.0.pkg --sha256 <64位哈希>

# 卸载
light pkg uninstall 示例包
```

### 隔离安装目录

默认安装到 `$LIGHT_HOME/packages/<包名>`（未设 `LIGHT_HOME` 时 `~/.light/packages/<包名>`）。
也可用 `--root <目录>` 显式指定 packages 根目录。发布归档写到 registry.json 同目录的
`packages/<包名>-<版本>.pkg`。

## 3. JSON 输出约定

所有独立包命令支持 `--json`，输出单个 JSON map：

```json
{
  "ok": true,
  "exit_code": 0,
  "command": "install",
  "output": ["..."],
  "data": {"name": "...", "version": "...", "install_dir": "...", "signature_verified": true},
  "error": ""
}
```

退出码：`0` 成功；`1` 操作/校验失败；`2` 用法/参数/非法包名；`3` 显式请求远端发布但远端待补。

## 4. 发布与远端边界

- 本地发布已闭环：写归档 + 更新本地 registry + 可选 HMAC-SHA256 签名；安装时条目带签名则必须
  用 `--sign-key` 或 `LIGHT_PKG_SIGN_KEY` 验签通过。
- 远端发布/远端 registry 签名服务**尚未实现**：`publish` 结果固定标注
  `local_publish: "ok"`, `remote_publish: "pending"`, `remote_verified: false`；
  显式 `--remote` 或远端 registry URL 返回退出码 `3` 并提示“远端发布待补（未验证）”。
- HTTP(S) 远端下载未在本卡离线环境中验证；请使用本地路径或 `file://` 离线 registry。

## 5. 兼容回退（legacy）

需要回到旧 Python 实现时使用以下任一开关：

```bash
light pkg search 模板 --legacy
LIGHT_PKG_BACKEND=legacy light pkg search 模板
LIGHT_PKG_LEGACY=1 light pkg update --all
```

- `--legacy` / `LIGHT_PKG_BACKEND=legacy|python|lightpkg` / `LIGHT_PKG_LEGACY=1`
- `search/info/list/update/publish` 回到旧 `cmd_pkg_*` 实现；
- `install` 回到 `src/lightpkg.py cmd_install`；`uninstall/remove` 回到 `cmd_remove`。

## 6. 格式与安全口径

纯光明实现与 4A/4B 保持同一口径（4A/4B 模块合入 main 后可切换为直接导入其实现）：

- 清单 `duanpub/1`；归档 `duanpub-archive/1`；
- `source_sha256 = SHA256(source 内容)`；
- 内容 `sha256 = SHA256(按 files 顺序拼接 "path\n<content_sha256>\n")`；
- 拒绝非法包名/版本、路径穿越（`..`/绝对路径/反斜杠/冒号）、重复路径、清单外文件与
  压缩炸弹上限；安装先写 `.staging-<包名>` 再原子替换目标目录，失败清理 staging。

## 7. 已知未验证项

- 远端发布、远端 registry 验签、HTTP(S) 远端下载与真实网络链路：未实现/未验证；
- 4A/4B 模块当前仍在各自分支 pending，本卡为同格式自包含实现，合入后需复核一致性；
- 原生编译腿（无 Python 实机）未验证，本卡测试均通过 `python3 cli/light.py` 宿主执行。
