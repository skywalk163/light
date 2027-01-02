# ADR-1B：C 运行时预编译库、TLS 静态库与纯光明标准库源码包（光明独立化 · 阶段 1）

- 状态：已实现（待主控合入）
- 日期：2027-01-02
- 任务卡：T-1851（repo=light，`light-indep` 系列）
- 口径依据：任务卡正文 §4-ADR-1B / 2.2-D5/D9，`docs/独立化/ADR-0F-工具链策略D9.md`（D9-3/D9-4/D9-5/D9-6），`ADR-0B` 盘点表（`reports/light_indep/0b_stdlib_inventory.csv`、`0b_lh_stdlib_inventory.csv`）
- 相关产物：
  - `scripts/indep_build_runtime_libs.py`（运行时预编译静态/动态库 + 冒烟 + 哈希）
  - `scripts/indep_build_tls_static.py`（mbedTLS 静态库 + 头文件/配置/许可证清单）
  - `scripts/indep_pack_stdlib.py`（纯光明标准库闭包/源码包 + 1B 发行包统筹 + 离线解压验收）
  - `src/llvm/runtime_typed.c`（仅新增 `LIGHT_RUNTIME_ABI_TAG` 与 `dv_runtime_abi_tag()`，不改既有 TLS 分支行为）
  - `reports/light_indep/1b_manifest.json`（1B 清单与验收记录）
  - `tests/test_light_indep_1b.py`
- 说明：任务卡引用的计划文档 `light-merge/docs/光明独立化开发计划.md`（v1.3）不在本机；本 ADR 以任务卡正文 + ADR-0F/0B + 本机实测为准；未改 `src/llvm/compiler.py`（生产接线由 3C2 负责）。

## 1. 背景与目标

独立化后客户机不带 Python/clang 亦可运行原生编译产物（clang 由 1D 随包工具链提供，或构建机预编译）。1B 的目标是把 1A/3C2 之间的**预编译资产**先备齐并固化口径：

1. `runtime_typed.c` 预编译为各目标平台静态/动态库并记录 SHA256；
2. POSIX 编译/打包 mbedTLS 静态库并验证 `-DLIGHT_TLS_MBEDTLS` 可链接；Windows 确认 Schannel 链接参数；
3. 整理纯光明标准库源码包（依赖闭包裁剪，含 `stdlib/lightpub` 与子目录策略，按 D8 lightharness 快照口径），严禁把 `.py` 伪装纯光明源码；
4. 包内带版本、目标三元组、ABI 与 SHA256 清单；离线解压后可找到 runtime/TLS/stdlib，`hello` 与导入标准库模块可编译运行，TLS 后端冒烟返回正确后端名；
5. 构建产物可复现（哈希记录），静态库不含 Python 依赖；缺 mbedTLS 如实标“环境缺失”，不 skip 当通过。

## 2. 决策

### D1B-1 运行时预编译库（`scripts/indep_build_runtime_libs.py`）

- 源：`src/llvm/runtime_typed.c`；产出 `runtime_typed.o`、`liblight_runtime_typed.a`、`liblight_runtime_typed.dylib`（Linux 为 `.so`；Windows 为 `.obj` / `light_runtime_typed.lib` / `.dll`）。
- POSIX 编译：`clang -c -O2 -fPIC -DLIGHT_TLS_MBEDTLS -I <tls>/include`；链接参数与 D9-3 一致：`-lmbedtls -lmbedx509 -lmbedcrypto -lm -pthread`（静态库为 `libmbedtls.a`/`libmbedx509.a`/`libmbedcrypto.a`）。
- Windows：`runtime_typed.c` 默认走 Schannel 分支；链接参数固定 `-lws2_32 -lsecur32 -lcrypt32 -lshell32`（与 `compiler.py::get_link_libs()` 一致）。
- ABI 标签：`runtime_typed.c` 新增编译期常量 `LIGHT_RUNTIME_ABI_TAG = "light-runtime-typed-abi-v1"` 与 `dv_runtime_abi_tag()`，随包 manifest 记录同一值，供 D9-6 启动前校验；既有 `dv_tls_backend()` 行为未改。
- 冒烟：编译最小 C 程序调用 `dv_tls_backend()`/`dv_runtime_abi_tag()`，链接预编译静态库 + TLS 静态库运行，POSIX 期望 `backend=mbedTLS`，Windows 期望 `backend=Schannel`；同时用 `nm` 扫描库符号确认无 `Py_*`/`PyObject`/`python` 符号。
- 缓存/可复现：默认输出 `build/light_indep/runtime/<triple>/`（被 `.gitignore` 忽略），按源码哈希 + TLS 库哈希 + clang 版本做缓存键；归档经 `sanitize_ar()` 归一化成员头 `mtime/uid/gid/mode`（保留成员顺序/内容与 `__.SYMDEF SORTED` 偏移），同输入重建哈希一致。

