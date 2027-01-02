# ADR-3G3：无 Python CI 矩阵（T-1872）

- 状态：已实现脚本 / workflow / 矩阵报告；当前宿主 macOS x86_64 已实跑，结果为 partial（仅 TLS 依赖未合入，标未验证）；Linux/Windows/arm64 未在本机实测
- 日期：2027-01-02
- 任务卡：T-1872（light，`light-indep` 系列，不可砍）
- 依赖：0A 门禁（T-1843）、1D 客户镜像（T-1853）、3A–3F（含 3C1 T-1862、3C2a T-1867）
- 关联：`docs/独立化/ADR-0A-契约冻结与验收门禁.md`、`docs/独立化/ADR-1D-独立包与M1验收.md`、`tools/ci/python_shim.py`、`tools/ci/contract_freeze.py`

## 1. 背景与目标

阶段 3 的 CI 矩阵必须证明：客户运行期不依赖 Python、不依赖系统 clang，并且
独立化门禁不是靠开发机环境“蒙混过关”。本卡建立两类镜像定义与可复跑矩阵：

1. **`dev_ci`（开发/CI 镜像）**：允许 Python（仅构建/测试/静态门禁）、clang、
   mbedTLS 开发包、pytest；不用于客户运行期。
2. **`client_clean`（客户干净镜像）**：PATH 无 `python` / `python3` / `py`，
   无系统 `clang` / `clang++`，无可导入 PyPI 包；只运行已编译原生产物。

在每个已测平台执行：纯光明 IO / JSON / HTTP / TLS 探针（dev_ci 编译 → client_clean
运行）、`native_dep_guard`、基线过期检查、Python shim 0 命中、以及反跑门禁
（客户镜像里任何调用 Python/clang 的步骤必须失败）。缺平台/环境/依赖一律标
`untested` 或 `unverified`，不得写 `passed`。

## 2. 镜像定义（与 ADR-0A/1D 同口径）

| 维度 | `dev_ci`（开发/CI 镜像） | `client_clean`（客户干净镜像） |
| --- | --- | --- |
| 允许 | Python 3（仅构建/测试/静态门禁）、clang/mbedTLS 开发包、pytest | 仅已编译原生产物 + 白名单 POSIX 基础工具（`sh/env/cat/printf/echo/ls/pwd/mkdir/rm/cp/mv/true/false/uname/date/dirname/basename`） |
| 禁止 | 不用于客户运行期 | `python` / `python3` / `py`（含 `.exe`/`.cmd`）、`clang` / `clang++`、`pip` / `pip3` |
| 用途 | 编译探针；运行 `native_dep_guard` 与 `indep_baseline_compare.py check` | 运行原生探针；shim 0 命中审计；反跑门禁 |

**本机隔离口径（如实披露）**：`tools/ci/indep_ci_matrix.py run` 在当前宿主
（macOS x86_64）用 **sanitized PATH + 记录型 Python shim** 模拟客户干净镜像
（与 ADR-0A/1D 一致）：PATH 只由 shim 目录与白名单工具目录组成，不含
`/usr/bin`、`/bin` 等系统目录；`python/python3/py` 一旦被调用即记账并 `exit 97`。
这不是开发/CI 镜像冒充客户镜像；但本机也没有运行真实干净容器/独立 OS 镜像，
报告 `host.real_clean_container_or_os_verified=false` 并明确标为 sanitized 模拟。

**CI 中的真实干净容器**：`.github/workflows/indep-matrix.yml` 的矩阵 job 另外用
`ubuntu:24.04` 干净容器（`--network none`）直接运行已编译的 `g3_io` / `g3_json`
产物，并先断言容器内 `python` / `python3` / `clang` / `pip3` 均不存在。
该 workflow 在本机未实际触发执行，属于「已接入 CI、待 CI runner 实跑」。

## 3. 矩阵检查项

