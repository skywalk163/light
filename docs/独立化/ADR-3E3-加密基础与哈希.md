# ADR-3E3：加密基础 / 哈希（原生腿可用路径与边界）

- 任务卡：T-1866（repo=light，depends T-1857）
- 改动文件：`stdlib/加密.light`、`stdlib/Base64.light`、`tests/test_light_indep_3e3.py`、本 ADR
- 未改动：`stdlib/哈希.light`、`stdlib/uuid工具.light`（既有实现在本卡实测通过，无需改写）

## 1. 已实现/已验证的原生可用路径

1. **哈希**（`stdlib/哈希.light` + runtime 既有内建，标准向量对拍）：
   - `MD5`、`SHA1`、`SHA256`、`SHA512`：全部与 Python `hashlib` 标准向量逐字符一致；
   - `HMAC_SHA256`：沿用既有语义（`pbkdf2_hmac('sha256', text, key, 1)`），**不是 RFC 2104 HMAC**，已在边界登记；
   - `Base64编码/解码`、`Base64URL编码/解码`（URL 变体去尾填充，与 `哈希.light` 既有口径一致）。
2. **编码**（`stdlib/Base64.light`）：
   - Base64 / Base64URL / Base16 / Base32 编解码与 UTF-8 字符串往返；
   - 新增非法输入响亮报错：`Base64解码失败`（长度非 4 倍数/非法字符）、`Base16解码失败`（奇数长度/非法十六进制）、`Base32解码失败`（非法字符）；不再静默返回错误值；
   - `Base64验证` 负例（`!!!=`）返回 `假`。
3. **加密基础模块**（`stdlib/加密.light`）：
   - 原文件是仅剩 `导出` 的 decl 0 空壳（原生腿导入直接 NativeImportError）；本卡改为真实可编译门面：
     - 公开 `MD5/SHA1/SHA256/SHA512/HMAC_SHA256/哈希(数据, 算法)/计算文件哈希(路径, 算法)`；
     - 与 `哈希.light` 复用同一 runtime 内建；
     - 高级/非对称算法（`AES`、`RSA`、`SHA224`、`SHA384`、`HMAC_MD5`、`HMAC_SHA1`、`HMAC_SHA512`、二进制摘要、密钥派生、TLS/SSH 工具等）保留导出名，调用即 `抛出 异常(...未支持...)`，**不静默回退 Python、不伪造算法输出**。
4. **UUID 工具**（`stdlib/uuid工具.light` 既有能力实测）：
   - `生成UUID4` 输出 RFC 4122 v4 格式；`验证UUID`/`解析UUID` 正反例通过；
   - `生成UUID3/生成UUID5` 在原生腿走 runtime `UUID3/UUID5` 内建（R13C 既有实现）。

## 2. 与 `src` 对拍与负例

- 正例：SHA-256/MD5/SHA1/SHA512 标准向量、Base64 中文 UTF-8 往返、Base64URL、Base16/Base32、UUID4 格式、UUID 验证/解析；除随机 UUID4 只校验格式外，两腿输出逐行一致；
- 负例：Base64/Base16/Base32 非法输入均在两腿抛异常；捕获后 src 打印完整中文消息，原生腿打印异常对象（见边界）；
- 未捕获异常时原生腿退出码非 0（`未捕获的异常: 异常:`），不会静默继续；
- 所有测试通过独立 `native_runner.run_native_file(stdlib_dir=stdlib)` 真实编译运行，pytest 见 `tests/test_light_indep_3e3.py`。

## 3. 未验证/降级/边界登记（如实）

- **非对称/AES/RSA/SHA224/SHA384/HMAC_MD5/HMAC_SHA1/HMAC_SHA512/二进制摘要/密钥派生**：不在本轮范围，原生 `加密.light` 明确抛出“未支持”异常；TLS 密码套件仍由 mbedTLS/Schannel 提供，本卡不重写；
- **`加密` 模块两腿实现来源差异**：src 后端优先加载同名 `stdlib/加密.py`（历史实现，未知算法回退 SHA256、AES 返回对象），原生腿加载 `stdlib/加密.light`（未知算法响亮报错）；本卡只改 `.light`，不改 `.py`/其他 paths。对拍选取两腿一致入口（MD5/SHA256/哈希 md5/sha256）；`哈希`/`Base64`/`uuid工具` 无同名 `.py`，两腿共用 `.light`；
- **原生 runtime 异常对象不携带 message**：`捕获 异常 e` 后 `转字符串(e)` 打印“异常 对象”，未捕获时 stderr 仅 `未捕获的异常: 异常:`；错误发生本身响亮且进程非 0，但中文细节当前只在源码/错误抛出点存在。属共享 runtime 限制（不在本卡 paths），建议后续集成在 `runtime_typed.c` 的异常对象中保留消息；
- **`哈希.HMAC_SHA256` 既有语义**是 pbkdf2_hmac(iterations=1) 而非 RFC HMAC，保持既有行为不破坏对拍，已在能力边界标注；
- **UUID3/5 在 src 基线**：`uuid工具.light` 的 `UUID3/UUID5` 内建只存在于原生 codegen_typed，src 后端无同名 builtins（实测 NameError），本卡未改 src 运行时；UUID4/验证/解析两腿对拍通过；`生成UUID1` 仍是随机 v1 格式近似（既有边界）；
- 跨平台（Windows/Linux）未验证；本机 macOS x86_64 实测。
