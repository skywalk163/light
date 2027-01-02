# ADR-2D：默认后端切换与 CLI 兼容（D7 矩阵 / 0G 别名契约）

- 任务卡：T-1857（light，P0/high）
- 状态：已实现 CLI 默认切换、平台 M1b 门禁、显式 `--backend src` 兼容与迁移文档；当前宿主 macOS x86_64 已按 1D 报告启用默认切换，Windows/Linux 因 M1b 未验证保持 `src`
- 依赖：ADR-1D（M1b 报告与发布门禁）、ADR-2A（执行形态与 X/Y 定义）、ADR-2B（原生 runner 核心）、ADR-2C（最小可用集）

## 1. 决策与默认矩阵（D7）

| 命令 | 该平台 M1b 已通过（当前仅 macOS） | 该平台 M1b 未通过/未验证（Windows/Linux） |
| --- | --- | --- |
| `light run` / `light 运行` | 默认 **X**：原生编译执行（`llvm-typed`，别名 `native`） | 保持默认 `src`（不强行切换） |
| `light compile` / `light 编译` | 默认 **Y**：原生 `llvm-typed` 可执行产物 | 保持默认 `src`（生成 `.py`） |
| `--backend src` | **永久保留**，显式固定走 Python 解释/生成，不随默认值变化 | 同左 |
| `--backend native` | `llvm-typed` 的一等别名 | 同左 |

- X 与 Y 是同一生产路径：`src.llvm.compiler.compile_light_typed`；`run` 的 X 入口通过 `src.indep.native_runner.run_native_args` 编译到临时目录并执行产物，退出码与输出直通、`--` 之后用户实参原样传递。
- 该平台 M1b 未通过前**不得在该平台执行默认切换**：切换逻辑不是写死平台常量，而是优先读取
  `reports/light_indep/1d_m1_report.json` 的
  `m1b.release_policy.per_platform_default_switch_allowed`（权威门禁），报告缺失时才回退到
  `{'macos': True, 'windows': False, 'linux': False}` 的已验证常数。当前 1D 报告：
  `macos=true`（passed），`windows=false` / `linux=false`（`未验证`）。
- `cli/light.py` 中 argparse 的 `default='src'` 字面量保留为阶段 0 静态契约（`test_light_indep_0e.py` 依赖），真正的动态默认在 `main()` 解析后按 `_argv_has_explicit_backend(argv)` 判定：用户未显式传 `--backend` 时调用 `default_backend_for(command)`；显式传参始终优先。

## 2. CLI 兼容面（ADR-0G D10）

### 2.1 `--backend src` 永久保留与缺 Python 诊断

- 帮助（`light run --help` / `light compile --help`）与主 epilog 明确标注 `--backend src` 永久保留且“需要 Python”。
- 显式 `--backend src` 时检查 Python 运行环境；不可用时在 stderr 输出明确缺依赖错误（包含 `--backend src`、“需要 Python”、“未找到可用的 Python（缺依赖）”），退出码 1，不伪装成功。测试通过环境变量 `LIGHT_NO_PYTHON=1` 模拟无 Python 环境。
- 默认路径（M1b 通过平台的 `run`/`compile`，即 X/Y）不得隐式启动 Python 子进程：CLI 只调用原生编译链并直接执行产物；在仅含记录型 Python shim 的 `PATH` 下默认 `run` 与 `compile` 均成功且 shim 命中数为 0（`tests/test_light_indep_2d.py`）。

### 2.2 帮助与诊断

- `light run` 帮助说明默认按 D7 在该平台 M1b 通过时走原生 X，未通过平台保持 `src`，并说明 `--stdlib-dir` 在原生后端同样有效。
- `light compile` 帮助说明默认为原生产物（Y），`--backend src` 才生成 `.py`。
- 主 `--help` 示例更新为默认原生运行/编译与 `--backend src` 旧契约示例。

### 2.3 `--stdlib-dir` 契约（run 专属）

- 仅 `run` 注册 `--stdlib-dir`（默认 `None`），其他子命令传入由 argparse 以退出码 2 拒绝。
- 原生路径同样遵守 0G 契约：有效显式目录作为模块搜索第一优先级（cwd/脚本目录同名模块不得遮蔽）；无效目录回退探测链且不报错、不改退出码。
- `--` 之后实参不进入 argparse，`--stdlib-dir` 与 `--backend` 不会被脚本实参污染。

### 2.4 入口与中文别名

- 控制台入口 `light` = `cli.light:main`；`lightc` = `cli.lightc:main`（旧版编译器兼容入口，文件与行为冻结：默认编译同名 `.py`，仅 `--run` 执行，无子命令，不引入 `--stdlib-dir`）。
- 中文子命令别名（`运行`/`编译`/`检查`/`测试`/`格式化`）只替换第一个非选项 token，与英文子命令逐字等价（含退出码）；默认后端选择同样适用于 `运行`/`编译`。
- 无子命令时 `light` 打印帮助并退出 1。
- lightharness / lightplugin 现有调用 `sys.argv=['light','run','--stdlib-dir',<stdlib>,<entry>]` 的形态保持兼容。

## 3. 迁移与验收

- 用户/脚本迁移说明见 `docs/迁移指南-默认后端切换.md`，变更记录见 `CHANGELOG.md`。
- 本卡验收测试：`tests/test_light_indep_2d.py`，覆盖 D7 默认矩阵与 M1b 报告/回退门禁、默认 run/compile 走 X/Y、cwd 干净 PATH 下 Python shim 0 命中、显式 `--backend src` 旧契约及无 Python 错误、原生 `--stdlib-dir` 优先/回退/非 run 拒绝、中文别名、`lightc` 旧契约、文档/CHANGELOG 与 0E 静态默认字面量保持。M1b 未通过平台上默认切换用例显式 skip 并记录“未启用默认切换”，不把未验证平台当成已切换。
- 已知阶段 0 回归口径：`tests/test_light_indep_0g.py` 的 3 个 stdlib 地砖用例按旧默认 `src` 断言 cwd poison，切换后应随“默认值变更”更新为显式 `--backend src`（本卡 paths 不含该测试文件，未在此卡内改写）；`tests/test_light_indep_0e.py::test_package_size_and_budget` 的 `runtime_typed.c` 字节数在进入本卡前的 base 即已漂移（68 万字节基线问题，与本卡 CLI 改动无关）。
