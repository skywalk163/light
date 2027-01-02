# ADR-3C2a（T-1867）：POSIX mbedTLS 生产 TLS 接线

## 背景与目标

此前 `src/llvm/compiler.py::get_link_libs()` POSIX 仅返回 `-lm -pthread`，且生产编译
`runtime_typed.c` 未传 `-DLIGHT_TLS_MBEDTLS`，runtime 的 POSIX TLS 落到 stub：HTTPS 不可用，
更严重的是若调用方把 stub 当作能力缺失而回退，可能造成静默明文降级。T-1867 把已在
T-1851 落地的 mbedTLS 静态库随包产物真正接入**单模块与多模块两条生产编译路径**。

## 决策

1. **生产编译强制启用 mbedTLS（POSIX）**
   - `get_link_libs()` POSIX 返回
     `['-lmbedtls', '-lmbedx509', '-lmbedcrypto', '-lm', '-pthread']`；
     Windows 分支保持 Schannel 系统库（`-lws2_32 -lsecur32 -lcrypt32` 等）。
   - `compile_light_typed`（单模块）与 `compile_light_project`（多模块）在 POSIX 下
     编译 `runtime_typed.c` 均追加 `-DLIGHT_TLS_MBEDTLS` 与 `-I <mbedTLS include>`，
     链接追加 `-L <mbedTLS 静态库目录>`；预编译运行时路径优先取随包
     `lib/tls/libmbed*.a`，并在 POSIX 下要求 TLS 三库齐全。
   - 新增 `resolve_posix_tls_assets()`：按 `LIGHT_TLS_STATIC_DIR` → 仓库
     `build/light_indep/tls/<triple>` → `LIGHT_PREBUILT_RUNTIME_DIR`/`LIGHT_HOME`
     包内 `lib/tls` → `LIGHT_MBEDTLS_PREFIX` → 常见系统前缀查找；缺任一头/库
     直接抛 `RuntimeError`（附构建/安装步骤），**绝不静默退回 stub/无 TLS 构建**。
     可控源码缓存 `~/.cache/light_indep/mbedtls-3.6.7`，构建机可执行
     `python3 scripts/indep_build_tls_static.py build`（脚本 T-1851 已有产物布局）。
2. **TLS 能力与安全口径**
   - 后端：POSIX `dv_tls_backend()` 返回 `mbedTLS`（定义 `LIGHT_TLS_MBEDTLS`），
     Windows `_WIN32` 继续 Schannel（本机 macOS，Windows 未实机验证，仅静态确认）。
   - 默认校验开启：`g_tls_verify_default = 1` → `MBEDTLS_SSL_VERIFY_REQUIRED`；
     信任根默认加载系统 CA（本机/测试可用环境 `SSL_CERT_FILE`），并保留显式信任锚
     `tls_add_trusted_cert`（独占根，只认显式这批根）。
   - SNI/主机名校验：`dv_tls_wrap(fd, host)` 拒绝无名主机；`mbedtls_ssl_set_hostname`
     同时下发 SNI 与证书主机名校验。
   - 非阻塞握手事件循环对齐：`dv_tls_bio_send` 入队、`dv_tls_flush` 遇 `EAGAIN` 返回
     `WANT_WRITE`、`dv_tls_handshake` 向上返回 `WANT_READ/WANT_WRITE`，
     `tls_want_event` 指示 READ/WRITE，可配 `poller_register/poller_wait` 循环；
     测试用非阻塞 socket + 显式信任锚实测握手并收发 HTTP 明文。
   - 可读错误：握手校验失败时用 `mbedtls_x509_crt_verify_info` 追加具体原因位
     （主机名 CN 不匹配 / 证书过期 / 非受信 CA），并保留 `host` 与 `flags`；
     不会把 HTTPS 失败当成功或降级明文返回。
   - 显式关闭校验 `dv_tls_set_verify(t, 0)` 保留受控测试用途，但 stderr 打印安全告警。
3. **随包与许可证（复用 T-1851 脚本）**
   - `scripts/indep_build_tls_static.py` 产出 mbedTLS 3.6.7 三静态库 + `include/mbedtls`
     + `LICENSE` + `tls_build.json`；元数据增加 `link_lib_files`、
     `trim_config`、`package_size_bytes`。
   - 许可：mbedTLS 3.x 双许可选 **Apache-2.0**，`LICENSE` 随包；配置为 mbedTLS 3.6.7
     默认配置（含 TLS 1.2/1.3 客户端），仅打包静态库/公共头/LICENSE，不含 tests/programs/docs。
   - 本机实测包体约 3.61 MiB（3,788,922 字节，104 个文件）。

## 验证（本机 macOS x86_64）

- `python3 -m pytest -q tests/test_light_indep_3c2a.py`：见 `.hive/summary.md` 最终结果。
- 本地回环自签 CA（Python ssl 服务端）：
  - 正例 `https://localhost:<port>/hello`：状态 200，正文 `hello-tls`；默认系统 CA 路径走
    `SSL_CERT_FILE` 指向自签 CA；显式信任锚路径走 `tls_add_trusted_cert` + 非阻塞握手。
  - 负例：主机名不匹配（SAN 仅 `other.example`，CN mismatch flags `0x4`）、过期
    （flags `0x1`）、错证书/非受信 CA（flags `0x8`）全部握手失败、状态码 0、错误以
    `TLS 握手失败` 开头并含对应原因，正文为空。
  - 明文降级反例：HTTPS 访问明文 HTTP 服务端 → 握手失败，不返回明文 200/`PLAIN!!`。
  - 缺库反跑：`LIGHT_TLS_STATIC_DIR` 指向缺头/库目录 → `resolve_posix_tls_assets()` 抛
    `RuntimeError`（不 skip、不静默回退）。
  - 后端名：生产 flags 编译 `runtime_typed.c` 的 C 探针输出 `mbedTLS`。
- 既有测试兼容性：`tests/test_llvm_tls.py`、`tests/unit/test_R13B_TLS_POSIX握手.py`
  等如需系统 mbedTLS 会按原逻辑环境缺失处理；本卡新增验收不依赖系统安装或公网。

## 未验证 / 边界

- **Windows Schannel**：本机 macOS，无 Windows 实机；仅静态确认 `_WIN32` 分支、
  `dv_tls_backend()=="Schannel"` 与 `get_link_libs()` 系统库清单，未实机握手。
- 静态库为开发/构建机 T-1851 脚本从 `~/.cache/light_indep/mbedtls-3.6.7` 源码构建；
  干净客户机需使用 T-1851/T-1852 随包产物（`lib/tls` 或 `LIGHT_TLS_STATIC_DIR`）并
  在无 clang 环境走 `light_driver`/预编译运行时；本卡不重写随包安装器。
- mbedTLS 配置未做更激进的裁剪（如关闭 TLS1.3/服务端/DTLS）；保持上游默认配置以降低
  证书链/TLS1.3 兼容风险，包体约 3.61 MiB 可接受。
- 非阻塞 `tls_send` 大报文背压只返回已接受部分（调用方需续写/等可写），本卡测试覆盖
  短请求，未做超大报文压力测试。
