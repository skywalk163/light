# ADR-3G1 lightpub 原生验证

- 任务卡：T-1870（阶段 3 第二波，3G1）
- 日期：2027-01-02
- 验证平台：macOS x86_64（当前开发机；未验证其他平台）
- 输入清单：`reports/light_indep/0b_lightpub_inventory.csv`（阶段 0 / T-1844 产出）
- 输出报告：`reports/light_indep/3g1_lightpub_status.json`
- 工具：`tools/ci/indep_lightpub_verify.py`
- 测试：`tests/test_light_indep_3g1.py`

## 1. 背景与口径

任务卡要求对 lightpub 清单逐库跑原生腿验证（可编 / 可跑 / 对拍），每库给出状态和证据命令、日志摘要；不可原生或未验证必须显式注明原因，不得静默回退成通过；超预算时按降级规则只保留已验证项，其余维持阶段 0 分类并标「未验证」；不改产品实现。

先把三个经常被混用的数字说清：

| 口径 | 数值 | 说明 |
|---|---:|---|
| `docs/lightpub` 文档 | **109 篇**（排除 README） | 阶段 0 统计：✅ 可用 50 + 🚧 规划中 59 |
| `stdlib/lightpub` 非下划线 `.py` 实现 | **54 个** | 文档与 Python 实现不是一一对应 |
| `stdlib/lightpub/*.light` | **0 个** | lightpub 目录下没有纯光明实现 |
| 0B 清单去重条目 | **114 行** | 表头外 114 行（文档 109 项 + 仅实现项去重后的合计） |

因此本卡**不承诺**「100/109 全绿」或「文档全部已原生实现」；只按实际存在的 `.light` 文件编译运行结果计数。`stdlib/<名>.light` 是仓库根标准库里的同名纯光明模块（与 `stdlib/lightpub/*.py` 不是同一目录）。

## 2. 验证方法

`tools/ci/indep_lightpub_verify.py` 只读 0B 清单与标准库，在临时目录写探针后用 `src.indep.native_runner.run_native_file(..., optimize_level=0)` 走 llvm-typed 原生可执行（探针文件名不使用库名，避免遮蔽被导入模块）：

1. **同名 `.light` 候选**（清单 114 行中共发现 14 个库有 `stdlib/<名>.light`）：
   - 阶段 0 分类为「原生可编」的 5 个核心库（JSON、哈希、数据结构、文件系统、正则表达式）使用**带期望输出的对拍探针**，stdout 逐字相等才记「对拍通过」；
   - 其余有 `.light` 的 9 个库只做 `导入 <库>` + `打印("IMPORT_OK")` 的**导入烟测**，通过记「可编可跑（导入烟测，未完整对拍）」，不冒充完整语义对拍。
2. **无同名 `.light` 的条目**：按阶段 0 分类显式落状态：
   - `仅文档规划、无实现` →「无实现（仅文档规划）」；
   - `明确拒绝` →「明确拒绝（仅Python桥接，不回退）」；
   - `需补门面` →「缺纯光明门面（仅Python桥接，未回退）」；
   - `待确认` →「未验证（待确认，无 .light 门面）」。
3. **超预算降级**：候选按「核心 5 库 → lightharness 闭包同名模块 → 其余」排序；耗时达到 `--budget-seconds` 后，剩余候选写「未验证（超预算降级）」，保留阶段 0 分类、证据摘要写未运行，不写通过。`--only` 可用单库复核，未选中行显式标「本次 --only 未选中」。
4. **禁止静默回退**：所有行 `fallback_allowed=false`；编译失败、导入到 Python 文件、缺 `.light`、超预算都单独成状态，不折算成通过。

## 3. 实测结果（114 行全覆盖）

生成命令：

```bash
python3 tools/ci/indep_lightpub_verify.py \
  --budget-seconds 120 \
  --budget-note "full run: core parity + import smoke for all found .light candidates" \
  --out reports/light_indep/3g1_lightpub_status.json
```

本次全量运行 `mode=full_attempted`，耗时约 38.0s，实际执行探针 14 个；报告计数如下。

### 3.1 阶段 0 分类（输入口径）

| 阶段 0 分类 | 行数 |
|---|---:|
| 仅文档规划、无实现 | 59 |
| 需补门面 | 38 |
| 明确拒绝 | 7 |
| 原生可编 | 5 |
| 待确认 | 5 |
| **合计** | **114** |

### 3.2 原生验证状态（输出口径）

| 原生状态 | 行数 | 说明 |
|---|---:|---|
| 对拍通过 | **5** | JSON、哈希、数据结构、文件系统、正则表达式：真实编译 + 运行 + 期望输出逐字一致 |
| 可编可跑（导入烟测，未完整对拍） | **7** | XML、协程、字符串处理、线程、HTTP服务端、加密、日期时间：真实编译 + 运行导入烟测，仅证明可编可加载 |
| 不可原生 | **2** | CSV、Socket：有 `.light` 但本次原生编译失败（见下） |
| 无实现（仅文档规划） | 59 | 阶段 0 明确无实现，不伪造实现或通过 |
| 明确拒绝（仅Python桥接，不回退） | 7 | 维持阶段 0 拒绝结论 |
| 缺纯光明门面（仅Python桥接，未回退） | 31 | 阶段 0「需补门面」且无同名 `.light` |
| 未验证（待确认，无 .light 门面） | 3 | 阶段 0「待确认」且无同名 `.light` |
| **合计** | **114** | 已验证原生 12 项，未验证/不可原生/无实现/拒绝 102 项 |

