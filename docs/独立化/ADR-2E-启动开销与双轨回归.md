# ADR-2E：启动开销与双轨回归（阶段 2 收敛）

- 任务卡：T-1858（light，medium）
- 状态：已实现门禁脚本、基准报告与双轨回归报告（当前宿主 macOS 实测通过本机门禁；Windows/Linux 未验证；lightharness 默认原生路径缺口按 2F 收窄）
- 依赖：ADR-1D（M1b 门禁）、ADR-2B（原生 runner 与初版基准）、ADR-2C（最小可用集）、ADR-2D（默认切换与 CLI 兼容）
- 产出：`tools/ci/indep_gate_2e.py`、`reports/light_indep/2e_bench.json`、`reports/light_indep/2e_regression.json`、`tests/test_light_indep_2e.py`

## 1. 目标与口径（复用 ADR-0E，只收紧不放宽）

1. 复用 ADR-0E 测量脚本口径：hello 源固定 `印("你好，世界")\n` → 期望 stdout `你好，世界\n`；每个样本为独立子进程墙钟毫秒；nearest-rank 百分位；同机同平台对照（src vs X/llvm-typed）。
2. 固定采样：原生 hello 30 样本（预热 3）、src 20 样本（预热 1；落实 0E §7 “2E 复测 src 样本量 ≥20”）；每个样本校验退出码，正式采样前校验 stdout。
3. 阈值逐项沿用 ADR-0E 初版上限（`BUDGET_CAPS`，不得上调）：

| 指标 | 阈值 | 判定 |
|---|---:|---|
| 原生 hello 冷启动 P50 | ≤ 50 ms | 绝对上限 |
| 原生 hello 冷启动 P95 | ≤ 500 ms | 绝对上限 |
| 相对门槛 | 原生 P95 ≤ 1.2 × 同机 src P95 | 相对底线 |
| hello 原生可执行 | ≤ 1 MiB | 包体单文件上限 |
| hello 进程峰值 RSS | ≤ 32 MiB（32,768 KiB） | 内存上限 |
| 包体可测子合计 | ≤ 15 MiB（发行）/ 40 MiB（解压） | 0E 初版下界核对 |

4. 门槛不高于切换前实测：报告读取 `tools/ci/test_baseline_snapshot.json#startup_gate` 中同平台实测门槛作为 `pre_switch_reference`，要求 `1.2 × 当前 src P95 <= 切换前实测 threshold_ms`；该条件纳入 `gate.passed`。
5. 内存采用更稳口径复测：改用 `/usr/bin/time -l`（macOS，字节→KiB）/`-v`（Linux，KiB）取子进程峰值 RSS（原生 5 次样本），修正 0E 中 `wait4 ru_maxrss` 抖动；`wait4` 结果仅作 fallback 并在报告注明。原生与 src 均记录峰值 RSS 原始样本/方法。
6. 包体复用 0E 可测组件口径：hello exe + runtime 对象/源码 + stdlib `.light` + mbedTLS 静态库（从 `reports/light_indep/1b_manifest.json` 读取对象/静态库大小）；独立编译器本体未随工作树，列为 `missing`/未验证，不伪造数字，不写“完整”。1D 独立归档含私有 clang 工具链，属于 D9 上限口径，报告以 `reference_1d_archive` 单独记录，不混同为 0E 组件子合计，也不据此放宽 0E 上限。

## 2. 基准实测结果（macOS x86_64，当前宿主）

> 精确数字与原始样本见 `reports/light_indep/2e_bench.json`（schema `light.indep.2e_bench/v1`）。原始样本完整落盘（`samples_ms` / `native_rss_samples` / `src_peak_rss_kb`），`check-report` 可从原始样本复算全部统计与门禁。

| 指标 | 实测 | 门槛/对照 | 结果 |
|---|---:|---:|---|
| 原生 hello 冷启动 P50（n=30，预热 3） | 21.830 ms | ≤ 50 ms | 通过 |
| 原生 hello 冷启动 P95（n=30） | 27.682 ms | ≤ 500 ms | 通过 |
| 原生 hello 冷启动范围 | min 17.560 / max 33.194 ms | — | — |
| src 冷启动 P50（n=20，预热 1） | 4454.704 ms | — | 同机对照 |
| src 冷启动 P95（n=20） | 5999.884 ms | 相对门槛 1.2× = 7199.861 ms | 通过 |
| 切换前 0A 实测门槛（macOS） | — | 12,015.4 ms（src P95 10,012.8，12 样本） | 7,199.861 ≤ 12,015.4，通过 |
| 原生 hello exe | 348,520 B | ≤ 1,048,576 B | 通过 |
| 原生 hello 峰值 RSS | 1,156 KiB（5 次：1144/1144/1156/1144/1144） | ≤ 32,768 KiB | 通过 |
| src 峰值 RSS（参考） | 78,964 KiB | — | 仅记录 |
| 包体可测子合计 | 4,083,870 B（≈3.9 MiB） | ≤ 15,728,640 B（发行）/ ≤ 41,943,040 B（解压） | 通过（未含独立编译器本体） |

