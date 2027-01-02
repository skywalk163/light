# ADR-1A：编译器原生驱动最小闭环（光明独立化 · 阶段 1）

- 状态：已实现（待主控合入）
- 日期：2027-01-02
- 任务卡：T-1850（repo=light，`light-indep` 系列，ADR-1A）
- 基线：`origin/main`（T-1851/T-1852/T-1846 等已合入）worktree `9ed59283`
- 相关产物：
  - `src/indep/light_driver.c`（原生 `light` 驱动 + hello 最小前端，C11，无 Python 依赖）
  - `scripts/indep_build_compiler.py`（构建原生驱动、随包私有工具链、自包含 bundle 与清单）
  - `src/llvm/compiler.py`（D9 接入：`find_clang` 优先私有工具链；`compile_light_typed` 优先 1B 预编译 runtime/TLS）
  - `tests/test_light_indep_1a.py`
  - 本 ADR
- 未改动（保持兼容/避免破坏契约）：`cli/light.py`、`src/llvm/codegen_typed.py`、`src/llvm/runtime_typed.c`、`bootstrap/`。
- 说明：任务卡引用的计划文档 `light-merge/docs/光明独立化开发计划.md` 在本机不存在；本 ADR 依据任务卡正文、ADR-0D/0E/0F/1B/1C 与仓内实测。

## 0. 结论（先给答案）

- **D1 执行记录（ADR-0D：verdict=yes）**：继续既定 native 路线，不触发 Plan B（B-1/B-2/B-3）。`bootstrap/bootstrap_v3.light` 仍是唯一 bootstrap 闭包入口，本卡未修改/未删除 `bootstrap/`，也未把它冒充为语义闭环。
  - 但 ADR-0D 已实测 `bootstrap_v3` 生成代码不可执行（G0D-3：`SyntaxError: unmatched ')'`），多模块 `bootstrap/main.light` 也不可编（G0D-1/2）；因此 1A 按 ADR-0D §10 建议的「新最小驱动」起点，新增 `src/indep/light_driver.c` 作为原生 `light` 入口，先打通客户机无 clang/无 Python 的 `hello.light` 最小闭环。这不是 D1=no 的 Plan B 触发器，也不宣称完整自举/完整语法已闭环。
- **最小闭环已打通**：客户机干净口径（PATH 仅 Python 记录 shim，无 `python/python3/py`、无 clang）下执行 `light compile --backend llvm-typed hello.light` → 原生 `light` 解析中文关键字/缩进/字符串/整数/函数/打印 → 直接生成 typed runtime ABI 的 LLVM IR → 随包私有 clang 编译 → 链接 1B 预编译 `liblight_runtime_typed.a` + mbedTLS 静态库 → 产出原生可执行并输出 `你好，世界！\n42\n`；shim 命中 0 次。
- **不依赖系统 clang**：编译期使用包内绝对路径 `toolchain/<triple>/bin/clang`（macOS 同时带私有 `ld` 及 `libtapi/libswiftDemangle`）；测试把 PATH 清到只剩 shim 目录（无 clang/ld、无 `/usr/bin`）复跑仍编译成功，verbose 日志只出现私有 clang 路径。
- **验证**：`python3 -m pytest -q tests/test_light_indep_1a.py` → **9 passed**；`tests/test_light_indep_0a.py` → **8 passed**（契约冻结基线未破坏）。
- **诚实边界**：Windows/Linux 工具链仅做脚本静态准备，本机（macOS x86_64）未实机验证；macOS 私有工具链仍依赖本机 SDK（sysroot 未随包），无 Xcode/SDK 的干净 macOS 客户机未验证；这些进入 1D 的 M1 报告与 2F 待办，不静默当通过。

## 1. D1 执行记录（ADR-0D → 1A）

