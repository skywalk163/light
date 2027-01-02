# ADR-1D：独立压缩包与 M1a/M1b 无 Python、无系统 clang 验收

- 任务卡：T-1853（light，high）
- 状态：已实现脚本/报告/测试；当前宿主 macOS x86_64 实测通过 M1b-macOS（附 SDK 限制），Windows/Linux 实机未验证，整体 M1a 未验证
- 依赖：ADR-1A（T-1850 原生 `light` 驱动）、ADR-1B（T-1851 预编译 runtime/TLS/stdlib）、1C（T-1852 安装/卸载脚本）

## 1. 背景与目标

阶段 1 要交付的是**不依赖 Python 解释器、不依赖系统 clang、可直接解压安装的独立发行包**。本 ADR 规定：

1. 独立包目录布局、`package_manifest.json`（D9-6 字段）、三平台归档命名与 SHA256 校验文件；
2. 用新独立编译器重建产物（调用 `scripts/indep_build_compiler.py build --force-1b`），不复用 lightharness 2026-12-24 旧 built 哈希；
3. 客户干净镜像验收口径（sanitized PATH + 记录型 Python shim + 无系统 clang，无真实 Python 解释器）；
4. 每平台 M1a/M1b 判定、发布/默认切换门禁与未验证项披露；
5. 迁移、安装、卸载、回滚与发布说明。

验收脚本：`scripts/indep_verify_m1.py`（子命令 `verify` / `package` / `check-report`）。
验收报告：`reports/light_indep/1d_m1_report.json`（schema `light.indep_m1_report/v1`）。
结构/证据测试：`tests/test_light_indep_1d.py`（pytest 只校验已提交报告、脚本纯函数/CLI 与 ADR，不在单测里重建大包，保证干净基线也能 exit 0）。

## 2. 包布局与命名（三平台统一）

归档顶层目录固定为 `light/`，解压后即包目录：

```text
light/
├── VERSION                       # 包版本、target、platform、runtime ABI、compiler sha256
├── package_info.json             # 安装脚本列表与安装说明
├── package_manifest.json         # schema=light.indep_package_manifest/v1（含全文件 sha256/size）
├── package_manifest_1b.json      # 1B 预编译 runtime/TLS/stdlib 清单
├── compiler_manifest.json        # 1A 编译器 bundle 清单（compiler/toolchain/runtime sha256）
├── bin/light[.exe]               # 原生 C11 驱动（无 Python 依赖）
├── toolchain/<triple>/           # 私有 clang/ld + lib + ir_flags/link_flags/sysroot 配置
├── lib/                          # liblight_runtime_typed.a、runtime_typed.o、runtime_build.json
├── lib/tls/                      # libmbedtls.a/libmbedx509.a/libmbedcrypto.a + include/LICENSE
├── stdlib/                       # 纯光明标准库源码快照（86 个 .light）
├── LICENSES/                     # light / mbedTLS 许可证
└── scripts/                      # indep_install.sh / indep_uninstall.sh
                                  # （Windows 包为 indep_install.ps1 / indep_uninstall.ps1）
```

当前包版本 `package_version = 0.4.6-indep-1d`（`VERSION` 首行 `light 0.4.6-indep-1d`）。

D9-6 字段由 `package_manifest.json` 完整提供：`package_version`、`target_triple`、`runtime_abi_tag`、`llvm_version`、`runtime_typed_sha256`、`toolchain_sha256`、`stdlib_snapshot_sha256`，并额外写入 `compiler_sha256`、`files[]`（每个文件的 sha256/size）、`fresh_rebuild`、`reused_old_lightharness_built_hash: false`。

归档与校验文件（输出到 `build/light_indep/release/`，build 目录不入库）：

| 平台 | 归档命名 | 校验文件 |
| --- | --- | --- |
| Linux / macOS | `light_indep_<triple>.tar.gz`（确定性：成员排序、mtime=0、uid/gid=0、gzip mtime=0） | `<归档>.sha256` 与 `SHA256SUMS` |
| Windows | `light_indep_<triple>.zip`（固定 DOS 时间、排序） | `<归档>.sha256` 与 `SHA256SUMS` |

当前宿主只产出自己平台的真实归档与哈希；其他平台**不伪造归档、哈希或通过结论**，只在报告的 `artifacts.planned_platforms` 记录计划命名，需在对应平台构建机运行同一脚本生成。

## 3. 重新构建策略（不复用旧 built 哈希）

`indep_verify_m1.py verify/package` 默认执行：

```text
python3 scripts/indep_build_compiler.py build --force-1b
```

