# ADR-0C：L4 引用清单与迁移结论（T-1845）

- 状态：已定稿（阶段 0 收口，供阶段 2/3 消费）
- 日期：2027-01-01
- 任务卡：T-1845
- 关联：`docs/独立化/ADR-0A-契约冻结与验收门禁.md`、`ADR-0B-盘点与基线重跑.md`
- 机器可读清单：`reports/light_indep/0c_l4_refs.json`
- 扫描器：`tools/ci/l4_scan.py`

## 1. 结论摘要

以当前 `light` main（T-1845 工作树 HEAD）为基准，扫描 `src/`、`stdlib/`、`lightharness/src/`、`lightharness/stdlib/`、`lightplugin/插件/`、`examples/` 中的 L4 外语言引用块（`引 Python/Py/C/Go/MoonBit` 块头）：

| 扫描面 | .light 文件数 | 命中块数 | 命中文件数 | 语言分布 |
|---|---:|---:|---:|---|
| `src/` | 7 | **0** | 0 | — |
| `stdlib/` | 126 | **0** | 0 | — |
| `examples/` | 180 | **24** | 22 | Python 21 / C 1 / Go 1 / MoonBit 1 |
| `lightharness/src/` | 300 | **0** | 0 | — |
| `lightharness/stdlib/` | 96 | **0** | 0 | — |
| `lightplugin/插件/` | 157 | **0** | 0 | — |

- **`src/`、`stdlib/` 的产品源码 0 处 L4**；L4 只存在于 `examples/` 的 22 个示例文件里（Python 21 处/19 文件 + C/Go/MoonBit 各 1 处）。
- **`lightharness/src`、`lightharness/stdlib`、`lightplugin/插件` 源码 0 处 L4 块**，可复跑校验（见 §2）。
- 分类：**必需桥接 4 处**（`examples/packages/{客户端,数据库}.light`、`examples/real_project/{客户端,数据库}.light`，均为 Python 块）；**可选扩展 20 处**（其余 18 个示例文件，含 C/Go/MoonBit 各 1）。
- lightharness / lightplugin 仍有 `导入 <Python 生态名>` 形式的依赖，**归 3G2 处理，与 L4 块分开记账**（§4，不在本卡改动）。
- `tests/` 下的「引 Python」都是测试字符串：宽松提及 **111 处**，其中行首块头形态 **35 处**（4 个 `.py` 测试文件），`.light` 测试文件 0 处；扫描器一律不计入源码命中（§5）。

## 2. 口径与复跑

```bash
# 输出 reports/light_indep/0c_l4_refs.json（只读扫描，不改任何源码）
python3 tools/ci/l4_scan.py --root . --json reports/light_indep/0c_l4_refs.json

# 验收
python3 -m pytest -q tests/test_light_indep_0c.py
```

扫描规则（`tools/ci/l4_scan.py` 顶部 `HEAD_RE`）：

- 块头正则 `^\s*引\s*(Python|Py|C|Go|MoonBit)(?![A-Za-z0-9_])`，同时接受无空格 `引Python:`、多空格 `引   Python:`；
- 以 `#` 开头的注释行不计；
- 只扫 `.light` 源码（`.py` 的 docstring、测试字符串中出现「引 Python」不是 L4 块）；
- `tests/` 不计入命中，只在 `tests_excluded` 中透明登记；
- 每个命中记 `file:line`、所属模块、语言、同文件块序号、原文与分类。

**复核「lightharness/lightplugin 源码 0 L4 块」的可复跑命令**（与扫描器独立，用于交叉复核）：

```bash
# 期望输出 0（仅统计 .light 源码，排除 # 注释行）
grep -rnE '^[[:space:]]*引[[:space:]]*(Python|Py|C|Go|MoonBit)([^A-Za-z0-9_]|$)' \
  ../lightharness/src ../lightharness/stdlib ../lightplugin/插件 --include='*.light' \
  | grep -vE ':[0-9]+:[[:space:]]*#' | wc -l
```

> 口径说明：`examples/` 的 21 处 Python 块与 `reports/light_indep/0c_l4_refs.json` 的 24 处总命中完全对上（24 = 21 Python + C/Go/MoonBit 各 1）；`tests/` 宽松提及 111 处与任务卡初始值一致。

## 3. L4 引用清单（24 处 / 22 文件）

### 3.1 必需桥接（4 处 / 4 文件，Python）

