# ADR-3C1 HTTP 本地/明文完整语义（T-1862）

状态：客户端/网络/socket 原生路径已实现并本地回环验证；HTTP服务端原生路径受并行依赖 3D（T-1863）未合入限制（如实登记）
日期：2027-01-02
范围：`stdlib/HTTP.light`、`stdlib/HTTP服务端.light`、`stdlib/网络请求.light`、`stdlib/网络.light`、`stdlib/socket.light`

## 决策

1. **HTTP 门面纯光明补齐**：`HTTP.light` 从空壳声明改为真实实现，基于 `网络请求` + `JSON核心` + `文件系统`；覆盖 HTTP获取/获取JSON/发送/发送JSON/Post/Put/Delete/下载文件/检查状态码/构建查询参数/拼接URL/解析URL/编码URL/解码URL。前两行不写纯光明魔数，Python/src 腿仍优先同名 `.py`，不改变现有语义；原生腿不再因 decl 0 空壳拒载。
2. **网络门面纯光明补齐**：`网络.light` 从空壳声明改为真实实现，URL 解析/编解码/拼接/查询、IPv4/IPv6 代数校验、地址类型/信息（私网/环回/多播近似）、端口检查/扫描、主机名兜底与字节序近似；不导入 `socket`/`urllib`/`ipaddress`。DNS 结果导出、反向 DNS 明确抛 `运行时错误`（响亮边界，不静默回退 Python）。
3. **网络请求连接复用**：`网络请求.light` 新增模块级 `_连接池`（键 `协议://主机:端口`）与 keep-alive 请求头；按响应头 `Content-Length` / `Transfer-Encoding: chunked` / 204/304 精确判定响应边界，保留剩余缓冲；响应头 `Connection: close`、对端关闭、解析失败或超时即关闭并移除连接；陈旧复用连接在收到任何字节前断开/超时时关闭并重连一次，避免无限重试。chunked 解码与重定向、POST/PUT/DELETE、自定义请求头沿用既有实现。
3.1 **原生实现细节/修复**：`网络请求.light` 本地助手改名加 `_请求` 前缀避免与 `内置核心字符串.查找子串` 等全局扁平原语冲突；`字典获取` 统一传 3 个参数且把 `响应["头部"]` 先绑定局部变量再取键（规避 native 零参默认与嵌套表达式方法调用边界）；连接池保存的 poller/TLS 句柄（type=8 指针）不得做 `加 0` 数值化，直接存取指针并在关闭时按原句柄销毁，复用连接才真正复用同一 poller/socket。
4. **URL 编码对齐**：`编码URL` 对 ASCII 非 unreserved 字符按 `quote(safe='')` 输出 `%XX`（此前一律 `%3F`，导致空格/查询参数编码与 src 不一致）；非 ASCII 仍按既有边界以 `%3F` 占位（原生字符串无 UTF-8 字节），在下方边界登记。
5. **socket 门面**：沿用既有纯光明 `socket.light` 内建转发（创建/连接/发送/接收/关闭、bind/listen/accept/set_nonblocking/shutdown/get_peer_addr、超时设置），本卡用真实回环 TCP 客户端/服务端测试验证，不改共享 runtime。
6. **HTTP服务端边界**：保持 `HTTP服务端.light` 原实现不变（仅加边界注释）。其 `导入 选择器` 仍命中旧版 `选择器.light`（导入 `ssl`），原生腿会响亮报 NativeImportError；该路径依赖 T-1863（3D 纯光明选择器/并发）合入后启用，本卡不越界改 `选择器`，也不静默回退 Python；`--backend src` 是显式解释后端，不是原生静默降级。

## 能力边界（诚实登记）

| 项 | 状态 |
| --- | --- |
| 原生 HTTP 客户端 GET/POST/PUT/DELETE、自定义头、重定向跟随 | 本地回环与 src 对拍通过 |
| chunked 响应解码（含跨连接缓冲边界） | 本地回环对拍通过 |
| 404 等错误响应（网络请求返回状态码/正文；HTTP 门面抛异常） | 本地回环负例通过 |
| 读取超时（poller 毫秒等待；超时返回状态码 0/读取超时；src 抛异常） | 本地回环 1s 超时负例通过；连接阶段 connect 仍阻塞无超时（runtime 无异步 connect 原语） |
| 连接复用（同源串行 keep-alive） | 回环服务器日志确认 reuse1/reuse2 同一 TCP 客户端端口；src urllib 默认每请求新连接，输出对拍一致 |
| HTTP/网络门面 JSON/查询参数/URL 解析 | 本地回环与 src 对拍通过 |
| 响应头大小写 | 原生 `网络请求.light` 键名/查询名均小写归一（`X-Test`/`x-test` 均可取）；src 腿 `网络请求.py::获取响应头` 按精确键名查找（查 `X-Test` 命中、查 `x-test` 为空）。对拍用 `X-Test`；建议后续在 `.py`（不在本卡 paths）改成大小写不敏感 |
| 网络 URL ASCII 编解码、IPv4/IPv6 校验、端口检查 | 与 src 对拍通过 |
| 非 ASCII URL 编码 | 原生腿以 `%3F` 占位（既有边界）；解码仅还原 ASCII `%XX` |
| 网络.主机名解析/主机名解析全部/反向DNS | 原生腿明确抛错（不静默回退），未实现 DNS 结果导出 |
| 网络.端口检查超时参数 | 接受参数但 connect 阻塞无超时（runtime 无 connect timeout 原语） |
| 网络字节序转换 | 近似实现（受限原生字符串模型），未纳入对拍验收 |
| HTTP服务端原生路径 | 未验证/阻塞：旧选择器导入 ssl；待 T-1863 3D 合入后接入；当前 src 后端回环服务端可运行 |
| TLS/HTTPS | 不在本卡（3C2 T-1867/T-1868） |

## 共享文件补丁建议（未改 runtime）

- `dv_socket_connect` 可增加带超时的非阻塞 connect/poll 原语，彻底覆盖连接阶段超时；当前读取/握手阶段由 poller 保护。
- 原生字符串模型可提供 UTF-8 字节视图，以便 URL 编码覆盖非 ASCII 字符（当前 `%3F` 占位）。
- 建议 `stdlib/网络请求.py`（不在本卡 `paths`）的 `获取响应头` 对响应头键名做小写归一，与原生腿 `获取响应头` 一致。

## 验证

命令：`python3 -m pytest -q tests/test_light_indep_3c1.py`
结果：`python3 -m pytest -q tests/test_light_indep_3c1.py` → **3 passed in 21.13s**（原生腿用 optimize_level=0 加速编译；HTTP 对拍 16.65s、socket 回环 1.68s、静态边界通过）；细节见 `.hive/summary.md`。
测试内自建 `127.0.0.1` HTTP 服务器（无公网）：GET/POST/重定向/chunked/404/响应头/超时/JSON，原生腿与 `cli/light.py run --backend src` 逐行对拍；服务器日志断言连接复用；另跑 socket 原生 TCP 客户端/服务端回环。
