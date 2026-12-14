#!/usr/bin/env sh
# 三远端同步：origin(gitea) → gitcode → github，顺序固定；每个远端推完立刻复核 SHA。
#
# 为什么要有它：README「推送与远端同步」里记的三个坑（helper-selector 死等、
# `git push | tail` 假成功、github 代理 502）长期靠人肉绕，没有可执行脚本，
# 三个远端指向同一个 main 全靠自觉。本脚本把「顺序 + SHA 复核 + 分叉停手」固化。
#
# 用法：
#   ./scripts/sync_remotes.sh                 # 依次推三个远端
#   ./scripts/sync_remotes.sh --dry-run       # 只打印计划，不执行
#   ./scripts/sync_remotes.sh --remote github # 只推一个（取值 origin|gitcode|github）
#   ./scripts/sync_remotes.sh --branch dev    # 非 main 分支（默认 main）
#
# 纪律（与 scripts/smoke.sh 一致）：纯 POSIX sh；不调用 grep/head/awk/sed；
# 不写 `git push ... | tail`（管道会让退出码恒 0）；永不 force push。

set -u

BRANCH=main
DRY_RUN=0
ONLY_REMOTE=
GCM=${GCM:-git-credential-manager}
REMOTES="origin gitcode github"
TMP_OUT=
CLEANED=0

say() { printf '%s\n' "$*"; }
warn() { printf '%s\n' "$*" >&2; }
die() { warn "✗ $*"; exit 1; }

cleanup() {
  if [ "$CLEANED" = 0 ] && [ -n "${TMP_OUT}" ] && [ -f "${TMP_OUT}" ]; then
    rm -f "${TMP_OUT}"
    CLEANED=1
  fi
}
trap cleanup EXIT HUP INT TERM

usage() {
  say "用法: ./scripts/sync_remotes.sh [--dry-run] [--remote origin|gitcode|github] [--branch main]"
  say "  --dry-run   只打印计划，不执行 git push / git fetch"
  say "  --remote    只同步一个远端（默认按 origin → gitcode → github）"
  say "  --branch    要同步的分支（默认 main）"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --remote)
      [ $# -ge 2 ] || die "--remote 需要一个远端名"
      ONLY_REMOTE=$2
      shift
      ;;
    --branch)
      [ $# -ge 2 ] || die "--branch 需要一个分支名"
      BRANCH=$2
      shift
      ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数: ${1}（用 --help 看用法）" ;;
  esac
  shift
done

# ---------- 远端名合法性（脚本只读远端配置，不改） ----------
if [ -n "${ONLY_REMOTE}" ]; then
  case " ${REMOTES} " in
    *" ${ONLY_REMOTE} "*) : ;;
    *) die "--remote 只支持: ${REMOTES}（收到: ${ONLY_REMOTE}）" ;;
  esac
fi

# ---------- 推前预检 ----------
CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null) || die "不在 git 仓库里"
[ "${CURRENT_BRANCH}" = "${BRANCH}" ] || die "当前分支是 ${CURRENT_BRANCH}，要推的是 ${BRANCH}（切分支或 --branch 指定）"

STATUS=$(git status --porcelain 2>/dev/null) || die "git status 失败"
if [ -n "${STATUS}" ]; then
  warn "✗ 工作树不干净，拒绝推送（推送前先提交或 stash）："
  printf '%s\n' "${STATUS}" >&2
  exit 1
fi

HEAD=$(git rev-parse HEAD) || die "取不到本地 HEAD"
say "本地 HEAD: ${HEAD}（分支 ${BRANCH}）"

# ---------- Windows helper-selector 绕法（Linux 上不触发） ----------
HELPER=$(git config --get credential.helper 2>/dev/null) || HELPER=
GCM_WRAP=0
case "${HELPER}" in
  *helper-selector*)
    GCM_WRAP=1
    say "检测到 credential.helper=${HELPER} —— 启用 GCM 直连绕法（${GCM}）"
    ;;
esac

TMP_OUT=$(mktemp 2>/dev/null) || TMP_OUT=/tmp/light_sync_remotes.$$.log

