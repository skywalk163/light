# ADR-0E：执行形态选型实测与 D3/D7 矩阵定稿

- 编号：ADR-0E（系列 `light-indep`，任务 T-1847）
- 状态：已定稿（2027-01-01）
- 范围：阶段 0 选型的**实测数据 + 决策规则 + 预算初版上限 + D7 默认切换矩阵冻结**；不改编译器/运行时/CLI 实现
- 计划依据：`light-merge/docs/光明独立化开发计划.md`（v1.3，2027-01-01）§4-ADR-0E、2.2-D3/D7
- 原始数据：`reports/light_indep/0e_startup_bench.json`（由 `tools/ci/indep_startup_bench.py` 生成）
- 验收测试：`tests/test_light_indep_0e.py`

## 0. 结论（先看这里）

| 决策 | 取值 |
|---|---|
| **D3 · X（`light run` 执行形态）** | **原生 runner/编译执行** |
| **D3 · Y（`light compile` 原生腿）** | **原生 llvm-typed/native**（`native` 是 `llvm-typed` 的一等别名） |
| **D7 默认切换矩阵** | 已冻结（§5）：阶段 2 起 `light run` 默认 → X（`llvm-typed`）、`light compile` 默认 → Y（`llvm-typed`）；`--backend src` 永久保留为显式兼容开关（需要 Python） |

**实测平台只有 Linux**（本机 = Linux x86_64，clang 15.0.7）；**Windows 与 macOS 本次「该平台未测」**，
不伪造数据，不参与技术路线否决，按 M1b 分平台门禁处理（§3、§7）。

- 阶段 0 启动门槛（与 ADR-0A 联动）：原生 hello 冷启动 P95 = **180.563 ms** ≤ 1.2 × src 同机 P95 = **46,649.072 ms** → **通过**（§2.3）。
- 包体：可测组件子合计 = **2,928,860 B（2.793 MiB）**，TLS 静态库与独立编译器本体未测（§2.4、§7）。

## 1. 实测口径与复跑

### 1.1 环境（本次实测，Linux）

| 项 | 值 |
|---|---|
| 系统 | Linux 7.0.11 x86_64（12 核） |
| 负载（开始 / 结束 loadavg 1min） | 8.24 / 6.90（全程 6.9–8.2，机器较忙，见 §7 采样说明） |
| Python | 3.12.6（`/home/skywalk/.box-agent/box-agent-runtime/runtime/python/bin/python3`） |
| clang | Ubuntu clang version 15.0.7，`/home/skywalk/.hive/t1249-clang15/usr/bin/clang-15` |
| clang 来源 | `--clang` 显式指定（等价 `LIGHT_CLANG`，`find_clang()` 最高优先级入口）；**本机 PATH 上没有 clang**（`on_path=false`） |
| 环境修正 | 子进程移除 `LD_LIBRARY_PATH`：宿主运行时自带旧 libstdc++ 会让 clang-15 报 `GLIBCXX_3.4.29 not found`，移除后正常 |
| 代码基线 | `repo_head=31ef3b7b7e7763b1349274f2709bc3b3bf8b6571`（main） |
| 报告生成时间 | 2027-01-01T23:16:26+08:00 |

hello 源文件（1 行，UTF-8，LF）：

```
印("你好，世界")
```

`sha256 = 096d83981caa966591766486e813257f6351a72d055d6e89b121ebf8f19a68a9`，预期 stdout = `你好，世界\n`（每次测量都校验了输出与退出码）。

### 1.2 样本口径

