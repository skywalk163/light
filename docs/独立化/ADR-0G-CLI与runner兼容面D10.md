# ADR-0G：CLI / runner 兼容面与 D10

- **ADR 编号**：ADR-0G
- **决策项**：D10（CLI/runner 兼容面与修改预算）；并登记 D13 的 `native_stubs` 处理策略、衔接 D12 发布链
- **任务**：T-1849（系列 `light-indep`，并行；只出方案 + 清单 + 测试）
- **状态**：已决策（方案冻结）
- **日期**：2027-01-01
- **依据**：`light-merge/docs/光明独立化开发计划.md`（v1.3，2027-01-01）§4-ADR-0G、2.2-D10；本卡交付物与卡面口径

> 本卡**只出方案、清单与测试**，不在本卡实现 runner 替换、不改 `cli/light.py`、不改 `lightharness` / `lightplugin` 源码。需要改共享文件（`cli/light.py`、`src/*`）的补丁建议已在本文写明，交集成负责人另立卡执行。

---

## 1. 结论摘要

1. **CLI 实测是 24 个顶层子命令**，不是 22 个：卡面列出的 22 条全部存在，但 argparse 顶层还注册了 `run`（主执行入口）与 `feedback`（由 `feedback_collector.setup_feedback_subparser` 动态注册）。本 ADR 的矩阵**全量登记 24 行**（22 条卡面 + 2 条补录），逐行给出分类、归属与目标阶段，未省略任何一条；卡面 22 条以 `card_listed=true` 保持一一对应。
2. 24 条的分类收敛为：**独立无 Python 路径 14 条**（目标阶段 M1/M2/M4）、**保留为需 Python 的显式兼容 5 条**（`ai`、`test`、`repl`、`lsp`、`py2light`）、**后置或删除 5 条**（`doc`、`profile`、`tutorial`、`harness`、`feedback`）。卡面点名「不强行在 37 ADR 内承诺全部重写」的 `repl` / `lsp` / `test` / `doc` / `profile` / `ai` 全部落在非原生承诺区。
3. `--stdlib-dir` 冻结为：**仅 `run` 子命令注册**、默认 `None`、有效显式目录优先于 cwd 探测、无效目录回退探测而非报错、`--` 后用户实参不受影响；非 `run` 子命令传它由 argparse 退出码 2 拒绝。C 运行时/原生后端在 M2 必须沿用同名同语义。
4. `light` / `lightc` 双入口并存：`light` 为主入口（默认 `--backend src`）；`lightc` 为旧版编译器兼容入口，行为与参数面冻结。
5. 两个 Python runner 的替换路径明确：`lightharness/运行.py` 与 `lightplugin/运行.py` 都收窄为过渡适配层，**无 Python 验收入口只能是原生编译产物**（承接 T-1247 的 `src/原生入口.light` 与 `examples/运行Web服务器.light` 契约），不得以 Python 运行器充当通过证据。
6. `lightharness` 修改预算定稿：**≤ 10 文件、≤ 500 行**（不含生成的标准库同步）；本 ADR 规划 9 个文件、预估 460 行。
7. `native_stubs` 按 D13 三选一登记为**上游化**（过渡期保留 `native_stubs/gate0` 并标 `legacy_stub`，M3 末满足退出条件后删除），并与 D12 的 `build_native_release.py` 发布清单/校验字段衔接。
8. 测试基线快照只定义**复跑口径与 schema**；lightharness 侧 T-1247 基线在本机无兄弟仓依赖环境时记为「未验证」，不写通过。

---

## 2. CLI 兼容矩阵（24 行 = 卡面 22 + 补录 2）

### 2.1 口径差异（必须公开记录）

| 口径 | 数量 | 集合 |
| --- | --- | --- |
| 卡面声明 | 22 | `ai` `ast` `check` `compile` `doc` `fmt` `harness` `init` `install` `lsp` `patch` `pkg` `profile` `publish` `py2light` `repl` `spec` `symbols` `test` `tokens` `tutorial` `type-check` |
| `cli/light.py` 实际 argparse 顶层 | 24 | 上述 22 条 + `run` + `feedback` |
| 补录说明 | 2 | `run` 是主执行入口（顶层 `subparsers.add_parser('run', ...)`）；`feedback` 由 `src/feedback_collector.py::setup_feedback_subparser(subparsers)` 动态 `add_parser('feedback')` |

