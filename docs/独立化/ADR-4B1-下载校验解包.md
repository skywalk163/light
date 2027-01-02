# ADR-4B1：包下载 / 校验 / 安全解包 / 离线缓存（T-1875）

- 状态：已实现（本地/HTTP + 离线缓存 + 安全负例）；HTTPS/TLS 未验证；无 Python 实机原生验收未验证
- 任务卡：T-1875（阶段 4B1，与 4B2 并行）
- 仓库：light
- 依赖：T-1860（纯光明 JSON/IO）、T-1867（3C2a TLS 生产接线，本 worktree 基线未合入）、T-1874（duanpub 格式，本 worktree 基线未合入，本卡按同一字段口径自包含实现并在摘要注明待合入后对接）
- 允许修改文件：`stdlib/包下载.light`、`stdlib/包校验.light`、`stdlib/包解包.light`、本 ADR、`tests/test_light_indep_4b1.py`

## 决策

1. **纯光明库分层（不依赖 Python 运行时实现）**
   - `stdlib/包校验.light`：SHA-256 计算/匹配、`duanpub/1` 清单校验、`duanpub-archive/1` 归档安全校验、默认目录约定（`LIGHT_HOME` > `~/.light`）。
   - `stdlib/包下载.light`：本地文件 / HTTP(S) 拉取（复用 `stdio/网络请求.light`）、期望哈希校验、写入离线缓存 `<LIGHT_HOME>/cache/<sha256>.pkg`、缓存命中与损坏缓存拒用/重取。
   - `stdlib/包解包.light`：校验通过后先写 `<LIGHT_HOME>/packages/.staging-<包名>`，全部文件与入口落盘后再原子替换 `<LIGHT_HOME>/packages/<包名>`；失败清理 staging、不落盘；支持 `duanpub-manifest.json` 读取、列出已安装、卸载、入口路径。
2. **包归档格式 `duanpub-archive/1`（4B1 定义的离线包载体）**
   - JSON 对象：`{"format": "duanpub-archive/1", "manifest": <duanpub/1 清单>, "files": [{"path": "main.light", "content": "..."}]}`；可选 `uncompressed_size` / `file_count` 声明用于压缩炸弹前置检查。
   - `manifest.source_sha256` = `manifest.source` 文件内容 SHA-256；`manifest.sha256` = 按 `manifest.files` 顺序拼接 `路径+"\n"+该文件 SHA-256+"\n"` 后整体 SHA-256（见 `包校验.归档内容哈希`）。
   - 默认限制：最多 64 文件、单文件 200000 字符、总内容 500000 字符、声明解压 1000000 字节/64 文件、单路径 200 字符。
3. **安全负例红线（先校验后落盘）**
   - 路径穿越/绝对路径/反斜杠/盘符/空段/`.`/`..`/重复路径：拒绝，不创建目标包目录、不写包外文件。
   - 哈希不匹配（期望包哈希、源码哈希、包内容哈希）：明确失败，不写缓存、不安装，损坏缓存命中失败并重取覆盖。
   - 压缩炸弹：声明大小/文件数超限或实际单文件/总大小/文件数超限，明确失败且不落盘。
   - 非法清单（格式/包名/版本/入口/校验和/缺字段）、归档含未登记隐藏文件、入口缺失：明确失败。
   - 卸载包名同样校验安全包名，拒绝 `../` 等越权删除。
4. **安装目录与源码树隔离**：默认 `$HOME/.light/packages/<包名>`；设置 `LIGHT_HOME` 时使用 `$LIGHT_HOME/packages/<包名>`，缓存 `$LIGHT_HOME/cache`。测试全部指向临时 `LIGHT_HOME`，不写源码树。
5. **能力边界**
   - 不做 semver/依赖图/锁文件（4B2）；不接入 `light pkg` CLI 子命令（4C）；不改共享 runtime/编译器。
   - HTTPS 下载路径复用阶段 3 `网络请求.获取`；T-1867（3C2a TLS 生产接线）尚未合入本基线，**HTTPS 实际连通未验证，不声称可用**；本地与 `http://` 回环下载已验证。
   - 运行步骤：本卡库级验证通过现有 `light run --backend src` 执行安装后的入口 `.light` 完成安装→运行→卸载闭环；独立 `light pkg` CLI 待 4C。**无 Python 实机（原生构建产物）完整闭环未验证**：本机 src 腿可复跑，原生腿因基线标准库 `_light_builtin` 边界与编译耗时未在本卡实测；不写成“无 Python 通过”。

## 验证

```bash
python -m pytest -q tests/test_light_indep_4b1.py
```

测试覆盖：本地包下载→哈希校验→离线缓存→解包安装→执行入口→离线缓存命中（源删除/来源不存在）→卸载幂等；HTTP 回环下载；路径穿越（`../`、绝对路径、反斜杠、`a/../../`、双重斜杠）、哈希不匹配、非法清单、隐藏文件、重复路径、声明/实际压缩炸弹、篡改包、损坏缓存、卸载越权等负例全部明确失败且不落盘、不污染源码树；`LIGHT_HOME` 覆盖生效；纯光明模块静态无 Python import/pip/subprocess 依赖。

## 剩余风险 / 未验证

- HTTPS/TLS 真实下载：未验证（依赖 T-1867 合入后再补验收）。
- 原生腿/真正无 Python 构建机上的完整安装→运行→卸载：未验证；需在 4C 接入独立 CLI 与原生腿环境后复跑。
- 本卡自包含校验/归档协议，T-1874 `duanpub` 模块合入后可复用其清单字段校验（字段口径一致），未修改 4A 文件。