| 检查项 | 镜像 | 判定 |
| --- | --- | --- |
| `io` | `client_clean`（dev_ci 编译） | 纯光明文件写入/读取/删除，运行输出含 `G3_IO_OK`，`compile_rc=0` 且 `run_rc=0` |
| `json` | `client_clean`（dev_ci 编译） | 纯光明 `JSON.解析JSON` 解析对象/列表并求和，输出含 `G3_JSON_OK` |
| `http` | `client_clean`（dev_ci 编译） | 纯光明 `网络请求.获取` 访问本机回环 HTTP 服务（dev 侧测试夹具），解析 JSON 响应输出 `G3_HTTP_OK 200 light-ci` |
| `tls` | `client_clean`（dev_ci 编译） | 纯光明 HTTPS 访问本机自签 `localhost` 回环服务，校验响应体输出 `G3_TLS_OK`；仅当 `src/llvm/compiler.py` 已有生产 mbedTLS 接线（ADR-3C2a/T-1867）时执行，否则标 `unverified` 并写明阻塞依赖，不伪造通过 |
| `native_dep_guard` | `dev_ci` | 对 4 个探针入口逐一运行 `tools/ci/native_dep_guard.py --json`，要求 `ok=true`、`python_dependencies=[]`、`unresolved=[]` |
| `baseline_stale_check` | `dev_ci` | 运行 `tools/ci/indep_baseline_compare.py check --root .`，`rc=0` 且 `ok=true`（四份基线 `built_from_commit` 可达、指标不回退） |
| `shim_zero_hits` | `client_clean` | 所有正常探针运行结束后 `shim_hits.log` 必须为空（0 命中） |
| `anti_run_python` | `client_clean` | 客户镜像中执行 `python3 -c ...`：必须命中 shim、`rc=97`、记账 ≥1 且 stderr 含 `light-python-shim`；若成功则门禁 `failed` |
| `anti_run_clang` | `client_clean` | 客户镜像中 `sh -c 'clang --version'`：`clang` 不可解析且命令非 0 退出（通常 127）；若可解析或 rc=0 则门禁 `failed` |

探针源码全部为纯光明（无 `引 Python:` / `引 C` 等 L4 块），由脚本内置模板写入
工作目录 `probes/` 后编译/扫描；报告中记录 `source_sha256` 与 `pure_light_no_l4`。

## 4. 当前实测结果（2027-01-02，macOS x86_64）

命令：`python3 tools/ci/indep_ci_matrix.py run --root . --report reports/light_indep/3g3_matrix.json`
（退出码 0），随后 `check-report` 退出码 0。报告：`reports/light_indep/3g3_matrix.json`。

| 平台 | 状态 | 说明 |
| --- | --- | --- |
| `macos-x86_64` | `partial` | 8/9 检查 passed；`tls` 为 `unverified`（见下） |
| `linux-x86_64` | `untested` | 本机为 macOS，未运行；由 `indep-matrix.yml` 的 ubuntu-24.04 runner 复跑 |
| `macos-arm64` | `untested` | 无 arm64 实机/runner，未验证 |
| `linux-aarch64` | `untested` | 无 arm64 runner，未验证 |
| `windows-x86_64` | `untested` | 无 Windows 实机，未验证 |

macOS x86_64 明细：

| 检查项 | 状态 | 证据摘要 |
| --- | --- | --- |
| `io` | passed | compile_rc=0，run_rc=0，stdout `G3_IO_OK bytes=11` |
| `json` | passed | compile_rc=0，run_rc=0，stdout `G3_JSON_OK name=light sum=6` |
| `http` | passed | compile_rc=0，run_rc=0，stdout `G3_HTTP_OK 200 light-ci` |
| `tls` | unverified | 当前 `main`（8e225266）尚未合入 ADR-3C2a/T-1867 生产 TLS 接线：`src/llvm/compiler.py` 无 `LIGHT_TLS_MBEDTLS`/`-lmbedtls` 与 `resolve_posix_tls_assets`；纯光明 HTTPS 在原生腿无法编译，按未验证登记，`blocked_by=["T-1867","ADR-3C2a"]`。已用 T-1867 临时树单独验证探针编译/握手/运行路径可输出 `G3_TLS_OK`（未冒充分支已合入） |
| `native_dep_guard` | passed | 4 个入口全绿，`python_dependencies=[]`，`unresolved=[]`，闭包 4–6 个 `.light` |
| `baseline_stale_check` | passed | rc=0，四份基线 commit 可达、指标无回退 |
| `anti_run_python` | passed | rc=97，shim_hits=1，stderr 含 `light-python-shim` |
| `anti_run_clang` | passed | resolved=None，rc=127 |
| `shim_zero_hits` | passed | 正常客户运行阶段 hits=0 |

整体 `summary.overall="partial"`：因为 `tls` unverified 且四个非宿主平台 untested，
不能写成整体通过。

## 5. workflow 接入（`.github/workflows/indep-matrix.yml`）

- 触发：`push`/`pull_request`（main，路径触及 `cli/**`、`src/llvm/**`、`stdlib/**`、
  矩阵脚本/门禁工具/独立化测试/报告/workflow）与 `workflow_dispatch`。
- `track-b-tests` job（开发/CI 镜像）：安装 Python/pytest/clang/mbedTLS，
  运行 `pytest -q tests/test_light_indep_*.py`（轨道 B 独立化测试接入 CI）。