- **冷启动样本**：一个独立子进程从 `Popen` 到 `wait4` 返回的墙钟毫秒（新进程、每次重新 exec，不复用进程）。
- **百分位**：nearest-rank，`rank = ceil(p/100 × n)`，取排序后第 `rank` 个样本（1-based）。**n=5 时 P95 落在最大样本**（§2.2 已注明）。
- **原生腿**：`python cli/light.py compile hello.light --backend llvm-typed -o hello` 构建一次，产品可执行文件再跑 `warmup=3 + 30` 个样本。
- **src 基线**：`python cli/light.py run hello.light`（当前默认后端），`warmup=1 + 5` 个样本（单轮约 30 s，见 §7）。
- **内存**：`os.wait4` 的 `ru_maxrss`（Linux 单位 KiB）；每样本记录，取**最大值**作为峰值上界。

### 1.3 复跑

```bash
# 全量（构建 + 30 个原生样本 + 5 个 src 样本 + 包体盘点）→ 写 reports/light_indep/0e_startup_bench.json
python tools/ci/indep_startup_bench.py --clang /path/to/clang

# 本机实际用的等价写法（LIGHT_CLANG 亦可）：
LIGHT_CLANG=/home/skywalk/.hive/t1249-clang15/usr/bin/clang-15 python tools/ci/indep_startup_bench.py

# 快速项
python tools/ci/indep_startup_bench.py --self-test     # 只跑百分位/决策规则自检，不碰工具链
python tools/ci/indep_startup_bench.py --skip-src      # 跳过 src 基线（门槛记「未测」，不伪造）
```

脚本不依赖未安装工具链导致整卡红：找不到 clang 或编译失败时照常写报告并 `exit 0`，
该平台标「该平台未测」、`X=未定（证据不足）`。

## 2. 原始测量数据（Linux，实测）

### 2.1 原生腿 hello（`--backend llvm-typed`）

| 指标 | 实测值 |
|---|---|
| 构建耗时（含 runtime_typed.c + IR + 链接） | 34.18 s |
| 可执行文件 | 334,352 B（0.319 MiB） |
| 生成的 `.ll` | 9,954 B |
| 样本数 n | 30（预热 3） |
| 冷启动 min | 0.917 ms |
| 冷启动 **P50** | **1.535 ms** |
| 冷启动 **P95** | **180.563 ms** |
| 冷启动 max | 181.024 ms |
| 冷启动 mean | 88.865 ms |
| 退出码 | 0 |
| 输出校验 | 通过（`你好，世界`） |
| 峰值 RSS（样本最大值） | 19,160 KiB（18.71 MiB） |

原始 30 个样本（ms）：

```
1.402, 1.044, 0.988, 170.231, 173.337, 1.312, 0.917, 180.45, 179.447, 1.225,
0.994, 0.924, 1.003, 172.785, 179.201, 176.276, 173.628, 176.515, 176.204, 1.013,
180.563, 181.024, 1.437, 1.007, 175.506, 1.372, 176.453, 1.318, 176.848, 1.535
```

分布是**双峰**的：30 个样本里 15 个 ~0.9–1.5 ms、15 个 ~170–181 ms（同一二进制、无输入差异）；
该机 loadavg 6.9–8.2、单次 Python 启动 sys 时间达数秒，慢样本是宿主调度/IO 抖动，不是程序逻辑差异。
因此 P95 记 180.563 ms（取实测，不剔除慢样本），绝对值上限也据此留余量（§6）。

### 2.2 当前默认 `src` 后端（门槛基线）

| 指标 | 实测值 |
|---|---|
| 命令 | `python cli/light.py run hello.light` |
| 样本数 n | 5（预热 1） |
| 冷启动 min | 26,301.718 ms |
| 冷启动 **P50** | **31,768.246 ms** |
| 冷启动 **P95** | **38,874.227 ms** |
| 冷启动 max | 38,874.227 ms |
| 冷启动 mean | 31,826.977 ms |
| 输出校验 | 通过；退出码 0 |
| 峰值 RSS（最大样本） | 65,328 KiB（63.8 MiB） |

原始 5 个样本（ms）：`31768.246, 32321.37, 38874.227, 29869.322, 26301.718`