### D1B-2 mbedTLS 静态库（`scripts/indep_build_tls_static.py`）

- 版本：**mbedTLS 3.6.7**（受控源码缓存 `~/.cache/light_indep/mbedtls-3.6.7`，来自 Debian/Ubuntu orig tar 的清华 TUNA 镜像 `mbedtls_3.6.7.orig.tar.bz2`；也支持 `--source-dir`/`LIGHT_MBEDTLS_SRC` 或已安装开发包前缀 `--prefix`/`LIGHT_MBEDTLS_PREFIX`）。
- 构建：`make -C library CC=clang -j8 static`（Makefile 默认 `CFLAGS?=-O2` + `LOCAL_CFLAGS=-fPIC -fpic`，`ZERO_AR_DATE=1`），产出 `libmbedtls.a`(379,656B) / `libmbedx509.a`(87,800B) / `libmbedcrypto.a`(825,032B)；随包携带 `include/mbedtls/*`、`include/psa/*`、`LICENSE`、`mbedtls_config.h` 快照与 `tls_build.json`。
- 配置：**mbedTLS 3.6.7 默认 `mbedtls_config.h`，未做自定义裁剪**（`config.sha256=004edfaa0f9877a9f3baa7911ab708fd9d7c615f836f6b6674434e337145b7be`，启用宏 142 个）：
  - TLS 1.2 开启（`MBEDTLS_SSL_PROTO_TLS1_2`），TLS 1.3 开启（`MBEDTLS_SSL_PROTO_TLS1_3`）；
  - 曲线 13 条全部启用（`SECP256R1/SECP384R1/SECP521R1/SECP256K1/…/CURVE25519/CURVE448` 等）；
  - 套件/交换：`MBEDTLS_KEY_EXCHANGE_ECDHE_ECDSA_ENABLED`、`ECDHE_RSA`、`RSA`、`DHE_RSA`、`PSK` 系列等 10 个均启用；对称/摘要 `AES_C`、`GCM_C`、`CHACHA20_C`、`POLY1305_C`、`SHA256/384/512_C` 均启用；`SSL_CLI_C`/`SSL_SRV_C`/`X509_CRT_PARSE_C`/`PEM_PARSE_C` 启用。
- 许可证：mbedTLS 3.x 为 **Apache-2.0 OR GPL-2.0-or-later** 双许可，本包选 **Apache-2.0**；`LICENSE` 原文随包（`LICENSES/mbedtls-LICENSE.txt` 与 `lib/tls/LICENSE`）。
- 缺依赖策略：找不到源码/开发包时脚本以 rc=3 退出并打印安装步骤（Debian/Ubuntu `apt-get install libmbedtls-dev clang make`；macOS `brew install mbedtls@3`；或 TUNA 镜像下载固定版本源码），`indep_pack_stdlib.py build` 会写 `status=environment_missing` 的 manifest，**不写任何“通过”字段**。

### D1B-3 纯光明标准库源码包（`scripts/indep_pack_stdlib.py`）

