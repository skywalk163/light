# ADR-3F：L4 外语嵌入块显式开关（T-1869）

- 状态：已实施
- 日期：2027-01-02
- 任务卡：T-1869
- 关联：`docs/独立化/ADR-0C-L4引用清单与迁移结论.md`（D4 决策）、`docs/迁移指南-L4显式开关.md`

## 1. 背景与结论

`引 Python:` / `引 Py:` / `引 C:` / `引 Go:` / `引 MoonBit:` 这类 L4 外语嵌入块会引入
Python/C/Go/MoonBit 的外部语言语义与运行时，是光明独立化的隐式依赖口子。阶段 0 的
0C 清单确认产品源码（`src/`、`stdlib/`、`lightharness/`、`lightplugin/`）为 **0 处 L4**，
24 处 L4 全部集中在 `examples/` 的 22 个演示文件里。

**决策：L4 默认关闭；提供统一显式开关 `--enable-l4`（等价环境变量
`LIGHT_ENABLE_L4=1`）。默认遇到 L4 块在编译期直接报错，错误信息同时给出语言名、
文件:行号、开启方式；显式开启后 `src` 腿恢复阶段 0 基线行为，原生腿对不支持的
语言给出明确诊断，绝不静默回退到 Python。**

## 2. 开关定名与入口

| 入口 | 形式 | 行为 |
|---|---|---|
| CLI 显式开关 | `light --enable-l4 run ...` 或 `light run --enable-l4 ...` | 开启 L4；全局位置与子命令位置均接受 |
| CLI 编译开关 | `light compile --enable-l4 文件.light` | 开启 L4 后走 `src` 腿生成 Python |
| 环境变量 | `LIGHT_ENABLE_L4=1`（也接受 `true/yes/on/enable/enabled`，大小写不敏感） | 等价开启，便于 CI/嵌入式调用 |
| 缺省 | 不传开关且环境变量未开 | **关闭**：编译期拒绝任何 L4 块 |
| Python API | `PythonCodeGenerator(enable_l4=True/False/None)` | `None` 读环境变量；直接调用 `generate` 也会做 AST 级门禁 |

选 `--enable-l4` 而不是配置文件项：CLI 显式可见、可随命令复现，避免隐式配置让
不同工作目录产生不同默认行为；环境变量只作为等价逃生口，不新增配置解析复杂度。
0C D4 草案提到的 `--warn-l4` 仅警告模式不在本卡范围，未实现。

## 3. 默认关闭时的行为与错误格式

在词法/语法分析之前做源码级扫描（`src/ai_pyisms.py::scan_l4_source`）：跟踪嵌入块
起止（`引|嵌入 ...:` 到 `结束引|结束嵌入`），只把首词为 `Python/Py/C/Go/MoonBit`
的块判为 L4；`引 SQL`、`引 模式`、`引 正则/Regex`、`引 公式/数学/Math` 等 L3 域
不拦截。块内代码/注释与普通注释行不误报。

错误示例（`light run demo.light`，第 2 行为 `引 Python:`）：

```
错误: L4DisabledError
  L4 外语嵌入块默认关闭：第 2 行发现「Python」嵌入块（demo.light:2）。
  L4 引用会引入 Python/C/Go/MoonBit 外部语言语义，核心链路禁止隐式依赖；
  开启方式：显式传入 --enable-l4（例如 `light run --enable-l4 文件.light`
  或 `light compile --enable-l4 文件.light`），或设置环境变量 LIGHT_ENABLE_L4=1。
```

- 语言名保留源码原词，别名 `Py` 显示为 `Py（Python）`；
- 文件:行号来自源码扫描（1-based），`light run`/`light compile` 传真实入参路径；
  依赖模块在 `_resolve_local_imports` 中逐个检查并带其磁盘路径；
- 直接调用 `PythonCodeGenerator.generate(module)` 时兜底做整棵 AST 遍历
  （`check_l4_ast`），覆盖嵌套在段落/类/块里的 `EmbedBlock`，同样给出 AST 行号；
- 默认关闭只拦截 L4 块，无 L4 的普通源码编译/运行路径不受影响。

## 4. 开启后的后端行为

### 4.1 `src` 腿（阶段 0 基线）

`--enable-l4` / `LIGHT_ENABLE_L4=1` 透传到 `_compile_src`、`_resolve_local_imports`
以及每个依赖模块的 `PythonCodeGenerator(enable_l4=...)`；`generate()` 默认关闭门禁
放行，随后沿用既有 `_generate_embed_block` 实现（Python/Py 作用域隔离沙箱、C 等
原有路径），行为与阶段 0 基线逐字一致。`--backend src` 保留，仍是默认后端。

