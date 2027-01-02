# ADR-2A：光明原生执行形态规范（X = 原生 runner / 编译执行）

- 任务卡：T-1854（light，medium）
- 状态：规范与参考实现已落地；与 `src` 后端小样本对拍通过（macOS x86_64 实测）
- 决策依据：ADR-0E（D3/D7）已判定 **X = 原生 runner/编译执行**（`light run` 编译到临时目录并执行原生产物，等价 `--backend llvm-typed`），**Y = 原生 llvm-typed/native**；不是轻量 VM 字节码。本 ADR 不引入字节码指令集/VM 分派，只规定原生执行形态的产物契约、入口行为、元数据信封、调试行号、模块/导入、版本兼容诊断与对拍基线。
- 参考实现：`src/indep/exec_format.py`（LRN1 编解码 + 编译入口骨架 + 兼容性检查）
- 共用对拍用例：`src/indep/conformance_cases.py`（供 2A/2B/2C/2F 共用）
- 验收测试：`tests/test_light_indep_2a.py`

## 0. 结论摘要

1. **执行形态**：原生编译执行（native-compile-execute），不是字节码 VM。`light run <file>` 的 X 入口 = 把源码编译为临时目录中的原生可执行文件（复用阶段 1 的 typed 编译器/runtime/TLS 静态库），再以子进程执行该产物并透传退出码；`light compile` 默认产物 Y = 原生可执行文件。
2. **产物规范**：平台原生可执行文件（ELF/Mach-O/PE；链接 `liblight_runtime_typed.a` + mbedTLS 静态库或平台 Schannel），并可选携带 **LRN1 执行描述信封**（Light RunNative Format v1.0）记录版本、目标三元组、runtime ABI、入口符号、模块/导入、字符串常量池与调试行号。
3. **格式版本**：魔数 `LRN1`，版本 `1.0`（头 48 字节：`magic[4] + major:u16 + minor:u16 + flags:u32 + payload_len:u32 + payload_sha256[32]`，payload 为确定性 UTF-8 JSON）。
4. **兼容策略**：主版本必须为 `1`；`minor <= 1.0` 兼容读取（缺省字段降级补默认）；未来主/次版本、坏校验、截断、魔数错误都显式拒绝并给出中文诊断，绝不猜测执行。
5. **语义对齐**：统一 `light-runtime-typed-abi-v1` 值模型（空/布尔/整数/浮点/字符串 UTF-8/列表/字典/函数）、UTF-8 字符串、异常非 0 退出、stdlib 搜索根优先级与内建导出；小样本 `hello` / 字符串 / 数学 / JSON 与 `src` 后端逐字节对拍一致。
6. **范围边界**：2A 不改默认后端（2D 完成切换）、不改 `src` 后端语义；`--backend src` 永久保留为显式兼容路径。

## 1. 格式与入口规范

### 1.1 LRN1 二进制信封

| 偏移 | 字段 | 类型 | 说明 |
|---:|---|---|---|
| 0 | magic | 4 bytes | 固定 ASCII `LRN1` |
| 4 | major | u16 LE | 主版本，当前 `1`；不同主版本拒绝 |
| 6 | minor | u16 LE | 次版本，当前 `0`；支持向下兼容读取 |
| 8 | flags | u32 LE | bit0 `HAS_NATIVE_PAYLOAD`（伴随原生可执行产物）；bit1 `HAS_DEBUG_LINES`（带源码行号表） |
| 12 | payload_len | u32 LE | JSON payload 字节数 |
| 16 | payload_sha256 | 32 bytes | payload 的 SHA-256（防截断/损坏/篡改） |
| 48 | payload | UTF-8 JSON | 键排序、紧凑分隔、中文不转义的确定性 JSON |

payload（schema `light.indep.native_exec_descriptor/v1`）字段：