- 包体可测子构成：hello exe 348,520 B + `runtime_typed.o` 378,776 B + `runtime_typed.c` 698,260 B + `stdlib/*.light` 121 文件 1,365,826 B + mbedTLS 三个静态库 1,292,488 B = 4,083,870 B；`compiler_binary_bytes` 未随工作树，列 `missing`/未验证（`package_size.complete=false`）。
- Windows / Linux：`status="未验证"`，无实机数据，不伪造数字，不参与本机通过判定。
- 1D 归档参考（macOS）：压缩包 72,288,306 B / 解压 224,875,192 B，均在 1D D9 上限内（`within_d9_archive_limit=true` / `within_d9_uncompressed_limit=true`）；与 0E 组件子合计口径不同，仅记录参考。

## 3. 阶段 2 双轨回归门禁

### 3.1 轨道 A：旧路径（显式 `--backend src`）无新增红

- **lightharness**：跑旧路径 smoke（`运行.py examples/冒烟.light --backend src`）与 0G 复跑口径的代表性子集 `tests/unit/test_native_distribution_entry.py`（T-1247，8 项），均通过、无新增红。
  - 0A 全量基线为 4406 collected / 4250 passed / 120 failed+7 errors（127 known_red，约 39 分钟）；2E 自动门禁未重跑全量，报告中 `baseline_full.rerun=false, status="未验证（全量未重跑）"`，不写全量通过。
- **lightplugin**：用旧 `运行.py` 逐条重跑全部 `插件/*/测试_*.light`（80 文件，4 并发）并与 0A 基线 known_red（6 条：团队界面 + 5 个桌面/浏览器驱动）逐项比对：`new_red_files=[]`、`no_new_red=true`；`smoke.sh` 5/5 通过（含缺陷探针排除口径）。
- 旧路径以显式 `--backend src` 固定为轨道 A；这是 D7 永久保留的兼容开关，确保阶段 2 默认切换不破坏既有业务回归判定。

### 3.2 无 Python 路径冒烟

`tools/ci/indep_gate_2e.py` 内置 `run_no_python_smoke`（不新增卡外文件）：

- 构造仅含记录型 Python shim（`python`/`python3`/`py`，命中即记录并 fail 127）的 `PATH`，清空 `PYTHONHOME`/`PYTHONPATH`，用绝对解释器启动 `cli/light.py`；
- 显式 `run --backend llvm-typed hello.light`、`compile --backend llvm-typed hello.light`、直接执行产出产物，全部 rc=0 且 stdout 正确；shim 日志为空（**0 命中**）；
- 若工作树含 ADR-2D 的 `default_backend_for`/`m1b_default_switch_allowed` 且当前平台 M1b 允许默认切换，则额外验证默认 `run`/`compile` 路径同样 0 命中；若基线尚未合入 ADR-2D，报告如实记录 `default_path.tested=false`（理由：depends T-1857 未合入该基线），显式 llvm-typed 用例已验证无 Python 路径。

### 3.3 默认切换前后差异（记录到 `2e_regression.json#tracks.default_switch`）

- **before**（阶段 2 切换前，0A/0E 基线）：`run`/`compile` 默认均为 `src`，默认路径需要 Python。
- **after**（D7 / 1D M1b 门禁）：macOS `llvm-typed`（X/Y）；Windows/Linux 因 M1b 未验证保持 `src`（不切默认）。
- **实测差异（显式对照，避免被默认切换状态遮挡；结果完整记录在 `2e_regression.json#tracks.default_switch.observed_differences`）**：
  - `lightharness/运行.py examples/冒烟.light --backend src`：rc=0，输出“自包含 stdlib 冒烟测试通过”；
  - 同命令 `--backend llvm-typed`：本次 T-1858 基线实测在 60s 内未完成（报告如实记 `timed_out=true, exit_code=null`，不伪造报错文案），说明原生闭包路径在 lightharness 自带 stdlib 上存在明显额外编译开销/兼容缺口；
  - 最小诊断 `cli/light.py run --stdlib-dir <lightharness>/stdlib --backend llvm-typed diag.light`（只 `从 字符串处理 导入 拼接`）：rc=1，报当前 worktree `stdlib/字符串处理.light` 是 decl 0 空壳（实现在同名 `.py`），原生腿不加载 Python 实现；历史基线/合入 2C 后已知同类缺口会表现为 `NativeImportError: '字符串处理' 导入了 Python 生态/标准库模块 're'`（lightharness 自带 stdlib 尚未切到 2C 纯光明最小集/闭包未覆盖）；
  - 含义：旧 `运行.py` 未显式传 `--backend src` 时，在 macOS 默认切换后会走 X 并触发上述缺口；旧路径回归门禁以显式 `--backend src` 守住无新增红，默认原生对 lightharness 全量闭包的覆盖交 ADR-2F/M4 继续收敛，不在本卡修改业务代码掩盖。