**处理方式**：矩阵以实际 24 条为全集校验（`tools/ci/indep_cli_matrix.py --check` 会静态解析 `cli/light.py` 与 `feedback_collector.py` 对拍），同时校验卡面 22 条集合完整存在。这样既不遗漏实际命令，也不改变卡面口径。

### 2.2 逐行分类（归属 / 目标阶段）

阶段口径：`M1` = ADR-1A..1D 原生编译最小闭环；`M2` = ADR-2A..2F 字节码/VM 与默认切换；`M4` = ADR-4A..4F 包生态与无 Python 验收；`compat` = 显式 Python 兼容（不承诺 37 ADR 内重写）；`defer` = 后置或删除（M4 后按保留/迁出/删除三选一）。机器可读版本见 `reports/light_indep/0g_cli_matrix.json`。

| 子命令 | 卡面 | 分类 | 归属 owner | 目标阶段 | 依据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| `run` | 否（补录） | 独立无 Python 路径 | runtime-vm | M2 | M1 先按 T-1247/ADR-1C 执行原生产物；M2 默认执行形态切换（ADR-2D/2E），argv/退出码/`--stdlib-dir` 口径不变 |
| `compile` | 是 | 独立无 Python 路径 | compiler-core | M1 | ADR-1A 原生驱动最小闭环首批；不再以生成 Python 文件为唯一产物 |
| `ast` | 是 | 独立无 Python 路径 | compiler-core | M1 | 随原生解析器输出结构化语法树 |
| `tokens` | 是 | 独立无 Python 路径 | compiler-core | M1 | 随原生词法器输出 token 流 |
| `spec` | 是 | 独立无 Python 路径 | compiler-core | M1 | 规格表读取/校验属纯数据操作，原生成本低 |
| `init` | 是 | 独立无 Python 路径 | cli-tools | M1 | 纯文件系统脚手架 |
| `check` | 是 | 独立无 Python 路径 | compiler-core | M2 | 依赖原生类型检查器与诊断稳定 |
| `type-check` | 是 | 独立无 Python 路径 | compiler-core | M2 | 与 `check` 共用原生类型检查器 |
| `symbols` | 是 | 独立无 Python 路径 | compiler-core | M2 | 依赖完整语义/作用域分析 |
| `patch` | 是 | 独立无 Python 路径 | compiler-core | M2 | 依赖原生 span 与源码映射 |
| `fmt` | 是 | 独立无 Python 路径 | cli-tools | M2 | 空白安全格式化依赖原生解析器保留注释/空白 |
| `pkg` | 是 | 独立无 Python 路径 | pkg-ecosystem | M4 | 包管理总入口，接 ADR-4A..4C 纯光明包格式与索引 |
| `install` | 是 | 独立无 Python 路径 | pkg-ecosystem | M4 | 走 ADR-4B1 下载/校验/解包与本地包库 |
| `publish` | 是 | 独立无 Python 路径 | pkg-ecosystem | M4 | duanpub 发布走 ADR-4A/4C 原生包协议 |
| `ai` | 是 | 保留为需 Python 的显式兼容 | python-compat | compat | 开发期可选 AI 辅助，不承诺重写，不阻塞无 Python 主链 |
| `test` | 是 | 保留为需 Python 的显式兼容 | python-compat | compat | 现复用 Python 执行链；M4 后如需原生另立 ADR |
| `repl` | 是 | 保留为需 Python 的显式兼容 | python-compat | compat | 现基于 Python 运行时，显式兼容入口 |
| `lsp` | 是 | 保留为需 Python 的显式兼容 | python-compat | compat | 现为 Python 进程，编辑器按需启用 |
| `py2light` | 是 | 保留为需 Python 的显式兼容 | python-compat | compat | 输入源即 Python，天然依赖 Python |
| `doc` | 是 | 后置或删除 | deferred | defer | 非核心编译链，卡面明确不强行重写，M4 后重评 |
| `profile` | 是 | 后置或删除 | deferred | defer | 依赖 Python 剖析设施，待 VM 稳定后另行评估 |
| `tutorial` | 是 | 后置或删除 | deferred | defer | 教学附属物，可迁出核心 CLI |
| `harness` | 是 | 后置或删除 | deferred | defer | deepseek-harness 评测包装，属评估夹具，不进入无 Python 验收 |
| `feedback` | 否（补录） | 后置或删除 | deferred | defer | 经 `setup_feedback_subparser` 动态注册，非编译主链 |