- `format_version`（`"1.0"`）、`kind`（`native-executable` / `native-ir`）、`schema`；
- `target_triple`（如 `x86_64-apple-macosx`）、`runtime_abi_tag`（`light-runtime-typed-abi-v1`）、`compiler_version`、`entry_symbol`（默认 `_light_main`）；
- `module`：模块名/源文件名/源码 SHA-256/字节数/行数/`imports`/`stdlib_dir`；
- `imports[]`：`module`、`symbols[]`、`kind`（`from-import` / `import`）、`stdlib`；
- `builtins[]`：源码调用的内建/导出函数名；
- `constants.strings[]`：**字符串常量池**（索引、值、UTF-8 字节数、编码），保留中文原样；
- `debug_lines[]`：源码级调试行号表（1-based 行号、UTF-8 字节起止偏移、行文本 SHA-256 前缀、是否非空、缩进）；
- `semantics`：值模型/字符串/异常/模块/内建/入口约定；
- `native_contract`：执行形态、编译入口、runtime 静态库列表、argv/退出码约定、临时构建目录、`no_implicit_python: true`。

原生可执行文件本身仍是平台原生二进制；LRN1 只做元数据/兼容性校验与调试行号映射，**不包裹/不替代可执行文件，也不承担字节码解释**。`src/indep/exec_format.py` 提供 `encode_descriptor` / `decode_descriptor` / `write_descriptor` / `read_descriptor` / `audit_descriptor` 参考实现，以及 `build_manifest_from_source` 编译入口骨架（抽取模块、导入、内建、字符串常量池与调试行号）。

### 1.2 运行入口约定（X 路径）

| 项 | 约定 |
|---|---|
| `light run <file>` | 编译到系统临时目录（不写源码树 `.ll/.o/.exe`）→ 执行原生产物 → 退出码原样返回 |
| `light compile <file>` | 默认 Y = 原生可执行（`-o` 指定输出），等价 `--backend llvm-typed`；`native` 为一等别名 |
| `--backend src` | 显式兼容路径：Python 转译执行/产出 `.py`，永久保留；无 Python 时给明确缺依赖错误，不静默回退 |
| 参数透传 | 产物 `argv[0]` 为自身路径，用户实参从 `argv[1:]` 透传；`--` 后参数不污染 CLI 选项 |
| `--stdlib-dir` | 仅 `run` 注册，默认 `None`；有效显式目录为第一优先级，跳过 cwd/脚本目录探测；无效目录回退探测链不报错、不改变退出码（ADR-0G 冻结契约） |
| 默认路径禁 Python | 运行期不隐式启动 Python 子进程；shim 命中必须为 0（2D 验收） |
| 临时目录 | `run` 模式产物只在临时目录生灭；编译失败返回非 0 并给可读错误摘要 |

### 1.3 版本兼容策略与诊断

| 情况 | 行为 | 诊断 |
|---|---|---|
| `major == 1`, `minor <= 0` | 正常读取；旧次版本缺失字段按缺省补默认 | — |
| `major != 1` | 拒绝（`IncompatibleFormatVersion`） | `不兼容的 Light 原生执行格式版本 X.Y：当前运行时支持 1.x（<= 1.0）…` |
| `major == 1`, `minor > 0` | 拒绝（`IncompatibleFormatVersion`） | 同上，提示“产物由更新次版本生成，请升级当前 light 运行时” |
| 头部版本与 payload `format_version` 不一致 | 拒绝（`FormatError`） | `LRN1 头部版本 … 与 payload format_version … 不一致` |
| 截断 / 长度不符 / 魔数错 / SHA-256 校验失败 | 拒绝（`FormatError`） | 分别给出截断字节数、长度期望/实际、魔数期望、校验失败诊断 |
| 目标三元组或 runtime ABI 不匹配 | 拒绝（`IncompatibleTargetError`） | `不兼容的目标平台：…` / `不兼容的 runtime ABI：…` |

兼容性策略由 `exec_format.version_policy()` 机器可读暴露（`major_must_match_minor_backward_compatible`，当前支持范围 `1.0..1.0`）。未来若扩展 payload 字段，次版本递增且旧运行时对未知未来次版本必须拒绝而非忽略；旧次版本读取时只补缺省、不静默丢字段。

## 2. 与 `src` 后端的语义对齐范围