| 项 | 记录 |
|---|---|
| ADR-0D verdict | `yes`（T0 hello 通过、T1 bootstrap_v3 编成可执行通过） |
| D1 决策 | 继续 native 路线，**不触发 Plan B** |
| 1A 选择 | 保留 `bootstrap/bootstrap_v3.light` 唯一 bootstrap 入口不动；采用 ADR-0D §10 建议的「新最小驱动」起点，在 `src/indep/` 新增原生 `light` 驱动与 hello 最小前端，避免把 G0D-3 语义不可用的 bootstrap 产物当作可用编译器 |
| 未夸大口径 | 不宣称 bootstrap 自举语义闭环（G0D-3 仍在 2F/后续自举专卡）；不宣称覆盖完整光明语法/标准库；不以 PyInstaller 或 `src` 转译产物冒充独立编译器 |
| 与 Phase 1 并行关系 | 复用 T-1851 的 1B 预编译 runtime/TLS/stdlib 资产；安装布局兼容 T-1852 的 `$LIGHT_HOME/bin/light` + 包整体复制；`--backend src` 路径保持不变（在 `cli/light.py` 中未改） |

## 2. 改动文件与职责

### 2.1 `src/indep/light_driver.c`（新增，约 1,600 行 C11）

- 入口命令：`light --version`、`light --help`、`light compile --backend llvm-typed|native <hello.light> [-o <out>] [-v] [--emit-ir <file>] [--keep-temps] [--toolchain <dir>]`。
- 前端：按 UTF-8 字节解析 `段落 ... 接收 ...：`、`返回`、`设 ... 为 ...`、`打印/输出/印(...)`、缩进函数体；表达式支持字符串（基本转义）、整数、布尔、变量、用户函数调用、`+ - * / %`、比较 `== != < <= > >=`、一元负号、括号。
- IR 生成：直接生成 `%LV = type { i32, i64, double, ptr, i32, i32, i32, ptr }`（与 `src/llvm/runtime_typed.c` 的 `LightValue` ABI 一致）的 LLVM IR，调用 1B 预编译 runtime 导出函数：`dv_int`/`dv_bool`/`dv_str`/`dv_add`/`dv_sub`/`dv_mul`/`dv_div`/`dv_mod`/`dv_eq`/`dv_lt`/`dv_le`/`dv_gt`/`dv_ge`/`dv_println`；字符串期常量放模块私有全局；函数以 `@light_fn_<N>(ptr out, ptr arg...)` 实现 out 槽返回。
- 冒烟内建：`TLS后端()`/`tls_backend()` 调用 `dv_tls_backend()` 并转成字符串；`ABI标签()`/`abi_tag()` 调用 `dv_runtime_abi_tag()`（供 1D 验收）。
- 工具链定位（D9-1）：
  1. `--toolchain` 或 `LIGHT_TOOLCHAIN_DIR`（显式指定无效则报错不回落）；
  2. `LIGHT_HOME/toolchain/<triple>`；
  3. 包内相对路径：`<exe_dir>/../toolchain/<triple>`（以及上一级兜底）。
  - 绝不从 PATH 搜索 clang；找不到直接报错并说明期望路径。
- 运行时定位：`LIGHT_PREBUILT_RUNTIME_DIR` → 包根 `lib/` → `LIGHT_HOME/lib/`；读取 `lib/liblight_runtime_typed.a` 与 `lib/tls/libmbed{tls,x509,crypto}.a`，缺失时显式失败（不会静默改为编译 `runtime_typed.c`）。
- 调用私有 clang：读取工具链目录 `ir_flags.txt`（Apple clang < 15 自动带 `-mllvm -opaque-pointers` + `-Wno-override-module`）、`link_flags.txt`（Linux 可用 `-fuse-ld=lld`）、`sysroot.txt`（macOS `-isysroot`）；子进程设置 `DYLD_LIBRARY_PATH`/`LD_LIBRARY_PATH` 指向私有工具链 `lib/`（macOS 私有 `ld` 的 `libtapi.dylib`、`libswiftDemangle.dylib`）；直接 `fork/execv`，不经过 shell、不调用 Python。
- 错误策略：未覆盖语法/内建显式退出非 0 并打印 `[1A未覆盖/2F]` 或“未在 1A 最小闭环覆盖（[1A未覆盖/2F]）”；未覆盖不静默。