汇总：实际 24 条；按分类 `native_no_python` 14 条、`python_compat_explicit` 5 条、`defer_or_delete` 5 条；按目标阶段 `M1` 5 条（`compile` `ast` `tokens` `spec` `init`）、`M2` 6 条（`run` `check` `type-check` `symbols` `patch` `fmt`）、`M4` 3 条（`pkg` `install` `publish`）、`compat` 5 条、`defer` 5 条。机器可读逐行统计以 `0g_cli_matrix.json` 为准，校验工具会对拍 `summary.by_category` / 行数 / 卡面 22 条集合。

---

## 3. `--stdlib-dir` 冻结契约

消费者：`lightharness/运行.py` 与 `lightplugin/运行.py` 都以 `['light','run','--stdlib-dir',<stdlib>,<entry>]` 调 `cli.light:main`；定义在 `cli/light.py` 的 `run` 子命令解析器。

1. **注册面**：仅 `run` 子命令接受 `--stdlib-dir <dir>`，默认 `None`；其它子命令未注册该选项，传入时 argparse 以退出码 2 拒绝。
2. **语义**：有效目录传给 `PythonCodeGenerator(stdlib_dir=...)`，生成代码引导直接嵌入 `_light_stdlib = <dir>`，作为地板 `builtins.py` 与纯光明模块解析的**第一优先级**；显式目录存在时**跳过** cwd/脚本目录探测。
3. **缺省/无效回退顺序**（现状冻结）：脚本目录 `stdlib` → 脚本目录 `../stdlib` → 当前 cwd `stdlib` → 脚本目录 `../../stdlib`。若显式路径不存在或不是目录，生成引导回退上述探测链，**不中断执行、不改变退出码**。
4. **后端矩阵**：
   - `src`（默认）：生效，决定 `_light_stdlib` 与 `_stdlib_light_is_pure` 探测优先级；cwd 中同名 `stdlib` 不得遮蔽显式目录。
   - `antlr`：argparse 接受但当前不消费（保持现状，不新增语义）。
   - `native` / `llvm-typed`：argparse 接受但当前不消费；**目标契约（M2 起）**原生 runner 以同一标志作为 stdlib 搜索根第一优先级，标志名/默认值/优先级不变。
5. **实参隔离**：`light run --stdlib-dir <dir> <entry> -- <args...>` 中 `--` 之后的实参原样交给脚本，`用户参数()`/`参数列表()` 语义不变。
6. **不变式**：不得改名、不得改成仅环境变量、不得让无效目录直接报错退出、不得改变脚本退出码。

契约测试见 `tests/test_light_indep_0g.py`：
`test_stdlib_dir_explicit_overrides_cwd_poison`、`test_stdlib_dir_absent_falls_back_to_cwd`、`test_stdlib_dir_invalid_directory_falls_back`、`test_stdlib_dir_rejected_by_other_subcommands`、`test_stdlib_dir_help_is_frozen`。测试用「在 cwd 放毒化 `stdlib/builtins.py`，显式目录应输出正常 `真` 而非 `POISON`」从行为上锁定优先级。

---

## 4. `light` / `lightc` 别名与默认行为冻结

- `light` 控制台脚本 → `cli.light:main`；`python -m light` 同一入口。默认 `--backend src`。
- `lightc` 控制台脚本 → `cli.lightc:main`；旧版编译器单独 argparse：位置参数 `.light` 文件、`-o/--output`、`--run`、`--ast`、`--tokens`、`--semantic`、`--version`、`--init`。**默认只编译为同名 `.py`、不自动运行**；仅 `--run` 执行。不新增子命令、不新增 `--stdlib-dir`。
- `light` 无子命令：打印帮助并以退出码 1 结束（维持现状）。
- 中文子命令别名（仅第一个非选项 token 替换，`--` 后不动，与英文命令逐字等价含退出码）：`运行`→`run`、`检查`→`check`、`编译`→`compile`、`测试`→`test`、`格式化`→`fmt`。
- 冻结口径：M1-M4 期间两个入口名都保留，不删除 `lightc`；若 M2 之后把 `lightc` 改为转发原生编译器，参数面与退出码必须保持等价（另立卡）。

