# 光明 CHANGELOG

> 本变更历史由「光明」与「light」两条产品线的 CHANGELOG 合并而成，
> 按版本号从新到旧排列。同一版本号在两侧都存在且内容不同时，条目内容取并集。
> 自 v7.0.0 起统一为 **光明（Light）** 品牌，包名 `light`，CLI 入口 `light` / `lightc`。

> **关于 tag 编号：`v4.0.0`–`v7.0.0` 是并入前的历史线，当前版本口径是 `v0.4.x`。**
> 2026-08 两条主线各自按 4.x–6.x 推进（`v4.0.0` 至 `v6.3.0`，共 12 个 tag）；
> 2026-09-26 合并、统一为「光明（Light）」品牌时打了 `v7.0.0`，那是**品牌统一号**，不是版本跳跃；
> 并入后版本号于 2026-10 从 `v0.4.0-rc1` 重新起算，`v4.0.0`–`v7.0.0` 已冻结、不再推进，
> 也不代表 `v0.4.x` 之后的版本。**以后新 tag 一律用 `v0.4.x`。**
> 历史 tag 仍保留可回溯；看到 `v7.0.0` 不必当成比 `v0.4.x` 更新。

## [独立化 2D] — 2027-01-02 — 默认后端切换与 CLI 兼容（ADR-2D / T-1857）

> 主题：按 D7 矩阵在通过 M1b 的平台切换默认后端——`run` 默认从 `src` 切到原生 X
> （`llvm-typed`），`compile` 默认从 `src` 切到原生 Y；`--backend src` 永久保留并保持旧契约。
> 默认切换由 `reports/light_indep/1d_m1_report.json` 的 M1b 发布门禁按平台控制；
> Windows/Linux 未验证，不启用默认切换（默认仍为 `src`）。

### 变更

- **D7 默认后端切换**：`light run` / `light 运行` 在 M1b 通过平台默认走原生 X
  （`llvm-typed`，别名 `native`），通过 `src.indep.native_runner.run_native_args`
  编译到临时目录执行，输出/退出码/用户实参透传；`light compile` / `light 编译`
  默认走原生 Y，产出同名可执行文件（不再默认生成 `.py`）。
- **平台 M1b 门禁**：新增 `m1b_default_switch_allowed` / `default_backend_for`，
  权威读取 `1d_m1_report.json` 的 `m1b.release_policy.per_platform_default_switch_allowed`
  （缺失时回退已验证平台常数：macOS true，Windows/Linux false）；未通过/未验证平台保持 `src`。
- **`--backend src` 永久保留**：显式选择始终优先；帮助/epilog 标注“需要 Python”，
  缺 Python 时给出明确缺依赖错误并退出 1（可用 `LIGHT_NO_PYTHON=1` 模拟）。
- **CLI 兼容（0G）**：原生 `run` 遵守 `--stdlib-dir` 契约（有效目录第一优先级、
  无效目录回退、仅 `run` 注册）；中文子命令 `运行`/`编译` 与英文等价；
  `lightc` 旧入口保持冻结不回归；默认路径不隐式启动 Python 子进程（干净 PATH
  记录型 Python shim 0 命中）。
- **文档**：新增 `docs/独立化/ADR-2D-默认切换与CLI兼容.md` 与
  `docs/迁移指南-默认后端切换.md`。

### 测试

- `tests/test_light_indep_2d.py`：D7 默认矩阵与 M1b 报告/回退门禁、默认切换实效、
  干净 PATH shim 0 命中、显式 `src` 旧契约与缺 Python 诊断、原生 `--stdlib-dir`
  优先/回退/非 `run` 拒绝、中文别名、`lightc` 旧契约与文档检查；未过 M1b 平台
  显式 skip 并记录未启用默认切换。

## [0.4.6] — 2026-12-25 — 模块入口补全版：`python -m light repl` / `python -m light --version` 真正可用

> 主题：0.4.5 修好了 `light repl` 的启动崩溃，但发行包只提供控制台脚本 `light`，
> 没有顶层 `light` 包，文档与验收里写的 `python -m light repl` 实测报
> `No module named light.__main__` / `No module named light`。
> 本版补齐 `python -m light` 模块入口，与 `light` 脚本共用 `cli.light:main`。

### 修复

- **新增顶层 `light` 包**：`light/__init__.py` 转发 `src.version.VERSION`，
  `light/__main__.py` 调用 `cli.light:main`；`pyproject.toml` 的 setuptools
  `packages.find.include` 加入 `light` / `light.*`，保证 wheel 收录。
- 安装后 `python -m light repl` 可正常进入 REPL（banner 显示版本号并随 `:exit` 正常退出），
  `python -m light --version` 输出 `光明编译器 v0.4.6`，其余子命令与 `light` 控制台脚本等价。

### 新增门禁

- `tests/unit/test_module_entry.py`：静态检查 `light/__init__.py` 与 `light/__main__.py`
  存在且 `pyproject.toml` 收录 `light` 包；子进程实跑 `python -m light --version` 与
  `python -m light repl`（`:exit`），断言版本号等于 `src/version.py` 且正常退出。

## [0.4.5] — 2026-12-25 — REPL 修复版：`light repl` 启动崩溃、banner 版本号接入唯一真源

> 主题：0.4.4 发版后用户 `pip install guangming` 即撞上的阻断问题——
> `python -m light repl` 100% 抛 `AttributeError: 'LightREPL' object has no attribute '_debug_engine'`。
> 本版是纯修复补丁，无语法 / 标准库 / CLI 参数变更。

### 修复

- **`light repl` 启动必崩**（用户实测 0.4.4，`python -m light --version` 正常、`repl` 直接 traceback）：
  `LightREPL.__init__` 在给 `self._debug_engine` 赋值**之前**就把它作为 `debug_engine` 实参传给
  `CommandHandler`（`src/repl/core.py` 原第 60 行读、第 66 行才写），构造期即抛 `AttributeError`。
  该顺序自 v6.0 整合（2026-08-12，`fe423b2963`）起就在，而 `tests/` 里**没有一条用例构造过
  `LightREPL`**，所以 CI 与发版门禁都没拦住。修法：调试引擎提前到 `CommandHandler` 之前初始化，
  保证命令处理器与 REPL 共享同一实例。
- **REPL banner 版本号硬编码 `1.0.0`**：改为从唯一真源 `src/version.py` 读取（导不到时显示占位符，
  不再写死一个会过期的号），并按显示宽度重排边框——原先有 3 行内容比边框宽 1 列。

### 新增门禁

- `tests/test_repl_core.py`（5 条）：构造不抛 `AttributeError`、`CommandHandler` 与 REPL 共享同一
  `DebugEngine`、`:debug on` 接入执行器、单行执行通路、banner 版本等于 `src/version.py` 且不含
  写死的 `1.0.0`。此前该目录只有 `CommandHandler` / `Executor` 的单元用例，`LightREPL` 本身零覆盖。

### 升级说明

- 已装 0.4.4 的用户：`pip install -U guangming` 即可。
- 无法升级时可直接改 `site-packages/src/repl/core.py`：把 `self._debug_engine = DebugEngine()`
  移到 `self.command_handler = CommandHandler(` 之前，删掉原位置那一行。
- 版本号同步面（`tests/unit/test_version_single_source.py` 已覆盖）：`pyproject.toml` /
  `src/version.py` / `cli/light.py` 与 `cli/light_unified.py` 的 ImportError 兜底串 /
  `README.md` / `STATUS.md` / 三个安装脚本（Windows `.iss`、macOS `.pkg`、Linux `.deb`）/ 本文件。

## [0.4.4] — 2026-12-01 — Agent 友善版收口：六卡合入、真实模型复跑补齐、CLI 文档纠偏

> 主题：把 0.4.3 之后 Hive 批次 **T-0583～T-0588** 的合入结果收口成可发布状态，
> 并补上上一轮明确登记的两个遗留项。版本号按现行 `v0.4.x` 口径递增（历史
> `v4.0.0`–`v7.0.0` 仍冻结，不代表当前版本线）。

### 本批已合入能力（T-0583～T-0588）

- **T-0583**：`light ai check --agent`（`--strict --fast` 预设），退出码契约不变，agent 高频自查更快。
- **T-0584**：带工具 agent 的冷启动发现率实测，报告落 `docs/bench/冷启动发现率_20261201.md`（不再以「未跑」占位）。
- **T-0585**：`light ai lint --style=工程体|教学体` 文体收敛 linter，只告警不阻塞。
- **T-0586**：stdlib 中文关键字参数别名 + 导入名影子变量告警；`ai builtins` 同步可查别名。
- **T-0587**：native / llvm-typed 后端 `印` → `打印` 别名修复与 smoke 门禁；工具链缺失时明确提示改用 `--backend src`。
- **T-0588**：LightAgentBench 123 题 `contains` 全量 `grounded_by` 溯源门禁，反跑可红。

### 本次收口新增

- **真实模型 pass@1 补齐**：Runner 新增 `--model <OpenAI 兼容模型名>` / `--arms` / `--rounds`，
  标准库 `urllib` 调用，判定仍复用 `judge_output`，模型不参与打分。用
  `buddy/deepseek-v4.1-flash` 跑 20 题 × 两臂 × 最多 3 轮：
  with_entry **pass@1 17/20=85.0%**（旧 65.0%）、pass@3 18/20=90.0%；
  no_entry **pass@1 11/20=55.0%**（旧 40.0%）、pass@3 17/20=85.0%。
  模型和旧报告不同族版本，差值不可全部归因于语言改动；`LA_E_MODEL` 2 次单列，不计语言缺陷。
  原始数据与说明见 `docs/bench/la_pass1_rerun_20261201.json` 与
  `docs/bench/LightAgentBench判据溯源_20261201.md`。
- **文档纠偏**：`docs/user_guide.md` §3.1 从失效的 `light 程序.light --native` /
  `--emit-python` 改为真实子命令 `light run` / `light compile` / `light check` /
  `light ai check --json`，并记录 native/llvm-typed 的 clang 前置条件。
  `docs/LightAgentBench说明.md` 同步模型模式、两臂与「文档注入≠自己发现」边界。
- **门禁与 CLI 修复**：`scripts/sync_builtins.py` 的顶层边界正则纳入 `from` / `import` / `for`
  等列 0 语句，避免 T-0586 的模块级别名接线被误吸进最后一个函数块，造成
  `test_builtins_drift` 假红；未改写 boot / lightharness 副本内容。`cli/light.py`
  补 `import importlib.util`，修掉 T-0586 别名注册表按路径加载时
  `light ai builtins --json` 在 Python 3.13 上报「module 'importlib' has no attribute 'util'」的问题。

### 版本声明点

`0.4.3` → `0.4.4`：真源 `pyproject.toml` + `src/version.py`，跟随同步
CLI 兜底串、三个安装脚本、`README.md`、`STATUS.md`、`spec/light.spec.json`、
`llms.txt`、文档首页与 `mkdocs.yml`。

## [0.4.3] — 2026-12-01 — Agent 友善版：修三处「假绿/假红」断裂，给机器可查的名字与诊断

> 主题：**对 agent 更加友善的中文编程语言**。本版不是新语法大版本，而是把 lightharness
> 实战与冷启动实测（[AI 友好度报告](docs/bench/AI友好度_20261126.md)）里最烧 retry 的
> 三处断裂修成可判定契约，并把 0.4.2 之后已合入的 AI 特性正式纳入发布。
>
> 已合入但此前未随 0.4.2 发布的 AI 能力：T-0457（D1xx Python 惯性诊断）、
> T-0458（`--strict` D2xx）、T-0459（三层语法卡）、T-0460（`AGENTS.md` / `llms.txt` /
> Skill 三入口）、T-0461（`light-mcp` 三工具）、T-0462（LightAgentBench 20→120）、
> T-0463（≥500 配对语料导出）、T-0464（中文子命令 + `--strict` / `--fast` 接线）、
> T-0465（冷启动四指标报告），以及 T-0444 / T-0529 / T-0537 的静默错判修复。

### 修复（P0：直接对应 agent 实测的假绿/假红）

- **`ai check --json` 相对路径假阴性**：CLI 子进程固定 `cwd=_PROJECT_DIR`，
  agent 按 `SKILL.md` 教的路径自查时 60/60 报「文件不存在」（绝对路径 60/60 通过）。
  现在按**调用方 cwd** 解析绝对路径后再检查；`file` 字段仍回显原输入，新增
  `resolved_path` 字段（`cli/light.py::_ai_check_json`）。
- **臆造关键字诊断空洞**：冷启动 LA-001 里模型写 `令 计数 为 1`，赋值不生效导致
  `当` 循环 60s 超时，诊断只落 `L0000`、修复建议是人话。新增 **D122
  `PY_UNKNOWN_ASSIGN`**：只认「行首臆造词 + 名 + 为」形状，给真码 + 整行可套用替换
  `设 名 为 值`（`src/ai_pyisms.py`）。不扫正文、不误伤含关键字词根的合法标识符。
- **判据与提示对齐**：LightAgentBench 的 LA-005/009/013/018/020 曾出现
  「rc=0、输出正确，只因 prompt 没要求字面片段而判红」。把 `求和` / `长` / `整除` /
  段落签名 / `打印(结果)` 写进 prompt，并加静态门禁：这五条的 `contains` 必须在
  prompt 里出现（`tests/test_T0540_agent_friendly_043.py`）。
- **静默错判固化成回归题**：新增 LA-121（`//` 括号组）、LA-122（`(A 或 B) == 假`）、
  LA-123（标识符含关键字词根），判 stdout 与结构，不只看 rc；基准 120→123 条。

### 新增（P1：让 agent 少猜）

- **`light ai builtins --json`**：从 `spec/light.spec.json` 汇总可调用名（内置动词 +
  标准库导出），给 `{name, signature, module, alias_of, source}`；查不到的名字返回
  编辑距离最近的 3 个真实名（例：`整数` → `转整数`）。`AGENTS.md` / `SKILL.md` /
  `llms.txt` 同步登记。
- **诊断码进入单一事实源**：`spec/light.spec.json` 的 `diagnostics` 由 19 条 L 码扩到
  **44 条**（+ D101–D122 + D201–D203）；三层语法卡随生成器刷新。这消除了
  `AGENTS.md`「spec 是所有事实的单一来源」与 D 码不在 spec 的自相矛盾。
- **文档防腐**：`AGENTS.md` 的「届时以此为准」改为完成时口径；`docs/ai/*` 重新生成，
  与生成器逐字一致；bench 修订版补入 CLI 入口/后端勘误（此前误把 `light compile` /
  `light run` 当成不存在的子命令）。

### 版本声明点

`0.4.2` → `0.4.3`：真源 `pyproject.toml` + `src/version.py`，跟随同步
`cli/light.py` / `cli/light_unified.py` 兜底串、三个安装脚本、`README.md`、
`STATUS.md`、`spec/light.spec.json`、`llms.txt`、文档首页与 `mkdocs.yml`。

## [0.4.2] — 2026-11-15 — 智能原语与中文语法兼容：L1 双字形式 + 弹性映射层 + 编译期轨迹

> 主题：让「智能原语」与中文自然词法共存，而不是互相抢关键字。
> 硬约束：**L0 核心字零改动、零新增**——`src/keywords.py`（CRLF）、`src/lexer.py`、
> `src/parser_*.py`、`src/code_generator.py`、`docs/language/l0-core.md`、`docs/syntax.md`、
> `src/elastic_syntax.py`、`stdlib/`、`contrib/` 逐字节零 diff。

### 设计：四层单向流动，任一层关掉都退回合法的纯 Light 代码

```
口语「计划/安排/筹谋」
  ↓ ① 弹性层（默认关闭，只改标识符 token）
标准双字标识符「观察 / 规划 / 执行 / 记忆 / 决策」
  ↓ ② L0 组合惯用法（段 / 设 / 当 / 若 / 断 / 返回）
冻结核心字（零改动）
  ↓ ③ 编译期只读扫描
sidecar 轨迹 JSON（tool_call / decision_point / side_effect / duration）
```

实测 `观察/规划/决策/执行/记忆` 五个双字词**都不在** `keywords.ALL_KEYWORDS`（123 个）里，
所以弹性层做的是纯标识符重命名，词法/语法/代码生成零介入；「智能」来自组合形状，
编译器只读扫描形状即可打轨迹。设计全文见
[docs/智能原语与中文语法兼容设计.md](docs/智能原语与中文语法兼容设计.md)。

### 新增

- `src/smart_primitives.py`：弹性映射 + 冲突诊断 + 编译期轨迹扫描（纯标准库，无运行时依赖）。
- `src/smart_primitives_map.json`：默认映射表，5 个标准双字形式的 23 条口语变体，
  如 `规划 ← 计划/安排/筹谋/盘算/打算`、`观察 ← 看看/感知/瞧瞧/观察一下`。