### 2.2 `scripts/indep_build_compiler.py`（新增）

- `build`（默认子命令）：
  1. 确保 1B 资产：若 `build/light_indep/dist/<triple>` 缺失则调用 `scripts/indep_pack_stdlib.py build --dist-dir build/light_indep/dist --manifest build/light_indep/1b_manifest.local.json`（**不覆盖 tracked 的 `reports/light_indep/1b_manifest.json`**）；`--force-1b` 强制重建 1B（供 1D 用新编译器/新资产重建使用）；
  2. 构建原生驱动：用构建机 clang 编译 `src/indep/light_driver.c` 到 bundle 的 `bin/light`（`-std=c11 -O2 -Wall -Wextra`，嵌入 `LIGHT_TARGET_TRIPLE` 与版本 `0.4.6`）；
  3. 准备私有工具链（默认缓存于 `build/light_indep/toolchain/<triple>/`，`--force-toolchain` 可强制重做）：
     - macOS：`xcrun --find clang/ld` 定位真实二进制，复制 clang/ld 及 `otool -L` 解析出的 `@rpath` 依赖库（实测为 `libtapi.dylib`、`libswiftDemangle.dylib`）；记录 `xcrun --show-sdk-path` 到 `sysroot.txt`；写 `ir_flags.txt`（Apple clang 14 → `-mllvm -opaque-pointers -Wno-override-module`）；用 `cp -c` clonefile 避免大量重复拷贝；
     - Linux：复制 clang，优先复制 `ld.lld`（写 `link_flags.txt=-fuse-ld=lld`），否则复制系统 ld；未实机验证；
     - Windows：复制 `clang.exe` + `lld-link.exe`，写 `link_flags.txt=-fuse-ld=lld`；未实机验证；
  4. 组装自包含 bundle `build/light_indep/compiler/<triple>/`：
     ```text
     bin/light
     toolchain/<triple>/bin/clang[.exe]、bin/ld[.exe]（或 ld.lld/lld-link.exe）、lib/…、sysroot.txt、ir_flags.txt、link_flags.txt、toolchain_manifest.json
     lib/liblight_runtime_typed.a、lib/runtime_typed.o、lib/liblight_runtime_typed.dylib|so、lib/runtime_build.json
     lib/tls/libmbedtls.a、libmbedx509.a、libmbedcrypto.a、lib/tls/include/…、lib/tls/LICENSE、lib/tls/mbedtls_config.h、lib/tls/tls_build.json
     stdlib/<86 个纯光明 .light>、LICENSES/、package_manifest_1b.json
     compiler_manifest.json
     ```
     - 1B 的 `package_manifest.json` 另存为 `package_manifest_1b.json`，不篡改 1B 原始清单；`compiler_manifest.json`（schema `light.indep_compiler_manifest/v1`）记录 compiler sha256、runtime/tls sha256、`toolchain_sha256`（文件相对路径+sha256 聚合）、文件全清单、支持子集与 `not_covered_2f` 清单。
- `check`：检查 bundle 是否就绪。
- 输出 JSON 摘要（`status/target_triple/bundle_dir/binary/manifest/compiler_sha256/toolchain_sha256/clang_version`），供 1D 编排与测试读取。

### 2.3 `src/llvm/compiler.py`（修改，D9 生产接线的最小部分）

新增/调整（保持既有默认行为不变）：