---

## 5. Python runner 替换方案（D10）

总原则：**无 Python 验收入口只能是原生编译产物**（T-1247 契约），`运行.py` 只能作为源码腿/开发期过渡适配层，不得作为无 Python 通过证据。两个 runner 的替换方案与验收门写入 `0g_cli_matrix.json.runners`。

### 5.1 `lightharness/运行.py`

- **现状**：定位 `LIGHT_MERGE` 与自带 `stdlib`，注入 `HARNESS_PY=sys.executable`、`HARNESS_PROJECT_ROOT`、`LIGHTPLUGIN`，配置 `sys.path`/纯光明导入钩子后调 `cli.light:main`。`HARNESS_PY` 会供给插件子进程（如 JEPA），导致无 Python 环境失败。
- **衔接契约**：`lightharness/src/原生入口.light`（`产物入口模块`、`产物CLI参数表`、`健康检查路径`、`产物入口摘要()`）与 `lightharness/examples/运行Web服务器.light`（CLI + Web 双模统一入口）；`docs/native_entry_contract.md` 的 T-1247 契约（argv 优先于 `HARNESS_*`；`--help` 退出 0；未知参数/非法端口退出码 2；`GET /api/health` 字段白名单）。
- **替换路径**：
  1. 目标形态：`build_native_release.py` 编译 `examples/运行Web服务器.light` 产出的 `lightharness-<平台>-<架构>[.exe]`；缺省 Web、`--cli` 或 `HARNESS_NATIVE_MODE=cli` 为无头 CLI，与 T-1247 完全一致。
  2. `lightharness/运行.py` 收窄为过渡适配层（保留旧命令）；检测到安装后的原生 launcher 时透传 argv/退出码，不再自行注入 `HARNESS_PY`。
  3. 原 `运行.py` 注入的 `HARNESS_PROJECT_ROOT` / `LIGHTPLUGIN` 由原生 launcher 按 T-1247「产物目录相对资源解析」推导；`HARNESS_PY` 在原生路径不注入、不读取。
  4. **可执行门禁**：PATH 移除 `python`/`python3`、清空 `PYTHONHOME`/`PYTHONPATH`；运行原生产物 `--cli --help`（退出 0、无 traceback）；启动 Web 校验 `/api/health` 字段完整且 `native_backend` 非 `python-source`、无密钥泄漏；核对未知参数/越界端口退出码 2。

### 5.2 `lightplugin/运行.py`

- **现状**：解析 `LIGHT_MERGE` / `LIGHTHARNESS` 兄弟仓，构造「宿主优先」`sys.path` 与导入钩子，Windows 下准备短临时目录，注入 `HARNESS_PY`/`HARNESS_ROOT`/`LIGHTPLUGIN`/`LIGHT_MERGE` 后调 `cli.light:main`。
- **替换路径**：
  1. 目标形态：M4 由 ADR-4C/4D 定稿的原生插件运行路径（`light run --plugin-root <lightplugin> --search-path ...` 或独立原生 launcher `light-plugin-run`，二选一）；承载入口为光明 `.light`，不依赖 Python 与 `运行.py`。
  2. 先冻结行为契约：入口相对插件根解析、插件一级目录搜索顺序、宿主 stdlib 优先、`LIGHTPLUGIN`/`LIGHTHARNESS`/`LIGHT_MERGE`/`HARNESS_ROOT` 默认值语义、退出码透传、Windows 临时目录需求。
  3. `lightplugin/运行.py` 收窄为过渡适配层：存在原生 runner 时透传；否则保留旧逻辑并打印「需 Python 兼容」提示。
  4. 原生 runner 负责动态加载插件（ADR-3H）、std 搜索根、短临时目录（ADR-3A/4E）；不注入 `HARNESS_PY`。
  5. **可执行门禁**：PATH 移除 `python`/`python3`，加载至少一个纯光明插件并注册工具；需 Python 的插件（如 `运行时Python`）显式降级并给可读原因，不崩溃。

---

## 6. 插件 Python 运行依赖盘点

