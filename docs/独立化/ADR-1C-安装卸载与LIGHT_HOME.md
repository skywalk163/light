# ADR-1C：安装 / 卸载脚本与 `LIGHT_HOME`（光明独立化 · 阶段 1）

- 状态：已实现（待主控合入）
- 日期：2027-01-01
- 任务卡：T-1852（repo=light，`light-indep` 系列）
- 基线：`origin/main` = `6eaae691`（T-1844/T-1845 合入后）
- 相关产物：
  - `scripts/indep_install.sh`、`scripts/indep_uninstall.sh`（Linux/macOS，POSIX sh）
  - `scripts/indep_install.ps1`、`scripts/indep_uninstall.ps1`（Windows，PowerShell 5.1+）
  - `tests/test_light_indep_1c.py`
  - 本 ADR
- 说明：任务卡引用的计划文档 `light-merge/docs/光明独立化开发计划.md`（v1.3）在本机不存在，本 ADR 口径依据任务卡正文（§4-ADR-1C、2.2-D6）+ 仓内实测；`cli/light.py` 与共享文件未改。

## 1. 背景与目标

D6：独立包不经过 pip/PyPI；安装脚本设置 `LIGHT_HOME` 并把 `$LIGHT_HOME/bin`（Windows `%LIGHT_HOME%\bin`）加入 PATH；卸载只移除安装清单内文件，不删除用户项目与 `~/.light` 包缓存（除非显式 `--purge`）。

约束：不使用 pip/python；无管理员权限可完成用户级安装；不要求客户安装 clang；三平台脚本同口径（同一安装清单格式与同一 PATH 托管语义）。

## 2. 决策

### D1C-1 目录布局与 `LIGHT_HOME`

- 默认 `LIGHT_HOME`：
  - Linux/macOS：`$HOME/.light`
  - Windows：`%USERPROFILE%\.light`
- 覆盖优先级：命令行 `--home` / `-HomeDir` > 环境变量 `LIGHT_HOME` > 默认值。路径统一转为绝对路径。
- 安装目录布局：把包目录（`--package-dir`）按相对路径整体复制到 `$LIGHT_HOME`；POSIX 包必须含可执行 `bin/light`，Windows 包必须含 `bin\light.exe` 或 `bin\light.cmd`。
- 安装清单固定写到 `$LIGHT_HOME/install_manifest.txt`（不记录清单自身）；用户项目（仓库/工程目录）与包缓存（`$LIGHT_HOME/packages`，与仓内 `src/lightpkg.py` 的 `~/.light/packages` 约定一致）不在清单内。

### D1C-2 安装清单格式（行式键值，schema `light.indep_install_manifest/v1`）

POSIX sh 与 PowerShell 共用同一格式（两种 shell 均可零依赖解析，不引入 JSON 解析器依赖）：

```text
schema=light.indep_install_manifest/v1
light_home=/abs/path/.light
package_dir=/abs/path/dist/light
installed_at=2027-01-01T15:00:00Z
path_applied=true
rc_file=/home/user/.profile          # Windows 用户级 PATH 写 USER_ENV:Path
rc_created=true
marker_start=# >>> light >>>
marker_end=# <<< light <<<
manual_hint=...                       # --no-path 时打印/记录的手动配置说明
dir=bin
dir=lib
file=bin/light|<sha256>|<字节数>
file=lib/hello.txt|<sha256>|<字节数>
```

- `file=` 记录相对 `light_home` 的路径、SHA-256（小写 hex）与大小；`dir=` 用于卸载回收空目录。
- `path_change` 记录：`path_applied`、`rc_file`、`rc_created`、`marker_start`、`marker_end`、`manual_hint`。

### D1C-3 PATH 更新（用户级、幂等、可恢复）

- Linux/macOS（`indep_install.sh`）：
  - 默认向 `$HOME/.profile` 写入托管块（`# >>> light >>>` … `# <<< light <<<`），块内 `export LIGHT_HOME='...'` 并在 PATH 未含 `$LIGHT_HOME/bin` 时前置；重复安装先删旧块再追加，**只保留一份**。
  - `--shell-rc FILE` 可改为写入 zsh 的 `~/.zshrc` 或其他 sh 配置；`--no-path` 不改任何配置文件，只打印手动 `export` 说明。
  - 卸载按标记精确删除托管块；若配置文件是安装时新建且清空后为空，则删除该文件，恢复安装前状态。
- Windows（`indep_install.ps1`）：
  - 默认写**用户级** PATH 环境变量（`[Environment]::SetEnvironmentVariable("Path", ..., "User")`），不触碰系统级 PATH，无需管理员权限；条目去重后追加，重复安装不重复追加。
  - 可选 `-RcFile FILE` 改为写 PowerShell 配置文件托管块（托管块语义同上）；`-NoPath` 不改 PATH，只打印 `setx` 手动配置说明。
  - 卸载从用户级 PATH 移除 `%LIGHT_HOME%\bin` 条目（保留用户后来追加的其他条目）；`-RcFile` 模式按标记删除托管块。

### D1C-4 卸载语义（只删清单内文件）

- 卸载只删除清单 `file=` 登记的普通文件与随后变空的 `dir=` 目录（拒绝绝对路径与 `..` 逃逸）；不递归删除 `$LIGHT_HOME`。
- 包缓存 `$LIGHT_HOME/packages` 与用户项目默认保留；只有显式 `--purge` / `-Purge` 才删除 `$LIGHT_HOME/packages`。
- 找不到清单时退出码 2，打印原因，不做任何删除（不猜测、不误删）。
- 清单 `schema` 不匹配时拒绝执行，避免误读未知格式。

