# ADR-0A：契约冻结与验收门禁（光明独立化 · 阶段 0）

- 状态：已接受（阶段 0 冻结）
- 日期：2027-01-01
- 任务卡：T-1843（repo=light，`light-indep` 阶段 0）
- 基线：`origin/main` = `31ef3b7b7e7763b1349274f2709bc3b3bf8b6571`（2027-01-01）
- 相关产物：`docs/契约冻结.md`、`tools/ci/contract_freeze.py`、`tools/ci/python_shim.py`、`tools/ci/test_baseline_snapshot.json`、`.github/workflows/indep-track-b.yml`、`tests/test_light_indep_0a.py`
- 说明：任务卡引用的计划文档 `light-merge/docs/光明独立化开发计划.md`（v1.3）在本机不存在，本 ADR 全部口径依据任务卡正文 + 仓内实测代码/测试数据。

## 1. 背景与问题

光明独立化（`light-indep`）要在不改语言语义的前提下，把「运行期依赖 Python」逐步切到「原生/LLVM 独立产物 + 客户机镜像零 Python」。阶段 0 不搬代码，只做**地基冻结**：没有可机器校验的契约基线与共享门禁，后续阶段（默认后端切换、L4 策略、门面补齐）无法判断「是不是改坏了现行为」。

## 2. 决策

### D0-1 冻结 CLI 可观察表面（不冻结内部实现）

以下为冻结基线（`contract_freeze.py::CONTRACT_BASELINE`，由 `observe_surface()` 从 `pyproject.toml` / `cli/light.py` / `src/` 源码抽取比对）：

- 入口：`light = cli.light:main`、`lightc = cli.lightc:main`。
- 顶层子命令 24 个：`run` `harness` `compile` `ast` `tokens` `symbols` `patch` `spec` `check` `type-check` `init` `pkg` `ai` `test` `fmt` `doc` `profile` `install` `publish` `repl` `tutorial` `py2light` `lsp` `feedback`。
- 中文别名 5 个：`运行`→`run`、`检查`→`check`、`编译`→`compile`、`测试`→`test`、`格式化`→`fmt`。
- `run` / `compile` 的 `--backend` 取值均为 `antlr`、`src`、`native`、`llvm-typed`，默认 `src`。
- `--stdlib-dir` 仅挂在 `run` 子命令上。
- L4 相关新旗标（`--enable-l4` / `--warn-l4`）当前不存在（`cli_flags_present = []`）。

### D0-2 L4 分阶段策略：阶段 3 前维持「现行为」，阶段 2 不叠加警告

- 现状：`src` 后端对 `引 Python` / `引 Py` / `引 C` / `引 Go` / `引 MoonBit` 块直接解析并在 `cli/light.py::_run_src` 内联解释执行，没有独立开关（`src/light_parser_v3.py` + `cli/light.py`）。
- 阶段 0/1：不新增 CLI 开关、不改 L4 语义；冻结为「现行为」。
- 阶段 2：默认后端/路径切换时**不叠加**新的 L4 警告或开关，保持输出面稳定，避免同一提交同时改变语义与诊断噪声。
- 阶段 3：再引入显式 L4 开关（例如 `--enable-l4` / `--warn-l4`），届时以本 ADR 的修订版 + 新基线同步变更。
- 本机实测 `run --backend src` 对含 `引 Python` 块的文件会内联执行（`/tmp` 探针 `add(1,2)=3`），作为 L4 现状证据。

### D0-3 退出码、诊断码与验收探针

- 诊断码冻结：`L` 族 57 个（`L1` 8 / `L2` 3 / `L3` 4 / `L4` 6 / `L5` 36），`D` 族 22 个，兜底 `L4003`。
- 验收探针（`contract_freeze.py check` 默认运行 8 项）与退出码：
  - hello（`输出("hello")`）→ rc 0，输出含 `hello`；
  - JSON（`导入 JSON。打印(JSON.解析JSON("[]"))。`）→ rc 0，输出含 `[]`；
  - IO（`examples/mvp/01_file_io.light`）→ rc 0，输出含 `MVP_IO_OK`；
  - 模块导入（`examples/mvp/05_pkg_module.light`）→ rc 0，输出含 `MVP_MODULE_OK`；
  - 解析错误（`run` 坏文件）→ rc 1，stderr 含「语法错误/解析错误」；
  - 缺失文件（`run` 不存在路径）→ rc 1，stderr 含「文件不存在」；
  - 编译解析错误（`compile` 坏文件）→ rc 1；
  - 未知子命令 → rc 2。
- 已实测（本机 macOS，独占机器）：hello / JSON / IO / 模块导入均 rc 0 且标记命中；三类错误场景均 rc 1（约 1 秒）；未知子命令 rc 2。`tests/test_light_indep_0a.py` 在验收时重跑整套探针并钉住同一组退出码。

### D0-4 共享验收门禁 + 客户机镜像模拟

- `tools/ci/contract_freeze.py` 作为阶段 0 起的**唯一共享门禁入口**：`snapshot`（采集）、`check`（比对 + 探针，红=退出码 1）、`validate-client-image`（禁 `python`/`python3`/`py`/`clang` 可执行文件面）、`measure-startup`、`check-startup-gate`、`install-shims`。
- `tools/ci/python_shim.py`：客户机镜像 PATH 垫片，`python`/`python3`/`py` 任一被调用即记账并向 stderr 输出 `light-python-shim` 标记，**退出码 97**；`status --log` 用于断言零命中。正反例均已在 `tests/test_light_indep_0a.py` 覆盖。
- 客户机镜像定义：PATH 无 Python 解释器、无 clang、无可导入 PyPI 包（真实镜像另需验证 `python3 -c "import requests"` 失败）；本工具校验可执行文件面并在 note 中保留该口径。