| 语义面 | 规范 | 对齐说明 |
|---|---|---|
| 值类型 | 空/布尔/整数/浮点/字符串/列表/字典/函数 | 与 `runtime_typed.c` `LightValue` ABI（`light-runtime-typed-abi-v1`）一致 |
| 字符串 | UTF-8，保留中文与多字节字符；`+` 拼接、`==` 比较 | 常量池 `utf8_bytes` 按 UTF-8 字节计，调试行号按 UTF-8 字节偏移 |
| 数学 | 整数 `+ - * / %`、浮点除法结果（如 `7 / 2 == 3.5`）、括号优先级 | 与 `src` 后端逐输出一致 |
| JSON | `从 JSON 导入 解析JSON, 序列化JSON`；中文不转义；非法输入抛“JSON 解析失败” | 2C 扩展负例（Unicode/非法输入）共用同一用例集 |
| 异常 | 运行时错误非 0 退出并输出错误；不吞异常、不静默回退 Python | 负例检查非 0 且含错误标记 |
| 模块导入 | `从 M 导入 a, b` / `导入 M`；stdlib 搜索根优先级见 1.2；导入拓扑展开 | 2A 参考实现抽取 imports 写入描述符 |
| 内建函数 | `打印/输出/印`、读写文件、类型/转换、运行时错误等；未覆盖内建显式诊断 | 不把 Python 调用混入默认路径 |
| 默认后端 | 2A 保持现状（`src`），2D 才切换默认 | 不越界改 `cli/light.py` |

### 2.1 共用小样本对拍用例（`src/indep/conformance_cases.py`）

| id | 语义面 | 输入要点 | 期望（src 基线，X 必须逐字节一致） |
|---|---|---|---|
| `hello` | hello/中文输出 | `印("你好，世界")` | `你好，世界\n` |
| `strings_unicode` | 字符串/UTF-8 | 中文拼接、ASCII 拼接、`==` | `你好，世界\nabcdef\n真\n` |
| `math_numeric` | 数学 | 整数优先级/取模、`7 / 2`、括号 | `7\n3\n3.5\n5\n` |
| `json_roundtrip` | JSON/Unicode | 解析中文+数字+列表，再序列化 | `世界\n42\n{"名字": "世界", "数": 42, "列": [1, 2]}\n` |
| `json_invalid`（负例） | 非法输入 | `解析JSON("{非法")` | 非 0 退出且含 `JSON 解析失败`（2C 全量验收，2A 已登记） |

对拍辅助 `run_case` / `assert_case_matches_src` 以 `src` 后端为唯一语义基线，X 路径（`llvm-typed` / 后续 2B runner）输出或退出码分叉立即 AssertionError。2B/2C/2F 直接复用此模块的用例 ID，不得各写一套分叉样本。

## 3. 验证结果（实测，macOS x86_64）

命令：`python3 -m pytest -q tests/test_light_indep_2a.py`

- 结果：**9 passed**（耗时约 99 s，含 `src` 后端 4 个样本与 `llvm-typed` 原生编译执行对拍；JSON 原生编译约 49 s，工程构建器较重）。
- 覆盖：
  - LRN1 魔数/版本/flags/payload 长度/SHA-256 校验、编码→解码往返无损（含中文常量池 6 字节、调试行号字节偏移）；
  - 版本拒绝诊断：主版本 `2.0`、次版本 `1.1`、头部/payload 版本不一致、截断、坏魔数、payload 篡改、长度不符；
  - 目标平台/runtime ABI 不匹配诊断；
  - 共用样本登记与 4 个 X vs `src` 对拍全部一致（JSON 样本原生编译执行结果与 src 逐字节一致）。

## 4. 未验证 / 降级 / 剩余风险

- **未验证**：Windows / Linux 本机未实测（当前仅 macOS x86_64）；相关行为按 ADR-1D M1b 分平台门禁处理。
- **未验证**：LRN1 仅作为规范参考实现/编译入口骨架落地，2A 尚未把它强制嵌入每个原生产物或安装包；实际强制写入/校验由后续 2B/2D/2F 按本规范接入，当前不以“有编解码器”宣称产物已带信封。
- **未验证**：完整语言语义（类/异常捕获/泛型/完整标准库/多模块闭包）不在 2A 范围（见 2F 覆盖矩阵与缺口清单）；2A 只声明与 `src` 对齐的上述语义面。
- **剩余风险**：`extract_imports`/`extract_builtins`/字符串常量池抽取是源码级参考骨架（正则），遇到复杂语法/注释中的关键字可能多抽或少抽，正式产物元数据应以编译器 AST 抽取为准（2F 接入）。
- **剩余风险**：原生产物依赖平台链接器/SDK（macOS SDK 未随包的问题见 ADR-1D），干净机无 SDK 时编译失败；LRN1 兼容检查不能替代编译期工具链检查。
