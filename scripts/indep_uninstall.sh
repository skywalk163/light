#!/bin/sh
# 光明独立包卸载脚本（Linux/macOS，POSIX sh；不依赖解释器运行时或包管理器）
#
# 用法：
#   sh scripts/indep_uninstall.sh [--home <LIGHT_HOME>] [--manifest <清单文件>] [--purge]
#
# 行为：
#   - 只删除安装清单（默认 $LIGHT_HOME/install_manifest.txt）里登记的文件与空目录；
#   - 删除安装时写入 shell 配置的 PATH 托管块（若安装时用了 --no-path 则不动配置）；
#   - 保留用户项目文件与包缓存（默认 $LIGHT_HOME/packages）；只有显式 --purge 才删除包缓存目录；
#   - 找不到清单时报错退出（exit 2），不猜测、不递归删安装目录。
set -eu

SCHEMA="light.indep_install_manifest/v1"
MANIFEST_NAME="install_manifest.txt"
MARKER_START_DEFAULT="# >>> light >>>"
MARKER_END_DEFAULT="# <<< light <<<"

die() {
  printf 'indep_uninstall: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
用法: sh scripts/indep_uninstall.sh [选项]

选项:
  --home DIR          安装目录（默认 $LIGHT_HOME，再默认 $HOME/.light）
  --manifest FILE     安装清单路径（默认 <安装目录>/install_manifest.txt）
  --purge             同时删除包缓存目录 <安装目录>/packages（默认保留）
  -h, --help          显示本帮助

示例:
  sh scripts/indep_uninstall.sh
  sh scripts/indep_uninstall.sh --home "$HOME/.light"
  sh scripts/indep_uninstall.sh --purge
EOF
}

HOME_OPT=""
MANIFEST_OPT=""
PURGE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --home)
      [ $# -ge 2 ] || die "--home 需要参数"
      HOME_OPT="$2"
      shift 2
      ;;
    --manifest)
      [ $# -ge 2 ] || die "--manifest 需要参数"
      MANIFEST_OPT="$2"
      shift 2
      ;;
    --purge)
      PURGE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "未知参数: $1（用 --help 查看用法）"
      ;;
  esac
done

if [ -n "$HOME_OPT" ]; then
  LIGHT_HOME_DIR="$HOME_OPT"
elif [ -n "${LIGHT_HOME:-}" ]; then
  LIGHT_HOME_DIR="$LIGHT_HOME"
else
  [ -n "${HOME:-}" ] || die "HOME 未设置，请通过 --home 或 LIGHT_HOME 指定安装目录"
  LIGHT_HOME_DIR="$HOME/.light"
fi
case "$LIGHT_HOME_DIR" in
  /*) ;;
  *) LIGHT_HOME_DIR="$(pwd)/$LIGHT_HOME_DIR" ;;
esac

if [ -n "$MANIFEST_OPT" ]; then
  MANIFEST="$MANIFEST_OPT"
else
  MANIFEST="$LIGHT_HOME_DIR/$MANIFEST_NAME"
fi

if [ ! -f "$MANIFEST" ]; then
  printf 'indep_uninstall: 找不到安装清单: %s\n' "$MANIFEST" >&2
  printf 'indep_uninstall: 未做任何删除（未安装或已卸载？）\n' >&2
  exit 2
fi

schema_val="$(sed -n 's/^schema=//p' "$MANIFEST" | head -n 1)"
[ "$schema_val" = "$SCHEMA" ] || die "安装清单 schema 不匹配: '$schema_val'（期望 $SCHEMA）"

# 清单里的 light_home 是实际安装目录（安装时 --home 可能覆盖了本次传入值）；
# 若用户显式给了 --home，仅用于定位默认清单，删除目标仍以清单自身 light_home 为准。
manifest_home="$(sed -n 's/^light_home=//p' "$MANIFEST" | head -n 1)"
if [ -n "$manifest_home" ]; then
  LIGHT_HOME_DIR="$manifest_home"
fi

remove_managed_block() {
  _rc="$1"
  _ms="$2"
  _me="$3"
  [ -f "$_rc" ] || return 0
  _tmp="${_rc}.lighttmp.$$"
  awk -v s="$_ms" -v e="$_me" '
    $0 == s { skip = 1; next }
    skip && $0 == e { skip = 0; next }
    !skip { print }
  ' "$_rc" > "$_tmp"
  mv "$_tmp" "$_rc"
}

removed_files=0
# 1) 按清单删除文件（只删登记在册的普通文件；拒绝绝对路径与 .. 逃逸）
while IFS= read -r _line; do
  _rel="${_line#file=}"
  _rel="${_rel%%|*}"
  [ -n "$_rel" ] || continue
  case "$_rel" in
    /*|../*|*/../*|*/..|..) continue ;;
  esac
  _target="$LIGHT_HOME_DIR/$_rel"
  if [ -f "$_target" ]; then
    rm -f "$_target"
    removed_files=$((removed_files + 1))
  fi