即强制重建 1B runtime/TLS/stdlib 缓存并重新编译 1A 原生驱动、重新打包，报告固定记录 `fresh_rebuild: true`、`rebuild_policy.reused_old_lightharness_2026_12_24_built_hash: false`、`rebuilt_with_new_independent_compiler: true`。不读取、不复用 lightharness 2026-12-24 旧 built 产物或其哈希。

当前实测重建结果（macOS x86_64，Apple clang 14.0.0，Python 仅作构建期编排）：

- `compiler_sha256 = c54aaf1a5b74e5f565f3f3abbb5d2993e65d012c4eec4b5d752562ed405ae691`
- `toolchain_sha256 = ef5b4d4869c840ba71e900fd31ed54685586a740370eb74bcca1cfa1802eeee9`
- `runtime_typed_sha256 = 5ec7352ec0518343611a1f595c7b5b2407e830cf15c02d49a3ab5021d64c8bdd`
- `stdlib_snapshot_sha256 = bd21c26aa4f6d2944865331bea0f9d8be4f5c14ef902fcc9a1181176e673550c`
- `llvm_version = Apple clang version 14.0.0 (clang-1400.0.29.202)`

说明：构建脚本确定性，因此完整重建得到的 compiler/toolchain 哈希与 1A 记录一致；这不是复用旧产物，`--force-1b` 已重新构建 1B 并重新执行驱动编译与完整打包。

## 4. 客户干净镜像口径（M1 验收）

`indep_verify_m1.py` 在临时目录构造客户干净镜像，而不是使用开发者宿主 PATH：

1. **记录型 Python shim**：临时 `shims/` 放置 `python` / `python3` / `py`（Windows 另有 `.cmd`），一旦被调用就写入 `LIGHT_SHIM_LOG` 并 `exit 97`；验收要求 shim 命中数必须为 0。
2. **sanitized PATH**：临时 `clean_bin/` 只放白名单 POSIX 基础工具（`sh/find/sed/awk/sort/cut/wc/cp/mv/rm/mkdir/rmdir/dirname/basename/chmod/grep/cat/head/tail/printf/expr/uname/date/sha256sum/openssl/file/otool/ldd/tar/gzip` 等）；**不把 `/usr/bin`、`/bin` 放入 PATH**，并扫描确认 `clang`/`clang++` 不可解析、PATH 目录内没有真实 `python/python3/py` 可执行文件。安装后 PATH 为 `shims : $LIGHT_HOME/bin : clean_bin`。
   - macOS 没有 `sha256sum`，且 `/usr/bin/shasum` 是 Perl 多版本包装脚本，符号链接进临时目录后会被 Perl 拒绝；因此干净镜像在 `clean_bin/sha256sum` 放一个以 `/usr/bin/openssl dgst -sha256` 实现的最小包装脚本（仍是白名单基础工具，不涉及 Python/clang）。这保证了安装/卸载脚本的 SHA256 计算在无 Python 环境下可运行。
3. **全流程步骤**（全部在干净环境变量下运行，`HOME/TMPDIR` 指向临时目录）：
   - 解压归档 → `sh scripts/indep_install.sh --package-dir <pkg> --home <LIGHT_HOME> --no-path`（Windows 用 PowerShell 脚本，实机未验证）
   - 校验 `$LIGHT_HOME/install_manifest.txt` schema 与 `$LIGHT_HOME/bin/light`
   - `light --version`（PATH 解析到安装后的 `light`）
   - `light compile --backend llvm-typed hello.light -o hello -v`，断言 verbose 日志中 clang 为 `$LIGHT_HOME/toolchain/<triple>/bin/clang`，不出现 `/usr/bin/clang` 或系统 LLVM 路径
   - 运行 `hello`，断言输出 `你好，世界！\n42\n`
   - TLS 后端冒烟：编译运行 `打印(TLS后端())\n打印(ABI标签())\n`，断言后端名为 POSIX `mbedTLS` / Windows `Schannel`，ABI 标签 `light-runtime-typed-abi-v1`
   - 产物无 Python 动态库依赖：macOS `otool -L`（+ `file`）、Linux `ldd` + `file`、Windows 纯 Python 解析 PE 导入表（`IMAGE_IMPORT_DESCRIPTOR`，检查无 `python*.dll`）；同时检查编译产物与 `bin/light` 本身
   - `sh scripts/indep_uninstall.sh --home <LIGHT_HOME>`，断言 `bin/light` 与安装清单被删除，用户项目源文件与产物保留
   - 最终 shim 命中数 = 0、再次审计干净 PATH 无系统 clang、无真实 Python。