### D1C-5 三平台用法

Linux/macOS（POSIX sh，`scripts/indep_install.sh` / `scripts/indep_uninstall.sh`）：

```sh
# 安装（默认 $HOME/.light；可用 LIGHT_HOME 环境变量或 --home 覆盖）
sh scripts/indep_install.sh --package-dir ./dist/light
# zsh 用户：写入 ~/.zshrc
sh scripts/indep_install.sh --package-dir ./dist/light --shell-rc "$HOME/.zshrc"
# 不改 PATH，只打印手动配置说明
sh scripts/indep_install.sh --package-dir ./dist/light --no-path
# 卸载（保留包缓存与用户项目）
sh scripts/indep_uninstall.sh
# 卸载并显式删除包缓存
sh scripts/indep_uninstall.sh --purge
```

Windows（PowerShell 5.1+，`scripts\indep_install.ps1` / `scripts\indep_uninstall.ps1`）：

```powershell
# 注意：默认执行策略可能拦截脚本，用 -ExecutionPolicy Bypass 仅对本次进程放行
powershell -ExecutionPolicy Bypass -File scripts\indep_install.ps1 -PackageDir .\dist\light
powershell -ExecutionPolicy Bypass -File scripts\indep_install.ps1 -PackageDir .\dist\light -NoPath
powershell -ExecutionPolicy Bypass -File scripts\indep_uninstall.ps1
powershell -ExecutionPolicy Bypass -File scripts\indep_uninstall.ps1 -Purge
```

### D1C-6 边界

- 不做管理员级/系统级安装；不改 `/etc/profile`、`/etc/environment`、系统级 PATH。
- 不删除用户项目与包缓存（`--purge` 仅删 `$LIGHT_HOME/packages`）。
- 不修改 `cli/light.py`；不写死任何个人本机路径。
- 脚本不调用 pip/python，也不要求客户机有 clang；只依赖 POSIX sh 基础工具（`find`/`sed`/`awk`/`sha256sum|shasum|openssl`）或 Windows 自带 PowerShell。
- `--shell-rc` 仅 POSIX 脚本支持；Windows 用 `-RcFile` 或默认用户 PATH 环境变量。
- 本卡不负责生成独立包载荷（由 1A/1B 产出）；测试用临时目录中的假包（`bin/light` 启动脚本）模拟客户机。

## 3. 验收与实测（2027-01-01，macOS 本机）

验证命令：

```bash
python -m pytest -q tests/test_light_indep_1c.py
```

实测结果：本机 macOS 执行 `python3 -m pytest -q tests/test_light_indep_1c.py` → **9 passed, 1 skipped**（skip 为 `test_windows_ps1_实机执行或显式跳过`：本机无 pwsh/PowerShell，仅做静态契约校验，未实机验证）；`sh -n` 校验两份 sh 脚本语法通过。覆盖点：

- 客户干净机（临时 `HOME` + 最小 PATH）：从包目录安装 → `source ~/.profile` 后 `light --version` 可运行并输出预期 → 卸载后 `light` 不可解析、安装文件与空目录清空、托管块移除、用户项目与 `~/.light/packages/示例包` 保留。
- 重复安装幂等：`~/.profile` 内容前后完全一致，托管块仅 1 份，清单文件条目数不膨胀，哈希一致。
- `--no-path`：不创建/修改配置文件，stdout 打印 `export LIGHT_HOME=...` 与 `export PATH="$LIGHT_HOME/bin:$PATH"` 手动配置说明；卸载同样不碰配置。
- `--purge`：卸载后 `packages` 删除，安装目录清空。
- `LIGHT_HOME` 环境变量覆盖：文件装到自定义目录，不写默认 `~/.light`；卸载通过同一环境变量定位清单。
- 未安装直接卸载：退出码 2，输出“找不到安装清单”，项目与缓存不动。
- 安装清单字段完整（schema/light_home/path_applied/rc_file/rc_created/marker/manual_hint/file 哈希与大小）且与真实文件 sha256 一致。

## 4. 未验证 / 降级项

- **Windows PowerShell 脚本未在 Windows 实机执行**：本机 macOS 无 `pwsh`/PowerShell，`test_windows_ps1_实机执行或显式跳过` 在该环境下显式 skip（skip 原因写明），只完成静态契约校验（参数、路径、schema、`-NoPath`、`-Purge`、用户级 PATH 写入、SHA-256）。真实 Windows 上的 PowerShell 5.1 执行策略、用户级 PATH 读写与 `light.cmd` 解析待 Windows 机器实机复跑后回填。
- **真实独立包载荷未验证**：1A/1B 的独立包产物尚在并行推进，本卡用假包（`bin/light` 脚本）验证脚本语义；真实二进制/启动脚本的复制、哈希与启动待集成后复跑。
- Linux 实机未跑：sh 脚本只用 macOS `/bin/sh` 实测；Linux 发行版（Ubuntu 等）待 CI/实机复跑。

## 5. 剩余风险

- 解析 `~/.profile` 托管块依赖精确标记行；若用户手工删改标记行，卸载将无法定位块（脚本不猜测，仅清理清单文件，并保留标记提示）。
- Windows 默认修改用户级 PATH 环境变量是对注册表的用户范围写入（无需管理员）；若企业策略限制注册表用户环境写入，需改用 `-RcFile` 或 `-NoPath`。
- 升级安装时旧清单外的历史遗留文件不会被清理（只清理“旧清单有、新包无”的文件）；这是“只删除清单内文件”原则的必然边界。
