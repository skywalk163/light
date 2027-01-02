# ADR-2F：语言覆盖矩阵与闭包编译门禁

- 任务卡：T-1859（depends T-1844 / T-1850 / T-1855；P0/high）
- 基线输入：`reports/light_indep/0b_closure_lang_usage.json`（entry = `lightharness/src/总入口.light`）
- 生成脚本：`tools/ci/indep_lang_coverage.py`
- 产出报告：
  - `reports/light_indep/2f_lang_coverage.json`（schema `light.indep.2f_lang_coverage/v1`）
  - `reports/light_indep/2f_closure_report.json`（schema `light.indep.2f_closure_report/v1`）
- 回归用例：`tests/test_light_indep_2f.py`
- 新增/修改实现：`src/indep/lang_support.py`（新增）、`src/llvm/compiler.py`（只做别名归一化接入与类型检查递归保护）

## 1. 背景与目标

ADR-2F 要给独立化原生编译链一个**可复算的语言覆盖基线**与**闭包编译门禁**：

1. 对 0B 统计出的 guard 闭包语法节点类、语法结构（关键字）、内建、模块导入逐项标注
   `supported / partial / missing`，形成覆盖矩阵；
2. 对 lightharness 入口闭包逐文件跑真实解析探测与真实独立 IR 编译探测，把逐模块状态、
   能编清单、缺口清单落盘为 `2f_closure_report.json`；
3. 补齐闭包所需高频语法/内建，并核对 `docs/known_issues.md` R135-A（语义分析器 v3）
   对独立编译器的影响；
4. 验证 `--backend src` 对拍不回归；
5. 覆盖率不足 100% 时**显式收窄 M4 验收范围**，不写“完整通过”。

## 2. 口径与诚实边界（先读）

- **131 vs 133**：任务卡写的“131 模块闭包”是出题口径；0B 在当前离线 main 上实测
  `guard` 闭包为 **133**（`official_scan` 同为 133、`matches_official=true`），差值为 2。
  本报告如实记录 `plan_card_value=131`、`actual_count=133`、`delta_vs_plan=2`，
  **不伪造 131**、不裁剪文件凑数。
- **native_leg_paths 136**：0B 另外记录了原生腿闭包 `136` 个路径（搜索根
  `lightharness/native_stubs`、`lightharness/src`、`lightharness/stdlib`、`light/stdlib`），
  与 guard 闭包有 24/27 个差异模块（`only_in_guard` / `only_in_native_leg`），两套口径
  分别保留，不合并。
- **独立 IR 探测**：编译探测对每个 guard 文件调用
  `src.llvm.compiler.compile_source_typed(source, opt_level='O0')` 在内存中生成 LLVM IR
  （记录 `ir_bytes` / `ir_sha256` / `ir_nonempty`），不链接 exe、**不解析外部依赖模块**。
  因此含外部导入符号的模块会报 `未定义的段落：<符号>`，归类为
  `unresolved_imported_symbol`，不代表该模块语法/内建一定缺失；该缺口与真正的
  `unsupported_syntax_or_builtin` / 其他编译错误在报告中分列，不静默吞掉。
- 所有“未验证”项（如全闭包工程可执行产物、Windows/Linux 平台）在报告中明确标注，不冒充通过。

## 3. 覆盖矩阵结果（`2f_lang_coverage.json`）

静态核对口径：typed 编译链（`src/llvm/codegen_typed.py`、`src/c_backend.py`、
`src/llvm/runtime_typed.c` 等）中以**带引号注册名**（含 ADR-2F 别名归一化后目标名）为证据；
仅出现在 runtime/转译腿、或仅注释/文本命中的降级为 `partial`；有 runtime 符号但 codegen
未注册分支、或已知未注册内建列 `missing`。

| 类别 | 总项 | supported | partial | missing | 支持率 |
|---|---:|---:|---:|---:|---:|
| 语法节点类 `syntax_node_classes` | 39 | 36 | 3 | 0 | 92.31% |
| 语法结构 `syntax_constructs` | 19 | 15 | 4 | 0 | 78.95% |
| 内建 `builtins` | 201 | 185 | 12 | 4 | 92.04% |
| 模块导入 `imports` | 135 | 118 | 7 | 10 | 87.41% |
| **合计** | **394** | **354** | **26** | **14** | **89.85%** |

> 上表对应脚本重生成后的最终值；矩阵中每一项都带 `name/count/support/reason/evidence`，
> 可直接在 JSON 内逐项核对。**总覆盖率 89.85% < 100%，`full_coverage=false`**，不写“完整通过”。

### 3.1 节点类与语法结构