## 5. 当前实测结果（2027-01-02，macOS x86_64）

命令：`python3 scripts/indep_verify_m1.py verify --report reports/light_indep/1d_m1_report.json`（退出码 0，`validation.ok=true`）。

### 5.1 当前宿主平台（macOS x86_64）M1b-macOS

| 项目 | 结果 |
| --- | --- |
| 归档 | `light_indep_x86_64-apple-macosx.tar.gz` |
| 归档 SHA256 | `53c5d7058d930423bac4147d6faade3a8150571fcd9155c5fb71ee1ffd4589be` |
| 归档大小 | 72,288,306 bytes（约 68.9 MiB）≤ D9 110 MiB 上限 |
| 解压后大小 | 224,875,192 bytes（约 214.5 MiB）≤ D9 260 MiB 上限 |
| 包内文件数 | 213（含 package_manifest.json） |
| 校验文件 | `light_indep_x86_64-apple-macosx.tar.gz.sha256`、`SHA256SUMS`（内容与归档 SHA256 一致） |
| 解压→安装 | rc 0；`install_manifest.txt` schema 正确；`bin/light` 存在可执行 |
| `light --version` | rc 0：`光明编译器 v0.4.6 (独立原生驱动 light，target x86_64-apple-macosx)` |
| hello 编译 | rc 0；verbose 显示私有 clang `$LIGHT_HOME/toolchain/x86_64-apple-macosx/bin/clang`，无系统 `/usr/bin/clang` |
| hello 运行 | rc 0；输出 `你好，世界！` / `42` |
| TLS 后端冒烟 | 输出 `mbedTLS` + `light-runtime-typed-abi-v1`（期望 `mbedTLS`） |
| 动态库依赖 | `otool -L`：hello / tls_smoke / bin/light 均仅依赖 `/usr/lib/libSystem.B.dylib`，无 Python 动态库 |
| shim 命中 | 0 |
| 卸载 | rc 0；`bin/light`、`install_manifest.txt` 删除；用户 `hello.light`/`hello` 与 `tls_smoke.light`/`tls_smoke` 保留 |
| M1b-macOS 判定 | **passed**（但见下方 macOS SDK 限制与整体未验证项） |

### 5.2 三平台判定矩阵

| 平台 | 本机实测 | M1a（Win+Linux 全流程） | M1b-平台 | 允许在该平台发布/切默认 |
| --- | --- | --- | --- | --- |
| Windows | 未验证（无实机） | 未验证（必需平台缺失） | 未验证 | 否 |
| Linux | 未验证（无实机） | 未验证（必需平台缺失） | 未验证 | 否 |
| macOS | 已实测（上述全流程通过） | macOS 不参与 M1a 必需项 | passed（附 SDK 限制） | 仅 macOS 包可发布，且需披露 SDK 依赖；不代表其余平台 |

- **整体 M1a**：`未验证`。M1a 要求 Windows + Linux 全流程通过、shim 0、客户镜像无 clang；当前只有 macOS，缺少 Windows/Linux 实机，故 `stage2_development_release_allowed=false`，不得对外宣称 M1a 通过。
- **整体 M1b 跨平台**：`all_platforms_status=未验证`；仅 `m1b-macOS=passed`。Windows/Linux 的发布与默认切换门禁均为 `false`，直到各自平台构建机复跑通过。

### 5.3 未验证项（必须如实披露）

1. Windows 全流程未验证：`indep_install.ps1`/`indep_uninstall.ps1`、PowerShell 干净环境、`bin/light.exe`、PE 导入表检查实际执行、TLS 后端名应为 `Schannel`（脚本已实现 PE 导入表解析与分支，但本机未实机跑过）。
2. Linux 全流程未验证：`ldd`/`file`、Linux 工具链布局（clang/ld.lld）、`mbedTLS` 后端（需 Linux 构建机复跑）。
3. macOS 无 SDK/Xcode 干净机未验证：当前包按 1A 设计未随包携带 SDK，`toolchain/<triple>/sysroot.txt` 指向本机 CommandLineTools SDK；完全没有 Xcode/SDK 的干净 macOS 是否可编译未验证（需后续决定 SDK 随包或声明前置依赖）。
4. macOS arm64、Windows arm64、Linux aarch64 未验证（本机 x86_64）。
5. 公网 TLS 握手未验证：仅做 `dv_tls_backend()` 后端名冒烟，未做真实远端握手。
6. lightharness/agent-loop 业务端到端未在本任务验收（任务卡禁止改其业务代码）。
7. 完整语法/标准库与 bootstrap 自举语义仍不在 1A/1D 范围（缺口归 2F，见 ADR-1A）。