### D0-5 启动性能门槛：1.2× 同机同平台 src hello 冷启动 P95

- 公式：`threshold = 1.2 * src_hello_cold_p95_ms`；仅 `status=measured` 的平台可判达标，未实测平台状态固定为「未验证」，`check-startup-gate` 直接判红并说明原因。
- macOS 实测（本机，`measure-startup --samples 12`，独占机器）：src hello 冷启动 P50 = 7309.9 ms，P95 = 10012.8 ms，门槛 = 1.2× = 12015.4 ms；`measured_commit` 见 `tools/ci/test_baseline_snapshot.json`。
- Linux / Windows：本机无对应实机，状态标「未验证」（不填推断值）；待实机测量后回填快照。
- 门槛判定与快照结构由 `tests/test_light_indep_0a.py` 覆盖（达标/超标 +1ms/未验证平台三类用例）。

### D0-6 测试基线快照（lightharness / lightplugin）

- 冻结到 `tools/ci/test_baseline_snapshot.json`（`schema = light.test_baseline_snapshot/v1`）：
  - **lightharness**：测试文件 375 个，collect 4403 条；全量 pytest 实测 4250 passed / 120 failed / 7 errors / 27 skipped / 2 xfailed（耗时 2355.98s≈39分16秒；失败与错误 127 条逐条列入 known_red）；已知红逐条列于 `lightharness.known_red`。复跑命令与 pytest 参数见快照 `command` 字段。
  - **lightplugin**：80 个 `测试_*.light` 文件（78 个插件目录；`插件清单.json` 登记 74 个）；实测 74 passed / 6 failed / 0 skipped（80 个测试文件、78 个插件目录，4 并发耗时 79.3s；失败 6 条逐条列入 known_red）；`smoke.sh` 5 项冒烟 5/5 OK（退出码 0）；失败/已知红逐条列于 `lightplugin.known_red`。
- 测试基线是「当前事实快照」而非「全部通过」的宣称：失败项如实记账，后续阶段以此为对照判断是否引入新红。

### D0-7 双轨 CI 骨架（轨道 A 不动，轨道 B 独立触发）

- 轨道 A：现有 `.github/workflows/ci.yml` 保持原样（`src` 默认路径 + 既有回归）。
- 轨道 B：新增 `.github/workflows/indep-track-b.yml`（`name: Indep Track B`）：
  - 触发：`on.push/pull_request.paths` 独立化路径过滤 + `workflow_dispatch`；**无 `workflow_run`**、不与轨道 A 互相 `needs`，互不阻塞。
  - 独立 `concurrency.group = indep-track-b-${{ github.ref }}` 与 `timeout-minutes: 20`。
  - 流程：开发镜像（clang + libmbedtls-dev）→ `pytest tests/test_light_indep_0a.py` → `cli.light compile --backend native` 产出 hello 原生可执行文件 → `python_shim.py install` → `validate-client-image` → `env -i` 客户机模拟 PATH 运行产物并断言输出 `hello`、shim 命中账本为空 → `--backend llvm-typed` 跑模块导入与文件 IO 探针。
- 边界：轨道 B 仅作骨架与门禁自检；真实客户机镜像（无 PyPI/clang）与 Linux/Windows 实机启动门槛仍需后续实机验证，状态标「未验证」。

## 3. 后果与约束

- 正面：后续阶段每次改动都有同一把机器尺子（`contract_freeze.py check` + `tests/test_light_indep_0a.py`）；L4 与 CLI 表面不会在阶段 1/2 静默漂移；双轨 CI 让独立化路径的回归不拖慢轨道 A。
- 约束：修改冻结项必须成对更新 ADR + 基线文件；`tools/ci/test_baseline_snapshot.json` 与两份测试基线失败清单不得伪造通过数；未验证平台/项必须写「未验证」。
- 风险：lightharness 全量 pytest 耗时约 25+ 分钟（本机并发 4），不进 PR 级门禁；lightplugin 为 `.light` 语言自测，不是 pytest 用例，CI 以快照对照而非重跑全量。

## 4. 复跑与核验

```bash
python3 tools/ci/contract_freeze.py snapshot
python3 tools/ci/contract_freeze.py check
python3 tools/ci/contract_freeze.py measure-startup --samples 12
python3 tools/ci/contract_freeze.py check-startup-gate --platform macos --value-ms <ms>
python3 tools/ci/contract_freeze.py validate-client-image --path <客户机目录>
python3 -m pytest -q tests/test_light_indep_0a.py
```

## 5. 附：探针实测读数（2027-01-01，macOS 本机）

- hello → rc 0，stdout `hello`；JSON → rc 0，stdout `[]`；IO → rc 0，stdout `MVP_IO_OK`；模块导入 → rc 0，stdout `MVP_MODULE_OK`。
- 解析错误 / `compile` 解析错误 / 缺失文件 → rc 1，约 1 秒返回；未知子命令 → rc 2。
- 静态契约快照与 `CONTRACT_BASELINE` 完全一致（entry_points、24 子命令、5 中文别名、`run`/`compile` backend choices 与默认 `src`、仅 `run` 有 `--stdlib-dir`、L4 旗标缺失、诊断码 57/22/L4003）。