- `_indep_target_triple()`：与 1B/1D 一致的三元组（`x86_64-apple-macosx`、`arm64-apple-macosx`、`x86_64-unknown-linux-gnu`、`aarch64-unknown-linux-gnu`、`x86_64-pc-windows-msvc`、`aarch64-pc-windows-msvc`）。
- `_private_toolchain_clang()`：优先 `LIGHT_TOOLCHAIN_DIR`（显式无效报错）→ `LIGHT_HOME/toolchain/<triple>/bin/clang`；`find_clang()` 在 `LIGHT_CLANG` 之后、ARM64 候选/硬编码系统候选/PATH 之前调用它，因此私有工具链真正优先于系统 clang。
- `_clang_toolchain_support()`：识别私有工具链目录，读取 `ir_flags.txt`/`link_flags.txt`/`sysroot.txt`，构造带 `DYLD_LIBRARY_PATH`/`LD_LIBRARY_PATH` 的子进程环境；非私有 clang 返回空支持（既有调用路径与源码关键形式保持兼容，`tests/unit/test_native_llvm14_compat.py::test_structure_compat_flag_usage` 通过）。
- `find_prebuilt_runtime_libs()`：按 `LIGHT_PREBUILT_RUNTIME_DIR` → 私有 clang 所属包根 `lib/` → `LIGHT_HOME/lib/` 查找 `liblight_runtime_typed.a` 与 3 个 mbedTLS 静态库。
- `compile_light_typed()`：当找到预编译 runtime 时直接链接预编译库（不再在客户机编译 `runtime_typed.c`），并在 verbose 输出 `[3/6] 使用预编译运行时库: ...`；链接顺序 `ir.o → runtime.a → tls libs → get_link_libs()`；私有工具链下附加 `sysroot`/link flags 与私有库环境。未找到预编译 runtime 时保持原有行为（编译 `runtime_typed.c`），现有测试不受影响。
- 未改 `cli/light.py`、`codegen_typed.py`、`runtime_typed.c`；`--backend src` 兼容路径与 0A 契约冻结基线全部保持。

## 3. 未覆盖语法 / 内建清单（进入 2F 待办）

1A 最小闭环仅覆盖 hello 子集；以下未覆盖项在驱动中显式报错（`[1A未覆盖/2F]`），并写入 `compiler_manifest.json::not_covered_2f` 与 `build_compiler.py` 源码清单：

- 控制流：`如果`/`否则`/`当`/`遍历`/`对于`/循环/提前跳出/作用域嵌套。
- 类型与数据结构：类/对象/属性/方法、列表、字典、元组、浮点、高精度十进制、集合、枚举、接口、泛型/类型标注、装饰器。
- 模块：`导入`/`从 … 导入 …`、多模块工程解析、stdlib 模块加载与包管理。
- 函数与内存：闭包/一等函数/匿名函数、默认参数/可变参数/关键字参数、递归之外的复杂调用约定、异常处理、GC/所有权细节。
- 运算与语句：赋值增强（`+=` 等）、位运算、逻辑短路 `且/或`、三元、`真/假` 之外的常量、字符串插值、格式化、下标/切片、成员访问。
- 内建：除 `TLS后端()`/`ABI标签()` 冒烟内建和 `打印/输出/印` 之外的完整标准库内建与 IO/网络/文件/并发/时间/JSON/正则等。
- CLI 子命令：`light run`/`check`/`test`/`fmt`/`ai` 等完整 CLI 仍由原 Python CLI 提供；独立原生驱动 1A 只实现 `--version`/`--help`/`compile`（`compile --backend src` 显式提示需原 Python CLI，兼容路径不改）。
- 目标平台：Windows/Linux 的私有工具链与 IR 链接路径已写脚本但本机未实机验证（见 §6）。

## 4. D9 工具链接入说明