- 分类依据：`reports/light_indep/0b_stdlib_inventory.csv`（126 行：纯光明实现 101、薄门面 23、需补门面 1、明确依赖 Python 生态 1）。
- 闭包：以 101 个“纯光明实现”为种子，用 `tools/ci/native_dep_guard.py::extract_imports_from_source` 解析顶层导入，取最小不动点（模块合法 ⇔ 自身纯光明且全部依赖合法）：
  - **入包 86 个**、**排除 15 个**；
  - 排除模块及阻断原因（完整机器可读清单见 manifest `stdlib_snapshot.excluded`）：
    - 直接依赖 Python 生态/外部：`JSONL(json)`、`代理工具集(locale)`、`代理循环(json)`、`伪终端(ctypes,struct,importlib)`、`大模型客户端(json,urllib.parse,SSE)`、`并发(asyncio)`、`流式(ssl,codecs)`、`进程树(codecs,ctypes)`、`选择器(ssl)`、`重试(asyncio)`；
    - 依赖非纯光明分类：`数学(随机=薄门面)`、`颜色处理(随机=薄门面)`；
    - 间接被阻断：`HTTP服务端(选择器)`、`主控(调度核心)`、`调度核心(并发)`。
  - 入包模块均校验：仓库源文件为 `.light`、正文含“纯光明实现”魔数、LF 行尾（无 CRLF）、SHA256 与仓库一致；**不打包任何 `.py`**，也不允许把 `.py` 改名/改扩展伪装。
- `stdlib/lightpub` 策略：当前盘点 `stdlib/lightpub` 只有 **56 个 `.py`、0 个 `.light`**；按“纯光明源码包禁止 `.py`”底线**不打包**（manifest `policy.lightpub.packaged=false` 并记录计数与策略）；后续补齐纯光明 `.light` 时按同一魔数+闭包规则纳入。
- 子目录策略：保留 `stdlib/` 相对路径不扁平化；本次保留 `分布式/` 下 3 个模块：`分布式/节点.light`、`分布式/节点核心.light`、`分布式/节点网络.light`（另 2 个 `主控`/`调度核心` 被排除）。
- D8 lightharness 快照口径：canonical 为 `light-merge/stdlib`（light `stdlib/`）；本快照按文件相对路径 + SHA256 排序拼接计算 `snapshot_sha256`（`bd21c26aa4f6d2944865331bea0f9d8be4f5c14ef902fcc9a1181176e673550c`，86 文件 / 1,032,336 字节），可作为 lightharness `stdlib/` 快照对齐源；lightharness 独有 5 模块（`UTF8增量解码器`、`事件循环`、`代理运行时`、`套接字`、`流式TLS`）与 87 个同名 overlap 记录在 manifest `stdlib_snapshot.d8`，归 3G2 处理，本卡不改 lightharness 仓（本机工作树亦未检出该仓，未重新生成其快照）。

### D1B-4 发行包布局与 manifest（`reports/light_indep/1b_manifest.json`）

发行包 `light_indep_1b_x86_64-apple-macosx.tar.gz`（Stage 目录布局，解压即用）：

```text
lib/runtime_typed.o
lib/liblight_runtime_typed.a
lib/liblight_runtime_typed.dylib      # Linux 为 .so，Windows 为 light_runtime_typed.lib/.dll
lib/runtime_build.json
lib/tls/libmbedtls.a
lib/tls/libmbedx509.a
lib/tls/libmbedcrypto.a
lib/tls/include/mbedtls/*.h
lib/tls/include/psa/*.h
lib/tls/LICENSE
lib/tls/mbedtls_config.h
lib/tls/tls_build.json
stdlib/<86 个纯光明 .light（保留 分布式/ 子目录）>
LICENSES/light-LICENSE.txt
LICENSES/mbedtls-LICENSE.txt
package_manifest.json                  # 确定性包内清单（版本/三元组/ABI/SHA256 清单）
```

