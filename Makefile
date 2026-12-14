# 光明（Light）常用开发入口。
#
# T-0859：`make ci-check` = 本地复现 CI 里最容易踩的 5 类坑（断言质量 / 文档数字 /
# 文档示例 strict / 诊断码单一源 / 收集完整性），默认档 ≈1–2 分钟，PR 前必跑。
# 实现体在 scripts/ci_check.sh：只调 CI 用的同一条命令，不复制 workflow 的 YAML。
#
# 分档：
#   make ci-check        # 默认档（PR 前必跑，≤3 分钟，不含 tests/unit 全量）
#   make ci-check-full   # 全量档（默认档 + tests/unit，≈20 分钟，合入前跑）
#   make ci-check-doc    # 文档档（文档数字 + 文档示例 strict，≤30 秒）
#   make install-hooks   # 把 tools/ci/hooks 接成 git hooksPath（pre-push 才真的会跑）
#
# 解释器：默认 `python`；换解释器用 `make PYTHON=/path/to/python ci-check`。

PYTHON ?= python

.PHONY: ci-check ci-check-full ci-check-doc install-hooks lightpub-test

ci-check:
	PYTHON="$(PYTHON)" sh scripts/ci_check.sh

ci-check-full:
	PYTHON="$(PYTHON)" sh scripts/ci_check.sh --full

ci-check-doc:
	PYTHON="$(PYTHON)" sh scripts/ci_check.sh --doc

# T-0859：pre-push 钩子早就写好了（tools/ci/hooks/pre-push），但两个原因让它没在跑：
#   ① core.hooksPath 一直是空的；② 该文件在 git 里是 100644（不可执行），
#   即使设了 hooksPath，git 也会以 "hook was ignored because it's not set as executable"
#   直接跳过。所以这一条既要设 hooksPath，也要补执行位。
# 判据：git config --get core.hooksPath → tools/ci/hooks，且 git push 时真的打印钩子输出。
install-hooks:
	chmod +x tools/ci/hooks/pre-push
	git config core.hooksPath tools/ci/hooks
	@echo "已接上 pre-push：git config --get core.hooksPath → $$(git config --get core.hooksPath)"

# R125-C1：lightpub 独立测试子集入口（将来分仓可整体搬走）
# 只跑 tests/lightpub/（桥接层测试），不触发全量、不触发 082 远端门。
# 外网用例（httpbin.org）默认 skip；LIGHTPUB_NETWORK=1 make lightpub-test 才跑。
# -o addopts=：清空 pyproject 的 -n 4 --timeout=60，子集极小无需 xdist/pytest-timeout。
lightpub-test:
	python -m pytest tests/lightpub -p no:randomly -q -o addopts=