- 采用 ADR-0F 方案 B：随包私有 clang + 链接器，不依赖客户机 PATH 上的 clang、不调用系统编译器；客户机不编译 `runtime_typed.c`，直接链接 1B 预编译 runtime/TLS 静态库。
- 调用链：
  - 客户/验收脚本执行 `<bundle>/bin/light compile --backend llvm-typed hello.light`；
  - 驱动按相对路径解析 bundle 根（`bin/light` → `..`）与 `toolchain/<triple>`、`lib/`；
  - 生成 LLVM IR 后执行私有 `toolchain/<triple>/bin/clang` 两次：`-c` 编 IR，随后链接（带 `-isysroot`/`link_flags`，macOS 子进程带 `DYLD_LIBRARY_PATH=<toolchain>/lib` 以加载私有 `ld` 的 `@rpath` 依赖库）；
  - 链接参数：POSIX `-lm -pthread` + 3 个 mbedTLS `.a`；Windows `-lws2_32 -lsecur32 -lcrypt32 -lshell32`（与 `compiler.py::get_link_libs()` 一致）。
- 私有工具链元数据：`sysroot.txt`（macOS SDK 路径；当前未随包，因此 macOS 干净机若无 SDK 会失败，属未验证缺口）、`ir_flags.txt`、`link_flags.txt`、`toolchain_manifest.json`（含 `toolchain_sha256`、文件哈希、clang 版本、链接器与未验证项）。
- Python 编译器入口（`src/llvm/compiler.py`）同样接入 D9：设置 `LIGHT_TOOLCHAIN_DIR` + `LIGHT_PREBUILT_RUNTIME_DIR` 时，`find_clang()` 返回私有 clang、`compile_light_typed()` 使用预编译 runtime/TLS 并产出可运行产物；`LIGHT_TOOLCHAIN_DIR` 显式无效时抛错而非回落系统 clang。
- 未随包/未验证项不静默：`toolchain_manifest.json` 的 `unverified`、`compiler_manifest.json` 的 `toolchain.unverified` 与 ADR §6 明确记录；不伪造 `toolchain_sha256`（已由真实文件哈希计算）。

## 5. 验证命令与日志证据

### 5.1 构建

```bash
python3 scripts/indep_build_compiler.py build
```

输出摘要（本机实测）：

```json
{
  "status": "ok",
  "target_triple": "x86_64-apple-macosx",
  "platform": "darwin",
  "arch": "x86_64",
  "bundle_dir": ".../build/light_indep/compiler/x86_64-apple-macosx",
  "binary": ".../build/light_indep/compiler/x86_64-apple-macosx/bin/light",
  "compiler_sha256": "c54aaf1a5b74e5f565f3f3abbb5d2993e65d012c4eec4b5d752562ed405ae691",
  "toolchain_sha256": "ef5b4d4869c840ba71e900fd31ed54685586a740370eb74bcca1cfa1802eeee9",
  "clang_version": "Apple clang version 14.0.0 (clang-1400.0.29.202)"
}
```

环境：macOS x86_64，构建机 Python 3.14.7，Apple clang 14.0.0（真实二进制位于 `/Library/Developer/CommandLineTools/usr/bin/clang`，私有复制到 bundle），mbedTLS 3.6.7（复用 1B 缓存 `~/.cache/light_indep/mbedtls-3.6.7`），SDK `/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk`（记录于 `sysroot.txt`，未随包）。

### 5.2 客户机干净口径 hello 编译 + 运行 + shim 0 命中

测试用干净环境等价复现：

```text
env: HOME=<空临时目录> PATH=<仅含 python/python3/py 记录型 shim 的目录>
     LIGHT_SHIM_LOG=<日志> TMPDIR=<临时目录>（无 /usr/bin、无 clang、无 python）
cmd: <bundle>/bin/light compile --backend llvm-typed hello.light -o hello -v
```

hello.light（中文关键字、缩进、字符串/整数/函数/打印）：

```light
段落 问候 接收 名字：
    返回 "你好，" + 名字 + "！"

段落 加法 接收 甲, 乙：
    返回 甲 + 乙

设 名字 为 "世界"
打印(问候(名字))
打印(加法(40, 2))
```