完整清单：`reports/light_indep/0g_plugin_py_deps.json`（schema `light.indep.plugin_py_deps.v1`），分类口径：`must_native`（必须改原生）、`python_compat`（可标 Python 兼容）、`test_only`（测试/开发专用）。共 11 条：must_native 6、python_compat 2、test_only 3。

| id | 文件 | 分类 | 目标 | 处理 |
| --- | --- | --- | --- | --- |
| `jepa-harness-py-hashlib` | `lightplugin/插件/JEPA/JEPA.light` | must_native | M3 | `HARNESS_PY`/`python3` 子进程算 base64 与 sha256 → 改原生二进制读+Base64+SHA-256（ADR-3A/3E3） |
| `dsh-bridge-test-harness-py` | `lightplugin/插件/DSH插件桥/测试_DSH插件桥.light` | test_only | M4 | 测试把 `HARNESS_PY` 当假 node 执行器；仅夹具，发布包排除 |
| `runtime-python-plugin-default-interpreter` | `lightplugin/插件/运行时Python/运行时Python.light` | python_compat | M4 | 能力本身执行 Python 代码，默认解释器 `python`；显式标注可选兼容，无 Python 时降级不崩溃 |
| `host-native-runtime-env-branches` | `lightharness` src/stdlib 共 12 处分支 | must_native | M4 | `HARNESS_NATIVE_RUNTIME` 环境变量自证 → 原生运行时能力接口，兼容期保留读取但非唯一真源 |
| `runner-harness-harness-py-inject` | `lightharness/运行.py` | must_native | M4 | 原生路径不再注入 `HARNESS_PY` |
| `runner-plugin-harness-py-inject` | `lightplugin/运行.py` | must_native | M4 | 随插件 runner 替换移除注入 |
| `host-code-runtime-python-subprocess` | `lightharness/src/代码运行时.light` | python_compat | M4 | 工具即执行 Python 代码；标可选兼容，无 Python 报不可用原因 |
| `host-e2b-local-sim-python` | `lightharness/src/e2b客户端.light` | test_only | M4 | 本地模拟属开发/测试路径，发布验收不调用 |
| `host-windows-sandbox-sysexecutable` | `lightharness/src/沙箱_windows.light` | must_native | M3 | ACL 启动器内嵌 `sys.executable -c` → 原生同契约运行器，不改沙箱语义 |
| `plugin-jet-hub-hmac-py` | `lightplugin/插件/jet-hub/标准HMAC.py`（`真HMAC.py` 备用） | must_native | M3 | `codearts转发器` 导入纯 Python 模块算真 HMAC；ADR-3E3 修正原生 HMAC 原语后迁入并退役 `.py` |
| `plugin-repo-tooling-py` | `lightplugin/归档.py`、`数据集/覆盖率评测.py` 等 | test_only | N/A | 开发/生成脚本，打包排除 |

特别说明：`HARNESS_NATIVE_RUNTIME` 分支现有 12 处（`src/web服务器.light` 2、`src/总入口.light` 1、`src/生产挂载.light` 1、`src/会话存储.light` 3、`stdlib/系统接口.light` 2 等），原生识别不得依赖「自己设置环境变量再自己读取」的自证链路。

---

## 7. lightharness 修改预算（D10 定稿数字）

- **最终预算**：`files_max = 10` 个文件，`lines_max = 500` 行，**不含生成的标准库同步**（与卡面上限一致，0G 不再放宽）。
- **规划占用**：9 个文件、预估 460 行（≤ 上限）。

| 文件 | 预估行 | 用途 |
| --- | --- | --- |
| `lightharness/运行.py` | 40 | 收窄为过渡适配层，存在原生 launcher 时透传 |
| `lightharness/src/总入口.light` | 60 | runner/插件根/资源目录与 T-1247 对齐 |
| `lightharness/src/原生入口.light` | 25 | 补充 runner/插件根契约常量与摘要字段 |
| `lightharness/src/生产挂载.light` | 35 | 原生能力门控与降级可读化（不改工具语义） |
| `lightharness/src/权限.light` | 20 | 无 Python 能力缺失时显式降级说明 |
| `lightharness/stdlib/系统接口.light` | 30 | 运行期能力探测改由接口读取 |
| `lightharness/native_stubs/dual_track.py` | 50 | D13 上游化切换与编译入口标记 |
| `lightharness/scripts/build_native_release.py` | 80 | D12 发布清单写入 CLI/插件兼容面与策略字段 |
| `lightharness/tests/unit/test_native_cli_runner_contract.py` | 120 | runner 契约与无 Python 验收回归 |

