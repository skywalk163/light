# ADR-4A：纯光明包格式与索引（T-1874）

- 状态：已实现（离线 registry 验证）；远端 HTTPS registry 标未验证
- 任务卡：T-1874（阶段 4A）
- 仓库：light
- 依赖：T-1860（纯光明 JSON/IO 基础）、T-1867（3C2a TLS 生产接线，基线尚未合入本 worktree）、T-1872（无 Python CI 矩阵，基线尚未合入本 worktree）

## 决策

1. **包清单格式 `duanpub/1`**：由 `stdlib/duanpub.light` 纯光明实现，字段包括名称、版本、描述、作者、分类、入口、源码文件、源码与包校验和（SHA-256）、最低光明版本、状态、依赖、文件列表、镜像。不导入 Python，不依赖 pip/PyPI。
2. **registry 索引格式 `duanpub-registry/2`**：由 `stdlib/包索引.light` 纯光明读取/校验；兼容现有 `registry/registry.json`（`schema_version=2`）的 15 个包。旧包项缺少 `entry`/`files`/`format` 时按固定规则适配（`entry` 缺省 `main.light`、`files` 缺省 `[source]`、`format=duanpub/1`），不改 15 包内容、不静默改 `registry.json`。
3. **Schema**：`registry/duanpub.schema.json` 描述 manifest 与 registry_index 两类对象及 schema 2 兼容映射；`tools/ci/indep_pkg_validate.py` 仅用 Python 标准库做结构校验与 15 包对账。
4. **命名边界**：
   - `duanpub`（`stdlib/duanpub.light`、`stdlib/包索引.light`）：纯光明包清单/registry 协议与索引读取骨架；
   - `lightpkg`（`src/lightpkg.py`）：既有 Python 兼容 CLI，保留兼容路径，阶段 4C 再接入 `light pkg` 独立子命令。
   两者不互相覆盖：`duanpub` 不调用 pip/PyPI；`lightpkg.py` 本卡不改动。
5. **离线优先**：纯光明路径直接读取本地 registry 文件（`包索引.读取索引文件` / `读取并校验索引`），无需网络。远端 HTTPS registry 读取必须等 ADR-3C2a（T-1867）生产 TLS 接线可用后才可实现；当前文档、schema 与报告均标 `未验证`，不声称可用。

## 15 个现有包兼容结论

- 15 个包在 schema 2 下 `status=available`、`source` 均位于 `stdlib/*.light`、`dependencies=[]`、`mirrors=[]`，按 `duanpub/1` 适配后字段结构全部通过（15/15）。
- 校验器额外核对 `source_sha256` 与实际源码文件：若历史任务已修改源码而 `registry.json` 未刷新哈希，则列入 `source_hash_drift` 明确清单（默认不阻塞结构校验，`--strict-hashes` 时失败），由维护者决定是否单独刷新 registry，不静默改 15 包或 registry 内容。
- 任何结构/字段不兼容项都会进入 `incompatible_items` 清单，不静默通过。

## 验收与复现

```bash
python3 tools/ci/indep_pkg_validate.py --json
python3 -m pytest -q tests/test_light_indep_4a.py
```

测试同时用 `cli/light.py run --backend src` 运行纯光明探针，直接读取本仓 `registry/registry.json` 并校验 manifest/索引，证明离线 registry 可被纯光明路径读取。

## 边界与未验证

- 未实现下载、校验解包、依赖图、锁文件与 CLI `light pkg`（分别归 4B1/4B2/4C）。
- 远端 HTTPS registry 未验证（依赖 3C2a/T-1867 生产 TLS 接线，当前基线未见 `LIGHT_TLS_MBEDTLS`/`resolve_posix_tls_assets` 合入）；不写“可用”。
- 不依赖 pip/PyPI/第三方包；不修改 15 包源码与 `registry/registry.json`。