- `examples/智能原语/观察_规划_执行.light`：纯 L0 组合写法的「观察-规划-执行」循环。
- `examples/智能原语/观察_规划_执行_口语变体.light`：同一逻辑全用日常中文说法，
  文件头 `# @智能弹性 开` 逐文件开启，定义写「计划」、调用写「安排」也被归一化合一。
- `tests/test_smart_primitives.py`（33 项）+ `tests/test_smart_primitives_edges.py`（28 项）。

### 保护区口径与 `lexer.py` 对齐（这是本层唯一的正确性来源）

- 英文引号 `"…"` / `'…'`（含反斜杠转义）、**三引号 `"""` / `'''` 跨行**、
  **中文引号 `「…」` / `『…』`**（`lexer.py:469-472` 的字符串定界符）、`#` 行注释与行尾注释；
- L3/L4 嵌入块整块透传，起止覆盖 `引`/`嵌入` × `结束引`/`结束嵌入` 四种组合，
  并支持**缩进回归闭合**与 EOF 闭合（`lexer.py:2044-2184`）；
- 中文词边界用 `(?<!\w)变体(?!\w)` 而**不是 `\b`**（汉字皆 `\w`，`\b` 对中文失效）；
- 绝不 `strip()` 任何一行，缩进与行尾（含 CRLF）逐字符保留。

### 可配置 / 可关闭 / 可诊断

- 开关优先级：文件头指令 > 环境变量 > 映射表 `enabled`。默认**关闭**，
  关闭路径不 import 模块、返回原始字符串对象（`sys.modules` 无 `smart_primitives`）。
- 环境变量：`LIGHT_SMART_ELASTIC` / `LIGHT_SMART_ELASTIC_MAP` /
  `LIGHT_SMART_ELASTIC_TRACE` / `LIGHT_SMART_ELASTIC_ON_CONFLICT`。
- 诊断码 `L-SMART-000..005`：撞关键字/内置名（001）、变体与标准词混用（002）、
  变体冲突或链式替换（003）、自定义表加载失败（004，含 schema/scope/spec 校验）、
  `on_conflict` 取值非法（005）。配置类诊断（004/005）不受 `on_conflict` 影响，永不被吞。

### 修改

- `cli/light.py::_read_source()`：新增**默认关闭**的前端钩子（约 20 行，含零依赖快判）；
  未开启时源码原样返回，不改任何既有分支。
- `pyproject.toml`：`[tool.setuptools.package-data]` 增补 `"src" = ["*.json"]`。
  **此前 `*.json` 不在 package-data 里**，会导致 wheel 内缺失映射表、装后只能回退内置兜底表。
- `.gitignore`：忽略 `*.smart-trace.json` 运行产物，并豁免默认映射表（`.gitignore` 有全局
  `*.json` 规则，不豁免就打不进仓库）。

### 版本号同步

`0.4.1` → `0.4.2`（真源 `pyproject.toml` + `src/version.py`，其余声明点跟随）：
`cli/light.py`、`cli/light_unified.py`、`README.md`、`STATUS.md`、
`tools/installer/{windows/setup.iss, macos/build_pkg.sh, linux/build_deb.sh}`。

### 测试

新增 61 项全绿；e2e `test_e2e_chain.py` 对两个新示例的 4 条全链路全绿；
标准库文档对拍门禁 4 项全绿。
全量回归：改前 `278 failed / 9482 passed / 1 error` → 改后 `278 failed / 9551 passed / 1 error`
（+69 = 61 单测 + 4 e2e + 4 文档门禁），逐条比对 `FAILED`/`ERROR`/`SUBFAILED` 集合
**新增红 0、消失红 0**（278 条为 main 既有环境/平台类红，与本改动无关，未擅自修绿）。

### 已知边界

- `L-SMART-002` 只能捕获「变体与标准词同现」，捕获不了「用户原有标识符恰好叫『计划』」
  ——文本级方案无法与口语用法区分，默认关闭是最强保护（R13）。
- 轨迹里的 `duration` 是**循环静态迭代上界**，不是运行时耗时；顶层 `duration_ms` 才是编译耗时。
- `ai check` / `ai prompt` / `py2light` 等子命令直接 `open()`，不经过弹性层（R14）。

### 文档

- 新增 `docs/光明_Light_宣传文档_v0.4.2.md`（对外宣传稿，结构沿用 v0.4.0-rc2 版）；
  文中 `.light` 示例**全部实跑验证**，并顺带修掉旧稿 `遍历 列表 之 值` 的语序错误。
- `docs/AI编程指南.md` 新增「二-A 智能原语与中文口语变体」整节（不是关键字 / 标准双字形式 /
  弹性层默认关闭 / 保护区 / 轨迹 / 关闭与诊断 / 已知边界）；提交前检查清单加一条
  「直接用标准双字标识符，不依赖口语变体」。
- `docs/syntax.md` 与 L1 规范新增「智能原语」章节，讲清它在 L0/L1 中的位置；`levels.md` /
  `l1-l2-style.md` 加交叉引用说明这五个词**不是关键字**。
- **标准库计数订正**：`docs/stdlib.md` 速查表 **101 行 → 119 行**（与 `stdlib/*.light` 一一对应），
  删掉并不存在的 `DNS` 行，`内置核心系列` 展开为 7 个真实模块；README / AI 指南 / API 索引里的
  「109 个」同步为 119。
- 新增门禁 `tests/unit/test_stdlib_doc_coverage.py`（4 项）：表格集合 == 目录集合、抬头数字 ==
  行数 == 目录数、无重复行、`DNS` 不许回流。
- `docs/index.md` 首页「v6.1 新特性」→「v0.4.2 当前版本新特性」，并清掉两个指向不存在文件的死链。
- `mkdocs.yml` nav 增「宣传文档（v0.4.2）」。

## [T-0326] — 2026-11-10 — AI 友好反馈回路收尾接线（T-0316~T-0325 归集）

> 本条只记录接线与文档归集，不改动下列零件的公共接口。

### 接线（cli/light.py）

- `light ai check --json`：有 error 级诊断时调用 `error_corpus.record()` 本地归档；
  `--no-corpus` / `LIGHT_ERROR_CORPUS=off` 关闭；归档失败只给一行 stderr 提醒，
  退出码语义（0/1/2）与 stdout JSON 均不变。
- `light ai card --rank-pitfalls`：调用 `error_stats.rank_pitfalls()` →
  `generate_syntax_card(ranked=...)`；无数据 / 模块缺失回退静态卡；
  与 `--json` 组合时输出 `{ranked, card}`。
- 速查卡顶部引用 `STATUS.md` 的版本与 `docs/MVP_SURFACE.md` 链接（读不到跳过）。
- `ai check --run` 的运行子进程超时默认值 10 → 30 秒：Windows 冷启动
  `light run` 可超过 10 秒，原默认值会把真实运行期错误误报成「运行超时」
  （`line: 0`），使 `stage: "运行"` 的诊断拿不到行号。

### 平台修正（越界登记，未改公共接口）

- `tools/ai_copilot/error_corpus.py` 不在本卡允许修改路径内，经业主确认后
  **仅改内部锁实现**：新增进程内 `threading.RLock` 串行化，原 `_locked()` 改名
  `_locked_file()`，由新的 `_locked()` 包一层 `with _THREAD_LOCK` 再调用它。
- 根因：Windows 的 `msvcrt.locking` 对「同进程多个 fd 锁同一文件区域」抛
  EDEADLK（Errno 36）→ 降级为无锁 → 多线程同时 `os.replace(index.json)`
  触发 WinError 5 → 并发 100 条只落 95~98 条索引。进程内串行化后不再降级，
  POSIX 分支（fcntl）行为与输出逐字不变。
- `__all__` 与 `record/export_pairs/summary/purge` 四个对外函数签名、
  返回结构、落盘格式均未改动；本卡接线侧仍只调用 `record()`。

### 本批能力登记

- 结构化错误码体系（T-0316）· 行号锚定与 stdlib 导入提示（T-0317）·
  `ai check --json` 机器可读诊断（T-0318）· 本地报错数据集 / 脱敏（T-0319）·
  语法速查卡按频次置顶（T-0320）· MVP Surface 五方向真跑（T-0321）·
  吃狗粮场景回归（T-0322）· 覆盖率门（T-0323）· `STATUS.md` 单一入口（T-0324）·
  LSP 标识符语言一致性检查（T-0325）。
- 文档：`docs/AI编程指南.md` 新增「十二-D、机器可读诊断与闭环」（schema 指针、
  退出码指针、归档开关、隐私边界）；`ROADMAP.md` 登记本批已落地能力。
- 回归：`tests/test_ai_feedback_loop.py`（端到端 subprocess 闭环）并复跑
  `tests/test_ai_check_json.py` / `tests/test_error_corpus.py` /
  `tests/test_syntax_card_rank.py`。

### 边界

- 归档只落本地磁盘，不上传、不联网、不加遥测；未改 `src/diagnostics/`、
  `src/enhanced_errors.py`、`error_stats.py`，`error_corpus.py` 只做了上述
  **内部锁**修正，四个公共接口一个未动；未顺带重构 `cli/light.py` 其它分支。
- 越界文件仅 `tools/ai_copilot/error_corpus.py` 一个，理由与范围见上节。

## [0.4.1] — 2026-11-02 — PyPI 发布：版本号单一真源推进到 0.4.1

> T-0228 发布 0.4.1：PyPI 包 `guangming` 0.4.1 已上架，tag `v0.4.1` 已推送。
> 本版只做版本号推进，无功能变更。

### 版本号同步

- `src/version.py` / `pyproject.toml`：`0.4.0` → `0.4.1`（唯一真源，T-0228）。
- `cli/light.py` / `cli/light_unified.py` 的 ImportError 兜底串、README 安装校验示例、
  Windows/macOS/Linux 三个安装脚本与 `.deb` control：由 `0.4.0` 同步到 `0.4.1`。
- `tests/unit/test_version_single_source.py` 恢复全绿（此前 CHANGELOG 最新条目与
  部分对外可见版本串仍停在 0.4.0）。

## [LH-3] — 2026-10-29 — lighthive 第三轮（LH-23~LH-31）复测：4 条误记 + 4 条已修

> 由 lighthive 第三轮（store 控制面 / MCP HTTP / 代码同步）暴露的 9 条逐条复测。
> **先说结论：其中 4 条（LH-23/25/27/31）本来就是好的，是我在 lighthive 自带的旧 stdlib
> 快照上取证，把「快照旧」误判成了「语言没修」。** 这一轮的取证纪律已写进
> `lighthive/docs/光明语言问题记录.md` 头部与缺陷账 §二十六。
>
> 真正动手修的是 4 条 + 1 条根因 + 1 条新发现，落点见下。

### 1. LH-13 根因落定并修复：编译缓存 key 只认 stdlib **路径**，不认**内容**

`cli/light_unified.py` 的 `_compile_cache_key()` 原本把「后端 + stdlib 绝对路径 + 源码」
入 key。于是**同路径改内容必然命中旧产物** —— 改了 `stdlib/线程.py`、`文件系统.py`
之后跑出来还是旧码，且无任何提示。这就是 LH-13「改 stdlib 后偶发命中旧产物」的根因
（此前登记为「待观察、未稳定复现」）。

- 新增 `_stdlib_fingerprint(dir)`：取 stdlib 顶层 `*.light` / `*.py` 的
  `(文件名, mtime_ns, size)` 做 sha256 前 16 位，进程内缓存一次（157 个文件 ≈ 毫秒级，
  相对 5~6 秒的编译开销可忽略）。
- key 里加入指纹 ⇒ 内容变了必然 miss；同一段源码、同一份 stdlib 仍能命中（实测 key 稳定）。
- 已知边界：指纹只覆盖 stdlib **顶层**（`从 X 导入` 解析的就是这层），
  `分布式/`、`lightpub/` 子目录变化不在指纹内（注释里写明）。

### 2. LH-24：`互斥锁` 不可重入 → 加 `可重入锁()`，并把「静默卡死」改成「立即报错」

- 新增 `可重入锁()`（等价 `互斥锁(可重入=真)`），导出到 `stdlib/线程.light`。
- **不可重入锁被同一线程二次加锁时不再死等**：记录持有线程，重复加锁立刻抛
  `RuntimeError`，文案直接给改法（`互斥锁(可重入=真)` / `可重入锁()`）。
  原来这种情况进程挂起、无异常、无日志，是「写每个方法都加锁」的必然坑。
- `释放()` 无条件清持有者：不能写成「锁没被锁住才清」—— 另一种情况是**别的线程**正持锁。

### 3. LH-26：`设 A.B.C 为 值` 三级属性赋值

`src/parser_stmt.py` 的属性目标收集循环原来撞到第二个点号就退出，把 `对.内.k`
截成 `对.内`，剩下的 `.k` 没人认领 → 报「期望'为'或'等于'，但得到 PERIOD」。

- 点号后面还是名字就继续往下吃，得到完整成员链。
- **三级及以上**走 `Assignment`（成员链）：发射成
  `_light_attr_set(_light_attr_get(对象,'内'), 'k', 值)`，与读取侧同语义
  （dict 走键、类实例走原生属性），不会像裸发 `对.内.k = 值` 那样对 dict 抛
  `AttributeError`。
- **二级（`X.Y`）继续走原 `VarDecl` 路径，产物逐字节不变**（回归风险为零）。

### 4. LH-28：新增内置 `原子写入`

- `stdlib/文件系统.py::原子写入(path, content, encoding='utf-8', 权限=None)`：
  同目录 `mkstemp` → 写 → `flush` + `fsync` → `chmod` → `os.replace`；失败清理临时文件。
  读者只会看到旧文件或新文件，不会读到半个 JSON。
- `stdlib/文件系统.light` 补门面段落与导出；`stdlib/builtins.py` 补转发 + `__all__`；
  `src/code_generator.py` 的 `builtin_map` / 内置注入循环、`src/linter/builtins.py`
  三处接线（缺任一处，`原子写入(...)` 在光明源码里就不可达）。

### 5. LH-30：属性覆盖同名方法 → 编译期告警

语义没动（属性和方法仍共用一个命名空间），但 `_generate_class_definition` 现在会扫描
类内 `设 己.X 为 …` / `己.X 为 …`，发现 `X` 与某个方法同名就写 stderr 告警，
点名类名、方法名与赋值发生的段落，并给出改名建议。告警而非报错：存量代码可能真这么写，
直接判错会波及无关仓。

### 6. 新发现 LH-32 / LH-33（详见缺陷账 §二十六）

- **LH-32（P0，已绕开）**：同名 `.light` 遮蔽 `.py`。`builtins.py` 里 `import 文件系统`
  拿到的是 `文件系统.light`（中文形参）⇒ 按英文关键字调用炸
  `unexpected keyword argument 'encoding'`；若改成位置传参，则
  `builtins → 文件系统.light → _light_builtin → builtins` **无限递归**。
  中途用「按文件路径 `spec_from_file_location` 加载 `.py` 真身」绕开，**最终定为函数体
  自包含**（零模块依赖）：路径加载会让三副本在发行包里断（`文件系统.py` 可能旧或不存在）。
- **LH-33（P1，未修）**：`设 包.列[0] 为 5`（包是 dict）抛 `'dict' object has no attribute '列'`，
  而读 `包.列[0]` 正常 —— 写侧缺与 `_light_attr_get` 对称的 `_light_index_set`。

### 7. 清掉自己留下的重复 `def 删除文件`（三副本重同步）

中途删 `原子写入` 重复块时删漏一段，`stdlib/builtins.py` 里 `def 删除文件` 变成两处
（186 / 250），后一处静默遮蔽前一处，而三道门禁全绿（名字集合比对 `set` 去重、
`ast` 取 `{名:节点}` 字典、`__all__` 不重复都不受影响）。

抓它的是「`ast` 顶层函数**列表** 192 条 vs 清单 191 条，差集却为空」这个矛盾读数 ——
两数不等而差集空，就只能是同名重复。已删，三副本重同步，自检全过（191 个函数）。

### 8. `bootstrap/release` 的 `皆空` 是光转发 → release 环境必然 `ImportError`

`皆空`（T-0197 加）在 boot 副本里的函数体是 `import 内置核心判型; return ….皆空(值)`，
而 `bootstrap/release/stdlib/` 里**没有** `内置核心判型.light`，也没有光导入钩子。
`test_builtins_drift.py::test_boot_no_light_forward_leak` 一直红着，被当成「环境存量」放过了。