- manifest schema：`light.indep_1b_manifest/v1`；包内 `package_manifest.json` 与仓库 `reports/light_indep/1b_manifest.json` 共用核心字段（后者额外带 `generated_at`、`host`、`bundle` 哈希、`offline_verify` 结果与未验证/风险清单）。
- D9-6 字段：`package_version="0.4.6-indep-1b"`、`target_triple`、`runtime_abi_tag="light-runtime-typed-abi-v1"`、`runtime_typed_sha256`、`stdlib_snapshot_sha256`；**`llvm_version` 与 `toolchain_sha256` 如实置 `null`** 并附说明——1B 不随包 LLVM 工具链（1D 负责，目标 22.1.8），不伪造工具链哈希；构建机 clang 版本另记 `build_host_clang_version`。
- 文件清单：`files` 列出包内除 `package_manifest.json` 自身外全部 197 个文件的相对路径/SHA256/字节数；`runtime.files`、`tls.files`、`stdlib_snapshot.files` 分别给出分类哈希。
- 确定性 tar.gz：成员按相对路径排序，`mtime=0`、`uid=gid=0`、`uname/gname=""`、`PAX` 格式、gzip `mtime=0`；相同输入重复打包 `sha256` 一致（本机 `d72eb587986b559abe851178a5c169da0097691e546dd4999a3de2c11d15fd5f`，2,081,241 字节）。

### D1B-5 Windows Schannel 确认（静态，不谎称实机）

- `compiler.py::get_link_libs()` 的 Windows 分支为 `['-lws2_32', '-lsecur32', '-lcrypt32', '-lshell32']`；`runtime_typed.c` 的 `_WIN32` 分支 `dv_tls_backend()` 返回 `"Schannel"`；manifest `linking.windows.static_check` 记录两项静态确认均为 True。
- 本机为 macOS，**Windows 构建/Schannel 冒烟标“未验证”**（需 Windows 构建机复跑 `indep_build_runtime_libs.py` 生成 `.obj/.lib/.dll` 并实测 `dv_tls_backend()=="Schannel"`）；manifest `platform_matrix.win32` 与 `linking.windows.status` 明确写“未验证”。

## 3. 验证与实测结果（本机 macOS x86_64）

环境：macOS x86_64，Apple clang 14.0.0（`/usr/bin/clang`），Python 3.14.7，mbedTLS 3.6.7 源码缓存 `~/.cache/light_indep/mbedtls-3.6.7`。

### 3.1 离线解压验收（包外临时目录，仅用解压资产）

`python3 scripts/indep_pack_stdlib.py build` 自动执行（`offline_verify.ok=true`，11 项检查）：

- 包内 `package_manifest.json` 与解压后 197 个文件 SHA256/大小逐项一致；布局完整可定位 runtime/TLS/stdlib。
- 标准库包仅 86 个 `.light`、无 `.py`；`stdlib_snapshot_sha256` 复算一致。
- hello：用编译器入口生成 IR，以解压出的 `lib/liblight_runtime_typed.a` + `lib/tls/libmbed{ls,x509,crypto}.a` 链接运行 → rc=0，stdout=`hello 1b`。
- 导入标准库模块：源 `从 Base64 导入 Base64编码。\n输出(Base64编码("hi"))`，搜索路径仅指向解压出的 `stdlib/`，解析模块 `[main, Base64]`，链接解压库运行 → rc=0，stdout=`aGk=`。
- TLS 后端冒烟：链接解压库运行 → stdout `backend=mbedTLS`、`abi=light-runtime-typed-abi-v1`。
- 静态/动态运行时库 `nm` 扫描无 Python 符号；hello 可执行不链接 Python 动态库。

### 3.2 产物哈希（manifest 记录）