- 若工作树已含 ADR-2D 默认切换，报告会额外记录 `default_runner_observation`（默认调用 `运行.py` 的实际 rc/stderr tail）。

## 4. lightharness 修改预算核对（0G D10）

- 预算：`≤ 10 文件 / ≤ 500 行`（不含生成的标准库同步）；超预算必须另立 ADR 评审并记录，不得借用本预算。
- 0G 规划：9 文件 / 460 行（`planned_check.passed=true`、`over_budget=false`）。
- 实际只读统计（相对 0A 基线 commit `6bb67e6e...` 的已跟踪 diff + 未跟踪文件）：当前 lightharness 工作区有 2 个既有无关 docs 改动（本卡未修改），计入后 2 文件 / 140 行，仍在预算内（`within_budget=true`、`review_required=false`）。
- 若后续实测超限：`check_modification_budget` 判 `over_budget=true` / `review_required=true`；未提供评审记录时门禁 `passed=false`，报告记录需另立 ADR 评审。

## 5. 反跑与防造假门禁

- `python3 tools/ci/indep_gate_2e.py --self-test`：校验统计口径、正常过阈值、改慢/内存超/exe 超/放宽阈值/切换前门槛收严均判红、预算超限规则。
- `python3 tools/ci/indep_gate_2e.py --reverse-check`：以已提交基准报告为正常输入，构造变异：原生样本统一 +100,000 ms（必超相对/绝对门槛）、峰值 RSS 超限、放宽 P95 阈值；要求正常 passed、三个变异全部判红，`turned_red=true` 才 exit 0。
- `python3 tools/ci/indep_gate_2e.py --check-report`：从 `2e_bench.json` 的原始 `samples_ms` 复算统计与门禁；样本被改慢、统计与原始样本不一致、阈值被放宽、`passed` 宣称与复算不符均 exit 1。
- `tests/test_light_indep_2e.py` 覆盖：与 0E 阈值逐项一致、报告 schema/原始样本复算、平台未验证标记、反跑与变异判红、预算超限评审、无 Python 冒烟实跑、回归报告门禁/基线 known_red 对照/文档自动化命令。

## 6. 未验证 / 降级项与剩余风险

| 项 | 状态 | 说明 |
|---|---|---|
| Windows / Linux 启动、包体、内存、回归 | **未验证** | 无该平台实机，报告标 `未验证`，不伪造数据；M1b 未过前不切默认 |
| lightharness 全量 pytest（4406 collected / 127 known_red） | **未验证（未重跑）** | 约 39 分钟超出 2E 自动门禁时间盒；仅重跑 T-1247 8 项 + smoke，全量沿用 0A 基线已知红清单 |
| lightharness 默认原生路径冒烟 | **已知缺口（记录）** | 显式 llvm-typed 下自带 stdlib 导入 `re` 报 NativeImportError；旧路径以显式 src 兼容开关无新增红，默认原生闭包覆盖交 2F |
| `compiler_binary_bytes` 包体组件 | **未验证** | 独立编译器本体未随工作树；报告 `package_size.complete=false`，未写完整通过 |
| 1D 独立归档 vs 0E 组件口径 | **口径差异（记录）** | 1D 归档含私有 clang 工具链，72 MB/224 MB 按 1D D9 上限判定通过；0E 15/40 MiB 仅用于可测组件子合计 |
| 默认切换代码是否已在本卡基线 | 如实记录 | T-1858 基线未合入 T-1857 时，`default_switch.worktree_has_2d_default_switch=false`、无 Python 冒烟默认路径标未验证；显式 src/llvm-typed 对照与 D7 策略已记录，合并后重跑脚本会自动验证默认路径 |

## 7. 自动化命令与日志

```sh
python3 tools/ci/indep_gate_2e.py bench          # 基准 → reports/light_indep/2e_bench.json
python3 tools/ci/indep_gate_2e.py regression     # 双轨回归 → reports/light_indep/2e_regression.json
python3 tools/ci/indep_gate_2e.py all            # 上述两步
python3 tools/ci/indep_gate_2e.py --self-test    # 口径/反跑规则自检
python3 tools/ci/indep_gate_2e.py --reverse-check # 变异改慢/超限/放宽阈值必须判红
python3 tools/ci/indep_gate_2e.py --check-report # 原始样本复算报告门禁
python3 -m pytest -q tests/test_light_indep_2e.py
```

本卡只改 `paths` 允许的文件：`tools/ci/indep_gate_2e.py`、本 ADR、两份报告与 `tests/test_light_indep_2e.py`；不修改 lightharness/lightplugin 业务代码、`cli/light.py`、`src/llvm/*` 等共享文件。lightharness 侧若需 runner 过渡/闭包补齐，另按 0G 预算与 2F 范围处理。