实测日志关键行（verbose，全部来自私有路径）：

```text
[light] target_triple=x86_64-apple-macosx
[light] bundle_root=.../build/light_indep/compiler/x86_64-apple-macosx
[light] toolchain=.../toolchain/x86_64-apple-macosx
[light] clang=.../toolchain/x86_64-apple-macosx/bin/clang
[light] runtime=.../lib/liblight_runtime_typed.a
[light] tls_libs=3
[light] sysroot=/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk
[light] ir_flags=-mllvm -opaque-pointers -Wno-override-module
[light] exec: .../toolchain/x86_64-apple-macosx/bin/clang -mllvm -opaque-pointers -Wno-override-module -c /tmp/light_indep_xxx/main.ll -o /tmp/light_indep_xxx/main.o
[light] exec: .../toolchain/x86_64-apple-macosx/bin/clang /tmp/light_indep_xxx/main.o .../lib/liblight_runtime_typed.a .../lib/tls/libmbedtls.a .../lib/tls/libmbedx509.a .../lib/tls/libmbedcrypto.a -isysroot /Library/Developer/CommandLineTools/SDKs/MacOSX.sdk -lm -pthread -o hello
```

产物运行（同一干净环境）：`rc=0`，stdout：

```text
你好，世界！
42
```

shim 日志 `0` 条命中（`python_shim.read_hits(log) == []`）；产物在 macOS 上 `otool -L` 仅依赖 `/usr/lib/libSystem.B.dylib`，无 Python 库依赖。

### 5.3 无 PATH clang 复跑证明

`test_移除PATH中的clang后仍可编译并输出预期`：PATH 仅指向 shim 目录（既无 clang/ld，也无 `/usr/bin`），`shutil.which("clang", path=PATH)` 为 `None`；`light compile --backend llvm-typed` 仍成功，运行输出 `无 clang PATH 编译通过\n7\n`，shim 0 命中；编译日志中的 clang 绝对路径属于 bundle `toolchain/<triple>/bin/clang`，无 `/usr/bin/clang`。

### 5.4 其他用例

- `印("你好，世界")` + `打印(TLS后端())` + `打印(ABI标签())`：编译运行输出 `你好，世界 / mbedTLS / light-runtime-typed-abi-v1`（macOS 实测；Windows 期望 Schannel 但未实机验证）。
- 未覆盖语法（`如果 真：`、未知内建）：非零退出，stderr/stdout 含 `[1A未覆盖/2F]` / “未在 1A 最小闭环覆盖”，不产出可执行文件，不静默忽略。
- 0A 静态契约：`observe_surface(REPO)` 与 `CONTRACT_BASELINE` 比较 `[]`（`compile_backend_default=src`、`run_backend_choices`、别名、entry_points、L4 开关均未变）；`tests/test_light_indep_0a.py` 8 passed。
- `--backend src` 兼容：`python3 -m cli.light run src_hello.light` 输出 `hello src\n42\n`。
- D9 Python 接入：设置 `LIGHT_TOOLCHAIN_DIR=<bundle>/toolchain/<triple>`、`LIGHT_PREBUILT_RUNTIME_DIR=<bundle>/lib` 后，`find_clang()` 返回私有 clang、`compile_light_typed()` 使用预编译 runtime（不残留 `*_runtime.o`）、产物运行输出 `hello 1a-py\n42\n`；无效 `LIGHT_TOOLCHAIN_DIR` 抛 `RuntimeError`。

### 5.5 pytest 结果

```text
$ python3 -m pytest -q tests/test_light_indep_1a.py
.........                                                                [100%]
9 passed in 23.70s
```

```text
$ python3 -m pytest -q tests/test_light_indep_0a.py
........                                                                 [100%]
8 passed in 25.xx s
```

回归补充：`tests/unit/test_ir_verify.py` 与 `tests/unit/test_native_llvm14_compat.py` 相关用例通过（`17 passed, 2 skipped`），确认 `compiler.py` 改动不破坏既有 IR 验证/LLVM14 兼容行为。

