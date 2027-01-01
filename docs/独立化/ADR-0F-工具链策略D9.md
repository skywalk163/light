# ADR-0F 工具链策略与 D9：客户机无 Python 无 clang

| 项目 | 内容 |
|---|---|
| ADR 编号 | ADR-0F（系列 `light-indep`） |
| 决策编号 | D9（工具链与 TLS，用户决策，写死） |
| 状态 | 已定稿（2027-01-01） |
| 计划依据 | `light-merge/docs/光明独立化开发计划.md`（v1.3，2027-01-01）§4-ADR-0F、2.2-D9、风险表 |
| 关联卡 | 0A（干净环境/im shim）、0E（包体/内存口径联动）、1A（接入随包工具链）、1B（预编译运行时/TLS 静态库）、1D（M1a/M1b 无 Python 无 clang 验收）、3C2（TLS 生产接线）、3G3（无 Python CI 矩阵） |
| 探测脚本 | `tools/ci/indep_toolchain_probe.py` |
| 数据报告 | `reports/light_indep/0f_toolchain_probe.json` |

## 1. 背景与硬约束

- **开发/CI 构建机**：允许要求系统 `clang` + mbedTLS 开发包（如 `libmbedtls-dev`），允许 Python 仅用于构建/测试/打包。
- **客户机（干净环境）**：**不要求 Python，不要求系统 clang**；只需安装/解压发行包即可编译运行。
- 本卡只做**选型、探测与 ADR**，不改编译器产品实现（接入由 1A/1B 完成）；不伪造缺少 mbedTLS/clang 的已测结论；不采购/引入未授权组件。

## 2. 本机实测事实（2027-01-01，Win-x64，记录见 JSON 报告）

| 项目 | 实测结果 |
|---|---|
| 平台 | Windows 10（`win32`/`AMD64`），Python 3.13.14（仅探测宿主用） |
| clang | `C:\Program Files\LLVM\bin\clang.EXE`，`clang version 22.1.8`，104,745,472 字节（99.89 MiB） |
| 链接器 | `C:\Program Files\LLVM\bin\lld-link.EXE`，`LLD 22.1.8`，71,456,768 字节（68.15 MiB） |
| LLVM 可链接开发库 | `C:\Program Files\LLVM\lib` 下**没有** `libLLVM*.lib/.dll`；仅有 `LLVM-C.lib`（297,236 B）、`LLVM-C.dll`（70,980,608 B）、`LTO.lib` 等；**没有** lld 可链接库（`liblldb.lib` 是调试器，不是 lld）→ 方案 A 硬前提不满足 |
| mbedTLS | `C:\msys64\{ucrt64,mingw64,usr}\include\mbedtls\ssl.h` 均不存在；常见库目录无 `libmbedtls*`/`mbedtls.lib`；仓库内无 vendored mbedTLS 源/静态库 → 标 **“需安装开发包，未验证”** |
| 生产链接参数现状 | `src/llvm/compiler.py::get_link_libs()`：Windows 返回 `-lws2_32 -lsecur32 -lcrypt32 -lshell32`（Schannel 系统库）；POSIX 只返回 `-lm -pthread`，**尚未**传 `-DLIGHT_TLS_MBEDTLS` 与 mbedTLS 三库（3C2 负责生产接线） |

## 3. 方案对比与选型

| 维度 | 方案 A：进程内链接 libLLVM/lld（或随包 LLVM 库） | 方案 B：随包私有 clang/lld 工具链 | 方案 C：A/B 均不可行时重估 M1 |
|---|---|---|---|
| 做法 | 编译器进程内链接 libLLVM/lld，自行 IR→目标码→链接 | 随发行包附带私有 `clang` + `lld-link`/`ld.lld`，编译器按**绝对路径**调用，不依赖系统 PATH | 明确记录 A/B 不可行，输出 `no` + M1 重估建议，不静默要求客户装 clang |
| 包体（本机实测） | 需 libLLVM + lld 开发库（本机缺失，体积未量化，通常远大于工具链） | Win-x64 **176,202,240 字节（168.04 MiB，未压缩）** = clang.exe 104.7 MB + lld-link.exe 71.5 MB | — |
| 许可证 | Apache-2.0 WITH LLVM-exception | Apache-2.0 WITH LLVM-exception（随包附 LICENSE.TXT 与第三方声明） | — |
| 平台覆盖 | 需每平台产出 libLLVM/lld 开发库；本机未验证 | **Win-x64 本机已实测**；Linux/FreeBSD/macOS 未验证（需在构建机同法测量） | — |
| 实现成本 | 高：C/C++ ABI 绑定、lld 库集成、目标后端平台差异 | 中：1A 在 `compiler.py` 中优先调用随包工具链绝对路径，保留系统 clang 作开发/CI 回退 | — |
| 结论 | 不选（本机缺可链接 libLLVM/lld 开发库，硬前提不满足） | **选定** | 仅当 A/B 均不可行时启用 |