### 4.2 原生腿（`native` / `llvm-typed`）

原生腿当前**不内嵌** Python/C/Go/MoonBit 外部语言运行时（`codegen_typed.py` 无
EmbedBlock 语句实现）。因此：

- 默认关闭时，`light run/compile --backend native` 在进入 clang 前就以统一 L4 错误
  失败（含语言名/文件:行号/开启方式）；
- 显式开启后，原生腿对五类 L4 语言给出明确诊断，例如：
  `原生腿不支持 L4 外语嵌入块「Python」（demo.light:2）：原生腿不加载
  Python/C/Go/MoonBit 外部语言运行时，也不会静默回退到 Python；请改用
  --backend src --enable-l4 转译腿运行/编译，或移除该嵌入块。`
- 另在 `src/llvm/codegen_typed.py::_reject_unsupported_stmt` 对适配层落入的
  `<unknown:EmbedBlock>` 特判，抛出 L4 专属说明，而不是泛化的“暂不支持语句类型”，
  防止直接调用原生编译 API 时静默或误导。

## 5. 改动文件

- `src/ai_pyisms.py`：新增 `L4_SWITCH_ENV`、`L4_LANGUAGE_CANON`、`L4Occurrence`、
  `L4DisabledError`、`L4NativeUnsupportedError`、`l4_is_enabled`、`scan_l4_source`、
  `check_l4_source`、`check_l4_native_source`、`check_l4_ast`；不改 `scan()` 原有
  D1xx 诊断行为。
- `src/code_generator.py`：`PythonCodeGenerator(enable_l4=...)`，`generate()` 入口
  AST 门禁。
- `cli/light.py`：全局及 `run`/`compile` 子命令 `--enable-l4`；`_compile_src` /
  `_resolve_local_imports` / `_run_src` 透传开关与文件标签；原生 `_run_native`、
  `cmd_compile` 原生分支接入原生门禁；帮助与示例文案更新。
- `src/llvm/codegen_typed.py`：`<unknown:EmbedBlock>` 的 L4 显式诊断。
- `examples/`：22 个文件、24 处 L4 块（Python 21、C/Go/MoonBit 各 1）在文件尾追加逐块
  注释 `# [L4 扩展示例] 第 <行号> 行 引 <语言>：需显式开启 --enable-l4（或 LIGHT_ENABLE_L4=1）；默认关闭时编译期报错`，
  不改任何示例语义/代码，也不移动既有源码行号（保证 0C 清单行号核对不回归）。
- `docs/独立化/ADR-3F-L4显式开关.md`（本文件）、`docs/迁移指南-L4显式开关.md`。
- `tests/test_light_indep_3f.py`：默认失败提示、显式开启/环境变量基线、原生诊断、
  L3 不误伤、examples 标注与普通源码不回归等测试。

未改动 `lightharness/`、`lightplugin/` 源码（0C 确认 0 处 L4，既有路径不受影响）。

## 6. 验证与留证

- `python3 -m pytest -q tests/test_light_indep_3f.py`
- 手工实测：默认 `run/compile` 含 `引 Python:` 失败且含语言/文件:行号/开启方式；
  `--enable-l4`（子命令前/后）与环境变量 `LIGHT_ENABLE_L4=1` 均得到与阶段 0 一致
  的 `src` 输出；`native` 默认与开启后均为明确诊断（见 summary）。
- 未实测项：C/Go/MoonBit 示例在 `src` 腿的真正外部工具链执行依赖本机 gcc/go/moonc，
  不在本卡环境验证范围内；本卡只验证默认门禁与开启后生成/诊断不被阻断。

## 7. 边界与剩余风险

- 源码扫描按行头识别 L4 块；L3 域（SQL/模式/正则/公式）不拦；未来若新增 L4 语言名，
  需同步维护 `L4_LANGUAGE_CANON`；
- `L4DisabledError` 在 `light run` 走 `format_error` 会带“错误: L4DisabledError”标题
  并展示源码片段，属预期输出格式；`light compile` 输出“编译错误: ...”；
- `tests/test_light_indep_0a.py` 的阶段前契约快照仍断言“无 L4 开关”（该文件不在
  T-1869 paths 内，本卡未改）；按任务边界交集成负责人/后续契约任务更新；
- 显式开启后若 L4 块自身运行失败，仍按既有 src 腿错误路径报告，不在本卡改变其语义。