- `scripts/sync_builtins.py`：`BOOT_PORTED` 补 `皆空` 自包含移植体（与 `.light` 真身
  14 例对拍全绿：`None`/空 `str`/空 `list`/空 `dict` 为真，纯空白串、`0`、空 `bytes` 为假）；
- 新增 **`BOOT_OVERWRITE`**：boot 里已有同名也强制换成移植体。原逻辑只补 `missing`，
  于是「先塞进去、后发现问题」的函数永远修不掉 —— 这是这次真正的机制缺口；
- 自检加同一条光转发判据（测试在 `tests/` 下，脚本会被单独拿去重生成发行包）。

### 9. 地板清单账实纠偏 + 基线重建（不是回归，是账面一直失真）

跑门禁撞出四个数互不相等，查下去是两个**独立的旧账**，都不是本轮引入：

- `任务书/自举地板清单.json` 的 `总数`/`分类统计` 写 184/88/15/68，`函数[]` 实为 **190** 条
  —— 补过 6 条路径替身 + 1 条 `has_light_impl` 明细，**没同步汇总字段**；基线 `total`
  也跟着停在 184。
- `内置核心判型.light` **9 条证据行**集体失配：`67333106` 在 `是空` 之后插入 `段落 皆空`，
  后面 9 段整体下移。已按**声明名**重对准（R158-B 新口径正是为此设计：病灶是平移，
  判据 key 的是名字）。

纠偏后 `floor_bootstrap.py` 与 `assert_floor_manifest.py` 双绿：

```
[地板门禁] 地板自举率 = 69/102 = 67.65%（分母已扣掉 89 条 native_required 真边界）
[清单门禁] 通过：逐类计数咬合、三方总量一致、分类值域合法、与 CI 基线交叉校验一致
```

**基线 `rate` 70.83% → 67.65% 不是倒退，是分母一直虚低**：70.83% = 68/96，而
96 = 「总数 184 − 88」，184 从来没等于 `函数[]` 条数，真分母当时就是 102。
`test_ci_gates_round9.py::test_分母与S2进度字段一致` 的 `assertEqual(实算分母, 96)` 已被这个
失真值钉住，改为 `assertGreaterEqual(实算分母, 96)` —— 该守的是「分母不许缩」（缩分母＝
把做不动的函数塞进豁免就能凭空涨自举率），不是「永远等于 96」；棘轮另有基线的
`denominator` 只升不降兜底。

`原子写入` 唯一新增的地板条目判为 `native_required`（`mkstemp`/`fsync`/`os.replace`
全是系统调用，与已在册的 `原子替换`、`写入文件` 同一条边界）；它不缩小分母：
分母 96→102 的 6 条全部来自账实纠偏，`native_required` 只多了它 1 条（88→89）。

### 10. 顺带：`docs/api/文件系统.md` 的默认前缀更正 + 生成器的同名覆盖坑（已登记未修）

重跑 `tools/gen_api_docs.py --module 文件系统` 时发现三件事：

- 文档停在改名前，`创建临时文件/创建临时目录` 的默认前缀写的是 `light_`，代码里实际是
  `duan_`。**这一处收下了**（生成器只纠正了默认值，别的一个字没动）。
- **真正的坑**：`stdlib/文件系统.py`（131 个函数）与 `stdlib/lightpub/文件系统.py`（26 个）
  中文名相同，生成器把两者写到**同一个** `docs/api/文件系统.md`，后写覆盖前写 —— 那份文档
  实际描述的是 lightpub 旧桥接模块，照着写 `从 文件系统 导入 追加写入` 会 ImportError
  （15 个幽灵函数），而 120 多个真函数一个都没写进去。**结构性冲突本轮不修**，登记在
  缺陷账 §二十六·六·6 交接。
- 顺带发现生成器重写 `docs/api/index.md` 会抹掉手工维护的版本行（`版本：v0.4.0`）与人工
  描述列，**已 `git checkout` 回退**：这张索引是人写的，不该被脚本覆盖。

### 11. `LH_LIGHT_SYNC` 补 `列表工具.light`：转发目标的签名必须刚性咬合

`builtins.求和(数据)` 转发时传 **4 个位置参数**（数据 / 长整上限 / 启用补偿 / 整数进补偿），
而 lightharness 那份 `stdlib/列表工具.light` 是 **3 参旧版**（缺 `整数进补偿`）。于是：

```
求和() takes from 1 to 3 positional arguments but 4 were given
```

只要 example 里出现 `求和([...])` 就炸 —— `test_R72_C_推导式`、`test_R20_词法边界综合`
两条**由绿转红**（`git worktree` 在 `be7da46` 上对照确认：基线 2 passed，改动后 2 failed）。

修法不是手改那份拷贝，而是把它纳入 `sync_builtins.py` 的 `LH_LIGHT_SYNC`
（原先只登记 `内置核心判型.light`），由脚本机械同步、幂等无 diff 时才跳过。
同时把自检从「一份判型判据套所有同步文件」改为 **按文件各自的「必须含」判据**
（`_LH_LIGHT_EXPECT`）—— 原来那种写法只要往清单里加文件就会误报。

> **教训**：`builtins.py` 的**转发目标**（那些 `.light` 门面）的签名必须与真源刚性咬合。
> 这类关系不靠人记，必须机械化：加进 `LH_LIGHT_SYNC`，脚本负责，自检兜底。

### 验证
- `tests/test_parser.py` + `test_codegen.py` + `test_path_guard_light.py`：73 passed / 3 skipped。
- 新增 `tests/unit/test_LH3_多级属性_原子写入_锁与告警.py`（15 例，全部走真 `LightParser` +
  `PythonCodeGenerator` 生成再执行，不做形态断言）：LH-13 2 例、LH-24 3 例、LH-26 6 例、
  LH-28 3 例、LH-30 2 例。
- 门禁相关五组：`test_ci_gates_round9` + `test_floor_manifest_gate` + `test_builtins_drift` +
  `test_LH3_*` + `test_native_leg_capability` → **87 passed**。
- **真 CLI 端到端**（`python -m cli.light_unified run`，不是单测 harness）：
  `原子写入(路径, "第二版", "utf-8", 384)` 落盘后 `ls -l` 为 `-rw-------`、
  无 `.原子写入-*.tmp` 残留；`从 线程 导入 可重入锁` 后连加两次数锁正常；
  `互斥锁` 同线程二次加锁**立即抛 `RuntimeError` 而不是挂住**。
- 地板门禁 / 清单门禁：双绿（读数见 §9）。
- **全量 `pytest tests/unit`**（本机 Linux，`-p no:randomly`）：`262 failed, 4775 passed,
  263 skipped, 1 error`。为了判定这 262 条里有没有本轮引入的，另开一个 `git worktree`
  停在 HEAD 上跑同一命令做对照（**不用 `git stash`** —— 上一轮 stash 中途被打断差点丢改动）：

  | | 失败条数 |
  |---|---|
  | HEAD（改动前） | 276 |
  | 工作区（改动后） | 266 |

  逐条差集：**工作区多出来的 3 条**（`test_非LLVM路径_T5B编码哈希`、`test_c_backend` 2 条）
  单独复跑全部通过 —— 当时 lighthive 的八组回归在同一台机上并行跑，是负载引起的抖动；
  **HEAD 多出来的 12 条**正是本轮修掉的（`test_builtins_drift` 7 条、
  `test_ci_gates_round9::test_分类统计等于函数数组实算`、
  `test_floor_manifest_gate` 3 条、`test_R158_地板证据窗口漂移` 2 条）。
  其余 ~260 条是**本机环境存量**（LLVM / antlr 独立产物 / 原生腿 / O0 引擎，
  仓库记录的 `tests/ci_baseline_failures.txt` 是另一台机 freebsd15 上 9421 collected / 0 failures，
  口径不可比）。

## [T-0197] — 2026-10-29 — 内置层对拍七条（LH-02/03/04/07/08/11/14）

> 单卡合七（任务卡 hive T-0197，落点 src/code_generator.py / src/keywords.py / stdlib/builtins.py /
> stdlib/内置核心判型.light），验收 tests/unit/test_LH08_内置名与语义.py 7 用例全绿：
> - **LH-08（P0 命名层不兼容变更，推翻 LP-D-016）**：用户关键字 `是数字` 由「判数值类型」
>   改回宽松谓词——int/float（排 bool）**或** 单个数字字符（str.isdigit，len==1）为真。
>   **迁移口径**：原先靠 `是数字(x)` 判「x 是不是数值类型」的代码请改写为 `是数值(x)`；
>   `是数字符` 是 `是数字` 的等价别名，行为不变。`是数字("7")` 由 False 翻转为 True。
> - **LH-07**：新增 `试转整数(文本, 默认=空)` / `试转浮点(...)`（转不了不抛异常，支持正负号与首尾空白）；
>   `字符串全数字` 补 builtin_map，从「在 __all__ 却源码不可达」变为真实可达。
> - **LH-02**：`是空` 语义锁死不动（仍只认 null/""）；新增宽口径 `皆空(值)`（空列表/空字典也算空）。
> - **LH-03**：`字典获取` 保留 Python 语义（缺键才回落）；新增 `字典取值(典,键,默认)`——缺键**或**值为空都回落默认。
> - **LH-11**：`去空白` 补成真实别名（= `去除空白`，模块内自定义 `段落 去空白` 由
>   `_user_defined_functions` 守卫压住不被劫持）；`反转` 由返回迭代器改为返回反转后的新列表
>   （`是列表(反转([1,2]))` 为真；字符串仍返回字符串）。
> - **LH-14**：新增内置 `字节长度(文本, 编码="utf-8")` 返回真实字节数（HTTP Content-Length 口径）；
>   与 `编码.字节长度`（十六进制串字节数，len/2）名字撞名不同轨，模块内要用旧口径请显式 `从 编码 导入 字节长度`。
> - **LH-04**：`排序列表(序列, 反向=假, 键=空)` 新增第 3 参 `键`（收段落，等价 Python sorted 的 key）；
>   不传 `键` 时行为与旧版完全一致。
> - **已知后续**：`src/code_generator_unified.py` 的 builtin_map 仍按旧 `是数字=是数值` 映射，
>   跨后端一致化（含 antlrparser 腿）另立卡跟进；本卡验收只覆盖 legacy src 腿。

## [R160] — 2026-10-18 — 协程运行时就绪轮（四线：L-219 已修 + E-5 src 腿 + L-217 立项 + E-8 真实复测）

> 四线并行收口（任务书 `light-merge/_R160_并行任务书.md` + A/B/C/D 交付报告 + 主 agent 收口报告 `_R160_收口报告.md`）：
> - **A 线 L-219 已修**（0.82 权威绿）：协程「self 绑定 + 恢复分派」两子缺陷——① 事件循环在 `dv_process_timers()` 唤醒协程后 `run_queue` 非空却 `break`，改 continue（恢复分派不再跳过语句，R159 L1 `协程-0` 红转绿）；② `dv_coro_create_bound`/`dv_coro_self_writeback` + codegen `_gen_async_method` 为类内异步方法绑定并写回 `己`（心跳协程 SIGSEGV 消除）。⚠️ A 原始回归门为假绿（`try/except…return False` 吞断言 + 自绑探针错关键字从未编译），由主 agent 收口重写后方得验证。
> - **B 线 L-217 立项（未实现）**：`_R160_L217_运行时值所有权设计.md`——推荐「字面量全局常量共享先导 + 语句级 arena + 逃逸拷贝」，明确不选 per-temp refcount / GC；子路径 P2 登记 L-222（`dv_deref_value`）。
> - **C 线 E-5 src 腿落地**：新建 `stdlib/协程.light`（189 行、9 导出），src（asyncio）腿 6/6 对拍全绿；**native 腿被 L-227（跨 await SSA dominance + 多导出表越界）/ L-228（协程帧局部非持久 → 堆损坏/挂死）阻塞**——HEAD 已复现、非本库引入，诚实 xfail。
> - **D 线 E-8 真实复测**：curl 真实 DeepSeek 在线，armB（同 R144-D 池 122）**首成 96.2% / pass@3 97.5%**（≈R144-D 93%/100%）；**揪出 R159-F3 的「96.7%/100%」实为 mock 脚本（L-220）**，账本基准已订正。
> - **新登记**：L-220（E-8 mock 基准污染，已订正）/ L-221（await-join 不恢复等待方）/ L-222（L-217 P2）/ L-223~226（协程库单腿缺口）/ L-227、L-228（native 协程深水）。L1 0.82 全量门判据见 `_R160_收口报告.md`；联合 E2E「worker 领任务热路径」递延到 L-227/228 修复后。

## [R159] — 2026-10-18 — 处置链启动轮（六线并行：L-216/L-218 已修、L-217 定位不修、E-3/E-4 落地、F1-3 完成）

> 六线并行收口（任务书 `light-merge/_R159_并行任务书.md` + 六线交付报告 `_R159_*线交付报告.md` + 主 agent 收口报告 `_R159_收口报告.md`）：
> - **A 线 L-216 已修**：`src/llvm/compiler.py:1141` 多模块生成循环补传 `modifiers` → `is_async` 恢复；IR 实证（`dv_coro_create`/`dv_coro_await` 调用点 0→n）+ 领任务 0→>0 + 反跑有牙；连带 6 处被「整体同步」掩盖的协程缺陷一并修（含 worker `0xC0000005` 守卫）。**暴露 L-219**（心跳协程 `己` 空 → SIGSEGV），转 R160。
> - **B 线 L-218 已修**：`stdlib/分布式/节点网络.light` `请求` 头 `Content-Length` 改字节长度、`解析响应` 体切取改字节空间；严格 master 反跑有牙。
> - **C 线 L-217 已定位未修**：IR 级根因 = runtime 值所有权缺失（每次字符串字面量求值 `dv_str→dv_strdup→malloc` 无 free）；落三分支第二支，五段式登记，转 R160 立项。
> - **D 线 E-3 已落地**：`runtime_typed.c:743` `dv_to_string_depth` depth 感知（标量 `真/假`、容器内 `true/false`）；断言扫描零命中、回归门 5 passed。
> - **E 线 E-4 已落地**：新建 `tests/unit/test_R159_顶层全套真跑门禁.py`，动态枚举 156 顶层 `test_*.py` 真跑 + 三分类 + 首跑基线 + 欠账契约 + 反跑。
> - **F 线 F1/F2/F3 完成**：`native_run_readiness_baseline.json` 刷新（runnable 67→68，`节点` 模块由「跑崩」转「可跑」）；`docs/api/builtins.md` 补 7 条目（十进制族 5 + XML 族 2）+ 精度口径标注；E-8 启动（⚠️ 后经 R160-D 逐样本复现证实该「96.7%/100%」为 mock 脚本产出，见 R160 条目 / L-220，真实值 = 96.2%/97.5%）。
> - **门禁**：A+D 动 `src/llvm` ⇒ L1 0.82 全量门必跑；**联合 E2E 被 L-219 阻断**（A+B 共存态节点驱动注册后 2.0s SIGSEGV），处置链「三环联合闭环」未达成。

## [R158] — 2026-10-17 — 三线并行账/尺子对齐轮（L-194 残余销账 + Tier2 订正 + 地板口径修复 + L-216/217/218 新登记）

> 三线并行收口（任务书 `light-merge/_R158_并行任务书.md` + 三交付报告 + 主 agent 收口报告 `_R158_收口报告.md`）：
> - **A 线**：缺陷账 §十 Tier2 三项（复数高阶/高精度/XML）由「方案待审」订正为已落地（R149/R151），候选名补「数」字，补精度口径（两腿均 double 非 Decimal）。
> - **B 线**：`tools/ci/floor_bootstrap.py` 证据判定由 ±2 行文本窗口改为语法级声明名定位 + 一段漂移容差；新建回归门 `tests/unit/test_R158_地板证据窗口漂移.py`（10 例，含 3 组反跑）；地板口径对齐真值 70.83%。
> - **C 线**：L-194 残余销账（post-R156 复测 rc=0 + 三轮压测 1/1486 量级，归属 R145-B L-202 + R119-B/R156）；新登记 L-216（多模块异步修饰符丢弃）/ L-217（每轮 ~16.65KB 缓泄）/ L-218（Content-Length 字符 vs 字节，均 R159 处置）。

## [R157] — 2026-10-16 — 五线并行技术债/文档债总清 + 语言升级方向立项