其中：共有 14 行找到同名 `.light`（5 核心 + 7 烟测通过 + 2 不可原生）；`verified_native=12`、`unverified_or_not_native=102`。

### 3.3 每个 `.light` 候选的证据摘要

| 库名 | 阶段 0 | `.light` 路径 | 原生状态 | 证据摘要 |
|---|---|---|---|---|
| JSON | 原生可编 | `stdlib/JSON.light` | 对拍通过 | stdout `1:2:{"x": 1}\n` 与期望逐字一致（约 6.1s） |
| 哈希 | 原生可编 | `stdlib/哈希.light` | 对拍通过 | SHA256(`abc`) + Base64(`abc`) 输出与期望逐字一致（约 1.6s） |
| 数据结构 | 原生可编 | `stdlib/数据结构.light` | 对拍通过 | 栈大小 2、弹出 `[1]`，输出 `2:[1]\n` 与期望逐字一致（约 2.7s） |
| 文件系统 | 原生可编 | `stdlib/文件系统.light` | 对拍通过 | 写入/读取临时文件输出 `FS_OK\n` 与期望逐字一致（约 4.6s） |
| 正则表达式 | 原生可编 | `stdlib/正则表达式.light` | 对拍通过 | `验证数字("12345")`=真、`验证数字("abc")`=假，输出逐字一致（约 4.8s） |
| XML | 需补门面 | `stdlib/XML.light` | 可编可跑（导入烟测） | 编译并输出 `IMPORT_OK`（约 2.7s）；未做 XML 语义对拍 |
| 协程 | 需补门面 | `stdlib/协程.light` | 可编可跑（导入烟测） | 编译并输出 `IMPORT_OK`（约 2.1s）；未做调度语义对拍 |
| 字符串处理 | 需补门面 | `stdlib/字符串处理.light` | 可编可跑（导入烟测） | 编译并输出 `IMPORT_OK`（约 2.7s）；未做语义对拍 |
| 线程 | 需补门面 | `stdlib/线程.light` | 可编可跑（导入烟测） | 编译并输出 `IMPORT_OK`（约 1.7s）；未做并发语义对拍 |
| HTTP服务端 | 需补门面 | `stdlib/HTTP服务端.light` | 可编可跑（导入烟测） | 编译并输出 `IMPORT_OK`（约 3.3s）；未做 HTTP 请求/响应语义对拍 |
| 加密 | 待确认 | `stdlib/加密.light` | 可编可跑（导入烟测） | 编译并输出 `IMPORT_OK`（约 1.9s）；高级算法语义未对拍 |
| 日期时间 | 待确认 | `stdlib/日期时间.light` | 可编可跑（导入烟测） | 编译并输出 `IMPORT_OK`（约 3.6s）；未做语义对拍 |
| CSV | 需补门面 | `stdlib/CSV.light` | **不可原生** | `NotImplementedError: 未定义的段落：CSV读取`（编译期失败；模块已定义列表不含 `CSV读取`），如实记失败，不回退 |
| Socket | 需补门面 | `stdlib/Socket.light` | **不可原生** | `NativeImportError: 模块 'Socket' 在原生腿不可用：解析到的是 Python 文件 'stdlib/Socket.py'`；原生解析被 Python 文件遮蔽，如实记失败，不回退 |

> 说明：CSV / Socket 的失败属于真实探测发现的门面/解析问题，本卡不改产品实现，登记给后续标准库/解析顺序治理；不把它们算作通过。其余 100 行无同名 `.light`，按阶段 0 分类显式标注原因（见报告逐行 `reason` 与 `evidence_command`）。

## 4. 验证边界与诚实声明

- 核心 5 库的「对拍通过」仅覆盖脚本内固定探针的语义输出，不代表这些库全部 API 都已对拍；导入烟测的 7 库**只证明可编可运行**，没有做完整语义对拍。
- 本次只在当前 macOS x86_64 开发机跑通；Windows / Linux / 其他架构**未验证**，报告不把它们写成已通过。
- 阶段 0 清单中 59 行仅文档规划、7 行明确拒绝、31 行缺纯光明门面、3 行待确认均保持未实现/未验证，不因本卡出现而改变为已实现。
- 超预算降级路径由单测用极小预算实测（所有候选标「未验证（超预算降级）」、`mode=degraded_budget`、`verified_native=0`），确保预算不足时不会静默通过。
- 提交报告位于 `reports/light_indep/3g1_lightpub_status.json`；仓库 `.gitignore` 全局忽略 `*.json`，提交时须 `git add -f` 纳入版本库。

## 5. 复现

```bash
# 全量（约 38s；单测另用临时小清单验证真实探针与降级）
python3 tools/ci/indep_lightpub_verify.py --budget-seconds 120

# 单库复核（其余行显式记为本次未选中，不冒充通过）
python3 tools/ci/indep_lightpub_verify.py --only "JSON" --out /tmp/3g1_only.json

# 验收测试
python3 -m pytest -q tests/test_light_indep_3g1.py
```
