# 假绿断言 not-none 清单（T-0794）

## 口径

`tools/ci/assert_quality.py --list --cat not-none --format csv` 静态扫全仓，
按 `(file, 违规数)` 聚合、违规多的文件在前。分三档：

- **旧口径**：断言写死旧产品语义/旧解析器能力，产品演进了断言没跟；红转绿时不改 `src` 也合理。
- **防御性**：确实在验行为，但只判「非 None」，判据弱。
- **永真**：无论代码怎么改都过（如构造函数必返实例、`x is not None` 后无任何使用）。

## 20 条抽样分档

| 文件:行 | 原断言 | 分档 | 建议改法 |
|---|---|---|---|
| antlrparser/test/test_types.py:42 | `assert module is not None` | 旧口径 | 旧 antlr 解析器已不产 `Module`；本卡改 `isinstance(module, Module)`，旧用例仍红，不在默认 testpaths |
| antlrparser/test/test_controlflow.py:137 | `assert module is not None, "解析失败"` | 旧口径 | 同上，改类型断言 |
| antlrparser/test/test_controlflow.py:169 | `assert if_stmt.else_body is not None` | 防御性 | 改断言 `else_body` 的语句类型列表 |
| tests/test_e2e.py:39 | `assert python_code is not None` | 防御性 | 改断言 `isinstance(str)` 且非空白 |
| tests/test_e2e.py:249 | `assert python_code is not None` | 防御性 | 同上；后续若有 `def` 内容断言可进一步合并 |
| tests/test_advanced_semantic.py:30 | `assert info is not None` | 永真 | 下一行已 `isinstance(info, VerbInfo)`，本条直接删除 |
| tests/test_advanced_semantic.py:83 | `assert result is not None` | 防御性 | `parse_verb_call` 返回 `(AST, consumed)`，改断言二元组 |
| tests/test_advanced_semantic.py:119 | `assert semantic_type is not None` | 防御性 | 改断言非空 `str` |
| tests/test_advanced_semantic.py:164 | `assert python_code is not None` | 防御性 | 改断言非空 `str` |
| tests/test_type_checker_compiler_integration.py:50 | `assert inferencer is not None` | 永真 | `type_check` 必返 `TypeInferencer` 实例，改 `isinstance` |
| tests/test_type_checker_compiler_integration.py:144 | `assert inferencer is not None` | 永真 | 同上 |
| tests/test_llvm_optimization.py:* | `assert ... is not None`（8 条） | 防御性 | 待后续批次：断言 pass 列表/IR 内容 |
| tests/test_self_host_bootstrap.py:* | `assert ... is not None`（7 条） | 防御性 | 待后续：断言自举产物可执行且输出匹配 |
| tests/_test_three_features.py:* | `assert ... is not None`（7 条） | 防御性 | 待后续：断言三个特性的 AST/产物结构 |
| tests/unit/test_lsp.py:* | `assert ... is not None`（6 条） | 防御性 | 待后续：断言 LSP 响应字段 |
| tests/test_ffi.py:* | `assert ... is not None`（6 条） | 防御性 | 待后续：断言 FFI 符号/调用结果 |
| tests/test_level6_types.py:* | `assert ... is not None`（6 条） | 防御性 | 待后续：断言类型推断结果 |
| tests/test_Web框架.py:* | `assert ... is not None`（5 条） | 防御性 | 待后续：断言路由/响应结构 |
| tests/test_context_manager.py:* | `assert ... is not None`（5 条） | 防御性 | 待后续：断言上下文协议 `__enter__/__exit__` 行为 |
| tests/archive/_test_phase5_compiler.py:* | `assert ... is not None`（6 条） | 旧口径 | `tests/archive` 已被 `addopts --ignore`，不投入 |

## 本轮清零（原 top 5）

| 文件 | 原 not-none | 现 not-none | 改法 |
|---|---:|---:|---|
| antlrparser/test/test_types.py | 30 | 0 | `module`/`value` 改 `isinstance(Module/BinaryOp)` |
| tests/test_e2e.py | 14 | 0 | `python_code` 改 `isinstance(str)` 且非空白 |
| tests/test_advanced_semantic.py | 12 | 0 | 元组/字符串/代码生成结果按真实类型断言；删 1 条永真 |
| antlrparser/test/test_controlflow.py | 8 | 0 | `module` 改类型名，`else_body` 改语句类型列表 |
| tests/test_type_checker_compiler_integration.py | 8 | 0 | `inferencer` 改 `isinstance(TypeInferencer)` |

> `antlrparser/test/*` 不在 `pyproject.toml` 的 `testpaths = ["tests"]`，且基线本就因旧解析器
> 返回 `None` 而红；本卡只把静态断言升级，未把旧解析器失败当新增。默认套件内的
> `test_e2e.py`、`test_advanced_semantic.py`、`test_type_checker_compiler_integration.py` 均全绿。

## 下一步顺序

1. `tests/test_llvm_optimization.py`（8）→ `test_self_host_bootstrap.py`（7）→ `_test_three_features.py`（7）；
2. `tests/unit/test_lsp.py`（6）→ `test_ffi.py`（6）→ `test_level6_types.py`（6）；
3. `tests/archive/*` 的旧口径条目不投入，等归档目录整体下线时一并清。

## 复现

```
python tools/ci/assert_quality.py --root . --list --cat not-none --format csv
python tools/ci/assert_quality.py --root .
```