done <<EOF
$(grep '^file=' "$MANIFEST" || true)
EOF

# 2) 清理 PATH 托管块
PATH_APPLIED="$(sed -n 's/^path_applied=//p' "$MANIFEST" | head -n 1)"
RC_FILE="$(sed -n 's/^rc_file=//p' "$MANIFEST" | head -n 1)"
RC_CREATED="$(sed -n 's/^rc_created=//p' "$MANIFEST" | head -n 1)"
MARKER_START="$(sed -n 's/^marker_start=//p' "$MANIFEST" | head -n 1)"
MARKER_END="$(sed -n 's/^marker_end=//p' "$MANIFEST" | head -n 1)"
[ -n "$MARKER_START" ] || MARKER_START="$MARKER_START_DEFAULT"
[ -n "$MARKER_END" ] || MARKER_END="$MARKER_END_DEFAULT"
if [ "$PATH_APPLIED" = "true" ] && [ -n "$RC_FILE" ] && [ -f "$RC_FILE" ]; then
  remove_managed_block "$RC_FILE" "$MARKER_START" "$MARKER_END"
  if [ "$RC_CREATED" = "true" ] && [ ! -s "$RC_FILE" ]; then
    rm -f "$RC_FILE"
  fi
fi

# 3) 删除安装目录里的空目录（由深到浅；非空目录保留）
grep '^dir=' "$MANIFEST" 2>/dev/null | sed 's/^dir=//' | LC_ALL=C sort -r | while IFS= read -r _d; do
  [ -n "$_d" ] || continue
  case "$_d" in
    /*|../*|*/../*|*/..|..) continue ;;
  esac
  rmdir "$LIGHT_HOME_DIR/$_d" 2>/dev/null || true
done

# 4) 删除清单本身
rm -f "$MANIFEST"

# 5) --purge：删除包缓存目录（默认绝不删除）
PURGED=false
if [ "$PURGE" -eq 1 ]; then
  if [ -d "$LIGHT_HOME_DIR/packages" ]; then
    rm -rf "$LIGHT_HOME_DIR/packages"
    PURGED=true
  fi
fi

# 6) 安装目录若已空则顺手移除（含包缓存/用户内容时 rmdir 会失败，保留）
rmdir "$LIGHT_HOME_DIR" 2>/dev/null || true

printf 'indep_uninstall: 已移除 %s 个清单文件；PATH 托管块已清理\n' "$removed_files"
if [ "$PURGE" -eq 1 ]; then
  if [ "$PURGED" = "true" ]; then
    printf 'indep_uninstall: --purge 已删除包缓存目录 %s/packages\n' "$LIGHT_HOME_DIR"
  else
    printf 'indep_uninstall: --purge 未发现包缓存目录 %s/packages（无操作）\n' "$LIGHT_HOME_DIR"
  fi
else
  printf 'indep_uninstall: 已保留包缓存 %s/packages（如存在）与用户项目文件\n' "$LIGHT_HOME_DIR"
fi