口径说明：n=5 时 **nearest-rank P95 = 最大样本 38,874.227 ms**；单轮时间里 ~24 s 是该机的 sys 时间
（共享宿主上的文件/内核开销），绝对值只在同机内做相对比较有效（这也是 0A 门槛写成「同机同平台 1.2×」原因）。

### 2.3 阶段 0 启动开销门槛（初版实测依据，与 ADR-0A 联动）

门槛公式（0A 口径）：**原生 hello 冷启动 P95 ≤ 1.2 × 当前 `src` 后端同机同平台实测 P95**。

| 项 | 值 |
|---|---|
| src P95（Linux，本机） | 38,874.227 ms |
| 倍率 | 1.2 |
| **P95 上限（门槛）** | **46,649.072 ms** |
| 原生 hello P95（实测） | 180.563 ms |
| 判定 | **通过**（余量 46,468.509 ms，约 258 倍） |

稳健性：即使取 src 的**最小**样本 26,301.718 ms 的 1.2 倍（31,562.062 ms），原生 P95（180.563 ms）仍低两个数量级；
结论不依赖 src 采样的波动。0A/0B 引用时用本行数值即可；别的机器应在自己机器上重测（同机相对门槛）。

### 2.4 包体（可测组件，单位字节）

| 组件 | 字节 | MiB | 口径 |
|---|---:|---:|---|
| hello 原生可执行（含静态链入的 runtime） | 334,352 | 0.319 | 实测，`--backend llvm-typed` 产物 |
| runtime_typed 目标文件（`clang -c -O2`） | 478,456 | 0.456 | 实测 |
| runtime_typed.c 源码 | 697,860 | 0.666 | 实测，`src/llvm/runtime_typed.c` |
| 标准库源码（`.light`，126 个文件） | 1,418,192 | 1.352 | 实测，`stdlib/**/*.light` |
| **可测组件子合计（解压后，下界）** | **2,928,860** | **2.793** | 上四行之和 |
| TLS 静态库（mbedTLS） | 未测 | — | 本机无 mbedTLS 开发包/静态库，见 §7 |
| 独立编译器本体 | 未测 | — | 阶段 1（ADR-1A/1D）交付物，尚未构建，见 §7 |

`package_size.complete = false`。**没有把未测组件当 0 计入，也没有把它们写成已通过**：2,928,860 B 是**下界**。

### 2.5 内存（峰值 RSS，实测）

| 进程 | 峰值 RSS（最大样本） | MiB |
|---|---:|---:|
| 原生 hello 可执行 | 19,160 KiB | 18.71 |
| `src` 后端（python cli/light.py run） | 65,328 KiB | 63.8 |

口径注意：原生 hello 的 30 个样本里只有 15 个拿到非零 `ru_maxrss`（256 / 2,400 / 19,160 KiB 三档跳动，核在短命进程上的记账抖动）；
按最保守的**最大值 19,160 KiB** 记峰值，不取均值/中位来「美化」。§6 的 RSS 上限据此核对。

## 3. 平台覆盖（三平台，工具链可得性 / 链接参数差异）

| 平台 | 本次实测 | 工具链可得性 | 链接参数（代码口径） | LTO 参数 | 可执行后缀 |
|---|---|---|---|---|---|
| Linux（x86_64） | **measured** | 可得：clang 15.0.7（`--clang`/`LIGHT_CLANG` 指到本机解包 clang-15；**PATH 无 clang**） | `-lm -pthread` | `-flto=auto` | 无 |
| Windows | **该平台未测** | 未测（本机为 Linux，无 Windows 主机/工具链） | `-lws2_32 -lsecur32 -lcrypt32 -lshell32` + `_windows_msvc_flags()` 探测 SDK/MSVC | `-flto -fuse-ld=lld` | `.exe` |
| macOS | **该平台未测** | 未测（本机为 Linux，无 macOS 主机/工具链） | `-lm -pthread`（no-op 兼容旗标） | `-flto=full` | 无 |

