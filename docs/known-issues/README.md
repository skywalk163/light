# Known Issues · CI / 门禁类（语言本体之外的工程侧遗留）

> 本目录只放**工程侧（CI / 门禁 / 测试稳定性）**的 known issue；
> **语言/编译器本体**的已知问题仍在 [`../known_issues.md`](../known_issues.md)。
> 建目录轮次：R94（2026-09-25 开发冻结轮）。

## 看板

| 编号 | 标题 | 状态 | 责任人 | 后续入口 | 阻塞发布 |
|---|---|---|---|---|---|
| KI-R94-01 | Windows 高负载下 xdist worker 被杀（node down → INTERNALERROR / 挂死） | `resolved (R95)`（误杀面结构性关闭；残余=上游 xdist 高负载脆弱性，已规避） | R95 轮负责人 | [R95-backlog-job-object.md](./R95-backlog-job-object.md) | 否 |
| KI-R94-02 | W-13 滑动窗口派发时序断言（阈值放宽换来的绿） | `resolved (R95)`（去抖动化完成，已从台账销账） | R95 轮负责人 | 已闭环 | 否 |
| KI-R94-03 | CI 对 Windows/macOS 的红绿都不计数（5 处 `|| true` + job 级 `continue-on-error` + 验收不走台账） | `accepted-risk`（默认软放行但**计数**进跨平台闸门；`ci_canary` 可解除放行证明有牙） | T-0789 / doubao-win | 见下方「T-0789 审计结论」，入口 `.github/workflows/ci.yml` + `tests/ci_judge_env_reds.py` | 否 |
| KI-T0860-01 | xfail 可永久绿：`tests/unit` 的声明式 xfail 只挂轮次代号 `R13C`，既无 issue 也无到期日；`strict=False` 的过期条目不会被任何人催 | `open`（机制已落地：`tools/ci/xfail_debt.py --check` 静态校验 + 过期判红，CI 已接；2 条存量欠账挂 L-264/L-265，2027-03-31 到期） | T-0860 / trae-mac | `tools/ci/xfail_debt.py --check`（`--apply` 手动把过期 `strict=False` 转 `strict=True`）；缺陷本体见 `../功能对标/语言缺陷账.md` L-264 / L-265 | 否 |
| KI-T0863-01 | 死代码信号被 `.flake8` 的 `F401/F841/F811` 显式静音；核心四文件覆盖率 70% 门只在 `.gitea` 副本，GitHub 侧只有全仓 25% 且上一步软判 | `open`（机制已落地：`tools/ci/dead_code.py` 基线棘轮 + CI 硬判；覆盖率口径收敛为 `scripts/check_coverage.py` 四文件 70%，全仓 25% 降级为大盘参考） | T-0863 / trae-mac | `python tools/ci/dead_code.py --check`；`python scripts/check_coverage.py --min 70` | 否 |

## T-0789 审计结论：`|| true` 与跨平台红绿计数

### 1. 全文口径（先对齐数字）

`|| true` 在 `.github/workflows/ci.yml` 全文出现 **21 次**，其中 **16 次只在注释/说明里**
（YAML 注释与文件头论证），**真正跟在命令末尾的只有 5 处**。本表只审计这 5 处可执行行；
注释里的 16 次不产生任何放行效果，不能拿来充当「已审计」的证据。

### 2. 5 处可执行 `|| true` 逐条结论