- **允许修改范围**：runner（`运行.py` 过渡适配层）、TLS 门面、标准库同步、插件适配层、动态加载接线、原生入口/发布脚本衔接字段。
- **禁止修改范围**：agent-loop 行为与状态机、工具注册表语义与工具 schema、沙箱语义（权限/隔离策略）、Web/SSE 协议语义与前端行为、题目/expect/checker/TokenSpace。
- **超预算规则**：超出 >10 文件或 >500 行（不含生成同步）必须另立 ADR 评审，不得借用本预算顺手修改。

---

## 8. `native_stubs` 策略（D13）与 D12 发布链接入

### 8.1 D13 三选一：选择「上游化」

- 选项：上游化（`upstreamize`）/ 显式 fork（`explicit_fork`）/ 废弃替换（`deprecate_and_replace`）。
- **决策**：选 **上游化**。理由：`native_stubs/gate0` 的 `ssl`/`codecs` 最小桩已被 `docs/native_runtime_boundaries.md` 要求标记 `legacy_stub`；长期 fork 产生双维护，废弃替换需原语先到位。把能力收敛进 light 原生运行时/标准库（TLS 走 ADR-3C2a/3G2，UTF-8 增量解码走原生运行时）后删除本地桩。
- **过渡期规则**：保留 `native_stubs/gate0/*`，能力清单必须标 `legacy_stub`；不得新增依赖 Python 的桩；不得把桩通过伪装成原生能力。
- **退出条件**：TLS 能力由 ADR-3C2a/3G2 承接后删除/降级 `gate0/ssl.light`；codecs 由原生解码承接后删除 `gate0/codecs.light`；能力清单不再出现 `legacy_stub`，`tests/unit/test_native_gate0_vertical.py` 同步更新。
- **兜底**：若 M3 末未达退出条件，转显式 fork 必须另立 ADR 指定 owner 与同步节奏，不得无限期静默保留。

### 8.2 与 D12 过渡发布链的衔接点

入口脚本：`lightharness/scripts/build_native_release.py`（T-0938/T-1248）。现有挂点保持不变：

- `resolve_native_entry()` 从 `src/原生入口.light` 读取 `产物入口模块`，缺省 `examples/运行Web服务器.light`；
- `check_layout()` / `prepare_layout()` 校验静态资源、运行目录与 `native-release-manifest.json`；
- `PLATFORMS` 四平台矩阵（windows-x64/linux-x64/darwin-arm64/darwin-x64）；
- `STATIC_ASSETS` / `RUNTIME_DIRS` / `CLI_ARGS` / `HEALTH_ENDPOINT` 与 T-1247 对齐；
- `secrets_bundled=false`，不复制 `.env`/密钥。

0G 要求新增/写入的衔接字段与门禁：

1. manifest 增加 `cli_compat_surface`：引用本矩阵 24 行摘要（含 22 卡面 + `run` + `feedback` 的分类/阶段），供发布审计核对兼容面。
2. manifest 增加 `plugin_python_policy`：引用 `0g_plugin_py_deps.json` 的 `python_compat` 插件与无 Python 验收排除清单。
3. 发布校验新增无 Python 门禁：PATH 无 `python`/`python3` 下启动原生产物并校验 `/api/health`；需 Python 的显式兼容入口必须打印可读降级原因而非 traceback。
4. 构建后按 D13 检查 `native_stubs` 标记：`legacy_stub` 项不得进入「原生完全能力」宣称。
5. **规则**：无 Python 验收入口只能是原生编译产物（T-1247），不得以 Python 运行器/薄 Python 适配脚本通过。

---

## 9. 测试基线快照与复跑口径

Schema：`light.indep.test_baseline.v1`；必备字段 `commit`、`platform`、`python_version`、`command`、`exit_code`、`passed`、`failed`、`skipped`、`duration_s`、`notes`。

基线命令：