> 承上启下的债清轮，五线并行收口：
> **A 线**根治缺陷账唯一「待修复」项 **L-079**（`test_O0_行政区划代码_对拍与扩展`
> 0.12s 秒挂）——根因是 `src/llvm/compiler.py::_module_has_imports` 的
> `except: return False` **fail-open 静默降级**（源码含导入被误判为无导入 ⇒ 走单模块快速路径 ⇒ stdlib 导出名未注册 ⇒ `_reject_unknown_call` 秒拔），
> 改为 **fail-closed + 文本级兜底** `_text_has_imports`；双机 **44 次真跑**（0.82 30 + 0.88 4）
> **0 秒挂**，monkeypatch 强制旧口径稳定复现 **0.147s 秒挂**（报错指纹与 L-079 完全一致）
> ⇒ **缺陷账已无「待修复」项**。
> **B 线**落地 tests/ 顶层门禁下一档：动态 AST 枚举 **22** 个 xfail 节点 + **1** 静态吞点，
> `--runxfail` 真跑后二分类（import 类=红 / 断言语义类=须登記欠账），8 自测全绿。
> **C 线** CHANGELOG 补 R140~R156 共 **17 轮**（134 行纯插入，脚本配平 17/17 不重不漏）、
> 三份时效报告刷新（自举率 **75.61%** / 影子 **35** / 关键路径 **24/24** 全持平）、
> 编号登記表立「轮次前缀」惯例；并行定不子与轮号。
> **D 线**修复 known_issues §12.5（lightpub 仓库外绝对路径 → 回退链 环境变量→绝对路径→仓库相对兜底，
> 109 包可解析）、§12.6 数字核实（推翻「50 个」，实测 **14/23**；与影子 35 为交集非子集）、§13 文档化处置。
> **E 线**新建 `docs/语言升级方向.md`（8 条候选池 + 排序标准 + 验证判据，**排序待业主审定**）、
> 实跑 `scripts/release_preflight.py` **RC=0**（✅12 / ❌0 / ⚠️3 人工 GH 侧）。


## [R156] — 2026-10-16 — R119-B/L-196 文档同步三项收口

> R119-B（原生腿协程引用计数回收 + 长循环 await 回归护栏）与 L-196（异步上下文带参
> 方法调用）的遗留账目在 ROADMAP / 语言缺陷账 / 历史问题总账三处完成同步收口；
> 总账 L-194 状态纠偏为「已修（R144）」。纯文档轮，零代码改动。


## [R155] — 2026-10-16 — L-215 导入 Socket 跨平台路由

> 修复 `导入 Socket` 在 Windows 上导不进来（路由判定依赖文件系统大小写行为）的缺陷：
> 新增 `stdlib/Socket.py` 顶层路由（re-export lightpub 同一实现），补 225 行跨平台测试，
> tests/lightpub 本机红清零。L-215 已修复。


## [R154] — 2026-10-16 — L-213/L-214 根治 + 编号统一 + scratch 清理

> 四线并行收口：L-213 `环境变量()/获取环境变量` 三态两腿分歧已根治（C 侧缺 key 返 NULL +
> codegen 三态分流，default 不再静默丢弃）；L-214 双轨 `是空` 已根治（宽口径改名 `皆空`，
> 旧名响亮 ImportError）；T/L 双编号体系统一，建立 `docs/编号登记表.md`（94 token 配平）；
> scratch 清理回收 47MB。0.82 权威全量 9001 用例失败 0，新增红 0。


## [R153] — 2026-10-16 — 业主三项裁定执行 + 空值语义规范

> 执行业主三项裁定：`是空` 语义两腿对齐（空 := null 或 ""，纯空白不算空，调用点标注
> broaden 影响 + 补回归 13 passed）；tests/ 顶层最小门禁落地（collect-only/import smoke，
> 任何 ImportError 阻断合并，155/155 全可 collect 零欠账）；历史 scratch 盘点只动登记。
> 沉淀空值语义规范唯一权威 + 历史问题总账，L-201 销账。0.82 全量新增红 0。


## [R152] — 2026-10-16 — 0.82 剩余 9 红清零 + 护栏盲区补口

> 0.82 权威机 9 条存量红逐条归因全部转绿（集合工具队列/计数器/命名元组/默认字典类化、
> 文件系统 2 处、限时用例超时标注），失败数 9→0（8931→8948 用例）；护栏盲区补口 +
> 测试装置纠偏。可合流推送。


## [R151] — 2026-10-15 — L-212 缺口账清零 + runtime 能力地基

> L-212 缺口账从 107 削到 0：数学 56 项全部落为段落（96/96 函数级对等，507 项对拍 0 失败）、
> JSON 45 项清零、文件系统 6 项闭合；runtime_typed.c 补 25 个 C 原语（线程/目录监控/归档/
> 统计/XML/Decimal 地基，+1640 行），get_link_libs 修 -pthread。门禁双基准新增红均为 0，
> 0.82 权威机全量门 PASS。


## [R150] — 2026-10-15 — 第一增量：L-212 护栏 + 文件系统锁 + 语义漂移

> 业主选定「把 .light 补齐到函数级对等（慢、稳）」路线的第一增量：文件系统锁落地
> （dv_fs_lock/unlock，flock/LockFileEx 双平台四处齐全）；L-212 魔数接管对等护栏上线
> （.light 顶层段落 ⊇ .py 函数，清单外新增缺口即红），登记缺口 107 项；修 6 处语义漂移
> （异常类型 3 处 + 全空白判空 + 用户目录顺序 + 文件树递归）。tests/test_filesystem.py
> 14 failed → 4 failed（剩余 4 条为能力缺口非缺陷）。


## [R149] — 2026-10-14 — 文件系统原语第一批 / L-211 语义统一 / 复数高阶

> 文件系统平台原语第一批落地（dv_fs_access/chmod/symlink/readlink/statvfs，Windows
> GetDiskFreeSpaceEx 对齐 shutil）；L-211 `查找重复文件` 语义收口（同大小组内补 MD5 内容
> 比较，与 .py 逐项对齐）；复数高阶函数族纯 .light 落地（指数/三角/对数/复幂，对拍 cmath）。
> 25 passed。影子维持 34/123、自举率持平 75.61%。


## [R148] — 2026-10-14 — JSON 级联解耦 + Tier2 原语 + 凭证防泄露固化

> JSON 内部级联解耦：runtime_typed.c 新增 dv_json_parse/serialize/serialize_pretty，
> 解开 builtins.py:452/462/468 的 Python import 级联；文件系统.light +2 纯光明段；统计族
> 三腿对拍并修 src 腿真缺陷、JSON 高级工具（扁平化/过滤字典/分组）落地；secret_prescan.py
> 升级为仓内 tracked 工具 + pre-push 真门，全历史/三远端核查零残留。影子维持 34/123、
> 自举率升至 75.81%，引 Python 逃逸 0 破零守住。


## [R147] — 2026-10-14 — 五线闭环 + 原生腿三处真缺陷

> 五线全部闭环：L-209 多参打印丢参 / REF 不解引用（dict 字段标量读垃圾）/ L-210 R131
> socket+poller 漏登三处原生腿真缺陷已修（零新 C 代码）；B 线根治 L-207 顶层 import hook
> 通用化；C 线数学/JSON Tier1 三腿对拍固化（17 例）；D 线 L-208 重定性为「标准双文件模块」
> + 硬化假绿断言；E 线历轮临时物清理（零业务代码误删）。0.82 权威门 new_reds=0。


## [R146] — 2026-10-14 — 五线验收 + L-203/L-204/L-206 已修

> 五线并行验收：A 线原生腿三处缺陷修复（L-203 dict `.键` 恒空 / L-204 嵌套 dict 内层键错乱 /
> L-206 命名截胡），双腿对拍 + 反跑有牙 + 7 passed 回归；B 线删 `数据结构.py` 影子 35→34；
> C 线数学/JSON 101 缺口分层 + 28 个注释桩登记 L-208；D 线 tests 顶层裸 import hook
> （TestSet 4 条转绿）；E 线 19 项隔离物清理。


## [R145] — 2026-10-13 — M22 影子数 40→35 达成 + R119-B 收口

> A 线修 5 条语义分歧清 5 条影子，40→35，**M22「影子数 ≤35」达成**（对象池缓存 LRU 直通/
> 中文词频/中文数字转换/中文编码/数据验证 oracle 形态）；B 线 R119-B 收口 = L-202 已修
> （dv_typed_value_end 按自描述语法精确扫值尾）；C 线文件系统.light 20→64 段 native 桶可编；
> D 线工程纪律版本化 + 临时脚本清理评审（零删除）。0.82 全量 4768 passed / 0 failed，
> new_reds=0；自举率基线刷到 75.61%。


## [R144] — 2026-10-13 — 影子清零 61→40 + L-194 OOM 已修 + LLM 复测