ls_remote_sha() {
  # $1=remote；输出远端分支 SHA（空=远端没有该分支）
  OUT=$(git ls-remote "$1" "refs/heads/${BRANCH}" 2>/dev/null) || return 1
  set -- $OUT
  [ $# -ge 1 ] || { printf ''; return 0; }
  printf '%s' "$1"
}

do_push() {
  # $1=remote；不接管道，退出码原样返回
  if [ "${GCM_WRAP}" = 1 ]; then
    GIT_TERMINAL_PROMPT=0 git -c credential.helper= -c "credential.helper=${GCM}" \
      push "$1" "${HEAD}:refs/heads/${BRANCH}" >"${TMP_OUT}" 2>&1
  else
    GIT_TERMINAL_PROMPT=0 git push "$1" "${HEAD}:refs/heads/${BRANCH}" >"${TMP_OUT}" 2>&1
  fi
}

verify_sha() {
  # $1=remote $2=期望 SHA；最多 3 次，防 ls-remote 读到推送前缓存
  N=0
  while [ "${N}" -lt 3 ]; do
    GOT=$(ls_remote_sha "$1") || GOT=
    if [ "${GOT}" = "$2" ]; then
      say "✓ $1/${BRANCH} = ${GOT}（SHA 复核通过）"
      return 0
    fi
    N=$((N + 1))
    [ "${DRY_RUN}" = 1 ] || sleep 1
  done
  warn "✗ $1/${BRANCH} 复核失败：远端=${GOT} 期望=$2"
  warn "  下一步：git ls-remote $1 refs/heads/${BRANCH} 手工核对；"
  warn "  若是 push 未生效，不要强推，先查凭据/网络（README「推送与远端同步」）。"
  return 1
}

check_divergence() {
  # $1=remote；返回 0=可快进/已同步，1=分叉或不可快进（已打印指引）
  REMOTE_SHA=$(ls_remote_sha "$1") || die "git ls-remote $1 失败（网络或凭据问题，见 README）"
  if [ -z "${REMOTE_SHA}" ]; then
    say "  $1 还没有 ${BRANCH} 分支，将新建"
    return 0
  fi
  if [ "${REMOTE_SHA}" = "${HEAD}" ]; then
    say "  $1/${BRANCH} 已与本地一致（${HEAD}），跳过推送"
    return 2
  fi
  if ! git cat-file -e "${REMOTE_SHA}^{commit}" 2>/dev/null; then
    say "  本地没有 $1 的 ${REMOTE_SHA} 对象，先 fetch 再比较"
    if [ "${DRY_RUN}" = 1 ]; then
      say "  [dry-run] git fetch $1 ${BRANCH}"
    else
      git fetch --quiet "$1" "${BRANCH}" >"${TMP_OUT}" 2>&1 || die "git fetch $1 ${BRANCH} 失败"
      REMOTE_SHA=$(git rev-parse FETCH_HEAD) || die "fetch 后取不到 FETCH_HEAD"
    fi
  fi
  if git merge-base --is-ancestor "${REMOTE_SHA}" "${HEAD}" 2>/dev/null; then
    say "  $1/${BRANCH} 是本地祖先，可快进"
    return 0
  fi
  BASE=$(git merge-base "${HEAD}" "${REMOTE_SHA}" 2>/dev/null) || BASE=未知
  warn "✗ $1/${BRANCH} = ${REMOTE_SHA} 与本地 ${HEAD} 分叉（共同祖先 ${BASE}）"
  warn "  不要强推。先：git fetch $1 && git log --oneline --graph HEAD..$1/${BRANCH}"
  warn "  合入后再跑本脚本。"
  return 1
}

# ---------- 主流程 ----------
for R in ${REMOTES}; do
  if [ -n "${ONLY_REMOTE}" ] && [ "${R}" != "${ONLY_REMOTE}" ]; then
    continue
  fi
  say ""
  say "== ${R} =="

  if [ "${DRY_RUN}" = 1 ]; then
    say "  [dry-run] git ls-remote ${R} refs/heads/${BRANCH}   # 复核远端 SHA"
    say "  [dry-run] git push ${R} ${HEAD}:refs/heads/${BRANCH}"
    say "  [dry-run] git ls-remote ${R} refs/heads/${BRANCH}   # 推完复核"
    continue
  fi

  check_divergence "${R}"
  RC=$?
  if [ "${RC}" = 1 ]; then
    exit 1
  fi
  if [ "${RC}" = 2 ]; then
    verify_sha "${R}" "${HEAD}" || exit 1
    continue
  fi

  if do_push "${R}"; then
    say "✓ git push ${R} 退出码 0（仍以 SHA 复核为准）"
  else
    RC=$?
    warn "✗ git push ${R} 失败（退出码 ${RC}），已停止，不推后面的远端。原始输出："
    cat "${TMP_OUT}" >&2
    warn "  下一步：先解决 ${R} 的凭据/网络问题（README「推送与远端同步」1/3 两条），"
    warn "  再单独重跑：./scripts/sync_remotes.sh --remote ${R}"
    exit 1
  fi

  verify_sha "${R}" "${HEAD}" || exit 1
done

say ""
if [ "${DRY_RUN}" = 1 ]; then
  say "ℹ dry-run 结束：以上为计划，未执行任何 git push / git fetch。"
else
  say "✅ 三远端同步完成：${REMOTES} 的 ${BRANCH} 均指向 ${HEAD}"
fi