| id | 命令 | cwd |
| --- | --- | --- |
| `0g_matrix_tool` | `python tools/ci/indep_cli_matrix.py --check --json` | light 仓根 |
| `0g_tests` | `python -m pytest -q tests/test_light_indep_0g.py` | light 仓根 |
| `lightharness_t1247` | `python -m pytest -q -o addopts=--timeout=300 tests/unit/test_native_distribution_entry.py` | lightharness 仓根 |

复跑判据：

1. **环境**：同平台族、同 Python 主次版本、同提交；跨平台分别记录，不得合并计数。
2. **通过线**：`failed=0` 且 `exit_code=0`；`passed` 数不得低于上次快照，新增用例须在 `notes` 说明。
3. **跳过项**：每个 `skipped` 必须在 `notes` 写明原因与恢复条件；关键判据不得 skip。
4. **波动**：允许 `duration_s` 波动；测试集合增/删/改名必须重录快照并在 `notes` 记差异。
5. **环境缺失**：缺依赖/兄弟仓无法运行时记录 `blocked` 与可复现命令，**不得写通过**。
6. **0G 记录状态**：`recorded_at_0g.status = not_recorded_at_0g`。本卡只在具备 light 仓环境执行 `0g_matrix_tool` 与 `0g_tests`；`lightharness_t1247` 需在 lightharness 环境执行后按 schema 落盘，本卡写「未验证」。

---

## 10. 本卡验证

本卡交付物与校验命令：

- `python -m pytest -q tests/test_light_indep_0g.py`（卡面 verify，必须 exit 0）
- `python tools/ci/indep_cli_matrix.py --check --json`

覆盖断言：24 个实际子命令全覆盖且 22 卡面条目完整、每行有 owner/target_stage/category、`--stdlib-dir` 行为契约测试（含真实子进程毒化 cwd 对照）、两个 runner 替换方案字段与 T-1247 衔接、插件依赖清单覆盖 JEPA/DSH插件桥/运行时Python/`HARNESS_NATIVE_RUNTIME`、修改预算数字与逐项合计闭合、D13/D12/基线口径字段齐全、ADR 内容与 JSON 自洽。

验证结果（本卡实测）：`python -m pytest -q tests/test_light_indep_0g.py` → 18 passed；`python tools/ci/indep_cli_matrix.py --check` → OK（24 子命令 / 卡面 22 / 插件依赖 11 条）。lightharness 侧 T-1247 基线未在本卡执行，记「未验证」。

---

## 11. 未验证 / 降级项 / 剩余风险

- **未验证**：`lightharness` 侧 T-1247 基线 `tests/unit/test_native_distribution_entry.py` 未在本卡环境执行（兄弟仓/依赖不在 light 仓测试面内）；按第 9 节口径记为 `blocked`/未验证。
- **未验证**：原生 runner 与 `--stdlib-dir` 在 M2 原生后端的实际消费行为尚未实现，仅冻结契约。
- **降级/边界**：插件依赖清单中的行号/分支数（`HARNESS_NATIVE_RUNTIME` 12 处）来自对 `lightharness` 检出的静态扫描，跨版本可能漂移；后续以 `0g_plugin_py_deps.json` 条目为准复核。
- **口径风险**：卡面写 22 子命令、实测 24，本 ADR 已公开差异并全量登记；若上游修改 `cli/light.py` 增删子命令，`indep_cli_matrix.py --check` 会直接红，需同步更新矩阵。
- **范围边界**：本卡不实现替换、不改 `cli/light.py` / `lightharness` / `lightplugin` 源码；如需改 `cli/light.py`（如原生 `--stdlib-dir` 消费）由集成负责人另立卡。
- **D13 依赖**：`native_stubs` 退出依赖 ADR-3C2a/3G2 与原生 UTF-8 解码落地；未达成前只能维持 `legacy_stub` 标记状态。

---

## 12. 产物清单

- `docs/独立化/ADR-0G-CLI与runner兼容面D10.md`（本文件）
- `tools/ci/indep_cli_matrix.py`（静态提取 + 矩阵/依赖/ADR 校验工具）
- `reports/light_indep/0g_cli_matrix.json`（24 行 CLI 矩阵 + 契约/runner/预算/D13/D12/基线）
- `reports/light_indep/0g_plugin_py_deps.json`（插件 Python 运行依赖清单）
- `tests/test_light_indep_0g.py`（verify 门禁）