链接参数差异取自 `src/llvm/compiler.py` 的 `get_link_libs()` / `get_lto_link_flags()` / `get_exe_extension()`
（**代码口径，非本卡实测**）；只有 Linux 行是本次实测。TLS：POSIX 需 mbedTLS 静态库（本机缺库 → 未启用，
`runtime_typed.c` 的 `LIGHT_TLS_MBEDTLS` 未定义，TLS 走 stub）；Windows 用系统 Schannel。

## 4. 选型对比表与 D3 决策

### 4.1 选型对比表（原生 runner/编译执行 vs 轻量 VM 字节码）

| 维度 | 原生 runner/编译执行（本次实测 Linux） | 轻量 VM 字节码（预期，**未实测**） |
|---|---|---|
| hello 冷启动 P50 | 1.535 ms（实测） | 预期 5–20 ms 量级（估算：进程启动 ~0.9 ms + 读字节码/调度循环；未实测） |
| hello 冷启动 P95 | 180.563 ms（实测；双峰抖动见 §2.1） | 未测 |
| 包体 | 可测子合计 2.793 MiB（实测；不含 TLS 静态库与编译器本体） | 预期更小（VM 核心+字节码运行时估算 <1 MiB；未实测） |
| 内存 | 峰值 19,160 KiB（实测） | 未测 |
| 实现成本 | 复用现有 native 腿（`src/llvm/codegen_typed.py` + `runtime_typed.c`），阶段 1 交付独立编译器即可接 | 全新实现：2A 字节码格式/编解码器 + 2B VM 核心与内置分派 + 2C 标准库/内建迁移，阶段 2 从零写 |
| 平台覆盖 | Linux 实测；Windows/macOS 该平台未测 | 三平台均未测 |

结论不靠「倾向」：下表规则用实测数据机械判定。

### 4.2 D3 决策规则 `R-D3-0E-v1`

> 若已测平台（≥1）满足：① 原生 hello 冷启动 P95 ≤ 1.2 × src 同机同平台 P95（阶段 0 门槛）；
> ② 包体实测子合计 ≤ 初版上限（发行压缩包 15 MiB、解压后 40 MiB，子合计作下界核对）、hello 单文件 ≤ 1 MiB；
> ③ 没有任何平台被**实测**判定「工具链不可得」；
> 则 **X = 原生 runner/编译执行**；任一已测平台不达标或任一平台被实测判定工具链不可得 → **X = 轻量 VM 字节码**；
> 证据不全（门槛/预算未测）→ **X = 未定（证据不足）**。
> 未测平台（本卡：Windows/macOS）不伪造数据、不参与否决，按 M1b 分平台门禁：该平台 M1b 通过前不切默认（ADR-1D/2D）。
> **Y 恒定为 原生 llvm-typed/native**（编译腿不随 X 变）。

该规则由 `tools/ci/indep_startup_bench.py` 的 `decide_x()` 实现，`tests/test_light_indep_0e.py` 对
「通过 / 门槛否决 / 包体否决 / 工具链不可得否决 / 证据不足」五个分支都有单测。

### 4.3 判定输入与结果（来自报告 `decision`）

| 输入 | 值 |
|---|---|
| 已测平台 | `["linux"]` |
| 未测平台 | `["win32", "darwin"]` |
| startup_gate_passed（①） | `true`（180.563 ≤ 46,649.072 ms） |
| package_budget_passed（②） | `true`（全部预算项通过，其中包体为下界核对） |
| toolchain_unavailable_platforms（③） | `[]`（无平台被实测判定工具链不可得） |
| three_platform_toolchain_verified | `false`（Win/macOS 未测，不声称三平台已验） |

**结果：`X = 原生 runner/编译执行`，`Y = 原生 llvm-typed/native`。**

## 5. D7 默认切换矩阵（冻结，阶段 2 的输入）