| # | 步骤（ci.yml） | 作用域 | 现状判据 | 结论 |
|---|---|---|---|---|
| 1 | `End-to-End Tests` | `tests/e2e/` | `|| true` → `test -f .ci/e2e.xml` → Linux 基线闸门 | **保留软**：12 条存量三方依赖欠账在 `tests/ci_baseline_failures.txt`；台账外新增红仍判红 |
| 2 | `Root Directory Tests (Linux)` | 根目录 27 个文件 | `|| true` → `test -f .ci/root.xml` → Linux 基线与 `--soft-classname 'tests.test_*'` | **保留软**（历史口径）：junit 必产，classname 命中 soft 只报不拦；collect error 不被豁免 |
| 3 | `Root Directory Tests (Cross-platform)` | 根目录 7 个文件 | `|| true` → `test -f .ci/root_other.xml` → 跨平台闸门 | **保留软**：跨平台闸门计红，且 `test -f` 只能证明「产出了」，通过与否交给闸门 |
| 4 | `Pure-Light Tests (explicit, soft)` | 9 个纯光明文件 | `|| true` → `test -f .ci/light_soft.xml` → Linux 基线闸门 | **保留软**（历史口径）：junit 必产，失败进闸门统计 |
| 5 | `覆盖率门禁（核心四文件·70% 硬门槛）` | 12 个核心测试文件 | `|| true` → `test -f .coverage` → `coverage json` → 70% 硬门槛 | **保留软**（T-0861 接线）：测试红绿由其它步骤计数，本步只对覆盖率硬判；`.coverage` 缺失或 70% 不达标仍判红 |

另有一处**非 `|| true` 的软分支**：`lint` 的 `flake8 ... || rc=$?`——它按退出码分流
（0=无违规、1=有违规不阻塞、>1=崩溃判红），不属于本表 5 处，但同样不是「无判据放行」。

### 3. Windows / macOS 的红绿怎么计数（本卡真正的牙）

- **job 级 `continue-on-error` 保留**，但表达式加了反跑出口：
  `matrix.os != 'ubuntu-latest' && !(workflow_dispatch && inputs.ci_canary)`。
- `Unit Tests` / `Integration Tests` 现在**产 junit**（`.ci/unit.xml` / `.ci/integration.xml`），
  与 `root_other.xml` 一起喂给 `tests/ci_judge_env_reds.py gate`；
  gate 的 stdout 逐平台打印 `N failed / M collected`，**红绿不再无声**。
- gate 判据：台账 `tests/ci_environment_reds.txt` 内的红豁免；**台账外的新增红判红**；
  **台账缺到期日或已过期同样判红**。job 级软放行保证默认不阻塞合并，但红有账、账有期限。
- **有牙证明**：`workflow_dispatch` 勾选 `ci_canary=true` → 非 Linux job 解除放行，
  并注入 `tests/unit/test_CI门禁有牙.py::test_反跑注入_必红`（平时 skip），
  Windows/macOS job 必须真的转红。反跑矩阵收敛为 **windows-latest × 3.11 一份**
  （只证有牙，不烧满 12 份）；常规 PR / push main 矩阵不变。
- **不做什么**：不删 `continue-on-error` 让整条流水线长期红（背景噪音）；不把已知环境红
  写成 `skip`（台账体例是「照跑照报、闸门豁免」，不是不跑）。


## 约定：什么叫「有状态、有责任人、有后续入口」

1. **有状态**：只能是 `open` / `accepted-risk` / `closed(销账，须附证据)` 三态之一，
   禁止「观察中」这种无终态表述。
2. **有责任人**：写轮次负责人；未指定前由仓库 maintainer 兜底，不许留空。
3. **有后续入口**：必须给出下一个可执行动作（文档、backlog 编号、或明确的回滚条件）。

## 相关

- 编号体系查证（KI-Rxx 与历史 T 编号的关系、为何不并号）：[`../编号登记表.md`](../编号登记表.md)（R154 建）
- 运行手册（Windows 本机全量）：[`../运行手册_Windows本机全量.md`](../运行手册_Windows本机全量.md)
- 环境红台账：`tests/ci_environment_reds.txt`
- 判据脚本：`tests/ci_judge_env_reds.py`（`judge` / `self-check`）

## T-0863：覆盖率门禁的两套口径怎么分工（别再问「到底哪个算」）

