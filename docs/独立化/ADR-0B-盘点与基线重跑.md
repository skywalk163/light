# ADR-0B：独立化盘点与基线重跑（光明独立化 · 阶段 0）

- 状态：已接受（阶段 0 盘点结论冻结为对照基线，不改写旧基线文件）
- 日期：2027-01-01
- 任务卡：T-1844（repo=light，`light-indep` 阶段 0）
- 基线：`origin/main` = `31ef3b7b7e7763b1349274f2709bc3b3bf8b6571`
- 说明：任务卡引用的计划文档 `light-merge/docs/光明独立化开发计划.md`（v1.3）本机缺失；本文所有口径与数字均来自仓内实际代码/文件盘点与真跑结果，不沿用未核实的转述值。
- 产物：
  - 工具：`tools/ci/indep_inventory.py`（四清单生成）、`tools/ci/indep_baseline_compare.py`（四基线重跑/比对门禁）
  - 报告：`reports/light_indep/0b_stdlib_inventory.csv`、`0b_lightpub_inventory.csv`、`0b_lh_stdlib_inventory.csv`、`0b_closure_lang_usage.json`、`0b_baseline_compare.json`
  - 测试：`tests/test_light_indep_0b.py`

## 1. 盘点口径总览

| 盘点对象 | 产物 | 行数/规模 | 结论摘要 |
|---|---|---|---|
| light `stdlib/` | `0b_stdlib_inventory.csv` | 126 行（顶层 121 + 子目录 5） | 顶层 121 中：纯光明实现 96、薄门面 23、需补门面 1（`SSE`）、明确依赖 Python 生态 1（`中文文本`）；含子目录全量分类为纯光明实现 101 / 薄门面 23 / 需补门面 1 / 明确依赖 1 |
| light `docs/lightpub/` + `stdlib/lightpub/*.py` | `0b_lightpub_inventory.csv` | 114 行（去重后） | 原生可编 5、需补门面 38、明确拒绝 7、仅文档规划无实现 59、待确认 5 |
| lightharness `stdlib/` | `0b_lh_stdlib_inventory.csv` | 96 行（顶层 92 + 子目录 4；另有同名 `.py` 136 个） | 与 light 同名对齐后 D8 漂移：overlap 87、lh 独有 5 |
| lightharness 闭包语言使用面 | `0b_closure_lang_usage.json` | guard 闭包 133 文件、native_leg 闭包 136 文件 | 全部解析成功（parse_failed 0）；guard 133 与官方扫描一致，任务卡初始值 131 差 +2 如实标注 |

### 1.1 light `stdlib/` 盘点（`0b_stdlib_inventory.csv`）

- 范围：`stdlib/` 下全部 `.light` 模块（顶层 121 个 + 子目录 5 个 = **126** 行）。
- 魔数口径双列：
  - 「纯光明魔数」= 文件全文含「纯光明实现」字样：**101**（顶层 **96**、子目录 5）；
  - 「首2行严格魔数」= 前两行含「纯光明实现」：**96**（顶层 **92**、子目录 4）。
- 分类（顶层）：纯光明实现 96、薄门面 23、需补门面 1（`SSE`）、明确依赖 Python 生态 1（`中文文本`，头部声明 pypinyin/opencc 依赖）。
- 同名 `.py`：顶层模块中 26 个存在同名 Python 标准库模块（`同名py=是`），提醒 shadow 风险；Python 生态依赖列记录 19 个模块存在 import/声明痕迹（107 个空白）。
- 结论：stdlib 顶层主体已是纯光明实现（96/121，79.3%），但「薄门面 23 + 需补门面 1 + 明确依赖 1」是后续门面补齐阶段的输入清单。

### 1.2 light `docs/lightpub/` 盘点（`0b_lightpub_inventory.csv`）

- 范围：`docs/lightpub/*.md` 109 篇（文档状态：✅ 可用 50、🚧 规划中 59）+ `stdlib/lightpub/` 非下划线 `.py` 实现 54 个，按路径键/包名键去重后 **114** 行（5 个无文档但有 py 实现的条目标 `无文档`）。
- 分类：**原生可编 5**（`JSON`、`哈希`、`数据结构`、`文件系统`、`正则表达式`，命中 light llvm 基线可编桶）、需补门面 38（含 `XML` 等纯光明实现未测项）、**明确拒绝 7**（`HTTP客户端`、`压缩算法`、`异步运行时`、`性能分析`、`系统信息`、`网络工具`、`进程管理`，均为 py 桥接依赖第三方包/OS 能力）、仅文档规划无实现 59、**待确认 5**（`加密`、`单元测试框架`、`数学运算`、`日期时间`、`配置管理`，当前仅 py 实现）。
- 结论：lightpub 生态的可原生替代面首期只有 5 个已进基线可编桶；38 个需补门面，7 个明确拒绝并保留 Python 桥接，5 个待确认，59 个仅有规划文档。