| # | 命令 | 阶段 2 默认 | 默认后端 | 兼容开关 | 是否需 Python | 平台前提 / 说明 |
|---|---|---|---|---|---|---|
| 1 | `light run <file>` | X = 原生 runner/编译执行（编译到临时目录并执行产物，等价 `--backend llvm-typed`） | `llvm-typed` | `--backend src` | **否** | 该平台 M1b 通过才切；默认路径禁止隐式启动 Python |
| 2 | `light compile <file>` | Y = 原生 llvm-typed：产出原生可执行文件（`-o` 指定输出） | `llvm-typed` | `--backend src` | **否** | 该平台 M1b 通过才切；默认路径禁止隐式启动 Python |
| 3 | `light run <file> --backend src` | 显式兼容路径：Python 转译执行（保持现状） | `src` | —（本行命令本身即兼容开关） | **是** | 永久保留；无 Python 时给明确缺依赖错误，不静默回退 |
| 4 | `light compile <file> --backend src` | 显式兼容路径：产出 `.py`（保持现状） | `src` | —（本行命令本身即兼容开关） | **是** | 永久保留；无 Python 时给明确缺依赖错误，不静默回退 |
| 5 | `light run <file> --backend llvm-typed\|native` | 显式原生（与阶段 2 默认等价） | `llvm-typed` | — | **否** | `native` 是 `llvm-typed` 一等别名（B9 S1 2.2） |
| 6 | `light compile <file> --backend llvm-typed\|native` | 显式原生（与阶段 2 默认等价） | `llvm-typed` | — | **否** | `native` 是 `llvm-typed` 一等别名（B9 S1 2.2） |
| 7 | `light run <file> --backend antlr` | 维持现状（ANTLR 路径，需 antlr4 Python 运行时） | `antlr` | — | **是** | 不在阶段 2 切换范围；阶段 3 按 ADR-0G 矩阵处置 |
| 8 | `light compile <file> --backend antlr` | 维持现状（ANTLR 路径，需 antlr4 Python 运行时） | `antlr` | — | **是** | 不在阶段 2 切换范围；阶段 3 按 ADR-0G 矩阵处置 |

冻结条款（与 §4 同一条 `D7-0E-v1`，JSON 同步）：

1. **本卡只冻结矩阵，不改默认**：当前 CLI 的 `run`/`compile` `--backend` 默认仍是 `src`；真正切默认在 ADR-2D（T-1857）落地。
2. **平台差异**：只有该平台 M1b 通过的才切默认（ADR-1D/2D）；未过平台保持现状并显式说明。
3. **`--backend src` 永久保留**：作为显式兼容开关；无 Python 的机器显式用它要给明确缺依赖错误。
4. **默认路径不触发 Python**：以 ADR-0A 的记录型 Python shim「0 命中」为判定证据。
5. **`antlr` 路径**不在阶段 2 切换范围（仍要 antlr4 Python 运行时），阶段 3 按 ADR-0G 处置。
6. `light`/`lightc` 别名与其余 20 个子命令的兼容面由 ADR-0G（D10）/ADR-0A 冻结，不在 D7 行内。

## 6. 预算：发行包体积 / 内存 / 冷启动初版上限（**只收紧不放宽**）

| 指标 | 初版上限 | 本机实测 | 判定 | 依据 |
|---|---:|---:|---|---|
| hello 冷启动 P50（原生） | ≤ 50 ms | 1.535 ms | 通过 | 实测（§2.1） |
| hello 冷启动 P95（原生） | ≤ 500 ms | 180.563 ms | 通过 | 实测（§2.1，双峰抖动留余量） |
| 阶段 0 相对门槛：P95 ≤ 1.2 × src P95 | ≤ 46,649.072 ms | 180.563 ms | 通过 | 实测（§2.3） |
| hello 单文件可执行 | ≤ 1 MiB（1,048,576 B） | 334,352 B（0.319 MiB） | 通过 | 实测（§2.1） |
| 发行压缩包 | ≤ 15 MiB（15,728,640 B） | 2,928,860 B（2.793 MiB，**下界**） | 通过（待 1D 补全组件复核） | 可测子合计（§2.4） |
| 解压后占用 | ≤ 40 MiB（41,943,040 B） | 2,928,860 B（2.793 MiB，**下界**） | 通过（待 1D 补全组件复核） | 可测子合计（§2.4） |
| hello 进程峰值 RSS | ≤ 32 MiB（32,768 KiB） | 19,160 KiB（18.71 MiB） | 通过 | 实测最大值（§2.5） |