- **唯一判据 = 核心四文件 70% 硬门**：`scripts/check_coverage.py --min 70`，守
  `src/lexer.py` / `src/light_parser_v3.py` / `src/compiler.py` / `src/code_generator.py`。
  这是语言链路，红就是红，不许 `|| true`、不许调 `--min`、不许加 `# pragma: no cover` 混过去。
  调用点：`.github/workflows/ci.yml`（Linux 单份）与 `.gitea/workflows/ci.yml`（权威副本）。
- **全仓 25% = 大盘背景参考**：`.github/workflows/quality-gate.yml` 里从 `coverage-full.xml`
  读 `line-rate`，分母是全仓。它只用来看「整体有没有断崖」，**不参与**四文件判定；
  它的上一步全量 pytest 是 `continue-on-error: true`（12 份 OS×Python 矩阵有已知平台红，
  硬判会全红），因此这一步的退出码只当信号。判据不可用（报告缺失/损坏）仍然判红。
- **两边分母不同**，不要拿 25% 去解释 70% 的红，也不要用全仓绿去反驳四文件红。
- 死代码侧同理：`.flake8` 仍 ignore 三码（存量 316 条），但 `tools/ci/dead_code.py --check`
  用 `--isolated` 绕过配置采集，按 `dead_code_baseline.json` 做只许减不许增的棘轮，CI 硬判。
  **刷基线不是修法**：先看 `--explain`，能删就删，真有意保留的写 `# noqa: F401` 并注明理由。

## KI-T0877-01 · 本机 SIGALRM 不打断 `time.sleep`，pytest-timeout 的 signal 法在这台机器上是"哑的"

- **现象**：`tests/unit/test_T0390_slow超时接线.py::test_没标slow的用例仍被全局1秒掐红`
  在 macOS 上恒红：探针 sleep 2.5s、全局 `-o timeout=1`，却整段跑完还 `1 passed`。
- **根因**：pytest-timeout 2.5.0 在 darwin 上默认 `signal` 法；本机 CPython 3.14.7
  （杜宝沙盒构建）**SIGALRM 投递不打断 `time.sleep`**，`setitimer(ITIMER_REAL, 1.0)`
  之后仍然睡满 3s。不是插件配错，也不是接线坏了——`-o timeout_method=thread` 正常触发。
- **现状**：探针按「本机真能用的方法」参数化（`_信号法可用()` 起 0.2s 真探针探测，
  不按平台名猜），macOS 走 thread 变体、Linux 走 signal+thread 两种；判据
  （slow 提限、非 slow 仍被掐）一条没放松。
- **注意**：本机**任何**依赖 signal 法超时的机制都可能是哑的（含 `--timeout=` 的默认
  行为、`pytest-timeout` 对卡死快用例的保护）。要看超时真生效，显式加
  `-o timeout_method=thread`。这属于环境缺陷，不属编译链。

## KI-T0877-02 · `secret_prescan --pre-push` 在「推 main 且远端无该分支」时基线等于自己 → 漏扫

- **现象**：`grep 'ghp_'` 明明在仓里，`python tools/ci/secret_prescan.py --pre-push`
  打印「干净」rc=0；对应 `tests/unit/test_R148_凭证防泄露.py::test_pre_push_mode_blocks_secret` 红。
- **根因**：`_new_branch_base()` 在 `remote_oid` 全 0 时用
  `merge-base(local_oid, refs/heads/main)` 当基线。被推的就是 main 时
  `merge-base == local_oid`，`git diff --name-only <oid> <oid>` 为空 → 一个文件都不扫。
- **修法**：基线候选排除被推的 ref 自己；`merge-base == local_oid` 时继续找，全不行
  才回退空树（`4b825dc…`）。「见文件就拦」那种过度收紧不做，`clean_passes` 仍 rc=0。
- **教训**：「diff 为空」和「确实干净」在 hook 里长得一样。凡是拿 merge-base 当基线的地方，
  都要显式断言 `base != 被比对的那个 oid`。