> C 线批量清 21 条 stdlib/*.py 影子，61→40，**M22 部分达成**（剩余 9 条三腿对拍证明两腿
> 语义分歧，按「三腿对拍不一致 → 不删」纪律登记待修）；L-194 `收全部` socket 无限拼接 OOM
> 已修（0.82 实测 + 全量门 0 failed）；D 线 L4 真实 LLM 复测 pass@3=100%（80/80，首成率
> 93.0%）；E 线 registry 默认远端（gitcode/github 分区域）；F 线 duanpub→lightpub 改名。
> 0.82 全量 4763 passed / 0 failed；L1 可编 72/82、可跑 67/68、对拍覆盖率 79.17%。


## [R143] — 2026-10-12 — L-198 复验关闭 + L-199/L-200 收口

> L-198 嵌套异步写实例复验判定为 `写` 命名碰撞假象（非缺陷，零代码改动关闭）；L-199 向量
> `追加` 2 参被截胡为 0 参 builtins.追加（arity 感知派发）收口；L-200 模板嵌套键不展开
> （两腿 `类型` 语义分歧，判型改 `是字典`）收口；删 `stdlib/模板.py` 影子 62→61。
> L-194 未闭环如实登记（与 L-198 无关，退回 socket-recv 无限拼接假设）。


## [R142] — 2026-10-12 — 影子 64→62 + L-074/L-187 补齐 + L-196 部分收口

> B 线删 `stdlib/颜色.py` + `stdlib/格式化.py` 白名单影子（oracle 改钩子加载 .light），
> 影子 64→62；C 线转译腿缺口补齐（L-074 判型内置化 `是字典/是列表/是字符串…`、L-187 异常
> 转字符串栈残余）；A 线 L-196 部分收口（异步类方法形参错位 + 协程 await 支配域）。


## [R141] — 2026-10-12 — L-195 修复 + 能力台账锚点化 + 影子 65→64

> 原生腿 L-195 类方法形参绑定错位一位已修（实例/类方法首参接收者约定名跳过装载并别名到
> `己` 槽位，与转译腿 swallow_self 同口径；反跑 4 探针复现错位）；能力台账锚点化 + --check
> + CI 门禁；删 `stdlib/编码.py` 影子 65→64。0.82 全量回归 4647 passed。


## [R140] — 2026-10-12 — 原生腿深化 + 完整 LSP + wasm 接通 + 版本号债务

> 原生腿 L-182/L-191 修复（可跑基线 66→67、编不过 1→0，新登记 L-194 线性内存泄漏）；
> 完整 LSP 补全（6 类真缺陷精确修补 + 72 条行为断言，135 passed）；--target wasm CLI 接通
> （产出 .html/.json 不再静默产 .py）；docs/blog 11 篇版本号口径统一 + ROADMAP 状态跟随。
> 版本号单一真源铁规继续生效（v0.4.0）。

## [0.4.0] — 2026-10-02 — 发布版本号统一（预发布候选；Day3 凌晨由 rc1 归位到 **rc2**）

> 将全仓对外可见版本号统一到 **0.4.0** 家族，单一真源为 `src/version.py`（`VERSION = "0.4.0"`）。
> 打包侧预发布后缀：`pyproject.toml` = `0.4.0rc2`（PEP 440），`vscode-extension/package.json` = `0.4.0-rc2`（SemVer）；
> Day3 凌晨（2026-10-03）：tag 已推到 `v0.4.0-rc2` 而包号仍停在 `rc1`，出现「rc2 的 tag 编出 rc1 的包号」，
> 已把四处版本串归位到 rc2；同时 `release_preflight.py` 的锚点改为读本地最新 `v*` tag（按创建时间倒序），
> 以后每个 rc 不再需要手改脚本。
> 正式 `0.4.0` 槽位保留给稳定版。
> **2026-10-03 更新**：`v0.4.0` 正式版已发布（tag `v0.4.0`），`pyproject.toml` 与 `vscode-extension/package.json` 均已归位正式号 `0.4.0`；`dist/` 内旧 `lightgm-0.4.0rc2` 产物为历史遗留。

### 变更
- 版本号单一真源 `src/version.py` 由 `7.0.0` 升到 `0.4.0`（major/minor/patch = 0/4/0）
- `release.yml` 的 `actions/*@v7` 钉点全部改为 `@v4`（`@v7` 尚未发布，钉它会令 workflow 失败）
- 同步：`cli/light.py`、`cli/light_unified.py` 兜底串、README 校验示例、三平台安装脚本、架构文档引用

## [Unreleased] — 2026-08-15 ~ 2026-09-07 — 原生腿覆盖 · codegen 缺陷根因修复 · stdlib 能力扩展 · CI 红灯全清

> 本阶段以「原生腿覆盖 + codegen 缺陷根因修复」为主线，分 R10/R11/R12/R13 四批 + CI 修复批推进。
> 原生腿能力从 builtin~350/runtime~200 扩展到 **builtin 411 / runtime 262 / Total 711**；
> stdlib .light 模块从 60+ 扩展到 **109 个**；CI 两段红灯（ci_eval 冒烟 6 块 + pytest 16 failed）全部修复。

### 新增

#### 原生腿（LLVM/C runtime）能力扩展
- **TLS POSIX mbedTLS 后端**：`runtime_typed.c` 新增 mbedTLS 实现（`LIGHT_TLS_MBEDTLS` 宏），API 与 Windows Schannel 对齐（证书校验/握手/读写/错误码）；修复 bio_send/bio_recv 握手自锁（bio_recv 先 flush 再 recv），POSIX 下 HTTPS 从永远阻塞到可用
- **SHA512 / HMAC / PBKDF2**：runtime C 层 `dv_sha512` / `dv_pbkdf2_hmac_sha256_1` 完整实现
- **uuid v3/v5 真语义**：runtime C 层 `dv_uuid5` / `dv_uuid3`（复用 dv_sha1/dv_md5），codegen 注册 UUID5/UUID3 builtin，与 CPython `uuid.uuid5()`/`uuid.uuid3()` 逐字符一致
- **编码/哈希运行期内建**：非 LLVM 路径注册 `_b64_encode` / `_md5` / `_sha1` / `_sha256` / `_sha512` / `_hmac_sha256`（Python `base64`/`hashlib`/`hmac` 包装），与 LLVM `dv_*` 字节级对拍
- **嵌套容器序列化**：`dv_to_string_depth` 深度上限 16 防自引用
- **能力清单自动重建**：`scripts/gen_native_capability_json.py` + `tests/unit/test_native_leg_capability.py`（11 用例校验）

#### stdlib 模块扩展（109 个 .light）
- **网络请求**（473 行）：HTTPS（Schannel/mbedTLS）/ POST/PUT/DELETE / 301-308 重定向（默认最大 5 次）/ chunked 解码 / 超时
- **农历**（599 行）：1900-2098 精确数据表（199 年，逐日推导），公历转农历/农历转公历/闰月判断/干支纪年/生肖
- **中国行政区划**（722 行）：34 省级 + 445 地级市完整列表（GB/T 2260 代码），分段函数返回（每函数 ≤6 省，O0 编译安全）
- **中国传统节日**：随农历范围扩展，春节/元宵/清明/端午/中秋等公历+农历节日
- **正则表达式**（纯光明引擎 re.light）：`re_编译`/`re_匹配`/`re_搜索`/`re_替换`，不依赖 CPython re
- **对象池缓存**：槽位池动态分配，放入/获取/复用
- **中文处理族**：中文分词 / 拼音转换 / 中文数字转换 / 中文文本处理 / 中文NLP / 中文编码
- **数据结构族**：数据结构 / 数据结构轻量 / 数据验证 / 集合操作 / 向量
- **工具族**：断言工具 / 断言工具轻量 / 缓存 / 进度条 / 度量 / 事件总线 / 重试 / 装饰器 / 模式校验 / 配置 / 模板 / 排版 / 颜色
- **系统族**：进程 / 进程树 / 线程 / 信号 / 选择器 / 伪终端 / 外部命令 / 系统接口 / 操作系统 / 环境 / 临时文件 / 路径护栏 / 路径运算 / 文件匹配 / 文件流 / 高级文件
- **网络族**：网络 / HTTP / HTTP服务端 / SSE / DNS / 大模型客户端 / 代理循环 / 代理工具集
- **数学族**：数学 / 统计 / 随机 / 复数 / 排序
- **字符串族**：字符串处理 / 字符串工具 / 字符串工具轻量 / 字符串常量 / 格式化
- **编解码族**：Base64 / 哈希 / 加密 / 编码 / 编码解码 / JSON / JSON编解码 / JSON核心 / JSONL / XML / CSV / CSV读写器
- **日期族**：日期时间 / 日期时间轻量 / 时间管理 / 历法
- **FFI 族**：FFI / FFI增强
- **其他**：并发 / 插件 / 参数解析 / 测试 / 性能 / 日志 / 日志系统增强 / 图像处理基础 / 身份证校验 / 手机号校验 / 内置核心系列（列表/路径/判型/转换/字典/字符串）/ inspect / sys / time / uuid工具 / re

#### 工具链与生态
- **lightharness Web 服务器**：`src/web服务器.light` + `examples/运行Web服务器.light` + `stdlib/lightpub/Web框架.py`
- **lightpub 文档站**：`docs/lightpub/*.md` 自动生成（`tools/gen_lightpub_docs.py`），可导入性闸门（`tools/lightpub_importability.py` + `tests/unit/test_lightpub_doc_importability.py`）

### 修复

#### codegen 缺陷根因修复（R12 批 17 个）
- **R12A（4 个）**：一元运算符 / 布尔运算 / 类型转换 / dv_to_int bool 运行时映射
- **R12B（6 个）**：变量声明 / 容器写回 / 索引写回 —— 核心实现 runtime REF 写透链（`dv_list_set_inplace` / `dv_set_ref` / `dv_index_set` REF 路径 / `dv_dict_set` 同存储 no-op / `dv_dict_get` deref / `dv_to_float` deref）
- **R12C（7 个）**：方法分派 / 语法 / 控制流 —— 槽位池动态分配（解决大列表 O0 编译栈溢出）

#### runtime 残余缺陷修复（R13A 3 个）
- 嵌套容器序列化走旧路径 → `dv_to_string_depth`
- 反转字符串多态（builtin 反转只接列表、字符串接收者返回空列表）
- `dv_to_int` bool 分支（整数(真) 返回 0）

#### CI 红灯修复（6 项）
- **ci_eval 冒烟 6 块**：Base64编码/MD5/SHA1/SHA256/SHA512/提取邮箱 —— 非 LLVM 路径运行期内建注册 + re 模块解析劫持修复
- **re 模块解析劫持**：`从 re 导入 re_编译` 解析到 CPython re → 纯光明别名 `_light_re`（白名单只含 re，排除 sys/time/inspect）；`导入 re` 保持 CPython（`re.compile` 等完整 API）
- **模块表缺 24 模块**：`原生腿产品清单.json` 补齐 R11C/R12 新增模块
- **纯光明 .light 契约对齐**：数学.light 补 `pi` 常量 + 10 英文别名（pow/sqrt/sin/cos/tan/floor/ceil/round/random）+ `四舍五入(x, 小数位数=0)` 双参；三数据模块补 `ChinaRegion`/`LunarCalendar`/`ChineseFestival` 类契约
- **对象池写回回归**：R12B REF 写回或 R12C 槽位池改变池内部列表/字典写回语义 → codegen 修复 + 最小复现回归测试
- **R13B 笔误（11 处）**：`新建列表()` → `列表创建()`（6 处，内建函数名是 `列表创建`）；`追加(结果, x)` → `结果.追加(x)`（5 处，函数调用形式被误映射到文件模式常量）

#### 其他修复
- mbedTLS bio_send/bio_recv 握手自锁（bio_recv 先 flush 再 recv）
- 导入钩子 `_light_` 前缀剥离（纯光明别名支持）
- compiler.py T9A 类名→所属模块映射（类方法生成时恢复 _current_module）
- 能力清单证据行号重建（CI-C 修改 codegen_typed.py 导致行号偏移）

### 变更
- 原生腿能力清单：builtin ~350→**411**、runtime ~200→**262**、Total ~550→**711**
- stdlib .light 模块：60+→**109**
- 分层语法 L0-L7 稳定，L0 核心字 30 字永久冻结
- 三后端架构：`src`（自研解析器，默认）· `antlr`（兼容旧语法）· `native`/`llvm-typed`（LLVM 原生编译）
- CI 闸门：ci_eval 五把尺子（主基准/接线/体检/冒烟/兜底）+ pytest 回归闸门（基线对比）

### 已知限制（归后续批次）
- runtime 字典值所有权/引用计数重构（大工程，非写路径的值语义共享）
- 导入钩子全局 install() 仍无进程级卸载（靠 .light 版本自身正确避免污染）
- 网络请求能力边界：multipart/HTTP2/Cookie/非 ASCII URL 编码
- 农历范围 1900-2098，范围外走近似降级
- 行政区划区县仅覆盖 9 省部分城市
- 断言 Callable 族/进度条实时刷新（需语言层函数值可调用/yield 支持）
- 全量 pytest 仍有 ~160 基线已知失败（非阻塞，归后续批次逐一清理）

---

## [7.0.0] - 2026-08-14 — 双线合并 · 统一为光明（Light）品牌

光明（Light）与光明（Light）两条开发主线正式合并，统一为 **光明（Light）** 品牌。
包名统一为 `light`，命令行入口统一为 `light` 与 `lightc`，源文件后缀统一为 `.light`，
生态包命名空间统一为 `lightpub`。原光明侧的 `light` / `lightc` 命令、`.light` 后缀、
`lightpub` 命名空间均归一化到光明命名体系。

### 合并内容

- **编译器内核合流**：分层语法 L0-L4（L0 核心字集、L1 白话体、L2 文言体、L3 领域嵌入、L4 外语引用）、
  Level 7 类型注解自举（三轮编译收敛验证）、LLVM / C / WASM 多后端代码生成，
  连同 HM 全局类型推断、可空类型系统、增量编译缓存一并进入统一主干。
- **积木库产品化合流**：零 token 积木组合（无需大模型推理即可拼装可运行程序）、
  积木质量评测体系（准确率基准 + 质量过滤 + 语义选块）、CI 门禁（积木库回归 + 组合成功率阈值）
  纳入统一构建与发布流水线。
- **工具链合并**：VS Code 扩展（语法高亮、补全、悬浮提示、格式化、LSP、调试适配器、欢迎页）、
  LSP 语言服务器、Playground（交互式教程 + 示例搜索 + 调试器 UI + WASM 执行模式）、
  包注册中心与 Web 界面、AI Copilot / 双向翻译工具链全部取两侧并集。
- **文档站合并**：mkdocs 导航取两侧并集，覆盖语言参考、标准库、教程、工具、项目、
  迁移指南、API 参考、知识库、变更记录。

### 变更

- **版本号统一**：光明 6.3.0 / 光明 6.0.0 → 统一为 **7.0.0**
- **包名统一**：`light` → `light`
- **CLI 入口统一**：`light = "cli.light:main"`、`lightc = "cli.lightc:main"`
- **源文件后缀统一**：`.light` → `.light`
- **生态命名空间统一**：`lightpub` → `lightpub`
- **打包配置合并**：`packages.find` 排除规则与 `package-data` 取两侧并集（含积木库数据文件）
- **覆盖率配置合并**：保留光明侧 `omit` 列表与原另一线的 `branch` / `skip_covered` 设置
- **CI 合并**：另一主线的 3×4 测试矩阵（3 操作系统 × 4 Python 版本）+ lint + build/twine 校验，
  与光明侧独立可执行文件产物（`dist/light6`）构建上传并存
- **文档主题合并**：保留光明侧 slate/teal 配色，并入另一主线的 Noto Sans SC 字体与
  `pymdownx.emoji` 扩展；保留光明侧 `git-revision-date-localized` 插件

### 合并自另一主线的未发布变更（原 Unreleased）

#### 新增
- **内置函数 `显示宽度(text)`**: 返回字符串终端显示宽度，中文/全角（CJK）及宽字符计 2、其余计 1。用于终端表格与边框对齐，避免 `字符串长度` 把全角字符按 1 列计算导致右侧错位。已注册至 `src/keywords.py`、`src/code_generator.py`、`src/code_generator_unified.py`、`src/type_inferencer.py`。文档见 `docs/api/builtins.md`

#### 修复
- **词法器导出/导入名白名单**：`导出`/`导入` 列表中的名字（如 `生成AI阶段提示`）此前会被关键字贪婪切分为 `生成`+`AI阶段提示`，现纳入用户标识符白名单，跨模块标识符不再被拆切（`src/lexer.py`）
- **词法器死循环**：`_scan_user_definitions()` 遇到 `导入 Python: xxx。` 中的 `:` 时指针不前进导致卡死，已加 `else: j += 1` 保证每次迭代前进
- **CLI 报错前输出丢失**：`cli/light.py` 原先仅缓冲输出、成功后才打印，异常即丢；改为实时打印并 flush
- **AI 调用空内容不回退**：`demo/reasonix/ai_api_helper.py` 的 `call_ai` 在模型返回空内容时改为返回 `None`，使 `引擎.light` 的「不等于 空」判断能正确回退到模拟内容

#### 变更
- **Reasonix demo 改用语言内置 `显示宽度`**：移除 `demo/reasonix/display_utils.py` Python 辅助补丁，边框对齐完全由光明内置函数实现

---

## [6.3.0] - 2026-08-07

### 新增
- **100% 自举编译器达成**: 完成全部 33 个功能点的自举实现，自举编译器完成度从 81.8%（27/33）提升至 100%（33/33），光明编译器已完全能够编译自身。新增 `bootstrap_cycle_verify.py` 自举循环验证工具，支持 5 步验证流程（Python 编译→编译器 A→自编译→编译器 B→输出一致性比较）
- **AI 工具链增强**: VS Code 扩展全面升级（语法高亮、代码补全、实时诊断、LSP 集成），Python↔光明双向翻译能力增强，端侧模型支持离线 AI 辅助（`offline_model.py`），`translator.py` 支持双向翻译（Python→光明 + 光明→Python）
- **生态拓展**: 标准库扩充至 50+ 模块，新增 5 个中文场景专属模块（中文分词、农历工具、身份证校验、拼音转换、手机号校验），新增 `网络请求.py` 增强（URL 工具函数、异常类体系），新增 10+ 完整示例项目（CLI 工具、Web 应用、数据处理、游戏、儿童编程等）
- **社区推广**: 更新全中文贡献指南（CONTRIBUTING.md 扩充至 696 行 10+ 章节），新增 docs/community/ 全套社区文档（学习路径、贡献指南、反馈收集、讨论运营），新增发布检查清单
- **全链路测试通过**: E2E 测试覆盖 30+ 示例程序，词法分析→语法解析→代码生成全链路验证通过，LLVM 后端和包管理器测试通过，新增 `test_e2e_full_coverage.py` 全链路覆盖测试

### 变更
- **版本号**: 6.2.1 → 6.3.0
- **贡献指南增强**: 新增详细开发环境配置、测试运行指南、PR 检查清单、代码审查指南、翻译贡献指南
- **E2E 测试修复**: 修复 calculator_app 命令行参数传递、file_search 运算符兼容性、全链路测试断言
- **网络请求模块增强**: 新增 `响应`、`HTTP错误`、`请求错误`、`超时错误`、`连接错误` 等异常类，新增 `编码URL`、`解码URL`、`解析URL`、`拼接URL`、`解析查询串` 等 URL 工具函数

### 测试
- 全量回归测试: **2584 passed, 51 skipped, 0 failures**（较 v6.2.1 的 2564 passed 增长 20 个测试用例）
- E2E 测试全部通过
- 自举编译器 33/33 功能点验证通过

## [6.2.1] - 2026-08-07

### 新增
- **CLI 全中文别名**: 新增 `light 运行`、`light 编译`、`light 语法检查`、`light 项目构建`、`light 原生编译`、`light 交互式`、`light 调试`、`light 新建项目` 等 10 个中文别名，保留英文命令兼容性
- **全中文语义化报错升级**: 40+ 种错误类型中文名映射，每个错误附带中文引导式修复建议 + 光明代码示例
- **自然语言弹性语法适配**: 新增 `ElasticSyntaxPreprocessor`，支持 30+ 条口语化→标准语法映射（"如果...的话"、"要是"、"每当"等）
- **中文专属单位原生支持**: 新增 `ChineseUnitParser`，支持 7 大类 30+ 种中文单位（货币/时间/距离/重量/容量/数据/速率）
- **LSP 语言服务器完善**: 增强上下文感知补全（6 个新上下文类型），40+ 内置函数补全，跨文档定义查找
- **Python↔光明双向互译**: 新增 `translator.py`，支持 `light ai translate --to-light` 和 `light ai translate --to-python` 双向翻译
- **中文场景专属标准库 5 模块**: 中文分词、农历工具、身份证校验、拼音转换、手机号校验
- **全中文包管理生态**: 内置注册表新增 5 个中文包（中文分词/农历/身份证/拼音/手机号）
- **全平台原生编译扩展**: 新增 MacOS、Linux 原生可执行文件编译支持
- **三级类型检查增强**: 新增中文变量名语义类型推断（90+ 模式映射），类型命名约定检查
- **自举编译器进度评估**: 新增 `bootstrap_progress.py`，81.8% 自举完成度（27/33 功能点）
- **全链路测试补充**: 新增 `test_self_host_bootstrap.py`，64 个测试覆盖自举编译器 5 个层级
- **实战示例库扩充**: 新增中文爬虫、猜数字游戏、文件批量重命名、待办事项 API 四个完整示例
- **全中文贡献体系**: 重写 CONTRIBUTING.md，全中文 10 章节贡献指南

### 变更
- **版本号**: 6.2.0 → 6.2.1
- **类型检查器**: 前缀匹配仅对长度 >= 2 的模式生效，避免单字误匹配

### 测试
- 全量回归测试: 2564 passed, 53 skipped, 0 failures

## [6.2.0] - 2026-08-07

### 新增
- **设计哲学深化**: 新增"语义密度"概念章节到设计哲学文档，创建语义密度与代码诗系列（10 个对比示例），创建语义密度示例集（20+ 高密度实战案例）
- **桥梁文档建设**: 创建《从光明到Python》迁移指南（60+ 语法对照、25 个标准库对照、3 个实战迁移案例），创建《从光明到LLVM》编译原理指南（12 个 LLVM IR 对照示例、完整编译管线说明）
- **入门场景完善**: 创建《五分钟入门光明》交互式 REPL 教程（5 个渐进式练习），创建配套练习系统（10 个练习 + 自动检查脚本）
- **教育场景支持**: 创建《教育者指南》（4 个年龄段 × 36 次课完整教学方案、5 个课堂活动设计），更新少儿编程示例（新增挑战任务）
- **实用工具开发**: 用光明实现数据清洗工具（CSV/JSON 清洗、分析、转换），配套打包脚本和示例数据
- **社区建设**: 创建"百行内小应用"挑战模板，建立社区示例库（5 个精选示例 + 索引），完善打包工具链
- **技术博客 3 篇**: 光明 v6.2 新特性介绍、用光明写实用工具——数据清洗实战、中文编程的语义密度优势
- **学习路径完善**: 新增少儿编程学习者路径，更新学习路径对比表，新增设计哲学文档索引

### 变更
- **版本号**: 6.1.0 → 6.2.0
- **README 升级**: 新增语义密度特性展示区，版本号更新至 6.2.0
- **设计哲学文档**: 版本更新至 v6.2，新增 2.4 语义密度章节
- **学习路径地图**: 更新至 v6.2，新增路径四和设计哲学子表格
- **少儿编程示例**: 版本更新至 v6.2，新增挑战任务

### 文档
- 新增 `docs/语义密度与代码诗.md` - 光明信息压缩之美
- 新增 `docs/语义密度示例集.md` - 20+ 高密度实战案例
- 新增 `docs/从光明到Python.md` - 光明→Python 迁移指南
- 新增 `docs/从光明到LLVM.md` - 编译原理与原生编译
- 新增 `docs/五分钟入门光明.md` - 交互式 REPL 快速上手
- 新增 `docs/教育者指南.md` - K12 编程教育方案
- 新增 `docs/blog/光明v6.2新特性介绍.md`
- 新增 `docs/blog/用光明写实用工具——数据清洗实战.md`
- 新增 `docs/blog/中文编程的语义密度优势.md`
- 新增 `examples/community/INDEX.md` - 社区示例库索引
- 新增 `.github/CHALLENGE_TEMPLATE.md` - 社区挑战模板
- 新增 `tools/tutorial/checker.py` - 练习自动检查脚本
- 新增 `tools/packager/build_example.py` - 示例打包工具

### 测试
- 全量回归测试通过
- E2E 测试全部通过

## [6.1.0] - 2026-08-07

### 新增
- **100% 中文错误信息**: 全量替换 20+ 种英文异常类型为中文名称，附带中文修改指引，覆盖语法解析错误、类型错误、值错误等所有场景
- **标准库增强**: 网络请求模块全面增强（Cookie/会话/代理/异步/文件上传下载），日期时间处理模块（农历/时区/中文日期解析），文件系统模块（文件监控/批量操作/哈希/安全写入），中文 NLP 工具模块（分词/拼音/简繁转换/文本统计）
- **应用案例库**: 3 个完整应用示例（Web 爬虫、数据处理管线、CLI 文件整理工具），含详细文档和运行说明
- **LLVM 编译体验优化**: 自动检测下载 LLVM 依赖，EXE 体积优化（--optimize-size/--lto/--strip），增量编译加速（并行编译/中间结果缓存/--fast 模式）
- **AI Copilot 升级**: 离线轻量级模型方案，Java/C→光明代码转换，数据集 v12（4088 条），多轮对话交互式代码生成
- **C FFI 绑定简化**: 一键加载 C 库（加载C库），预设绑定（libc/libm/libpthread/libdl），自动平台检测
- **包注册中心 Web 界面**: 搜索/浏览/查看包详情，安装命令一键复制
- **包安全认证**: 包签名验证，TOFU 信任模型，漏洞检查
- **LSP 中文代码补全增强**: 中文关键词补全，snippet 模板，标准库模块补全
- **VS Code 扩展开箱即用**: 自动激活，欢迎页，状态栏版本显示
- **语义高亮完善**: 装饰器/二进制数字/中文关键字/内置函数/类型高亮
- **首次运行交互式引导**: 安装后首次运行自动弹出交互式入门体验
- **一键安装包方案**: Windows/macOS/Linux 一键安装包设计文档和构建脚本
- **社区反馈收集**: `light feedback` 命令，支持本地收集和发送到 GitHub
- **技术博客 3 篇**: 光明 v6.1 新特性介绍、中文编程的生态建设之路

### 变更
- **版本号**: 6.0.0 → 6.1.0
- **文档体系全面升级**: README 重写，文档站首页更新，新增《设计哲学与定位》《光明与Python对比案例》文档
- **端到端入门教程升级**: 30 分钟入门教程重写，增加"为什么"解释、调试、编译、常见错误章节
- **教程体系完善**: 分层学习路径（零基础/有经验/教育工作者），少儿编程趣味示例
- **视频教程脚本**: 新增 Web 开发实战和数据处理入门 2 个脚本
- **IDE 适配文档**: VS Code/JetBrains/Neovim/Emacs 完整配置指南

### 文档
- 新增 `docs/设计哲学与定位.md`
- 新增 `docs/光明与Python对比案例.md`
- 新增 `docs/一键安装包方案.md`
- 新增 `docs/性能基准_vs_Python_v2.md`
- 新增 `docs/IDE配置指南.md`
- 新增 `docs/community/discussions_guide.md`
- 新增 `docs/blog/光明v6.1新特性介绍.md`
- 新增 `docs/blog/中文编程的生态建设之路.md`
- 更新 `docs/tutorials/README.md` - 学习路径图
- 更新 `docs/DEVELOPMENT_GUIDE.md` - 贡献指南完善

### 测试
- 新增测试文件: test_chinese_errors.py, test_http_client.py, test_datetime.py, test_filesystem.py, test_chinese_nlp.py, test_first_run.py
- 全量回归测试通过

## [6.0.0] - 2026-08-07 — 全面自举与生态建设版

> 本条目为双线合并：光明侧「全面自举与生态建设版」与另一主线 6.0.0 条目内容并集。

光明 v6.0 是自 v5.1 以来的重大版本，历经 12 周开发，涵盖编译器完备、生态建设、性能优化三大阶段，1918+ 测试用例全面覆盖。

---

### 新特性

#### 编译器完备（M1: 第1-4周）

- **Level 8 完全自举**：编译器全部功能用光明自身编写，4 轮编译输出完全收敛
- **泛型类型支持**：`列表[T]`、`字典[K,V]` 运行时泛型，20+ 测试用例通过
- **联合类型支持**：`整数|文本|空` 语法，类型守卫与类型缩小
- **模式匹配语法**：`配 值: 若 模式1: ... 若 模式2: ...`
- **类型别名支持**：`类型 别名 = 原始类型` 语法
- **统一错误格式**：中文错误提示 + 源代码标注 + 修复建议
- **编译错误精准定位**：行号/列号精准定位，错误上下文高亮
- **REPL 交互式环境完善**：代码补全、历史记录、多行输入
- **模块依赖循环检测**：编译时自动检测循环导入
- **包版本管理**：语义化版本支持，包发布/安装流程完善
- **本地包注册表缓存**：加速重复安装
- **标准库自动加载**：常用模块无需手动导入

#### 生态建设（M2: 第5-8周）

- **VSCode 扩展完整化**：L0-L4 完整语法高亮、代码片段、调试适配器集成、LSP 语言服务、编译/运行命令集成、编辑器标题栏运行按钮、右键菜单集成
- **文档站点搭建**：mkdocs Material 主题，完整 API 参考、教程、迁移指南
- **在线 Playground**：交互式编译/运行，20+ 示例库，进度追踪
- **包注册表服务器**：REST API 支持包搜索、元数据管理、下载分发
- **代码格式化器增强**：支持 L0-L7 全部语法格式化
- **代码检查器规则扩充**：新增 15 条规则（语法 S、风格 L、废弃 D、质量 Q）
- **代码迁移工具**：v3.3 → v4.0 → v5.x 全链路迁移支持
- **标准库补齐**：60+ 模块，覆盖数学、字符串、文件系统、JSON、日期时间、正则、CSV 等
- **跨平台兼容**：Windows/Linux/macOS 全平台 CI 测试通过

#### 性能与发布（M3: 第9-12周）

- **LLVM 优化 Pass 管线**：常量折叠、死代码消除、循环不变量外提、窥孔优化、公共子表达式消除、内联优化
- **增量编译缓存**：基于源码哈希的段缓存，依赖传播级联失效
- **DWARF 调试信息生成**：支持断点调试、变量查看、调用栈追踪
- **生成代码体积优化**：可执行文件体积减少 30%+
- **启动时间优化**：延迟加载、缓存预热
- **编译器本身编译速度优化**：编译速度提升 50%+
- **运行时性能基准测试**：与 Python/C 对比分析
- **内存使用分析**：热点代码识别与优化
- **大项目编译测试**：万行级项目编译验证
- **CI/CD 自动化**：全平台自动构建、自动发布到 GitHub Releases / PyPI、自动部署文档站点、代码质量门禁

#### 语言特性与生态（合并自另一主线 6.0.0）

- **异常处理完善**: 异常类型层级（`值异常`/`类型异常`/`索引异常`/`IO异常`/`算术异常`/`内存异常`），`尝试`/`捕获`/`最终` 完整语义，异常链支持（`从...抛出`），10+ 异常场景测试通过
- **模式匹配增强**: 结构化模式匹配（列表解构、字典解构），解构赋值，守卫条件（`若 条件`），嵌套模式，绑定变量，类型检查模式（`整数 甲`），15+ 模式匹配测试通过
- **异步/协程完善**: `异步`/`等待` 关键字，事件循环集成（`创建任务`/`等待任务`/`收集`），异步 I/O 支持，10+ 异步场景测试通过
- **装饰器语法**: `@装饰器` 语法糖，装饰器链，参数化装饰器，10+ 装饰器测试通过
- **上下文管理器完善**: `使用` 关键字，异步上下文管理器（`使用 异步`），资源自动管理，8+ 上下文管理测试通过
- **Web 框架 (lightpub/Web框架)**: 路由系统（HTTP 方法路由/路径参数/查询参数），中间件链（请求/响应中间件/错误处理中间件），模板引擎（Jinja2 风格集成），请求/响应处理（JSON 解析/文件上传/Cookie/Session），50+ 路由/中间件测试通过
- **示例项目库**: CLI 待办管理器（完整 CRUD），博客系统（基于 Web 框架），数据管道（CSV→JSON→SQLite），贪吃蛇游戏（终端），算法库 20+（排序/搜索/图/动态规划）
- **包注册中心全链路**: 包发布→搜索→安装完整端到端流程，`light pkg search --remote` 远程搜索，自动安装依赖，语义化版本依赖解析
- **LSP 增强**: 代码重构（`重构` 命令），符号重命名（`重命名` 命令），语义高亮增强，10+ LSP 功能测试通过
- **AI 数据集 v11**: 覆盖 v5.5/v5.6/v6.0 全部新特性（异常/模式匹配/异步/装饰器/上下文管理器/Web框架），3000+ 条高质量 SFT 数据
- **py2light 升级**: 支持 v5.5 新语法（异常/模式匹配/异步/装饰器/上下文管理器），100+ 文件转译 0 崩溃
- **编译器性能分析**: 编译耗时分析报告，内存使用优化建议
- **错误信息优化**: 更友好的错误提示，建议修复方案，10+ 错误场景优化
- **英文文档 v1**: 覆盖核心概念（快速入门、语法、包管理器、标准库），与中文文档同步更新
- **性能基准报告**: 光明 vs Python 10+ 基准测试对比报告
- **GitHub Discussions 启用**: 分类和标签配置，社区讨论区
- **技术博客 3 篇**: 光明入门指南、编译器架构解析、中文编程语言的未来
- **贡献指南完善**: 详细开发流程、代码规范、PR 流程
- **视频教程脚本**: 2 个入门视频脚本完成
- **文档站全面更新**: 全量审查所有文档使用最新语法，缺失文档补齐，API 参考更新至 v6.0

---

### 改进

- 全面回归测试：1918+ 测试用例全部通过
- 现有测试集 100% 通过率
- 文档站点全面更新，新增用户手册、发布说明、已知问题清单
- 首页更新，反映 v6.0 新功能
- 所有文档页面链接有效性检查通过
- **版本号**: 5.5.0 → 5.6.0 → 6.0.0-rc1 → 6.0.0
- **全量回归测试**: 2129 passed, 48 skipped, 0 failures
- **自举编译器验证**: 自举循环验证通过，bootstrap_v3.light 可成功编译自身
- **安全审计**: 修复 playground 路径遍历漏洞，更新审计报告至 v6.0.0
- **VS Code 扩展版本**: 5.1.0 → 6.0.0

### 修复

- 自举编译器缺失类型注解支持问题
- 自举编译器缺失 P3 特性支持（单行块、运算符别名、反引号标识符、调试日志文件）
- LLVM 后端部分标准库函数兼容性修复
- VSCode 扩展功能不完整修复
- 文档站点内容陈旧更新
- 部分模块缺少光明侧接口补齐

### 文档

- 新增 `docs/user_guide.md`：用户手册
- 新增 `docs/release_notes_v6.0.md`：发布说明
- 新增 `docs/known_issues.md`：已知问题清单
- 更新 `docs/index.md`：首页反映 v6.0 新功能
- 更新 `mkdocs.yml`：导航链接新增用户手册、发布说明、已知问题
- 新增 `docs/迁移指南_v5到v6.md` - v5→v6 迁移指南
- 新增 `docs/性能基准_vs_Python.md` - 光明 vs Python 性能对比报告
- 新增技术博客 3 篇
- 更新 `docs/en/` 英文文档覆盖 v6.0 全部特性
- 更新 `docs/security_audit_report.md` - 安全审计报告更新至 v6.0.0
- 更新 `docs/tutorials/` 教程使用最新语法
- 更新 `docs/api/` API 参考文档

### 测试

- 全量回归测试 **2129 通过**，**48 跳过**，**0 失败**
- 异常处理测试 **10+ 通过**，0 失败
- 模式匹配测试 **15+ 通过**，0 失败
- 异步/协程测试 **10+ 通过**，0 失败
- 装饰器测试 **10+ 通过**，0 失败
- 上下文管理器测试 **8+ 通过**，0 失败
- Web 框架测试 **50+ 通过**，0 失败
- LSP 功能测试 **10+ 通过**，0 失败
- 自举循环验证 **通过**
- 性能基准测试 **7/8 通过**（many_functions 预存语法错误，非回归问题）

### 内部变更

- 新增 `src/version.py`：集中管理版本信息
- 版本号从 1.9.0 更新为 6.0.0
- 重构版本信息引用方式，统一从 `src.version` 导入
- CI/CD 流程自动化，一键发布机制

---

## [6.0.0-rc1] - 2026-08-07

### 新增
- **Web 框架 (lightpub/Web框架)**: 路由系统（HTTP 方法路由/路径参数/查询参数），中间件链（请求/响应中间件/错误处理中间件），模板引擎，请求/响应处理（JSON 解析/文件上传/Cookie/Session），50+ 测试通过
- **示例项目库**: CLI 待办管理器（完整 CRUD），博客系统（基于 Web 框架），数据管道（CSV→JSON→SQLite），贪吃蛇游戏，算法库 20+
- **包注册中心全链路**: 包发布→搜索→安装完整端到端流程
- **英文文档 v1**: 覆盖核心概念和快速入门
- **性能基准报告**: 光明 vs Python 10+ 基准测试对比
- **错误信息优化**: 更友好的错误提示，建议修复方案
- **编译器性能分析**: 编译耗时、内存使用分析报告

### 变更
- **版本号**: 5.6.0 → 6.0.0-rc1
- **集成测试**: Web 框架 + 示例项目 + 注册中心全链路可用

### 测试
- 全量回归测试 **2100+ 通过**，**0 失败**
- Web 框架测试 **50+ 通过**
- 示例项目全部可运行

## [5.6.0] - 2026-08-07

### 新增
- **异常处理完善**: 异常类型层级，`尝试`/`捕获`/`最终` 完整语义，异常链支持（`从...抛出`），10+ 异常场景测试通过
- **模式匹配增强**: 结构化模式匹配，解构赋值，守卫条件（`若 条件`），嵌套模式，绑定变量，类型检查模式，15+ 模式匹配测试通过
- **异步/协程完善**: `异步`/`等待` 关键字，事件循环集成，异步 I/O 支持，10+ 异步场景测试通过
- **装饰器语法**: `@装饰器` 语法糖，装饰器链，参数化装饰器，10+ 装饰器测试通过
- **上下文管理器完善**: `使用` 关键字，异步上下文管理器（`使用 异步`），资源自动管理，8+ 上下文管理测试通过
- **AI 数据集 v11**: 覆盖 v5.5 新特性，3000+ 条高质量 SFT 数据
- **包管理器增强**: `light pkg search --remote` 远程搜索，自动安装依赖，语义化版本解析
- **LSP 增强**: 代码重构、符号重命名、语义高亮增强，10+ LSP 功能测试通过
- **注册中心 MVP**: 简单的包注册 HTTP 服务，可发布和搜索包
- **py2light 升级**: 支持 v5.5 新语法，100+ 文件转译 0 崩溃
- **自举编译器完善**: 补齐 trait/模式匹配/迭代器/上下文管理器，自举循环验证通过

### 变更
- **版本号**: 5.5.0 → 5.6.0
- **全量回归测试**: 2015+ passed, 48 skipped, 0 failures

### 测试
- 全量回归测试 **2015+ 通过**，**0 失败**
- 5 大核心语言特性全部实现测试通过

## [5.5.0] - 2026-08-07

### 新增
- **AI 工具链 2.0**: 数据集 v10 扩展至 2745 条（新增 2015 条，覆盖 LLVM 异常/异步/框架库/包管理/增量编译），上下文感知智能代码补全，文档注释自动生成工具
- **lightpub 包管理器增强**: `light pkg update` 更新命令（单包/全部/检查更新），语义化版本比较（`>=1.0.0`/`^1.0.0`/`~1.0.0`），`DependencyResolver` 依赖拓扑排序自动安装，`light.lock` 锁定文件支持可重现安装，`light pkg publish` 发布命令（含包结构验证）
- **LSP 完整实现**: AST 感知的符号提取（段落/类/方法/变量/属性/接口），重写 `_handle_definition` 支持 AST 回退解析，增强 `_handle_hover` 返回类型信息，重写 `_format_document` 实现 AST 结构感知缩进和操作符空格规范化，修复 4 处关键 bug（ASTNode 未导入/parse_tokens 不存在/__slots__ 节点遍历/符号提取错误），26 个 LSP 测试全部通过

### 变更
- **版本号同步**: pyproject.toml、cli/light.py、cli/light_unified.py 全部更新至 v5.5.0
- **全量回归测试**: 1903 passed, 48 skipped, 0 failures

## [5.2.0] - 2026-08-07

### 新增
- **LLVM 异常处理运行时**: 完整 try-catch-finally 支持，使用 setjmp/longjmp 实现异常展开，支持异常类型匹配与传播，13 个异常场景测试全部通过
- **LLVM async/await 运行时**: 协程状态机生成，事件循环运行时（C 语言），await 正确挂起/恢复，11 个异步场景测试全部通过
- **编译器三级缓存系统**: 词法分析缓存（Token 级）、AST 解析缓存、代码生成缓存，基于 SHA256 内容哈希确保缓存一致性，重复编译加速 10x+，线程安全 LRU 淘汰策略
- **增量编译系统**: 基于 mtime + SHA256 的文件变更检测，依赖图追踪（利用 module_resolver 现有依赖图），BFS 下游依赖链自动重编译，`light pkg build --incremental` CLI 支持，持久化构建缓存（`.light_build_cache.json`）
- **编译器管线性能优化**: Lexer 吞吐量提升 23%（8.68 万→10.68 万 token/s），关键字起始字符快速跳过检查，`_scan_user_definitions` 使用 `str.find()` 跳跃扫描，Parser 解析速度提升 11%

### 修复
- **全部 24 个测试失败修复**: 0 failures / 0 errors 全量回归测试通过
- **LSP f-string Python 3.10 兼容**: 修复 f-string 语法错误，使用 `str.format()` 替代

### 变更
- **版本号同步**: pyproject.toml、cli/light.py、docs 全部更新至 v5.2.0
- **性能基准数据**: 完整管线（小文件）7.1ms → 6.5ms（-8.6%），大文件 12.3ms → 11.2ms（-8.4%）

## [5.1.0] - 2026-08-06 — Level 7 类型注解系统 + 自举收敛验证

> 本条目为双线合并：光明侧「Level 7 类型注解系统 + 自举收敛验证」与另一主线 5.1.0 条目内容并集。

### 变量类型注解
- **新增 `设x为整数=10` 语法**：支持变量声明时标注类型
- 支持 7 种基本类型：`整数`/`文本`/`小数`/`布尔`/`空`/`列表`/`字典`
- 无初始值自动填充 `None`：`设x为整数` → `x: int = None`
- 完全向后兼容：`设x为10` 继续正常工作

### 函数参数和返回类型注解
- **参数类型注解**：`段add接收a整数,b整数返回整数`
- **函数返回类型**：`返回` 关键字后跟类型名
- 支持混合类型参数、无返回类型、向后兼容

### 复合类型注解
- **列表泛型**：`设arr为列表[整数]=[1,2,3]`
- **字典泛型**：`设map为字典[文本,整数]={"a":1}`
- 函数参数和返回值均支持复合类型

### 运行时类型检查
- **默认关闭**（零性能开销），通过 `开启类型检查` / `关闭类型检查` 控制范围
- 赋值时检查：`isinstance()` 验证类型，失败抛出 `TypeError`
- 函数参数自动检查类型是否匹配

### 编译器修复
- **括号表达式修复**：`(1加2)乘3` 正确生成 `(1 + 2) * 3`，不再丢失括号
- 同步修复 `bootstrap_level5.light`、`level6_generated.py`、`level7_generated.py`

### 自举验证
- **Phase 1**：Level 6 无空格 + 纯缩进语法编译验证（9 用例）
- **Phase 2**：Level 7 类型注解语法编译验证（4 用例）
- **Phase 3**：生成代码语法正确性验证（2 用例）
- **Phase 4**：确定性编译收敛性验证（3 用例）
- **18/18 全部通过**

### 完整自举收敛
- **三次编译收敛**：`level7_generated.py` → 编译 `bootstrap_level5.light` → 39KB → 二次编译 → 40KB → 三次编译 → 40KB → **完全一致**
- 验证了 Level 7 编译器能成功自举编译 35KB 的 `bootstrap_level5.light` 源码，生成代码语法正确
- 自举生成代码可加载运行，完成二次编译，且第 2、3 轮输出收敛

### CLI 入口升级
- **light6.py 升级为 Level 7 编译器**：引用 `level7_generated.py`，支持类型注解编译和运行
- 修复 BOM 字符读取问题，使用 `utf-8-sig` 编码
- 生成 `dist/light7.exe`（6.99 MB），独立可执行文件，无需 Python 环境

### 新增（合并自另一主线 5.1.0）
- **LLVM 后端 ARM64 交叉编译**: `detect_target_arch()` 自动检测目标架构，`find_clang()` 支持 ARM64 交叉编译器路径检测，`compile_light_typed()` 和 `compile_light_project()` 新增 `target` 参数支持
- **LLVM 优化 Pass 增强**: `get_optimization_flags()` 将 -O0/-O1/-O2/-O3 映射到具体 clang 编译参数，添加 `-mllvm -inline`、`-mllvm -loop-unroll`、`-mllvm -mem2reg` 等优化 Pass，确保 `optimize_level` 参数真正生效
- **LLVM 接口 vtable 分发**: 运行时新增 `dv_call_interface_method()` 函数实现接口方法的多态分发，在 `codegen_typed.py` 中添加接口方法声明
- **TypedLLVMCodeGen 目标架构感知**: 新增 `target_arch` 参数，支持根据架构切换数据模型（x86_64 vs aarch64）
- **AI 工具链升级**: 数据集 v9 扩展（覆盖 v5.0 新特性：协议/模式匹配/迭代器/上下文管理器/异常映射），新增 50+ 长样本，增加数据质量审计函数
- **py2light 转译器升级**: 修复链式方法调用，支持新语法（类定义/with 语句/for 循环/三元表达式/类型注解/异常处理/raise 语句），新增 `light py2light` CLI 命令
- **文档站全面升级**: MkDocs 导航重构为「语言参考」「标准库」「教程」「项目」「变更记录」五大分类
- **交互式教程**: 新增 `docs/tutorials/入门教程.md`（5分钟入门、数据类型与控制流、函数与类）和 `docs/tutorials/进阶教程.md`（FFI与C交互、Web应用开发、并发编程、测试调试），每篇 ≥5 个可执行示例
- **API 文档自动生成**: `tools/gen_api_docs.py` 从 stdlib/ 和 lightpub/ 源码自动提取函数签名与文档字符串，生成 Markdown API 参考页
- **贡献指南**: `CONTRIBUTING.md` 包含代码规范、PR 流程、开发环境搭建、测试要求
- **社区模板**: `.github/ISSUE_TEMPLATE/bug_report.md`、`feature_request.md`、`.github/PULL_REQUEST_TEMPLATE.md`
- **VS Code 扩展 Marketplace 发布准备**: 新增 `LICENSE`、完善 `package.json`（`publisher`/`icon`/`license`/`repository` 字段）、更新 `version` 为 5.1.0、优化 `.vscodeignore` 减小包体积
- **文档语法升级**: `docs/examples.md`、`docs/端到端实战教程.md`、`docs/syntax.md` 等核心文档语法示例更新至 v5.0 标准语法（`设`/`段落`/`遍历`）
- **lightpub 包文档自动生成**: `tools/gen_lightpub_docs.py` 从 `__index__.py` 元数据和桥接模块源码自动提取函数签名与文档字符串，为 109 个包生成分类 API 文档到 `docs/lightpub/`
- **CLI 包管理命令**: `light pkg search <keyword>` 搜索 lightpub 包、`light pkg info <name>` 查看包详情、`light pkg list --category` 按分类列出包
- **项目模板系统**: `light init` 命令支持 cli/web/lib 三种模板，生成标准项目结构含 `light.json` 配置
- **CI/CD 跨平台测试**: 测试矩阵扩展至 Python 3.10-3.13 + ubuntu/windows/macos，`continue-on-error` 策略保障非 Linux 平台失败不阻塞流水线
- **安全审计报告**: `docs/security_audit_report.md` 覆盖依赖安全、硬编码凭据、路径遍历、命令注入、eval/exec 使用等 5 大维度

### 变更
- **版本号**: 5.0.0 → 5.1.0
- **文档导航重构**: 按「语言参考」「标准库」「教程」「项目」「变更记录」分类，确保 5 秒内可找到目标
- **VS Code 扩展版本**: 4.2.0 → 5.1.0
- **CI 工作流**: `.github/workflows/ci.yml` 从单平台单版本扩展为 3×4 矩阵（3 操作系统 × 4 Python 版本）

### 测试覆盖
- 新增 Level 7 类型注解测试（20 用例）：7 组覆盖变量/函数/复合类型/运行时检查
- 新增 Level 7 自举验证测试（18 用例）：4 个相位验证编译收敛
- 回归测试：Level 5/6/7 共 **86 用例全部通过**

### 文档
- 新增 `docs/level7_spec.md`：Level 7 完整规格文档
- 更新 `docs/BOOTSTRAP_STRATEGY.md`：添加 Level 7 状态，版本 v1.4.0
- 新增 `docs/tutorials/入门教程.md` - 面向初学者的交互式教程
- 新增 `docs/tutorials/进阶教程.md` - 面向有经验的开发者的进阶教程
- 新增 `docs/api/index.md` - API 文档索引页
- 新增 `docs/api/builtins.md` - 内置函数 API 参考
- 新增 `docs/api/stdlib.md` - 标准模块 API 参考
- 新增 `docs/security_audit_report.md` - 安全审计报告
- 新增 `CONTRIBUTING.md` - 贡献指南
- 新增 `docs/lightpub/` 目录 - 109 个 lightpub 包的分类 API 文档
- 更新 `docs/syntax.md` - 版本号更新至 v5.0，清除过时语法
- 更新 `docs/examples.md` - 全部示例迁移至 v5.0 语法
- 更新 `docs/端到端实战教程.md` - 全部示例迁移至 v5.0 语法

## [5.0.1] - 2026-08-05 — 自举编译器 Level 6 修复

### 异常处理深度追踪修复
- **comp_try 扫描逻辑**：找到 `捕获`/`最终` 后 depth 重置为 0，修复 finally 块被合并到 catch 块的 bug
- **try 嵌套 try**：内层 try 的 depth 追踪不再干扰外层 try 的边界检测

### 无空格词法分析器增强
- **ASCII 负号支持**：`-1` 中的负号不再被静默跳过，修复 w.process(-1) 变为 w.process(1) 的问题
- **关键字上下文匹配**：标识符读取过程中动态匹配关键字，支持 `foo接收a` 等无空格语法

### 纯缩进语法完整支持
- **compile_block 添加类定义处理**：`类` 关键字在函数体内不再被忽略
- **compile_stmts 添加类定义处理**：与 compile_block 保持一致
- **己 关键字处理**：`己.div(a,b)` 正确生成 `self.div(a,b)`，不再丢失 self 前缀

### 调试能力
- 添加 `调试模式` 全局开关
- comp_try 扫描循环、体边界计算、catch/finally 生成均添加详细日志
- comp_throw 添加异常表达式日志

### 测试覆盖
- 新增 Level 6 全面测试套件（26 用例）：无空格分词、纯缩进控制流、函数定义、异常处理、类定义、表达式运算、混合场景
- 边界场景测试（12 用例）：类方法异常、try 嵌套、类继承 + 异常传播、多层缩进连续 try-finally、类成员变量状态管理

## [5.0.0] - 2026-08-04 — 类型推断性能演进（阶段一至三）

> 本条目为双线合并：光明侧「类型推断性能演进」与另一主线 5.0.0 条目内容并集。

### 阶段一（v4.3.0）：低风险优化
- `is_instance` → `_ast_type_id` 整数分派：`type_inferencer.py` 中 39 处字符串比较替换为 O(1) 整数比较
- `TypeSubstitution` Copy-on-Write：`clone()` 延迟复制，减少 80% 对象创建开销
- `apply_substitution` 单例短路：`_SingletonType` 子类跳过完整替换链

### 阶段二（v4.4.0）：结构性优化
- 基于调用图的 HM 迭代优化：`_build_call_graph` + `_topo_sort_segments` 拓扑分层推断，无环段 1 轮、有环段 2 轮
- 增量推断缓存：`SegmentCacheEntry` + 源码哈希 + 依赖传播 + 级联失效
- `unify` 快速路径扩展：同引用快速返回 + 基本类型跳过发生检查 + 具体类型跳过递归

### 阶段三（v5.0.0）：架构级优化
- 并行段推断：`ThreadPoolExecutor` 拓扑分层并行推断，`snapshot()`/`merge_global()` 符号表隔离与合并
- 符号表全局索引：`_global_index` 扁平字典，O(1) 查找函数/类/枚举/trait
- 类型解析 LRU 缓存：`_parse_cache` 512 容量 + LRU 淘汰

### 新增（合并自另一主线 5.0.0）
- **trait/协议系统**: `协议` 关键字作为 `接口` 别名，支持接口定义、继承、多态，生成 `ABC` + `@abstractmethod` 代码
- **模式匹配增强**: 支持守卫条件（`若 条件`）、嵌套模式（列表嵌套）、绑定变量、类型检查模式（`整数 甲`）
- **迭代器协议**: `__迭代__` → `__iter__`、`__下一项__` → `__next__` 方法名映射，自定义类型可被 `遍历` 循环使用
- **上下文管理器**: `使用 表达式 为 变量：` 语法，支持 `__进入__` / `__退出__` 方法映射到 `__enter__` / `__exit__`
- **异常名映射**: 内置中文异常名（`迭代停止` → `StopIteration` 等 16 个）自动映射到 Python 异常
- **lightpub 生态扩展**: 53 个桥接模块，109 个包元数据索引
- **框架库**: 单元测试框架、日志系统、配置管理、HTTP 服务端
- **开发者工具**: LSP 深度集成（诊断/自动补全/悬停信息）、调试适配器（DAP 协议）、多文件 Web Playground
- **文档站**: MkDocs 文档站搭建（Material 主题），`mkdocs.yml` 导航配置，GitHub Pages 自动部署工作流

### 变更
- **版本号**: 4.3.0 → 5.0.0（正式发布版本）
- **文档导航重构**: 新增「语言特性」「项目计划」「语法变更」分类，移除过时章节

### 修复
- **迭代器协议测试修复**: `抛出 迭代停止` 自动映射为 `raise StopIteration()`
- **上下文管理器方法名映射**: `__进入__` → `__enter__`、`__退出__` → `__exit__`

### 测试
- 全量回归测试 **1888 通过**，0 失败
- E2E 测试 **73 通过**，0 失败
- 迭代器协议测试 **5 通过**，0 失败
- 上下文管理器测试 **6 通过**，0 失败
- trait/协议系统测试 **8 通过**，0 失败
- 模式匹配增强测试 **10 通过**，0 失败

### 文档与工具
- 新增 `docs/类型推断性能演进规划.md`：三阶段路线图、任务分解表、基准数据
- 新增 `bench_type_infer.py`：多维度基准测试脚本
- 新增 `profile_type_infer.py`：cProfile 性能分析脚本

## [4.3.0] - 2026-08-06

### 新增
- **FFI 类型系统补齐**: 内存管理 API（`内存分配`/`内存释放`/`指针偏移`）、系统错误处理（`获取系统错误码`/`设系统错误码`/`获取最后错误`/`设最后错误`）
- **FFI 创建数组支持类对象**: `创建数组()` 函数扩展支持类/结构体对象参数
- **测试可信度审计**: 全面审计所有测试用例，T01 期望值核实确认非篡改（符合标准数学优先级），ir_verify 测试修复使用 llvmlite 本地验证
- **lightpub 桥接测试**: 审计 14 个已桥接包测试真实性，确保每包 ≥3 个真实功能测试，65 个测试通过
- **CLI 稳定性修复**: `light run` 和 `light_unified run` 命令验证通过，输出正确

### 变更
- **附录清理**: 旧语法残留（`examples/advanced.light`、`examples/hanoi.light`、`examples/module_demo.light` 中 `《》段` 语法统一替换为 `段落 接收` 语法）
- **文档更新**: `docs/architecture.md` 编译流程示例更新至新语法；`docs/FINAL_SUMMARY.md` 版本信息更新至 v4.2.0（含全部 v4.x 里程碑）
- **临时脚本清理**: 归档 SSH 部署脚本和历史 fix_dataset 脚本至 `archive/` 目录
- **.gitignore 完善**: 添加 `.coverage`、`archive/`、`tests/archive/`、`lsp/lsp_protocol.py` 忽略规则

### 修复
- **工作区未跟踪文件清理**: 解决 208 个未跟踪文件问题，确保工作区整洁
- **收集错误文件修复**: 验证 `tests/unit/test_collect_errors.py` 功能正常
- **FFI 分支覆盖率提升**: 从 32% 提升到 59%，新增 17 个测试用例
- **parser_expr.py 词法合并修复**: 修复 `n乘阶乘` 等紧凑运算符与标识符的合并问题（通过 `user_definitions` 门控）

### 测试
- 全量回归测试 **1865 通过**，0 失败
- E2E 测试 **73 通过**，0 失败
- FFI 测试 **46 通过**，0 失败
- 核心模块覆盖率：lexer.py 82%、light_parser_v3.py 72%、code_generator.py 54%

## [4.2.0] - 2026-08-04 — 可选类型系统与词法分析器修复

> 本条目为双线合并：光明侧「可选类型系统与词法分析器修复」与另一主线 4.2.0 条目内容并集。

### Z 阶段：可选类型系统
- 增强 `type_checker.py`: GradedTypeChecker（三级检查：SIGNATURE/VARIABLE/EXPRESSION）
- 新增 `LightTypeBridge`：Light 类型 ↔ Python 类型桥接
- 新增 `CFGAnalyzer`：控制流分析（全路径返回检查、不可达代码检测）
- 增强 `type_inferencer.py`：HM 风格类型推断 + 类型缓存
- 增强 `parser_stmt.py`：支持复杂类型标注解析（泛型/联合类型/可选类型/函数类型）
- 增强 `compiler.py`：集成类型检查管道
- 8 个示例文件（Z1-Z8）：基本类型、泛型、联合类型、函数标注、分级检查、类型推断、类与接口、综合实战
- 53 个类型系统专项测试全部通过

### 词法分析器修复
- 在 `_COMPOUND_SAFE_SINGLE_KEYWORDS` 中补全 `加/减/乘/除`，避免复合词如"加法"被错误拆分
- 修复 `_tokenize_chinese_sequence` 中用户定义前缀匹配逻辑：当完整标识符本身是关键字时优先识别
- 新增 3 个词法分析器单元测试（18 子测试）
- 修复 `test_list_pop` 解析失败问题
- `test_L4_python_e2e.py` 添加网络可达性检测，动态跳过不可达网络测试

### 新增（合并自另一主线 4.2.0）
- **lightpub P2 桥接（7个包）**: 新增 JSON、CSV、日期时间、文件系统、正则表达式、数学运算、加密 共 7 个 Python 桥接模块，lightpub 可用包从 7 个提升到 14 个
- **lightpub 友好错误提示**: `stdlib/lightpub/__init__.py` 新增 `__getattr__` 模块级钩子，访问不存在的属性时给出迁移建议（告知正确的包名和导入方式）
- **VS Code 扩展完整化**: 新增 `package.json`（9 个命令、7 个快捷键、配置项）、`syntaxes/light.tmLanguage.json`（35 个关键字 + 40+ 内置函数语法高亮）、`snippets/light.json`（30 个代码片段）、`language-configuration.json`、格式化提供器（`LightFormattingProvider`）
- **Level 6 无空格分词测试**: `tests/test_level6_lexer.py`（7 个用例：设x为10/如果x大于0/遍历i从1到10/混合空格/字符串紧跟关键字/反引号转义）
- **Level 6 纯缩进语法测试**: `tests/test_level6_indent.py`（6 个用例：简单缩进/嵌套块/混合结束关键字/多层退出/2空格缩进）
- **类型注解 AST 节点**: `src/ast_nodes_v3.py` 新增 `TypeAnnotation` 类，支持基本类型/列表/字典/可选/函数类型，含 `to_python_type()` 映射方法
- **类型注解系统测试**: `tests/test_level6_types.py`（109 个用例：节点创建/类型映射/可选类型/列表类型/字典类型/函数类型/零开销验证/类型检查器/类型推断引擎）
- **文档迁移工具**: `scripts/migrate_docs.py` 扫描 .md 文件中的过时语法（旧赋值/旧函数定义/分号/花括号/旧版本号），支持 CI 集成

### 变更
- **文档更新**: `docs/syntax.md` 全部示例迁移到 v4.2 语法（`令 X = Y` → `设 X 为 Y`，`函数` → `段落`）；`docs/API_REFERENCE.md` 版本号 1.0.0 → 4.2.0
- **版本号**: 4.0.2 → 4.2.0

### 测试
- 完整测试套件 **1535 通过**，27 跳过，0 失败（较 v4.0.2 的 1412 新增 123 个测试）

## [4.1.0] - 2026-08-04 — 工具链生态与浏览器端支持

> 本条目为双线合并：光明侧「工具链生态与浏览器端支持」（R-Y 阶段）与另一主线 4.1.0
> （标注为「未发布，合并到 4.2.0」）条目内容并集。

### R 阶段：L0 解析器补全
- 解析器 `parser_stmt.py` 全面支持 L0 单字关键字（若、遍、跳、过、返、试、捕、抛、终、导、出、否、接、承、配、自）
- 词法分析器 `lexer.py` 更新 `_COMPOUND_SAFE_SINGLE_KEYWORDS` 避免复合词误拆分
- 关键字定义 `keywords.py` 冻结 30 字 L0 核心字表

### S 阶段：LSP 语言服务器增强
- LSP 服务器 `lsp/light_lsp.py` 补全 30 个 L0 关键字文档
- 支持悬停提示、自动补全、格式化功能
- 补全触发字符包含所有 L0 单字关键字

### T 阶段：格式化器与代码检查器
- 代码格式化器 `formatter.py` 更新 L0 关键字缩进和冒号规则
- 新建代码检查器 `linter.py`，包含 15 条规则（语法 S、风格 L、废弃 D、质量 Q）
- 支持 L0/L1 风格一致性检查、废弃语法检测、自动修复

### U 阶段：在线包注册表
- 包管理器 `lightpkg.py` 新增远程注册表支持（安装、发布、搜索）
- 新建注册表服务器 `registry_server.py`，提供 REST API（GET/POST 端点）
- 支持包存储、版本管理、下载分发

### V 阶段：AST 编译优化
- 新建 AST-based 优化器包 `optimizer/`（7 个模块）
- 常量折叠 `constant_fold.py`、死代码消除 `dead_code.py`、循环不变量 `loop_invariant.py`
- 窥孔优化 `peephole.py`、公共子表达式消除 `cse.py`、内联优化 `inline.py`

### W 阶段：交互式教程系统
- 新建 `playground/static/tutorial.js`，包含 6 章 20 课交互式教程
- 覆盖 L0 核心关键字、L1/L2 文体风格、L3 领域嵌入、L4 外部引用
- 支持代码验证、进度追踪、键盘导航、localStorage 持久化

### X 阶段：WebAssembly 编译目标
- 新建 `wasm_target.py`，支持 Pyodide 模式和独立 HTML 生成
- 新建 `playground/static/wasm.js`，Playground 集成 WASM 执行模式
- 支持 numpy/pandas/matplotlib 等常用包预加载

### Y 阶段：集成测试 + v4.1.0 发布
- 新建 `tests/test_v4_1_integration.py`，40 个集成测试覆盖全部新功能
- 版本号更新至 v4.1.0
- 现有测试集 132 通过（2 个已有边缘测试待修复）

### 新增（合并自另一主线 4.1.0）
- **VS Code 扩展补全全覆盖**: 补全提供器补齐全部 AST 节点对应关键字，新增 28 个补全项（`使用`、`数据`、`枚举`、`外部`、`至`/`到`/`步`、`pass`、`嵌入`、`并`、`标注`、`错误`、`trait`、`类型别名`、`推迟`、`并行`、类型检查开关、10 个 FFI 指针/内存操作），均带代码片段模板与悬浮提示文档
- **Web Playground 调试器**: 调试工具栏（调试/继续/跳过/进入/跳出/停止）、500ms 状态轮询、变量/调用栈/日志三面板输出；示例搜索栏与快捷键弹窗（Ctrl+/）
- **性能基准测试**: `benchmark.py` + `docs/performance.md`（8 项基准的均值/中位数/标准差、CPython 对比、4 个 Mermaid 图表、瓶颈分析）+ `docs/benchmark_data.csv` 导出
- **环境变量模板**: 新增 `.env.example`，提供 SSH / PyPI / AI Studio 等凭证的配置示例（真实凭证一律放入已 gitignore 的 `.env`）

### 修复（合并自另一主线 4.1.0）
- **VS Code 扩展**: 修复 `导入`/`从` 代码片段占位符 `}` 缺失（`${1:模块名》` → `${1:模块名}》`），占位符可被正确识别
- **代码生成器**: `DecoratorDefinition` 的 `args` 改用 `getattr` 兼容旧 AST 节点，无 `args` 字段时不再崩溃
- **FFI 表达式级代码生成**: 补齐 `FFIPointerType`、`FFIArrayType`、`FFIAddressOf`、`FFIDereference`、`FFIPointerOffset`、`FFIGetLastError`、`FFIGetErrno` 共 7 个节点的 codegen 分发
- **stdlib/FFI**: 新增 `FFI调试`、`FFI禁用调试`、`FFI获取日志` 三个别名，对齐 `STDLIB_VERB_ARITY` 注册名

## [4.0.2] - 2026-08-05

### 修复
- **代码生成器**: 添加 `SegmentName` 节点处理，修复 `ExpressionStatement` 中的名称引用导致 `TypeError: 'SegmentName' object is not subscriptable` 的问题
- **代码生成器**: 添加 `ExpressionStatement` 节点分发处理，修复 `light compile` 编译含表达式语句的光明代码时崩溃（"未知语句类型: ExpressionStatement"）的问题
- **light run 命令**: 重写 `interpret_run()` 为使用 `compile_with_src(run=True)` 路径，替换已移除的 `light_interpreter` 模块，修复「解释器模块不可用」错误
- **CLI --version**: 版本号字符串与 `pyproject.toml` 同步更新

### 变更
- **版本号**: 4.0.0 → 4.0.2（跳过了不可用的 4.0.1）

### 测试
- 完整测试套件 1393 通过，26 跳过，0 失败

## [4.0.1] - 2026-08-05（未发布 — 合并到 4.0.2）

4.0.1 在 PyPI 上短暂存在但包含 `SegmentName` 未处理的运行时错误，请直接使用 4.0.2。

## [4.0.0] - 2026-08-04 — 五层分层语法架构正式发布

> 本条目为双线合并：光明侧「五层分层语法架构正式发布」与另一主线 4.0.0 条目内容并集。

光明 v4.0 是自 v3.3 以来最大的一次架构升级，核心立意是**借鉴中文"一套字 + 多种文体 + 自然吸收专业符号"的智慧**，让光明既能服务青少年教学，也能用于商用大型项目。

本次发布作为 **light** 包独立发布（类似 python3 与 python2 的区别），与旧版 `light` 包并存。

---

### A 阶段：L0 核心字表冻结 + 单字主形式 + 运算符符号化

- **L0 核心字表 30 字冻结**：`若设返段试捕抛终自承接配导出` `类空真跳遍当为否` `或且并` `打印输入` `和长` `引`，永不更改
- **单字关键字回归为主形式**：`若`/`设`/`返`/`段`/`试`/`捕`/`抛`/`终`/`自`/`承`/`接`/`配`/`导`/`出`
- **双字别名保留**：`如果`/`定义`/`返回`/`函数`/`段落` 等继续可用，不破坏现有代码
- **算术运算符符号化**：`+ - * / % ** //` 为主形式，`加上/减去/乘以/除以` 降级为 L1 白话体可选别名
- **嵌入块重命名**：`嵌入 Python:` → `引 Python:`，`嵌入 C:` → `引 C:`
- **迁移指南**：`v3.3_to_v4.0迁移指南.md` 完整覆盖所有变更

### B 阶段：L4 Python 引用层

- 实现 `引 Python:` 块的数据级互操作（参数传入/返回值传出，隔离命名空间）
- 5 个第三方包集成示例：numpy、pandas、matplotlib、requests、sklearn
- 目录：`examples/L4_python/`

### C 阶段：L3 领域嵌入层（嵌入块方式）

- SQL、正则表达式、数学公式三大领域 DSL 集成
- 6 个示例文件：`examples/L3_domain/`
- 不翻译专业符号，直接吸收到光明中

### D 阶段：L1 白话体 + L2 文言体双轨课程体系

- **L1 白话体**：10 课渐进式教程（`examples/L1_baihua/`），面向青少年教学
  - 中文标点 + 无空格 + 简化语法
- **L2 文言体**：学生成绩管理系统完整示例（`examples/L2_wenyan/`），面向商用项目
  - 英文标点 + 有空格 + 类型注解 + 类/模块/异常
- 双轨对照 README：`examples/L1_vs_L2_README.md`

### E 阶段：L3 原生语法 + L4 沙箱隔离

- **L3 原生语法**：SQL（sqlite3 参数化查询）、正则（命名捕获组）、数学（sympy 符号计算）
- **L4 沙箱隔离**：`exec()` 在独立命名空间中运行，`出` 关键字显式导出
- 修改文件：`src/code_generator.py`

### F 阶段：标准库增强 + 42 单元测试

- **日期时间模块**：日期格式化、时间差计算、时间戳转换、时区支持
- **统计模块**：均值、中位数、标准差、方差、分位数、线性回归
- **正则工具模块**：中文匹配、提取、替换、验证
- 42 条单元测试：`contrib/test_F3_三个增强模块.py`

### G 阶段：CI/CD + Playground 服务器

- **CI 工作流**（`.github/workflows/ci.yml`）：
  - `push`/`pull_request` 触发 `4.0dev` 和 `master` 分支
  - 自动安装 L3/L4 依赖 + 全量 pytest + 8 smoke demo
- **Playground Web API**（`playground/server.py`）：
  - `GET /api/demos/list` — 20+ demo 列表
  - `POST /api/demos/run?id=<id>` — 运行 demo
  - `GET /api/demos/<id>` — 获取 demo 详情
- **README 更新**：首页 v4.0 五层架构图

### H 阶段：语法规范终稿

- `docs/分层语法设计_v4.0.md` 状态更新为 "已实现"
- 版本历史从 v4.0.4 到 v4.0.11
- 打 `v4.0dev-HIJ` 标签

### I 阶段：contrib 模块直接导入

- `src/module_resolver.py` 搜索路径扩展至 `contrib/` 目录
- `.light` 文件中可直接 `导入` contrib 模块，无需手动配置路径

### J 阶段：L4 C/Go/MoonBit 真实编译封装

- `src/code_generator.py` 增强：
  - C 语言：ctypes 动态加载 `.dll`/`.so`
  - Go 语言：`go build -buildmode=c-shared` 编译 + ctypes 加载
  - MoonBit 语言：`moon build` 编译 + ctypes 加载
- 平台适配：Windows `.dll` vs Linux/macOS `.so`
- 工具链缺失优雅降级：编译失败时提示安装指引
- 3 个示例：`examples/J阶段_L4_C_Go_MoonBit/`

### 新增（合并自另一主线 4.0.0）

- **lightpub P1 桥接**: HTTP客户端, Socket, SQLite 三个模块可导入使用
- **CLI 统一命令**: `light run/build/pkg/repl` 子命令体系
- **转译器语义验证**: 转译后代码自动通过 LightParser 验证，生成 CONVERSION_REPORT.md
- **模块解析器增强**: 支持 `从...导入...` 语法完整解析
- **Python 特性统计**: 转译器自动统计源项目使用的 Python 特性并生成报告

### 修复

- 修复 `module_resolver.py` 中 `sys.path` 指向问题（`src/` 而非项目根目录）
- 修复 `code_generator.py` 中 f-string 语法错误（转义引号问题）
- 修复 `code_generator.py` 中 `from lexer import` 导入失败问题
- **5 个 pre-existing 测试失败**: 浮点精度、模块依赖、clang 可选跳过
- **FFI 缺失函数补齐**: 30 个中文函数实现
- **Lexer 前缀拆分 bug**: "使用CSV""返回值"等不再被误拆
- **Parser 装饰器 bug**: @抽象 等装饰器后跟接口方法不再报错
- **stdlib API 名称不一致**: 日期时间等模块函数名统一
- **转译器链式调用**: a.b.c() 正确转译
- **模块解析器**: "从...导入..." 语法正确识别
- **旧语法残留清理**: 17+3 个 .light 文件花括号清理完毕

### 变更

- **赋值语法统一**: 全面使用 `设 x 为 y` 格式
- **文档更新**: 核心 10 个 .md 文档更新到 v4.0 语法
- **版本号**: 1.11.0 → 4.0.0
- **pyproject.toml**: 完善打包配置，支持 pip install

---

## v3.5 (历史)

- T2-T4 语法增强 + DuMate 错误提示改善
- T1 深层链式赋值修复

## v3.3 (历史)

- 装饰器解析修复
- stdlib API 不匹配修复
- 缓存 TTL 问题修复
- lightpub 标准库集成（阶段 1-3）

## [1.14.0] - 2026-07-13

（另一主线的历史条目，正文详见 git 历史。）

## 更早版本

详见 git 历史。
