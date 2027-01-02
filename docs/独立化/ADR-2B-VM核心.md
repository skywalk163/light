# ADR-2B：X 核心（原生 runner）与内建分派

- 编号：ADR-2B（系列 `light-indep`，任务 T-1855）
- 状态：已定稿（2027-01-02）
- 依赖：ADR-0E（X = 原生 runner/编译执行）、ADR-1A（编译器原生最小闭环）、ADR-1B（运行时/TLS/标准库包）、ADR-2A（LRN1 执行描述信封，可选 sidecar 接入）
- 实现：`src/indep/native_runner.py`、`src/indep/bench_2b.py`
- 报告：`reports/light_indep/2b_bench.json`
- 验收测试：`tests/test_light_indep_2b.py`

## 0. 结论（先看这里）

| 项 | 结论 |
|---|---|
| X 后端取值 | `llvm-typed`（别名 `native`），与 ADR-0E D3/D7 一致；**不是** VM 字节码 |
| `light run` 执行形态 | 编译到临时目录 → 直接执行原生产物 → 透传 stdout/stderr/退出码，临时目录默认清理 |
| 默认切换 | **本卡不切默认**；`cli/light.py` 的 `run`/`compile` 默认仍为 `src`，切换由 ADR-2D（T-1857）落地 |
| 内建分派 | 打印/读取文件/写入文件/追加文件/长度/类型/转整数/码位/字符/TLS 后端/ABI 标签均映射到既有 runtime 符号，不引入 Python 调用 |
| 核心用例对拍 | hello、函数+循环、字符串（含 Unicode）、列表/字典 4 组样本 X 与 `src` 逐字节一致（另验证退出码透传） |
| 启动开销（macOS x86_64 本机实测） | 原生 hello 冷启动 **P50 11.514 ms / P95 14.673 ms**；同机 `src` P95 6097.201 ms；门槛 P95≤1.2×src 且 P50≤50ms、P95≤500ms → **通过**（hello 产物 348,520 B ≤ 1 MiB） |
| 未测平台 | Windows / Linux 本次「未验证」，报告中如实标记，不参与放行 |

## 1. 实现

### 1.1 `src/indep/native_runner.py`

- `SCHEMA = "light.indep.native_runner/v1"`，`X_BACKEND = "llvm-typed"`，`X_BACKEND_ALIASES = ("llvm-typed", "native")`。
- `compile_native(source_path, output_path=None, verbose=False, optimize_level=2, optimize_size=False, debug=False, search_paths=None, write_descriptor=True)`
  - 复用阶段 1 `src.llvm.compiler.compile_light_typed`（内部走 `compile_light_project`/codegen、`runtime_typed.c` 与 mbedTLS 静态库），不自写编译器。
  - 若 `src.indep.exec_format` 可用（ADR-2A 已合入时），在产物同目录写 `<output>.lrn` sidecar，返回其路径；未合入时跳过并返回 `None`，不阻塞 2B 独立验收。
- `run_native_file(source_path, argv=None, capture=True, timeout=None, ...)`
  - 在系统临时目录 `light_x_native_*` 编译，执行产物，收取 `rc/stdout/stderr` 及 `compile_seconds/run_seconds/total_seconds/exe_bytes`；`capture=False` 时直连终端（CLI 交互）。
  - `stdlib_dir`：传入有效目录时作为第一优先级 `search_paths`；目录无效时不报错回退现有探测链（对应 ADR-0G 契约；2B 不改变 CLI 注册面）。
  - 输出规范化 CRLF→LF（仅 `capture=True`）。
- `run_native_args(args)` / `main(argv)`：可独立运行的 X 入口
  - `python -m src.indep.native_runner run <file> [--backend llvm-typed|native] [--stdlib-dir DIR] [-v] [--optimize O] [--debug] [-- 用户实参...]`
  - `compile <file> -o <out> ...`、`--version`
  - 退出码透传：`退出(3)` → 入口返回 3（与 `cli/light.py --backend llvm-typed` 一致）。
- 异常：`NativeRunError`。

### 1.2 与阶段 1 编译器/运行时/TLS 静态库的复用边界