| 文件:行 | 所属模块 | 语言 | 说明 |
|---|---|---|---|
| `examples/packages/客户端.light:7` | `packages/客户端` | Python | HTTP 客户端（urllib/socket 桥） |
| `examples/packages/数据库.light:10` | `packages/数据库` | Python | SQLite 数据库（sqlite3 桥） |
| `examples/real_project/客户端.light:7` | `real_project/客户端` | Python | 同上，真实项目副本 |
| `examples/real_project/数据库.light:10` | `real_project/数据库` | Python | 同上，真实项目副本 |

### 3.2 可选扩展（20 处 / 18 文件）

| 文件:行 | 语言 | 说明 |
|---|---|---|
| `examples/E阶段_L3L4原生语法/E4_L4_沙箱隔离验证.light:11/33/72` | Python | L4 作用域隔离演示（3 个块） |
| `examples/J阶段_L4_C_Go_MoonBit/J1_C_快速求和.light:4` | C | 外语言扩展示例 |
| `examples/J阶段_L4_C_Go_MoonBit/J2_Go_斐波那契.light:4` | Go | 外语言扩展示例 |
| `examples/J阶段_L4_C_Go_MoonBit/J3_MoonBit_快速排序.light:4` | MoonBit | 外语言扩展示例 |
| `examples/L0_core/10_导_模块导入.light:23` | Python | 教学示例 |
| `examples/L1_baihua/10_引Python画笑脸.light:10` | Python | 教学示例 |
| `examples/L3_domain/all_in_one_L3_demo.light:5` | Python | 领域示例合集 |
| `examples/L3_domain/demo1_sql.light:5` | Python | SQL 示例 |
| `examples/L3_domain/demo2_regex.light:5` | Python | 正则示例 |
| `examples/L3_domain/demo3_math.light:5` | Python | 数学示例 |
| `examples/L3_domain/demo4_echarts.light:5` | Python | 图表示例 |
| `examples/L3_domain/demo5_markdown.light:5` | Python | Markdown 示例 |
| `examples/L4_python/all_in_one_demo.light:5` | Python | L4 Python 示例合集 |
| `examples/L4_python/demo1_numpy_mean.light:4` | Python | numpy 示例 |
| `examples/L4_python/demo2_pandas_csv.light:4` | Python | pandas 示例 |
| `examples/L4_python/demo3_matplotlib_plot.light:4` | Python | matplotlib 示例 |
| `examples/L4_python/demo4_requests_http.light:4` | Python | requests 示例 |
| `examples/L4_python/demo5_sklearn_iris.light:4` | Python | sklearn 示例 |

（逐条机读记录见 `reports/light_indep/0c_l4_refs.json` 的 `hits` 数组；分类规则：`examples/packages/**` 与 `examples/real_project/**` 为必需桥接，其余 examples 为可选扩展。）

## 4. lightharness / lightplugin：0 处 L4 块，但仍有 3G2 的 `导入` 生态依赖

- **L4 块**：`lightharness/src`（300 个 .light）、`lightharness/stdlib`（96 个 .light）、`lightplugin/插件`（157 个 .light）均为 **0 处**（扫描器与 §2 grep 双口径一致）。
- **3G2 相邻线索（不改，仅登记）**：三处源码里存在 `导入 <Python 生态名>` 顶层导入，属 Python 生态依赖（3G2 议题），不是 L4 外语言块：
  - `lightharness/src`：26 行导入、9 个模块（`sys` 6、`subprocess` 5、`time` 4、`os` 3、`threading` 3、`shutil` 2、`asyncio` 1、`socket` 1、`tempfile` 1）。
  - `lightharness/stdlib`：30 行导入、14 个模块（`sys` 5、`time` 5、`socket` 4、`os` 3、`threading` 3、`subprocess` 2、`codecs`/`ctypes`/`errno`/`locale`/`selectors`/`signal`/`struct`/`tempfile` 各 1）。
  - `lightplugin/插件`：0 行。
- 结论：lightharness/lightplugin 的独立化障碍**不是 L4 块**，而是 3G2 的 `导入` Python 生态依赖；0C 不触碰其源码，交由 3G2 统一处理，避免与 L4 默认开关口径混淆。

## 5. tests/ 排除样本