- **39 个节点类全部可解析，36 supported + 3 partial、0 missing**：
  - `FunctionCallExpr`（20）：计算型函数值调用，复杂组合 partial；
  - `AwaitExpr`（7）：协程等待基础支持，异步闭包组合 partial；
  - `YieldStmt`（3）：生成器状态机已实现，高层生成场景按 0G/2C 边界 partial。
  - 其余如 `Identifier/StringLiteral/BinaryOp/ParagraphCall/VarDecl/IfStmt/ReturnStmt/
    NumberLiteral/IndexAccess/Paragraph/MemberAccess/DictLiteral/ListLiteral/Assignment/
    ExportStmt/ForeachStmt/ThrowStmt/ClassInstantiation/WhileStmt/Parameter/ImportStmt/
    MethodDefinition/IndexedAssignment/AttributeDeclaration/TryStmt/ContinueStmt/Module/
    SliceExpr/UnaryOp/BreakStmt/ScopeDeclStmt/KeywordArg/ClassDefinition/TupleLiteral/
    StringInterpolation/Pipeline` 均 supported。
- **19 个语法结构 15 supported + 4 partial、0 missing**：
  - `引`（330）：L4 外语言块，原生腿不加载 Python 生态（D1/D7 设计边界，partial）；
  - `匹配`（185）、`等待`（92）、`异步`（42）：解析已覆盖，复杂原生组合按 partial 登记，
    需后续闭包工程编译实测确认。

### 3.2 内建（201 项）

- **高频内建别名已通过 `src/indep/lang_support.py` 归一化补齐**（AST 级，仅对非自定义段落、
  非显式导入名的调用生效，不覆盖用户自定义/导入同名符号）：
  - `去空白` / `去除首尾空白` / `去空格` → `去除空白`
  - `去除左侧空白` → `lstrip`；`去除右侧空白` → `rstrip`
  - `字符串对齐右` → `右对齐`；`字符串对齐左` → `左对齐`
  - `字符串计数` → `计数`；`路径连接` → `连接路径`
  - 接入点：`src/llvm/compiler.py` 的 `compile_source_typed` / `compile_modules_typed`
    （`AstAdapter.convert_module` 之后调用 `_apply_indep_builtin_aliases`，导入失败静默保持原 AST）。
  - 影子规则：只改带括号的真实 `FunctionCall`；若模块内存在同名段落/类/显式导入/
    变量声明/参数（`VariableDeclaration/Parameter/Assignment`），整个模块不改写该名字。
    实测 guard 闭包中这些名字均来自显式导入或 stdlib 自定义段落（影子命中），因此
    `alias_normalization.files_rewritten_count=0`（正确地不劫持用户/标准库定义）。
- **仍然缺失的 4 项内建**（`KNOWN_UNREGISTERED_BUILTINS`，需后续 ADR/任务卡补
  `src/llvm/codegen_typed.py` 分支，本卡 paths 不允许改 codegen_typed，故如实列缺口）：
  - `字典值列表`（11）：`runtime_typed.c` 已有 `dv_dict_values`，但 `codegen_typed.py`
    未注册对应内置分派；
  - `字典项列表`（4）：runtime/codegen 均缺双向分派；
  - `创建临时目录`（2）：原生链未注册对应分支；
  - `字符串全数字`（2）：`codegen_typed.py` 未注册分支。
- **12 项 partial**：`字节长度`（runtime 有符号但 codegen 未注册分支）、`序列化`（11）、
  `列表反转`、`字符串反转`、`字符串对齐居中`、`替换字符串次数`、`皆空`、`转标题`、
  `随机浮点`、`随机选择`（仅转译腿/编译器静态引用或仅类似符号，typed 原生分支未登记），
  以及 `写入`（1）、`拼接`（1）（仅 runtime/转译腿弱证据，需后续闭包实测）。
- 完整缺口与逐项理由见 `2f_lang_coverage.json` 的 `matrix.builtins` 与
  `high_frequency_gaps`。

### 3.3 模块导入（135 项）

- 118 项在 `lightharness/src`、`lightharness/stdlib`、`light/stdlib` 或 native_stubs 找到
  同名 `.light` 模块；7 项命中 `native_stubs` 桩（`沙箱_freebsd`、`进程树`、`沙箱_bwrap`、
  `沙箱_seatbelt`、`沙箱探测`、`沙箱_windows`、`沙箱统一`），按接口同形/能力降级标 partial。
- **10 项 Python 标准库依赖缺失**（设计边界 D1/D7：原生腿不加载 Python 生态）：
  0B 明确登记 `codecs/ctypes/shutil/tempfile` 4 项；使用统计中另见 `re(8)、sys(7)、
  os(5)、time(5)、subprocess(3)、threading(3)` 共 6 项（与 `PY_STDLIB_NAMES`
  交叉核对），合计 10 项；原生替代能力由 native_stubs/标准库层承担，需后续闭包工程验证。

## 4. 闭包解析与独立编译探测（`2f_closure_report.json`）

### 4.1 解析探测：100% 可解析

