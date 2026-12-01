# LightAgentBench 判据可溯源与 pass@1 对照 · T-0588

> 报告日期：2026-12-01（0.4.4 补跑更新）。原始数据：`docs/bench/coldstart_20261125.json`、`docs/bench/bench_grounding_20261201.json`、`docs/bench/la_pass1_rerun_20261201.json`、`benchmarks/light_agent/tasks.jsonl`。
> 口径：静态全量溯源门禁 + 真实模型复跑**都已跑**；复跑模型为 `buddy/deepseek-v4.1-flash`（旧报告为 DeepSeek 官方 `deepseek-flash`，同族但不同版本，**不可把差值全归因于语言修复**），两臂 20 题 × 最多 3 轮，判定仍复用原 judge，不用 stub 冒充。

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

| 臂 | 指标 | 旧判据（2026-11-25，deepseek-flash，实测） | 0.4.4 复跑（buddy/deepseek-v4.1-flash，实测） |
|---|---|---:|---|
| with_entry | pass@1 | 13/20 = 65.0% | **17/20 = 85.0%** |
| with_entry | pass@3 | 16/20 = 80.0% | 18/20 = 90.0% |
| with_entry | 平均 retry | (33−20)/20 = 0.65 | (25−20)/20 = 0.25 |
| with_entry | 自愈率 | 3/7 = 42.9% | 1/3 = 33.3% |
| with_entry | 错误码 | LA_E_FILE_CONTAINS 17 次 | LA_E_FILE_CONTAINS 7 次 |
| no_entry | pass@1 | 8/20 = 40.0% | **11/20 = 55.0%** |
| no_entry | pass@3 | 14/20 = 70.0% | 17/20 = 85.0% |
| no_entry | 平均 retry | (39−20)/20 = 0.95 | (32−20)/20 = 0.60 |
| no_entry | 自愈率 | 6/12 = 50.0% | 6/9 = 66.7% |
| no_entry | 错误码 | L0000 13 / LA_E_FILE_CONTAINS 11 / LA_E_TIMEOUT 1 | L0000 5 / LA_E_FILE_CONTAINS 3 / LA_E_FILE_NOT_CONTAINS 3 / LA_E_MODEL 2 / D122 1 / LA_E_RC_1 1 |

旧数字取自 `coldstart_20261125.json`；本轮数字取自 `docs/bench/la_pass1_rerun_20261201.json`（20 题 × 2 臂 × 最多 3 轮，共 40 条记录、57 次尝试）。retry 沿用旧报告口径：`(rounds_total − 题数) / 题数`；Runner 汇总里的 `retries_total=20` 按「中途失败次数」累计，两者口径不同，不要混读。旧报告里 5 条「产物能跑但缺字面判据」的题（LA-005 / 009 / 013 / 018 / 020）在 0.4.3 已做 prompt grounding 修复；本卡把同样的可溯源要求扩到全部 123 题。

**结论口径**：两臂 pass@1 分别 +20pp / +15pp，方向支持「判据对齐 + D122 + 入口文档」有效；但复跑模型从 DeepSeek 官方 `deepseek-flash` 换成了 `buddy/deepseek-v4.1-flash`（官方端点持续 402、hy4flash-free 限流），**不能把差值全部归因于语言改动**。LA_E_MODEL 2 次是模型侧限流/空正文，未计入语言缺陷。

## 3. 边界

- 真实模型复跑已补：官方 DeepSeek 端点仍为 `402 Insufficient Balance`，改用本地兼容端点的 `buddy/deepseek-v4.1-flash`；未调用 `--model stub` 冒充，未把配置伪影计入语言缺陷。
- Runner 在 0.4.4 起支持 `--model <OpenAI 兼容模型名>` / `--arms` / `--rounds`；判定仍由 `judge_output` 独立完成，真实模型不参与打分。
- 本报告的静态门禁结果与「模型 pass@1」是两类证据，不能互相替代；带工具臂与无工具臂同样不可混算。
- 门禁只增加标注字段，不改 `judge_output`、不改语言判据；Runner 模型模式是并行新增，不改变 stub 路径的 123/123 绿。