| 产物 | SHA256 | 字节数 |
|---|---|---:|
| runtime_typed.o | `c852079cc9cce0c785254ab336add9c51c2f581df00a5a163ecd8b272787a0b6` | 378,776 |
| liblight_runtime_typed.a | `ed0e2b30b9231a4f164a06525967a7ee05306ef53feaa84a387a5099e5a44a33` | 389,728 |
| liblight_runtime_typed.dylib | `e96a0d1a528f05b726fb27f14da6e5c6c5b35e4374bf0b1711e745c6241beecd` | 1,139,160 |
| libmbedtls.a | `becf7a1455099d6471e28bb47f45e81eba6ae5b8c04cf02abdadf641aef0a232` | 379,656 |
| libmbedx509.a | `ed8ad68242fc4a0dd7d19623ee9d02332937da15e5fbf001fb2c2dab47668599` | 87,800 |
| libmbedcrypto.a | `3b79c90e3062222652a0ff78f8095f77cf3052d97ab405698bed337da73fc746` | 825,032 |
| `light_indep_1b_x86_64-apple-macosx.tar.gz` | `d72eb587986b559abe851178a5c169da0097691e546dd4999a3de2c11d15fd5f` | 2,081,241 |

- 可复现：同输入强制重建 runtime 两次（独立输出目录）三产物哈希一致；清理重建 mbedTLS 后经 `sanitize_ar()` 归一化，三静态库哈希与当前产物一致；重复打包 tar.gz 哈希一致。

### 3.3 测试命令与结果

- `python -m pytest -q tests/test_light_indep_1b.py` → **13 passed**（exit 0）。
  - 覆盖 manifest 字段/源码一致性、mbedTLS 版本/配置/许可/链接参数、Windows 静态确认、闭包 86/15 与策略、离线解压哈希/布局/TLS 冒烟/无 Python 符号、hello 与 Base64 导入离线编译运行、可复现哈希、缺 mbedTLS 如实报环境缺失并给安装步骤。
- `python3 scripts/indep_build_tls_static.py check` → `{"status":"ok","kind":"source","path":".../mbedtls-3.6.7","version":"3.6.7","target_triple":"x86_64-apple-macosx"}`。
- `python3 scripts/indep_pack_stdlib.py closure` → `file_count=86, excluded_count=15, snapshot_sha256=bd21c2...`。

## 4. 未验证 / 降级项 / 剩余风险

- **Linux 未验证**：本机为 macOS，无 Linux 实机/交叉工具链；脚本按 `platform` 分支准备好了 `.so` 与 GNU 链接命令，需 Linux 构建机复跑生成 `x86_64-unknown-linux-gnu` 产物与 manifest。
- **Windows 未验证**：无法实机编译 Schannel 分支与 `.obj/.lib/.dll`；仅静态确认 `get_link_libs()` 的 `-lws2_32 -lsecur32 -lcrypt32 -lshell32` 与 `dv_tls_backend()=="Schannel"`；manifest 如实标未验证。
- **公网 TLS 握手未验证**：按任务卡只做 `dv_tls_backend()` 冒烟与静态链接验证，不做公网握手。
- **工具链字段为空**：`llvm_version`/`toolchain_sha256` 为 `null`，待 1D 产出私有 LLVM/clang/lld 工具链后回填并接 D9-6 启动校验；本卡未改 `compiler.py` 生产接线（3C2 负责）。
- **编译器入口依赖**：离线验收的 IR 生成仍以仓库 Python 编译器入口（`src/llvm/compiler.py`）为工具（1A/3C2 才产出独立编译器/生产接线），但链接与运行的 runtime/TLS/标准库资产全部来自解压包，未读仓库 `src/llvm/runtime_typed.c` 或仓库 `stdlib/`。
- **stdlib/lightpub**：当前只有 56 个 `.py`、0 个 `.light`，未打包入纯光明源码包；lightharness 快照未在本机重新生成（无该仓检出），只固化 D8 口径与 ADR-0B 对齐基线（overlap 87 / lh 独有 5 归 3G2）。
- **mbedTLS 体积/配置**：使用 3.6.7 默认配置（TLS 1.2/1.3 全开、13 条曲线全开、未裁剪）；发行总包体积与许可清单需在 1D 合包后按 D9-4/D9-5 复核（本包 tar.gz 约 2.0 MiB，未压缩包约 6.9 MiB）。
- **跨平台哈希差异**：不同 clang/make 版本会产生不同对象哈希，manifest 需由对应平台构建机各自生成；本机 manifest 仅代表 macOS x86_64 构建结果。