- 宽松提及（`引\s*(Python|Py|C|Go|MoonBit)` 任意出现）：**111 处**（与任务卡初始值吻合）。
- 行首块头形态（`^\s*引\s*(Python|Py|C|Go|MoonBit)(?![A-Za-z0-9_])`，非注释行）：35 处，分布于 4 个 `.py` 测试文件（`tests/e2e/test_L3_domain_e2e.py`、`tests/e2e/test_L4_compiled_e2e.py`、`tests/e2e/test_L4_python_e2e.py`、`tests/test_ffi_stdlib_mock.py`），全部是测试字符串/样例，非源码。
- `tests/` 下 `.light` 文件的块头：0 处。
- 扫描器 `tests_excluded` 字段原样记录，源码命中不含 `tests/`。

## 6. D4 草稿：阶段 3 前 L4 默认行为与迁移结论

| 编号 | 决策 | 备选方案 | 影响面 | 验收方式 |
|---|---|---|---|---|
| D4-1 | 阶段 3 前 **维持现行为**：`src` 默认后端继续允许 L4 块内联执行，不新增默认阻断/警告；阶段 2 只做默认后端切换，不叠加 L4 警告，避免“双重破坏”。3F 再提供显式 opt-in：`--enable-l4`（原生腿放行 L4 块）与 `--warn-l4`（仅警告） | A. 阶段 2 起默认阻断 L4：会同时叠加默认切换与 L4 阻断，造成双重破坏；B. 阶段 2 起默认打印警告：噪声大且与 0A 契约冻结（现行为钉住）冲突 | `cli/light.py` 默认行为保持不动；仅 3F 新增旗标 | `tests/test_light_indep_0a.py` 契约快照校验 `--enable-l4/--warn-l4` 当前不存在、L4 默认内联执行；3F 落地后改为旗标行为测试 |
| D4-2 | `examples/` 21 处 `引 Python`（19 文件）全部**标为扩展示例**：其中 4 处 `examples/packages/**`、`examples/real_project/**` 为必需桥接，走 `--enable-l4` 验收；其余 17 处（15 文件）为可选扩展演示 | 直接改写成纯光明：超出阶段 0 范围且会丢失演示目标 | 22 个示例文件不删除、不改写；文档与验收命令标注 | 0C 扫描报告分类计数（必需桥接 4/可选扩展 20）；3F 用 `--enable-l4` 跑通 4 个必需桥接示例 |
| D4-3 | `lightharness`/`lightplugin` 的 0 L4 块结论**只用于划界**，不改其源码；其 `导入` Python 生态依赖（lh src 26 行、lh stdlib 30 行、plugin 0 行）归 3G2 单独处理 | 与 3G2 合并到本卡处理：会越界改动兄弟仓源码 | 兄弟仓保持只读；仅登记线索在 0C JSON | 0C 扫描 `hits=0` + 3G2 线索字段；复核 grep 输出 0 |
| D4-4 | 扫描口径**只认 `.light` 源码行首块头**，排除 `#` 注释与 `tests/` 字符串；`tests_excluded` 透明登记（111/35/0） | 全量 grep 字符串：会把 111 处测试字符串误计为源码引用 | 统计口径固化在 `tools/ci/l4_scan.py` | `tests/test_light_indep_0c.py` 断言 24 处命中、无 tests/py 命中、111 提及仅出现在 `tests_excluded` |
| D4-5 | `引 Python`、`引 Py`、`引 C`、`引 Go`、`引 MoonBit` 统一归类为 **L4 显式扩展**，共享同一默认开关与 `--enable-l4` 语义 | 按语言拆多个开关：增加组合复杂度，无收益 | 仅 1 处 MoonBit、1 处 Go、1 处 C，均在示例 | 扫描器 `by_language` 计数 Python 21/C 1/Go 1/MoonBit 1；`引Python:` 无空格也命中 |

## 7. 验收与留证

- `python3 -m pytest -q tests/test_light_indep_0c.py` 退出码 0。
- 复跑扫描命令生成 `reports/light_indep/0c_l4_refs.json`，字段：`summary`、`hits`（24 条）、`tests_excluded`、`python_ecosystem_imports_3g2`。
- 本卡只新增/修改：`tools/ci/l4_scan.py`、`docs/独立化/ADR-0C-L4引用清单与迁移结论.md`、`reports/light_indep/0c_l4_refs.json`、`tests/test_light_indep_0c.py`；不改产品代码、标准库实现、lightharness/lightplugin 源码。
