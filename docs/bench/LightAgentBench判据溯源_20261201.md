# LightAgentBench 判据可溯源与 pass@1 对照 · T-0588

> 报告日期：2026-12-01。原始数据：`docs/bench/coldstart_20261125.json`、`docs/bench/bench_grounding_20261201.json`、`benchmarks/light_agent/tasks.jsonl`。
> 口径：本轮只做**静态全量溯源门禁**；真实模型 pass@1 复跑**未跑**，原因见下，不用 stub 冒充。

## 1. 全量溯源门禁（实测）

- 任务数：123；`expected.files[].contains` 总条数：194（实测）。
- 每条 `contains` 都新增平行字段 `contains_grounded_by`，原 `contains` 字符串一个未删（实测）。
- 未标注 / 空值 / 错标：0（实测）。

| `grounded_by` | 条数 | 校验方式 |
|---|---:|---|
| `prompt` | 55 | 字面片段必须在 `task.prompt` 中原样出现 |
| `spec_keyword` | 79 | 去调用括号后必须在 `spec/light.spec.json` 关键字/别名集合 |
| `spec_stdlib` | 33 | 去调用括号后必须在 spec stdlib 导出名集合 |
| `fixture` | 1 | 字面片段必须在 `setup` 声明的起始件里出现 |
| `explicit_contract` | 26 | `body` 必须写明为何字面一致，且含「必须」 |

判据池的 `error_class` 分布：新建 40 / stdlib 30 / pyism 32 / alias 21（实测；合计 123）。

反跑：`benchmarks/light_agent/grounding_audit.py::validate` 对内存中故意错标的副本抛 `AssertionError`，门禁会红；测试 `test_wrong_grounding_is_rejected` 覆盖（实测）。

## 2. 真实模型 pass@1 前后对照

| 臂 | 指标 | 旧判据（2026-11-25，实测） | 本轮 `--agent` 复跑 |
|---|---|---:|---|
| with_entry | pass@1 | 13/20 = 65.0% | 未跑（原因：DeepSeek 官方端点 402 Insufficient Balance） |
| with_entry | pass@3 | 16/20 = 80.0% | 未跑（同上） |
| with_entry | 平均 retry | (33−20)/20 = 0.65 | 未跑（同上） |
| with_entry | 自愈率 | 3/7 = 42.9% | 未跑（同上） |
| with_entry | 错误码 | LA_E_FILE_CONTAINS 17 次 | 未跑（同上） |
| no_entry | pass@1 | 8/20 = 40.0% | 未跑（原因同上） |
| no_entry | pass@3 | 14/20 = 70.0% | 未跑（同上） |
| no_entry | 平均 retry | (39−20)/20 = 0.95 | 未跑（同上） |
| no_entry | 自愈率 | 6/12 = 50.0% | 未跑（同上） |
| no_entry | 错误码 | L0000 13 / LA_E_FILE_CONTAINS 11 / LA_E_TIMEOUT 1 | 未跑（同上） |

旧数字取自 `coldstart_20261125.json`，同批 20 题 × 2 臂 × 最多 3 轮；retry 由 `rounds_total − 题数` 除以题数算出（实测）。旧报告里 5 条「产物能跑但缺字面判据」的题（LA-005 / 009 / 013 / 018 / 020）在 0.4.3 已做 prompt grounding 修复；本卡把同样的可溯源要求扩到全部 123 题（实测）。

## 3. 边界

- **未跑**真实模型复跑：官方端点连续返回 `402 Insufficient Balance`；未调用 `--model stub`，未把空正文/预算烧穿（配置伪影）计入语言缺陷。
- 本报告的静态门禁结果与「模型 pass@1」是两类证据，不能互相替代；带工具臂与无工具臂同样不可混算。
- 门禁只增加标注字段，不改 `judge_output`、不改 runner、不改任何语言判据。