| 层 | 归属 | 2B 是否修改 | 说明 |
|---|---|---|---|
| 源码解析 → 语义/类型检查 → LLVM IR → 原生产物 | 阶段 1 `src/llvm/compiler.py` 等 | 否 | 通过 `compile_light_typed` 调用 |
| 运行时函数（`dv_*`） | 阶段 1 `src/llvm/runtime_typed.c` | 否 | 2B 只做名字分派表，不新增/不改语义 |
| TLS 静态库与 `dv_tls_backend`/`dv_runtime_abi_tag` | 阶段 1A/1B 运行时/TLS 打包 | 否 | 由阶段 1 产物链接链提供，2B 不重写 |
| 临时目录/参数/退出码/输出捕获、内建分派表、基准 | 2B `src/indep/native_runner.py`、`bench_2b.py` | 是 | 本次新增 |
| LRN1 描述信封 | ADR-2A `src/indep/exec_format.py` | 否（可选 sidecar） | 未合入时自动跳过 |
| CLI 默认值与子命令注册 | ADR-0G `cli/light.py` | 否 | 2D 负责切换 |

### 1.3 内建分派表（`BUILTIN_DISPATCH`）

| 光明内建 | runtime 符号 | 类别 |
|---|---|---|
| 打印/输出/印 | `dv_println`、`dv_print` | io |
| 读取文件 | `dv_read_file` | fs |
| 写入文件 / 追加文件 | `dv_write_file` / `dv_append_file` | fs |
| 长度/长 | `dv_len` | collection |
| 取类型/类型 | `dv_get_type_name` | introspection |
| 转整数 | `dv_to_int` | convert |
| 码位 / 字符自码位 | `dv_ord` / `dv_chr` | string |
| TLS后端 | `dv_tls_backend` | tls（阶段 1 提供） |
| ABI标签 | `dv_runtime_abi_tag` | abi（阶段 1 提供） |

## 2. 性能与启动开销（`reports/light_indep/2b_bench.json`）

- 口径：hello 源码 `印("你好，世界")`，native 样本 20 次（预热 3）、src 样本 5 次（预热 1），均校验输出等于 `你好，世界\n`。
- 门槛（ADR-0E 初版上限，只收紧不放宽）：native P95 ≤ 1.2 × src P95，且 native P50 ≤ 50 ms、P95 ≤ 500 ms，hello 产物 ≤ 1 MiB。
- macOS x86_64 实测（本机）：native P50 11.514 ms、P95 14.673 ms；src P95 6097.201 ms；比值远小于 1.2；产物 348,520 B。
- `decide_gate` 与 `--self-test` 已覆盖改慢判红；Windows/Linux 报告标 `未验证`（不伪造）。

## 3. 干净机口径与限制

- 已验证：在 `PATH` 仅含记录型 `python/python3/py` shim、`HOME`/`TMPDIR` 指向临时目录、`LC_ALL=C` 环境下，用绝对路径 `python3 -m src.indep.native_runner run hello.light` 可输出 `你好，世界`，shim 日志 0 命中。
- 已验证：编译产物在 `PATH=""` 下可直接运行（不依赖 Python 环境变量）。
- 如实说明：2B 阶段入口本身的启动仍是 Python CLI/模块（`python -m ...`），编译期由 `compile_light_typed` 查找 clang；真正无 Python 宿主机与独立安装包集成由 ADR-1D/2D/2F 衔接，本卡不做「无 Python 解释器宿主机」声明。`PATH` 干净测试证明的是**运行期不调用 Python 子进程**。
- 未改 `src/llvm/runtime_typed.c`（禁止路径），若后续需要新 runtime 符号按任务卡在 summary 中提补丁建议。

## 4. 测试覆盖（`tests/test_light_indep_2b.py`）

1. 内建分派与核心特性符号在 `runtime_typed.c` 存在，分派表不含 Python。
2. X 入口 `--version`、`compile -o` 产物可直接运行。
3. 干净 PATH 仅 Python shim：X run hello shim 0 命中。
4. 4 个核心样本（hello / functions_loops / strings_unicode / lists_dicts）X 与 `src` 逐字节对拍且临时目录清理。
5. `退出(3)` 从 Python API 与 CLI 入口均透传 3。
6. `--stdlib-dir` 无效目录回退不报错。
7. `preserve_temp=True` 产物在 `PATH=""` 下运行成功。
8. `2b_bench.json` schema、平台标记（macOS measured / Windows、Linux 未验证）、原始样本复算 P50/P95/mean 一致、`decide_gate` 一致且 passed，未测平台列表非空。
9. `bench_2b --self-test` 通过；反跑改慢即判红。