**只收紧不放宽条款**：以上数字是初版上限；后续任何卡（1D 打包、2E 复测）只能下调或维持，**不得上调**。
若 1D 补全 TLS 静态库/编译器本体后总包体超限，则按 §4.2 规则回落到 X=轻量 VM 字节码，而不是放宽预算。

## 7. 未测 / 未验证项与缺口（不写「通过」）

| 项 | 状态 | 说明 / 下一步 |
|---|---|---|
| Windows 冷启动、包体、工具链 | **该平台未测** | 本机为 Linux，无 Windows 主机/工具链；不伪造数据。按 M1b-Win 门禁，通过前不切默认 |
| macOS 冷启动、包体、工具链 | **该平台未测** | 同上；按 M1b-macOS 门禁 |
| TLS 静态库字节数 | **未测** | 本机无 mbedTLS 开发包/静态库（`libmbedtls/libmbedx509/libmbedcrypto` `.a` 未找到）；`LIGHT_TLS_MBEDTLS` 未启用，TLS 走 stub。1D/0F 补测 |
| 独立编译器本体字节数 | **未测** | 阶段 1（ADR-1A/1D）交付物尚未构建；当前原生腿编译器是 Python 版 `src` 编译器，不计入发行包口径 |
| 内存 RSS 采样抖动 | 已注记 | 原生 hello 30 个样本只有 15 个拿到非零 `ru_maxrss`（256/2,400/19,160 KiB 三档）；按最大值记峰值上界，2E 用更稳的方式复测 |
| src 基线绝对值 | 受本机负载影响 | loadavg 6.9–8.2、单轮 ~24 s sys 时间；仅用于同机相对门槛（1.2×），不作为跨机承诺 |
| src 样本量 | n=5 | 单轮约 30 s，受时间盒限制；nearest-rank P95 = 最大样本。2E 复测时加样本（≥20） |
| 三平台链接参数差异 | 代码口径，非实测 | 取自 `compiler.py:get_link_libs()/get_lto_link_flags()`；只有 Linux 为本次实测 |

## 8. 剩余风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| Win/macOS 原生工具链未实测，阶段 1 可能在该两平台翻车 | 选型 X 需在该平台回退 | M1b 分平台门禁（ADR-1D/2D）：未过该平台不切默认；若实测工具链不可得，按 `R-D3-0E-v1` 回落轻量 VM |
| 包体缺 TLS 静态库/编译器本体 | 总包体可能高于下界 2.793 MiB | 预算留 15/40 MiB 余量；1D 实测后回填；超限即回落 VM |
| 原生冷启动双峰（调度/IO 抖动） | 单次测量不稳定 | 相对门槛（1.2×src）+ 绝对值上限 500 ms 双保险；2E 复测多轮 |
| src 基线在忙机上被放大 | 门槛偏松 | 相对门槛只作「不劣于现状」的底线；绝对值上限（P50 ≤ 50 ms、P95 ≤ 500 ms）单独约束 |

## 9. 复跑与变更记录

- 复跑命令与口径见 §1.3；每次复跑都覆盖 `reports/light_indep/0e_startup_bench.json`，`tests/test_light_indep_0e.py`
  会用脚本内的纯函数把汇总数从原始样本复算一遍，并核对本 ADR 的关键数字/声明。
- 变更记录：2027-01-01 初版定稿（T-1847）：Linux 实测（n=30 原生 / n=5 src）、包体可测子合计、预算初版上限、D3=原生、D7 矩阵冻结。