## 6. 未验证 / 降级项与剩余风险

- **Windows 未验证**：本机 macOS，无法实机构建/运行 `.exe`、验证 `clang.exe` + `lld-link.exe` 工具链、Windows SDK/CRT 链接、`light.exe --version`/`compile`、以及 `dv_tls_backend()=="Schannel"`。`indep_build_compiler.py` 的 Windows 分支只做静态准备（复制 `clang.exe`/`lld-link.exe`、写 `-fuse-ld=lld`），未实机跑过；1D 报告需在 Windows 构建机复跑，未过 M1b-Windows 前不得在 Windows 发布/切默认。
- **Linux 未验证**：本机 macOS，未实机验证 Linux 私有 clang + `ld.lld`/系统 `ld`、glibc/crt 链接、`ldd` 无 Python 依赖、mbedTLS 静态链接与产物运行；脚本分支仅静态准备，1D 报告需在 Linux 构建机复跑。
- **macOS 无 Xcode/SDK 的干净客户机未验证**：私有 clang/ld/`libtapi`/`libswiftDemangle` 已随包，但 macOS SDK（`MacOSX.sdk` 头文件/库）未随包，驱动从 `toolchain/<triple>/sysroot.txt` 读取本机 SDK 路径并传 `-isysroot`。没有 Xcode/SDK 的干净 macOS 客户机可能链接失败；本卡仅验证本机（有 CommandLineTools SDK）空 PATH 干净环境，未验证无 SDK 机器。若 1D 要求真正零依赖干净的 macOS 客户机，需要把最小 SDK stub/库随包（体积/许可需评估）或明确 macOS 前提。
- **macOS 私有工具链复制依赖**：复制 `ld` 时按 `otool -L` 的 `@rpath/` 依赖递归复制（当前为 `libtapi.dylib`、`libswiftDemangle.dylib`）；若未来构建机 Xcode/clang 版本变化引入新的 `@rpath` 依赖，脚本会显式报错（不会静默），需重新验证。
- **架构/平台三元组**：`arm64-apple-macosx`、`aarch64-*` 分支已按 1B 三元组写入脚本/驱动，但本机为 `x86_64-apple-macosx`，未在其他架构实测。
- **1A 最小前端语义范围**：仅覆盖 §3 之外的 hello 子集；运算符重载、字符串格式化、标准库函数、异常/错误传播等均未覆盖；若客户 hello 超出子集会显式报错，不会静默降级。
- **bootstrap 自举语义缺口未在 1A 解决**：G0D-3（bootstrap_v3 生成代码 `SyntaxError: unmatched ')'`）、G0D-1/G0D-2（多模块 `bootstrap/main.light` 解析/codegen）仍存在；1A 的新最小驱动不是 bootstrap 自举语义闭环，进入 2F/后续专卡。
- **1B manifest 未覆盖工具链字段**：`reports/light_indep/1b_manifest.json` 中 `llvm_version`/`toolchain_sha256` 为 null（1B 范围）；1A 在 bundle 的 `compiler_manifest.json` 补齐真实 `toolchain_sha256` 与 clang 版本；最终发行包 manifest 的统一合并由 1D 完成。
- **体积**：未压缩 bundle 含私有 clang（约 200MB）+ ld/依赖库 + runtime/TLS/stdlib，预计约 208MB<D9 上限 260MiB；压缩包（tar.gz）实际大小与上限 ≤110MiB 需在 1D 打包时实测并记录，不在 1A 宣称通过。
- **`--backend src` 与完整 CLI**：未改 `cli/light.py`，原 Python CLI 仍是 `src` 后端与完整子命令入口；原生 `light` 驱动 1A 只覆盖 `--version`/`compile`，完整替代属于后续阶段（D7 阶段 2 才切默认）。