**选型决策规则**（探测脚本 `decide_scheme()` 实现）：若方案 B 的“私有 clang/lld 在清洗 PATH 下完成最小 IR→可执行→运行”探测通过 → 选 B；否则若方案 A 的 libLLVM/lld 开发库齐备 → 选 A（仍需 spike 验证）；否则 → 选 C，输出 `no` 与 M1 重估建议。

**本机探测结论：`decision=B`（随包私有 clang/lld 工具链）。**

## 4. D9 决策（冻结口径）

### D9-1 客户编译 hello 不需要 PATH 上的 clang/Python

客户机干净环境定义（机读字段见 `reports/light_indep/0f_toolchain_probe.json` 的 `clean_env_definition`）：

1. **无 Python**：`python`/`python3`/`py` 不存在于 PATH 且 PATH 最前的记录型 shim 命中数必须为 0；不随包分发 Python，不把 PyInstaller 解释器当独立编译器。
2. **无系统 clang**：PATH 只保留操作系统必需目录（Windows：`System32;Windows`；POSIX：空/最小系统目录），不得含 LLVM/编译器目录；编译器不调用 PATH 上的 clang。
3. **工具链位置**：随发行包附带私有工具链目录（默认 `$LIGHT_HOME/toolchain/<target>/bin`），由编译器按**绝对路径**调用；保留 `LIGHT_CLANG` 等显式覆盖用于开发/CI 与负向测试（指向不存在路径即等价“本机无 clang”）。
4. **安装形态**：解压发行包 + 可选安装脚本即可编译运行，无需 pip/系统编译器。

### D9-2 客户机无需系统 clang：选定方案 B

- 随包分发私有 `clang`（Win-x64）+ `lld-link`（Windows）/ `ld.lld`（POSIX），由 1A 接入编译器调用路径（绝对路径，不依赖 PATH）。
- 本机实测（Win-x64，清洗 PATH 仅含临时 shim 目录，`clang_on_path=[]`，`python_shim_hits=0`）：
  - 最小 IR→可执行：私有 clang 编译 `.ll` → 私有 `lld-link` 链接 → 运行退出码 **42**（`minimal_ir_to_exe.ok=true`）；
  - 现有 native 腿对照：无 clang（`LIGHT_CLANG` 指向不存在路径）**失败**，报“LIGHT_CLANG 指向的路径不存在”，说明当前 `compiler.py` 仍依赖系统 clang，需要 1A 接线；同一 native 腿改用 `LIGHT_CLANG=<临时随包 clang>` 后在清洗 PATH 下编译 `hello.light` 成功并输出 `hello-0f`（`native_leg_bundled_toolchain.ok=true`）。
- **接线责任（1A）**：`find_clang()` 优先解析 `$LIGHT_HOME/toolchain/<target>/bin/clang(.exe)` 并同时定位随包 `lld-link`/`ld.lld`，未找到再回退系统 clang（仅开发/CI）；链接调用显式使用随包链接器，不得回落到 PATH。

### D9-3 运行时预编译静态库、TLS 宏/链接参数

| 平台 | 后端 | TLS 宏 | 链接参数 | 随包内容 |
|---|---|---|---|---|
| Windows | Schannel（系统库） | 无需额外宏（`runtime_typed.c` 默认启用 Schannel 分支） | `-lws2_32 -lsecur32 -lcrypt32 -lshell32`（与现有 `get_link_libs()` 一致） | 预编译 `runtime_typed` 目标文件（1B 产出）；系统库不再分发 |
| POSIX（Linux/FreeBSD/macOS） | mbedTLS | `-DLIGHT_TLS_MBEDTLS`（编译 `runtime_typed.c` 时传） | 静态库优先：`-lmbedtls -lmbedx509 -lmbedcrypto -lm -pthread` | 预编译带 TLS 的 `runtime_typed` 目标文件 + 随包 mbedTLS 静态库（1B 产出） |