- `indep-matrix` job：
  1. `indep_ci_matrix.py anti-run --json` 反跑并断言 python/clang 依赖步骤失败；
  2. `indep_ci_matrix.py run --work-dir build/light_indep/3g3` 编译/运行客户镜像矩阵并落盘报告；
  3. `indep_ci_matrix.py check-report` 校验报告结构、未测标记与门禁；
  4. `docker run --rm --network none ubuntu:24.04` 真实干净容器断言无 Python/clang/pip
     并运行 IO/JSON 原生产物；
  5. 上传矩阵报告、反跑结果、shim 日志与客户产物。
- 本 workflow 未在本机 GitHub Actions 上实际执行；Linux 实机结果待 CI runner 复跑后
  更新报告，不把「workflow 已配置」写成「已通过」。

## 6. 反跑验证

- 脚本 `anti-run` 与矩阵内 `anti_run_python` / `anti_run_clang` 使用独立临时客户镜像；
  反跑故意触发 Python shim 的命中账本不污染正常矩阵的 `shim_zero_hits`（仍为 0）。
- `evaluate_anti_run_step` 的判据：Python 依赖步骤只有在 `rc==97` 且 shim 命中 ≥1 且
  stderr 含 `light-python-shim` 时才算「成功阻断」，否则 status=failed；
  clang 依赖步骤只有在 `clang` 不可解析且命令非 0 退出时才算成功阻断，否则 failed。
- `tests/test_light_indep_3g3.py` 同时做报告反跑（篡改报告：缺平台/未测冒充通过/
  反跑依赖成功/开发镜像冒充客户镜像/删除检查项等）必须 `validate_report` 报错红。

## 7. 复跑命令

```sh
# 当前宿主执行矩阵并落盘报告
python3 tools/ci/indep_ci_matrix.py run --root . --report reports/light_indep/3g3_matrix.json

# 保留工作目录（供检查产物/日志）
python3 tools/ci/indep_ci_matrix.py run --root . --work-dir build/light_indep/3g3

# 反跑门禁（客户镜像调用 Python/clang 必须失败）
python3 tools/ci/indep_ci_matrix.py anti-run --json

# 校验报告结构/诚实标记/反跑门禁
python3 tools/ci/indep_ci_matrix.py check-report --root . --report reports/light_indep/3g3_matrix.json

# 任务卡 verify
python3 -m pytest -q tests/test_light_indep_3g3.py
```

## 8. 未验证、降级与剩余风险

1. **TLS 探针当前未验证**：依赖 T-1867/ADR-3C2a 合入 `main`；合入后脚本会检测到
   `LIGHT_TLS_MBEDTLS`/`resolve_posix_tls_assets` 并自动执行 HTTPS 探针与自签证书夹具，
   无需改本卡脚本。若合入后探针失败，则 `tls` 会变为 `failed`（不再被当作未验证掩盖）。
2. **Linux x86_64 未在本机实测**：仅有 workflow 配置；CI runner 实际执行前保持
   `untested`，不得引用为已通过。
3. **Windows / macOS arm64 / Linux aarch64 未验证**：脚本 Linux/Windows 分支与
   Windows 自签证书/命令路径未实机跑过；报告固定标 `untested`。
4. **真实干净容器仅在 workflow 中定义**：本机运行使用 sanitized PATH + shim 模拟；
   真实容器无 Python/无 clang 的 IO/JSON 执行需 CI runner 实跑确认；本机未运行 Docker
   （daemon 未启动）。
5. **HTTP/TLS 本地回环服务由 dev/CI 侧 Python 夹具提供**：被测客户镜像内只运行已编译
   纯光明二进制，不启动 Python 服务端；这符合「客户运行期无 Python」，但 HTTP/TLS 测试
   夹具本身不是客户镜像的一部分。
6. **不改产品/标准库实现**：本卡只新增脚本/workflow/ADR/报告/测试；TLS 接线与 HTTP
   语义改进仍归对应 ADR（3C1/3C2a），失败登记并反馈，不在本卡越界修改。
7. **报告 JSON 被 light 仓 `.gitignore` 的全局 `*.json` 忽略**：提交时需
   `git add -f reports/light_indep/3g3_matrix.json`。

## 9. 改动文件（仅任务卡 paths）

- `tools/ci/indep_ci_matrix.py`：镜像定义、客户干净镜像构造/审计、探针编译与运行、
  `native_dep_guard`/基线检查、反跑门禁、报告校验 CLI。
- `.github/workflows/indep-matrix.yml`：轨道 B 独立化测试与矩阵 workflow（含真实干净
  容器产物运行步骤）。
- `docs/独立化/ADR-3G3-无PythonCI矩阵.md`（本文件）。
- `reports/light_indep/3g3_matrix.json`：当前宿主实测报告。
- `tests/test_light_indep_3g3.py`：报告结构/诚实性/反跑/镜像审计/workflow 静态断言测试。