- guard 闭包实测 **133/133 parse_ok**（`LightParser` → `AstAdapter.convert_module`），
  `parse_failures=[]`；native_leg 闭包 136 个文件中的共集合同样全部 parse_ok。

### 4.2 独立 IR 编译探测：53 可编 / 80 缺口

- 逐模块 `compile_source_typed(O0)`：**53 个成功产出非空 LLVM IR**，80 个失败，
  合计 133，无缺失文件、无静默跳过；
- 失败分类统计：`unresolved_imported_symbol` **80/80**（全部是单模块探测不解析外部依赖
  导致的 `未定义的段落：<符号>`；不是语法解析失败或“暂不支持”类硬缺口）；
- 高频未解析符号（`gap_symbols_top`）：`去除首尾空白`(5)、`路径连接`(4)、`匹配正则`(4)、
  `获取环境变量`(4)、`字符转ASCII`(3)、`字符串对齐右`(3)、`HTTPPost`(2)、`是已知预设`(2)、
  `是有效模式`(2)、`取调用根`(2)、`造工具结果`(2) 等；
- 因为本探测不解析导入，**不能把 53/133 说成“闭包已可编译”**；能编清单 `compiled_modules`
  与缺口清单 `gap_modules`（含每个文件的 `gap_kind/gap_symbol/error/note`）均已落盘。
- 对个别模块（如 `lightharness/src/智能体指令.light`）类型检查阶段触发 `RecursionError`：
  已在 `src/llvm/compiler.py:_run_type_check_on_ast` 中捕获 `RecursionError` 并仅
  verbose 告警跳过（不改语义基线，不吞语法/代码生成错误）；该模块现报正常未解析符号
  缺口而非递归崩溃。

## 5. known_issues.md R135-A 核对

- `docs/known_issues.md:46` 残留登记：SemanticAnalyzer v3 节点分派覆盖 **67/102**，
  未定义符号假阳性率 **21.1%（63/298 文件）**，编译链默认关闭。
- **独立编译器不沿用该语义分析器**：`compile_source_typed` / `compile_modules_typed` /
  O0 IR 探测链不调用 SemanticAnalyzer v3，其 67/102 覆盖率与 21.1% 假阳性只影响 src
  语义告警路径，不构成独立编译阻断；报告中 `known_issues_check` 显式记录该结论与
  `_run_type_check_on_ast` 的 RecursionError 保护措施。
- 0B `usage.native_leg.known_issues` 的原始引用与上述常量一致，测试中做一致性断言。

## 6. `--backend src` 对拍不回归

- 复用 ADR-2A `src/indep/conformance_cases.py`：`hello`、`strings_unicode`、
  `math_numeric`、`json_roundtrip` 与负例 `json_invalid`，逐用例真实调用
  `run_case(repo, "src", ...)` 执行 `cli/light.py --backend src`；
- 结果：**5/5 passed**（`status=passed`），见报告 `src_backend_conformance`；
- 本次对 `compiler.py` 的改动只增加独立编译入口的别名 AST 归一化与类型检查递归保护，
  不改 `--backend src`（Python 转译腿）路径；既有 `tests/test_light_indep_2a.py` /
  `2b` 相关用例在本卡验证中复跑确认不回归。

## 7. M4 范围显式收窄（不写“完整通过”）

- 静态覆盖 354/394（89.85%）< 100%，独立 IR 探测 53/133 可编、80 项缺口且 **全部可 parse**；
  `full_coverage=false`。
- **纳入 M4 验收**：
  1. guard 实测 133 个 `.light` 全部可 parse（计划口径 131，差值 2 如实记录）；
  2. 独立 IR 探测可编的 53 个模块清单（见 `compiled_modules`）；
  3. 已补齐的高频内建别名白名单与影子规则；
  4. known_issues R135-A 语义分析器不纳入独立编译器；
  5. `--backend src` 对拍基线 5/5 不回归。
- **收窄出 M4 / 转后续任务卡**：
  1. 80 个单模块探测缺口（以 `unresolved_imported_symbol` 为主）需闭包工程依赖解析编译；
  2. Python 生态依赖（`re/sys/os/time/subprocess/threading/shutil/codecs/ctypes/tempfile`）
     原生腿不加载，按 D1/D7 设计边界另行处理；
  3. 仍未注册的 4 项内建（`字典值列表/字典项列表/创建临时目录/字符串全数字`）与 9 项
     partial 内建需后续任务卡补 `codegen_typed.py`（本卡 paths 未授权修改）；
  4. 全闭包工程可执行产物/运行语义对拍与上游 lightharness 全量业务测试，超出本卡范围。

## 8. 复现命令

```bash
python3 tools/ci/indep_lang_coverage.py --self-test
python3 tools/ci/indep_lang_coverage.py   # 重新生成两份报告（约 1 分钟）
python3 -m pytest -q tests/test_light_indep_2f.py
```
