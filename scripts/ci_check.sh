#!/bin/sh
# T-0859：`make ci-check` 的实现体 —— 本地复现 CI 里最容易踩的 5 类坑。
#
# 设计口径（写给后来人）：
#   * **只调脚本，不复制 workflow 的 YAML**：每一步都是 `.github/workflows/ci.yml`
#     里同名 step 用的同一条命令，保持单一真源；CI 改了命令，这里跟着改一行即可。
#   * **不走网络**：全部是仓内脚本 / 本仓测试，断网也能跑。
#   * **失败必须可操作**：「✗ 哪一项 + 命令 + 原始输出 + 修法」四件套，
#     不许只回一个 rc=1。原始输出里本来就有 `文件:行`，原样透传。
#   * 默认档 ≈1–2 分钟（不含 tests/unit 全量）；全量档另跑 `--full`。
#
# 用法：
#   sh scripts/ci_check.sh          # 默认档（PR 前必跑）
#   sh scripts/ci_check.sh --doc    # 文档档（≤30s）
#   sh scripts/ci_check.sh --full   # 全量档（tests/unit，≈20 分钟）
set -u

PYTHON="${PYTHON:-python}"
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT" || { echo "✗ 进不去仓库根：$ROOT"; exit 2; }

MODE=default
case "${1:-}" in
    --doc)  MODE=doc ;;
    --full) MODE=full ;;
    --default|"") MODE=default ;;
    *) echo "用法: sh scripts/ci_check.sh [--doc|--full]"; exit 2 ;;
esac

FAILED=0
FAILED_NAMES=""

# run_step <名称> <修法提示> <命令...>
run_step() {
    name=$1
    hint=$2
    shift 2
    echo "▶ $name"
    start=$(date +%s)
    out=$("$@" 2>&1)
    rc=$?
    end=$(date +%s)
    took=$((end - start))
    if [ "$rc" -eq 0 ]; then
        echo "  ✓ ${name}（${took}s）"
        return 0
    fi
    FAILED=1
    if [ -z "$FAILED_NAMES" ]; then FAILED_NAMES="$name"; else FAILED_NAMES="${FAILED_NAMES}、$name"; fi
    echo "  ✗ ${name}（${took}s，rc=${rc}）"
    echo "  命令：$*"
    echo "  ── 原始输出 ──"
    printf '%s\n' "$out" | sed 's/^/  /'
    echo "  修法：$hint"
    return 0
}

check_assert_quality() {
    run_step "断言质量（假绿/零信号断言）" \
        "按上面列出的 文件:行 把零信号断言改成对内容的断言；基线冻结口径见 tools/ci/assert_quality.py --help" \
        "$PYTHON" tools/ci/assert_quality.py --root .
}

check_doc_numbers() {
    run_step "文档数字单一源" \
        "按提示改文档里的数字，不要改 spec/light.spec.json 去迁就文档；口径见 tools/ci/doc_numbers.py" \
        "$PYTHON" tools/ci/doc_numbers.py --check
}

check_doc_examples() {
    run_step "文档示例 strict" \
        "按上面指的文档行号修示例（或改 docs 里对应代码块），run-ignore 标记只为外部依赖用" \
        "$PYTHON" -m pytest -q tests/unit/test_文档示例可自查.py -n 8
}

check_diag_single_source() {
    run_step "诊断码单一源" \
        "一个码只许在一处定义：L 码进 registry.py 的 DIAGNOSTICS（或 _EXTRA_SPECS），跑 python -m spec.build_spec 重建 spec" \
        "$PYTHON" -m pytest -q tests/unit/test_诊断码单一源.py -n auto
}

check_collection_integrity() {
    run_step "收集完整性" \
        "按上面缺/多的文件补齐或删掉；这条防的是「测试没被收集到 = 假绿」" \
        "$PYTHON" -m pytest -q tests/unit/test_收集完整性门禁.py -n auto
}

check_unit_suite() {
    run_step "单元测试（tests/unit 全量，xdist）" \
        "先看上面第一条 FAILED 的文件:用例；平台相关红见 docs/known-issues/README.md" \
        "$PYTHON" -m pytest -q tests/unit -n auto
}

echo "== make ci-check（${MODE} 档，仓库 ${ROOT}）=="

case "$MODE" in
    doc)
        check_doc_numbers
        check_doc_examples
        ;;
    full)
        check_assert_quality
        check_doc_numbers
        check_doc_examples
        check_diag_single_source
        check_collection_integrity
        check_unit_suite
        ;;
    *)
        check_assert_quality
        check_doc_numbers
        check_doc_examples
        check_diag_single_source
        check_collection_integrity
        ;;
esac

if [ "$FAILED" -eq 0 ]; then
    echo "== 全部通过 ✓ =="
    exit 0
fi
echo "== 失败项：$FAILED_NAMES =="
echo "== 逐条按上面的「修法」改；改完重跑 make ci-check =="
exit 1
