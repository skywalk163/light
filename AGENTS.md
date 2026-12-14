# AGENTS.md — 光明（Light）语言

> 给 AI Agent 的最短入口。看完这一页就能写、能跑、能自查。长内容不在这里搬，只给指针。

- **这是什么**：一门中文关键字的编程语言。解释器在 `src/`，CLI 在 `cli/`，标准库在 `stdlib/`，机器可读规格在 `spec/light.spec.json`。
- **一行 hello**：`印("你好，世界")`
- **怎么跑**：`python cli/light.py run hello.light`（装好后：`light 运行 hello.light`）
- **怎么查**：`python cli/light.py ai card` 出速查卡；`python cli/light.py ai check --agent --json hello.light` 出机器可读诊断（`profile="agent"`，strict+fast，warning 不翻转 `ok`）
- **改完怎么验**：`make ci-check`（默认档 2~3 分钟：断言质量 / 文档数字 / 文档示例 strict / 诊断码单一源 / 收集完整性）；合入前再跑全量 `python -m pytest -q tests/unit`（或 `make ci-check-full`）。

## 六条硬规则

1. 只用中文关键字，且用 spec 登记的主形式：`段`、`若`、`否`、`遍`、`当`、`设`、`返回`、`类`、`引`。
2. 块首行必须带冒号（规范用英文 `:`），否则报语法错误。
3. `print` 一律写 `印`；同理 `len` 写 `长` 或 `长度`。
4. `读取(x)` 是读 **stdin**，不是读文件。
5. 读文件用 `读取文件(路径)`；规范写法先 `从 文件系统 导入 读取文件, 写入文件`。
6. 代码块靠缩进划分，统一 4 空格，不混 tab。

值类型写 `真`/`假`/`空`；容器用 `[]`、`{}`、`()`；注释用 `#`。

## 常用导入

```光明
从 文件系统 引 读取文件, 写入文件, 文件存在
从 字符串处理 引 分割, 拼接
```

## 常用命令

| 命令 | 作用 |
|------|------|
| `light ai card` | 输出精简速查卡；`--full` 出完整版 |
| `light ai check --agent --json 文件.light` | Agent 自查推荐：stdout 单个 JSON（顶层 `profile="agent"`），strict+fast；退出码 0 干净 / 1 有 error / 2 用法错，D2xx warning 不翻转 `ok`；与 `--run` 同给时跳过运行并在 stderr 提示 |
| `light ai snippets` | 列出片段模板，`light ai snippets 变量-整数` 看单个 |
| `light ai builtins --json 转整数` | 机器可查的内置/标准库名；拼错时给最近名（`整数` → `转整数`） |
| `light 运行 文件.light` | 解释执行 |

没装 `light` 命令时，把 `light` 换成 `python cli/light.py`，子命令不变。

## 能跑的完整示例

```光明
从 文件系统 引 读取文件, 写入文件

段 统计行数 接收 路径: 字符串 返回 整数:
    设 文本: 字符串 = 读取文件(路径)
    设 行: 列表 = 分割(文本, "\n")
    返回 长(行)

段 主:
    印(统计行数("README.md"))
    写入文件("out.txt", "完成")
```

## 别做

- 别按 Python 惯性写 `def`、`if`、`for`；值只写 `真`/`假`/`空`（`True`/`None` 即使能跑也不用）。
- 赋值只写 `设 名 为 值`；别发明 `令` / `赋予` / `设定`（会被当普通标识符，`当` 循环里可能死转，0.4.3 起报 D122）。
- 别用 `&&`、`||`、`+=`；逻辑用 `且`/`或`/`非`，累加用 `加上`。
- 列表追加统一写 `列表.追加(项)`，别用 `追加(列表, 项)` 的函数式写法。
- 路径、正则、Windows 盘符别裸写反斜杠：`"C:\temp\a.txt"` 会被当转义（`\t`→TAB），
  静默读不到文件；一律用原始字符串 `r"C:\temp\a.txt"`（`r「…」` 同）。
- 别新增第三方依赖，也别为了通过检查放宽判据。

## 卡住了看哪里

- `docs/AI编程指南.md` —— §六 避坑 14 条、§十二-C `light ai check --json` 闭环
- `docs/STDLIB_REFERENCE.md` —— 标准库函数名权威表（119 个模块；口径：顶层 `stdlib/*.light`，含子目录 124）
- `docs/language/l0-core.md` —— L0 核心字表（44 字）
- `spec/light.spec.json` —— 所有事实的单一来源：关键字、L0、stdlib 导出
- `docs/MVP_SURFACE.md` —— 最小可用面，先写这些保过
- `light ai snippets` —— 现成模板，改占位符就行

三层语法卡按需现出：`light ai card`（compact）、`light ai card --level standard`、`light ai card --full`（索引页）。静态副本已随 T-0459 落到 `docs/ai/{compact,standard,README}.md`，与生成器逐字一致；0.4.3 起卡内诊断条目与 `spec/light.spec.json` 同源（21 条 L 码 + 25 条 D 码 = 46 条；L 侧 = 19 条收编 + `L1008` 源码编码 + `L4003` 未分类兜底，D 侧 = 22 条 D1xx 惯性 + 3 条 D2xx 文体）。33 条 lint 规则（L5004–L5036）**不在** spec 里——它们会随 lint 产出，进卡会把 agent 卡撑爆。