## 6. 迁移、安装、发布与回滚说明

### 6.1 安装（用户侧）

POSIX（Linux/macOS）：

```sh
tar -xzf light_indep_<triple>.tar.gz
sh light/scripts/indep_install.sh --package-dir "$PWD/light" \
  [--home "$HOME/.light"] [--no-path]
export PATH="$HOME/.light/bin:$PATH"   # 若使用 --no-path
light --version
```

Windows（PowerShell 5.1+，未实机验证）：

```powershell
Expand-Archive light_indep_<triple>.zip -DestinationPath .
powershell -ExecutionPolicy Bypass -File .\light\scripts\indep_install.ps1 `
  -PackageDir "$PWD\light" [-HomeDir "$env:USERPROFILE\.light"] [-NoPath]
```

校验归档完整性：

```sh
shasum -a 256 -c light_indep_<triple>.tar.gz.sha256   # 或 sha256sum -c
```

### 6.2 从旧方式迁移

- 新旧可并存：独立包默认安装到 `$LIGHT_HOME`（未设置时 `$HOME/.light`），不改动 lightharness 业务代码，也不覆盖 Python 源码树；`PATH` 通过 rc 文件的 `# >>> light >>>` 托管块管理。
- 迁移步骤：备份旧 `LIGHT_HOME`（如 `~/.light`）→ 安装独立包 → 验证 `light --version` 与最小 hello 编译运行 → 检查输出/动态库依赖 → 确认后再切换默认入口。
- 独立包内 `bin/light` 为 x86_64 macOS 实测的原生驱动，不依赖 Python 运行期；Python CLI 仍保留在源码仓供开发/兼容使用，切换前不得删除旧路径。
- 若从旧独立包升级：`indep_install.sh` 按清单清理旧包中已不存在文件，清单外的用户项目与 `$LIGHT_HOME/packages` 不被触碰（`--purge` 才会清理 `packages`）。

### 6.3 卸载与回滚

- 卸载（只删安装清单内文件与空目录，保留用户项目）：

```sh
sh light/scripts/indep_uninstall.sh --home "$HOME/.light"
# 如需同时清理 $LIGHT_HOME/packages：加 --purge
```

- 回滚：安装前备份 `$LIGHT_HOME`；回滚时先 `indep_uninstall.sh` 移除新包（含 PATH 托管块），再恢复备份目录或重新安装上一版本包，检查 `light --version` 与最小编译。
- 卸载脚本找不到清单返回 2 且不删除任何文件；清单 schema 不匹配时报错退出。

### 6.4 发布门禁

1. **M1a（阶段 2 开发放行）**：Windows + Linux 全流程通过、shim 0 命中、客户镜像无 clang 仍可编译。当前不满足（`未验证`），不得放行阶段 2 开发发布。
2. **M1b（平台发布/切默认）**：该平台全流程通过 + 产物无 Python 动态库依赖 + TLS 后端名正确（POSIX `mbedTLS` / Windows `Schannel`）。未通过前**不得在该平台对外发布独立包或切默认**；当前仅 macOS 可发布且必须披露 SDK 未随包限制，Windows/Linux 禁止发布。
3. 在三平台构建机分别执行 `python3 scripts/indep_verify_m1.py verify --report reports/light_indep/1d_m1_report.json`，将各自证据合并/重新生成报告并跑 `python3 scripts/indep_verify_m1.py check-report` 与 `python3 -m pytest -q tests/test_light_indep_1d.py`，全绿后才可宣称完整跨平台支持。

## 7. 复现与验证命令

```sh
# 全流程（重建 1B + 编译驱动 + 打包 + 干净镜像验收 + 写报告）
python3 scripts/indep_verify_m1.py verify --report reports/light_indep/1d_m1_report.json

# 仅打包
python3 scripts/indep_verify_m1.py package

# 校验报告结构/证据
python3 scripts/indep_verify_m1.py check-report

# 任务卡 verify
python3 -m pytest -q tests/test_light_indep_1d.py
```

本任务只新增/修改任务卡允许的 4 个路径：`scripts/indep_verify_m1.py`、`docs/独立化/ADR-1D-独立包与M1验收.md`、`reports/light_indep/1d_m1_report.json`、`tests/test_light_indep_1d.py`；不修改 T-1850/T-1851/T-1852 脚本与 lightharness 业务代码。