- 证书校验**默认开启**，支持 CA 路径/显式信任锚；**不静默降级明文**；沿用 `runtime_typed.c` 现有 `#if defined(LIGHT_TLS_MBEDTLS)` 客户端后端，不另写 TLS 实现。
- **本机未安装 mbedTLS 头/库**：标“需安装开发包（未验证）”，不伪造已测；1B 需在构建机安装开发包产出静态库，3C2 接通生产编译链接参数。
- 现有缺口（交 3C2/1B，本卡不改产品实现）：`compiler.py::get_link_libs()` 非 Windows 目前只返回 `-lm -pthread`；编译 `runtime_typed.c` 未传 `-DLIGHT_TLS_MBEDTLS`；链接无 mbedtls 三库。

### D9-4 许可证清单

| 组件 | 许可证 | 分发要求 |
|---|---|---|
| LLVM / clang / lld（随包私有工具链） | Apache-2.0 WITH LLVM-exception | 随包附 `LICENSE.TXT` 与第三方声明 |
| mbedTLS（POSIX TLS 静态库） | Apache-2.0（mbedTLS 3.x 为 Apache-2.0 OR GPL-2.0-or-later，选 Apache-2.0） | 1B 附 mbedTLS LICENSE、版本与配置清单 |
| Windows Schannel / 系统库（ws2_32/secur32/crypt32/shell32） | 操作系统组件，不随包再分发 | 仅链接调用 |
| 光明标准库（`stdlib/*.light`） | MIT（仓库 `LICENSE`） | 纯光明源码随包；不得把 `.py` 实现伪装成纯光明源码 |

### D9-5 包体与内存上限（初版，与 0E 联动，只收紧不放宽）

| 指标 | 上限 | 依据/备注 |
|---|---|---|
| 发行包未压缩体积 | ≤ 260 MiB | 实测随包工具链 168.04 MiB（Win-x64）+ mbedTLS 静态库预留 8 MiB + 运行时库/标准库源码/编译器可执行；**0E 产出后复核，只收紧不放宽** |
| 发行包压缩体积 | ≤ 110 MiB | 初版打包压缩上限 |
| 编译 hello 峰值常驻内存（编译器进程） | ≤ 512 MiB | 初版上限，本卡未做内存计量，1D/0E 复核 |
| 客户程序运行常驻内存 | ≤ 128 MiB | 初版上限，1D 复核 |

### D9-6 版本/ABI 校验方式

- 随包 manifest（JSON）必须记录：`package_version`、`target_triple`、`runtime_abi_tag`、`llvm_version`（本机随包工具链 22.1.8）、`runtime_typed_sha256`、`toolchain_sha256`、`stdlib_snapshot_sha256`。
- 编译/启动前校验：目标三元组一致、`runtime_abi_tag` 与编译期常量一致、工具链与运行时库 SHA256 与 manifest 一致；不匹配即**报错退出**，不静默混用。
- TLS 后端冒烟：调用 `dv_tls_backend()`，Windows 期望 `"Schannel"`，POSIX 期望 `"mbedTLS"`（1B/1D 验收项）。
- 目标三元组口径：Win-x64 `x86_64-pc-windows-msvc`、Linux-x64 `x86_64-unknown-linux-gnu`、macOS-arm64 `arm64-apple-macosx`。

### D9-7 构建机依赖清单

- Python 3.10+（仅构建/测试/打包脚本，不随客户包分发）
- clang（实测 22.1.8；编译 `runtime_typed.c` 与产出随包私有工具链）
- lld / lld-link（实测 22.1.8；随包私有链接器）
- POSIX：mbedTLS 开发包（头文件 + 可链接静态库，如 `libmbedtls-dev`；本机缺，需安装）
- Windows：Windows SDK + MSVC 头/库（仅构建机预编译 `runtime_typed` 与链接系统导入库用）
- pytest（仅测试）

## 5. 可复跑探测

命令：

```bash
python tools/ci/indep_toolchain_probe.py
python tools/ci/indep_toolchain_probe.py --detect-only --json   # 只探测本机事实
```