### 1.3 lightharness `stdlib/` 盘点与 D8 漂移（`0b_lh_stdlib_inventory.csv`）

- 范围：`lightharness/stdlib/` 全部 `.light` 模块 **96** 行（顶层 92 + 子目录 4；另有同名 `.py` 文件 136 个）。
- 魔数口径：全文含「纯光明实现」字样 **50**，首 2 行严格魔数 **35**；同名 `.py` 存在于 53 个模块。
- 静态摸底分类：可编（同名基线证据）42、其它错误（同名基线证据）7、需补门面 30、未测（纯光明魔数，本轮未真编）17。
- **D8 漂移**：以 light `stdlib/` 顶层 121 与 lh `stdlib/` 顶层 92 按模块名对齐：同名 overlap **87**，lh 独有 **5**（`UTF8增量解码器`、`事件循环`、`代理运行时`、`套接字`、`流式TLS`），light 独有 34。lh 独有 5 项是 lightharness 侧新增/分叉能力，需在后续阶段明确归属与并入策略。
- 口径说明：本清单分类为静态摸底（不真编）；「未测 17」不宣称可编，待阶段 1 真编译补齐。

### 1.4 闭包语言使用面（`0b_closure_lang_usage.json`）

- schema：`light.indep_inventory/v1`。
- **guard 闭包**（对齐 `tools/ci/native_dep_guard.py` 官方扫描）：**133** 文件，官方 `closure_light_count=133`，`matches_official=true`。
  - 任务卡初始值为 **131**，实测 133，**delta_vs_plan = +2**（上游新增导入导致）；报告如实标注差异，不伪造 131。
  - Python 依赖：`codecs`、`ctypes`、`shutil`、`tempfile`。
- **native_leg_paths 闭包**（搜索序 `lightharness/native_stubs → lightharness/src → lightharness/stdlib → light/stdlib`）：**136** 文件，未解析模块 3 处（`shutil` 2、`tempfile` 1）。
- 解析与语法使用面：guard 133 文件全部 `parsed_ok`（`parse_failed=0`），使用 39 个语法节点类、201 个内建、135 个导入名；native_leg 136 文件全部解析成功（`parse_failed=0`），使用 38 个节点类、171 个内建、134 个导入名。
- 已知问题（来自 `docs/known_issues.md:46`，R135-A 残留登记）：语义分析器 v3 节点分派覆盖 **67/102** 个节点类；真实语料未定义符号假阳性 **21.1%**（63/298 文件），编译链默认关闭语义分析。本报告不把这些指标当通过，只作阶段 0 风险登记。

## 2. 四份基线重跑（`0b_baseline_compare.json`）

门禁规则（`indep_baseline_compare.py`）：每份基线只允许「只升不降 / 只降不升」，且 `built_from_commit` 必须可解析为当前 HEAD 的祖先（防过期/改写提交上的旧基线）；`check` 子命令只读存档基线，红=退出码 1。

| 基线 | 存档基线（commit / 关键指标） | 计划对齐基线 | 本轮重跑范围 | 结果 |
|---|---|---|---|---|
| `llvm_stdlib_readiness` | `c0e26e753`，total=82、ready=72、rate=87.80% | 2026-10-10 `c0e26e753` 82/72 | **采样**：`Base64`、`JSON`、`HTTP服务端`、`并发`（单模块真编译） | 4 个采样模块全部与存档基线同桶（`all_match_baseline=true`）：Base64→可编（26.5s）、JSON→可编（65.6s）、HTTP服务端→其它错误（1.5s）、并发→其它错误（1.1s）；全量 126 模块未在本轮执行（未验证，交夜间全量） |
| `native_run_readiness` | `3845a5121`，total=72、runnable=68、crashed=0、uncompilable=0、pair_covered=57、pair_rate=79.17% | 2026-10-17 `3845a5121` 72/68/68/57 | **采样**：`Base64`、`JSON`（真编译+真执行） | 2 个采样模块全部与存档基线同桶（`all_match_baseline=true`）：Base64→可跑（17.0s）、JSON→可跑（52.4s）；全量 72 模块未在本轮执行（未验证，交夜间全量） |
| `bootstrap_rate` | `ca493f7af12b`，stdlib_light_total=126、stdlib_light_has_impl=102、file_dim_rate=80.95%、shadow_count=26、critical_path_total=24、critical_path_has_impl=24 | `ca493f7af12b` 同值 | **全量重跑** | 与存档基线完全一致（126/102/80.95%/shadow 26/critical 24/24） |
| `native_product` | `3ab1c7a37c90`，module_total=123、module_compilable=30、rate=24.39%、module_untested=0、matrix_passed=10、matrix_total=16、matrix_stub=2、matrix_untested=4、cli_total=9、cli_broken=0 | `3ab1c7a37c90` 123/30/10 | **全量重跑** | **31/126 = 24.60%**（基线 30/123=24.39%，deltas：可编 +1、总数 +3）；无合规问题；平台矩阵 16 格（10 通过 / 2 桩 / 4 未实测）；CLI 9 条 / 0 坏 |

- 结论：`bootstrap_rate` 与 `native_product` 全量重跑与存档基线一致（`native_product` 因新增 3 个模块导致总数/可编数变化，按只升不降规则不构成回退）；`llvm_stdlib_readiness` 与 `native_run_readiness` 本轮只做**采样**，采样结果见 `0b_baseline_compare.json` 的 `reruns` 字段，未跑全量的部分明确标「未验证」，不改写基线文件。
- `built_from_commit` 四份均为当前 `origin/main` 的祖先（`baseline_checks.*.commit_reachable = true`）；`plan_alignment.*.matches_plan = true`（四份存档基线与计划 §1 对齐值一致）。
- 夜间全量建议（不进 PR CI）：
  - `python3 tools/ci/indep_baseline_compare.py run --root . --out reports/light_indep/0b_baseline_compare.json --llvm-samples <全量 126> --native-run-samples <全量 72>`（单模块真编译/真跑耗时高，全量预计夜间窗口）。

## 3. 任务书《原生腿产品清单》与矩阵对齐

- 文件：`任务书/原生腿产品清单.json`（生成时间 2026-09-07）。
- **摘要声明**（`summary_declared`）：可编译 **25** / 不可编译 **89** / 总数 **114**。
- **矩阵实际**（`matrix_actual`）：可编译 **31** / 不可编译 **95** / 总数 **126**。
- **差异**（`summary_vs_matrix_delta`）：**+6 / +6 / +12** —— 2026-09-07 之后新增模块未回填摘要；计划 §1 同时引用摘要 25/89/114 与矩阵 31/126，本报告按矩阵实数对齐，并保留差异记录。
- 平台矩阵 16 格（10 通过 / 2 桩 / 4 未实测）与 CLI 9 条（0 坏）与当前 `native_product` 全量重跑 31/126 一致。

## 4. 基线只升不降门禁的验证方式

`tests/test_light_indep_0b.py` 覆盖：
- 存档基线 `evaluate_stored` 绿（四份 `built_from_commit` 均可达）；
- `built_from_commit` 改为不存在的 sha → 判红（commit 规则）；临时 git 仓验证「存在但非祖先 commit」判红、「祖先 commit」判绿；
- 逐项篡改指标（`llvm.ready` 72→71、`native_run.runnable` 68→67、`bootstrap.shadow_count` 26→27、`file_dim_rate` 降、`native_product.module_untested` 0→1、`matrix_untested` 4→5、`matrix_passed` 10→9、`cli_broken` 0→1）→ 全部判红；
- 指标改进（升上/降下）→ 不判红。

## 5. 复跑命令

```bash
# 生成四清单（--skip-closure 可跳过闭包解析快速重生成 CSV）
python3 tools/ci/indep_inventory.py --root . --out-dir reports/light_indep
# 校验存档基线（commit 可达 + 自洽，退出码 0 绿）
python3 tools/ci/indep_baseline_compare.py check --root .
# 全量/采样重跑并生成比较报告
python3 tools/ci/indep_baseline_compare.py run --root . \
  --out reports/light_indep/0b_baseline_compare.json \
  --llvm-samples Base64,JSON,HTTP服务端,并发 --native-run-samples Base64,JSON
python3 -m pytest -q tests/test_light_indep_0b.py
```

## 6. 风险与未决

- `llvm_stdlib_readiness`（126）与 `native_run_readiness`（72）全量重跑未在本轮完成，仅采样；全量结论留待夜间窗口，不将采样结果冒充全量。
- `guard` 闭包 133 与任务卡初始 131 的 +2 差异、`native_leg_paths` 闭包 136、任务书摘要与矩阵 +6/+6/+12 差异均已在报告与测试中断言留证。
- 语义分析器 v3 覆盖 67/102、假阳性 21.1% 属已知残留，不阻塞阶段 0，但进入阶段 1 前需评估对类型/语义校验的影响。