默认写入 `reports/light_indep/0f_toolchain_probe.json`；退出码 0 表示探测跑完并给出结论（含结论 C/no），2 表示用法/内部错误。本机实测输出：

- `decision=B`、`selected_scheme=B`；
- `probes.minimal_ir_to_exe.ok=true`（私有 clang + lld-link，清洗 PATH，退出码 42）；
- `probes.native_leg_no_clang.ok=false`（当前代码仍依赖系统 clang，需 1A 接线）；
- `probes.native_leg_bundled_toolchain.ok=true`（清洗 PATH + 临时随包 clang，`hello.light` 输出 `hello-0f`）；
- `llvm_libs.scheme_a_ready=false`（缺 libLLVM/lld 可链接开发库）；
- `mbedtls.available=false`（标“需安装开发包，未验证”）。

## 6. 未验证 / 降级项 / 剩余风险

1. **POSIX（Linux/FreeBSD/macOS）随包工具链包体与无 clang 行为：未验证**。仅 Win-x64 实测；需在各平台构建机按同法测量（clang + ld.lld 体积、crt/系统库搜索、glibc 基线）。
2. **mbedTLS：未验证**。本机缺头/库，只给出构建机依赖与链接参数口径；1B/3C2 需安装开发包后产出静态库并验证 `-DLIGHT_TLS_MBEDTLS` 链接与 `dv_tls_backend()=="mbedTLS"`。
3. **客户机同时无 Windows SDK/MSVC 的干净场景：未验证**。本机能编译 `runtime_typed.c` 依赖本机 SDK/MSVC 绝对路径；1B 预编译运行时后应由 1D 在无 SDK 客户镜像复验（并评估 lld-link 所需系统导入库的随包/系统供给）。
4. **编译 hello 峰值内存：未实测**，D9-5 为初版上限，待 0E/1D 计量复核。
5. **macOS codesign/架构与 Linux glibc 版本基线：未验证**。
6. **当前 `compiler.py` 尚未接入随包工具链**：本机“无 clang 现有 native 腿”对照失败即证据；1A 必须完成接线，期间不得把本探测通过等同于客户 M1 验收通过。
7. 随包工具链许可证/SBOM 需在 1B/4F 发布链落盘并复核（本卡只给出清单口径）。

## 7. 若 A/B 均不可行时的 M1 重估建议（方案 C 口径，本次未触发）

1. M1 范围重估：仅在“随包私有工具链可编译最小 hello”路径打通后放行 M1a；**不得静默改为要求客户安装 clang**。
2. 若 1A 预算内无法接入随包工具链：把 M1a 收窄为构建机验证（带系统 clang）+ 明确标“未通过客户干净机验收”，并新增/调整 ADR 重排阶段 1。
3. 不把 PyInstaller 打包解释器或“客户装 clang”计作 D9 达成；客户机无 Python 无 clang 为硬约束。

## 8. 补丁建议（本卡 paths 外共享文件，交集成负责人/后续卡）

- `src/llvm/compiler.py`（1A）：
  - `find_clang()` 优先返回 `$LIGHT_HOME/toolchain/<target>/bin/clang(.exe)`（或显式 `LIGHT_TOOLCHAIN_DIR`），其次再回退系统 clang；
  - 链接步骤显式传入随包 `lld-link`/`ld.lld`（如 Windows `-fuse-ld=lld` 并定位同目录 lld-link，POSIX `--ld-path=<随包 ld.lld>`），不依赖 PATH；
  - 定位/校验 manifest 的 `runtime_abi_tag`、`target_triple`、SHA256；
  - 客户包路径优先使用 1B 预编译的 `runtime_typed` 目标文件，不再在客户机编译 `runtime_typed.c`。
- `src/llvm/compiler.py` + `runtime_typed.c`（1B/3C2）：
  - POSIX 编译 `runtime_typed.c` 传 `-DLIGHT_TLS_MBEDTLS`，链接追加静态库优先的 `-lmbedtls -lmbedx509 -lmbedcrypto`（现有 `get_link_libs()` 只有 `-lm -pthread`）；
  - Windows 保持 Schannel 系统库 `-lws2_32 -lsecur32 -lcrypt32 -lshell32`。
- 以上仅为建议，本卡未改产品实现。
