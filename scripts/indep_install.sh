#!/bin/sh
# 光明独立包安装脚本（Linux/macOS，POSIX sh；不依赖解释器运行时或包管理器）
#
# 用法：
#   sh scripts/indep_install.sh --package-dir <包目录> [--home <LIGHT_HOME>] [--no-path] [--shell-rc <文件>]
#
# 说明：
#   - 默认安装到 $LIGHT_HOME（未设置时 $HOME/.light），只做用户级安装，无需管理员权限。
#   - 包目录需包含 bin/light（可执行文件或启动脚本）；整目录文件按相对路径复制到 $LIGHT_HOME。
#   - 默认把 $LIGHT_HOME/bin 写入用户级 PATH（shell 配置文件中的托管块）；--no-path 不改文件，只打印手动配置说明。
#   - 安装清单写到 $LIGHT_HOME/install_manifest.txt（行式键值，schema=light.indep_install_manifest/v1）。
#   - 可重复执行（幂等）：同内容文件不重复复制，PATH 托管块只保留一份。
set -eu

SCHEMA="light.indep_install_manifest/v1"
MANIFEST_NAME="install_manifest.txt"
MARKER_START="# >>> light >>>"
MARKER_END="# <<< light <<<"

die() {
  printf 'indep_install: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
用法: sh scripts/indep_install.sh --package-dir <包目录> [选项]

选项:
  --package-dir DIR   必填，独立包目录（需含 bin/light）
  --home DIR          安装目录（默认 $LIGHT_HOME，再默认 $HOME/.light）
  --no-path           不修改 shell 配置，只打印手动 PATH 配置说明
  --shell-rc FILE     写入 PATH 托管块的配置文件（默认 $HOME/.profile）
  -h, --help          显示本帮助

示例:
  LIGHT_HOME=$HOME/.light sh scripts/indep_install.sh --package-dir ./dist/light
  sh scripts/indep_install.sh --package-dir ./dist/light --no-path
EOF
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  elif command -v openssl >/dev/null 2>&1; then
    openssl dgst -sha256 -r "$1" | awk '{print $1}'
  else
    die "找不到 sha256 工具（需要 sha256sum / shasum / openssl 之一）"
  fi
}

abs_path() {
  # 把目录/文件路径转为绝对路径（不要求存在）
  case "$1" in
    /*) printf '%s\n' "$1" ;;
    *) printf '%s/%s\n' "$(pwd)" "$1" ;;
  esac
}

json_escape() {
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
}

# 从 rc 文件中删除托管块（按精确标记行，支持块不在文件末尾）
remove_managed_block() {
  _rc="$1"
  [ -f "$_rc" ] || return 0
  _tmp="${_rc}.lighttmp.$$"
  awk -v s="$MARKER_START" -v e="$MARKER_END" '
    $0 == s { skip = 1; next }
    skip && $0 == e { skip = 0; next }
    !skip { print }
  ' "$_rc" > "$_tmp"
  mv "$_tmp" "$_rc"
}

append_text() {
  # 确保文件以换行结尾后追加 stdin 内容
  _target="$1"
  if [ -s "$_target" ] && [ "$(tail -c 1 "$_target" | wc -l | tr -d ' ')" = "0" ]; then
    printf '\n' >> "$_target"
  fi
  cat >> "$_target"
}

PACKAGE_DIR=""
HOME_OPT=""
NO_PATH=0
RC_OPT=""

while [ $# -gt 0 ]; do
  case "$1" in
    --package-dir|--from)
      [ $# -ge 2 ] || die "$1 需要参数"
      PACKAGE_DIR="$2"
      shift 2
      ;;
    --home)
      [ $# -ge 2 ] || die "--home 需要参数"
      HOME_OPT="$2"
      shift 2
      ;;
    --no-path)
      NO_PATH=1
      shift
      ;;
    --shell-rc)
      [ $# -ge 2 ] || die "--shell-rc 需要参数"
      RC_OPT="$2"
      shift 2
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

[ -n "$PACKAGE_DIR" ] || die "缺少必填参数 --package-dir（用 --help 查看用法）"
[ -d "$PACKAGE_DIR" ] || die "包目录不存在: $PACKAGE_DIR"
PACKAGE_DIR="$(cd "$PACKAGE_DIR" && pwd)"
[ -f "$PACKAGE_DIR/bin/light" ] || die "包目录缺少 bin/light: $PACKAGE_DIR"
[ -x "$PACKAGE_DIR/bin/light" ] || die "包目录的 bin/light 不可执行: $PACKAGE_DIR/bin/light"

if [ -n "$HOME_OPT" ]; then
  LIGHT_HOME_DIR="$HOME_OPT"
elif [ -n "${LIGHT_HOME:-}" ]; then
  LIGHT_HOME_DIR="$LIGHT_HOME"
else
  [ -n "${HOME:-}" ] || die "HOME 未设置，请通过 --home 或 LIGHT_HOME 指定安装目录"
  LIGHT_HOME_DIR="$HOME/.light"
fi
LIGHT_HOME_DIR="$(abs_path "$LIGHT_HOME_DIR")"

# 防止安装目录与包目录相同导致把包复制进自身
if [ "$LIGHT_HOME_DIR" = "$PACKAGE_DIR" ]; then
  die "--package-dir 不能与安装目录 LIGHT_HOME 相同: $LIGHT_HOME_DIR"
fi

mkdir -p "$LIGHT_HOME_DIR"

# 1) 复制包内文件（按相对路径），记录清单行到临时文件
BODY_TMP="$LIGHT_HOME_DIR/.indep_manifest_body.tmp"
LIST_TMP="$LIGHT_HOME_DIR/.indep_files.tmp"
: > "$BODY_TMP"
: > "$LIST_TMP"

# 先建目录（含空目录），保证清单外行为可预测
(cd "$PACKAGE_DIR" && find . -type d) | LC_ALL=C sort > "$LIST_TMP"
while IFS= read -r _d; do
  _rel="${_d#./}"
  [ "$_rel" = "." ] && continue
  [ "$_rel" = "$MANIFEST_NAME" ] && continue
  mkdir -p "$LIGHT_HOME_DIR/$_rel"
  printf 'dir=%s\n' "$_rel" >> "$BODY_TMP"
done < "$LIST_TMP"

(cd "$PACKAGE_DIR" && find . -type f) | LC_ALL=C sort > "$LIST_TMP"
while IFS= read -r _f; do
  _rel="${_f#./}"
  [ "$_rel" = "$MANIFEST_NAME" ] && continue
  _src="$PACKAGE_DIR/$_rel"
  _dst="$LIGHT_HOME_DIR/$_rel"
  _dst_dir="$(dirname "$_dst")"
  mkdir -p "$_dst_dir"
  _src_hash="$(sha256_of "$_src")"
  if [ -f "$_dst" ] && [ "$(sha256_of "$_dst")" = "$_src_hash" ]; then
    : # 内容一致，跳过复制（幂等）
  else
    cp "$_src" "$_dst"
  fi
  if [ "$_rel" = "bin/light" ]; then
    chmod +x "$_dst"
  fi
  _size="$(wc -c < "$_dst" | tr -d ' ')"
  printf 'file=%s|%s|%s\n' "$_rel" "$_src_hash" "$_size" >> "$BODY_TMP"
done < "$LIST_TMP"

rm -f "$LIST_TMP"

# 2) 清理上一次清单里已不存在于新包的文件（升级时避免遗留旧文件）
if [ -f "$LIGHT_HOME_DIR/$MANIFEST_NAME" ]; then
  NEW_RELS="$LIGHT_HOME_DIR/.indep_new_rels.tmp"
  OLD_RELS="$LIGHT_HOME_DIR/.indep_old_rels.tmp"
  grep '^file=' "$BODY_TMP" | sed 's/^file=//' | cut -d'|' -f1 > "$NEW_RELS" || true
  grep '^file=' "$LIGHT_HOME_DIR/$MANIFEST_NAME" 2>/dev/null | sed 's/^file=//' | cut -d'|' -f1 > "$OLD_RELS" || true
  while IFS= read -r _old; do
    [ -n "$_old" ] || continue
    case "$_old" in
      /*|../*|*/../*|*/..|..) continue ;;
    esac
    if ! grep -Fqx "$_old" "$NEW_RELS"; then
      rm -f "$LIGHT_HOME_DIR/$_old"
    fi
  done < "$OLD_RELS"
  rm -f "$NEW_RELS" "$OLD_RELS"
fi

# 3) 用户级 PATH（shell 配置托管块）
PATH_APPLIED=false
RC_FILE=""
RC_CREATED=false
MANUAL_HINT=""
if [ "$NO_PATH" -eq 1 ]; then
  MANUAL_HINT="export LIGHT_HOME='$LIGHT_HOME_DIR'; export PATH=\"\$LIGHT_HOME/bin:\$PATH\""
else
  if [ -n "$RC_OPT" ]; then
    RC_FILE="$RC_OPT"
  else
    [ -n "${HOME:-}" ] || die "HOME 未设置，无法定位 shell 配置文件；请用 --shell-rc 指定"
    RC_FILE="$HOME/.profile"
  fi
  RC_FILE="$(abs_path "$RC_FILE")"
  _rc_dir="$(dirname "$RC_FILE")"
  mkdir -p "$_rc_dir"
  if [ ! -f "$RC_FILE" ]; then
    : > "$RC_FILE"
    RC_CREATED=true
  fi
  # 重复安装时保留“该 rc 文件由安装器首次创建”的事实，卸载才能正确回收空文件
  if [ -f "$LIGHT_HOME_DIR/$MANIFEST_NAME" ]; then
    _old_rc_file="$(sed -n 's/^rc_file=//p' "$LIGHT_HOME_DIR/$MANIFEST_NAME" | head -n 1)"
    _old_rc_created="$(sed -n 's/^rc_created=//p' "$LIGHT_HOME_DIR/$MANIFEST_NAME" | head -n 1)"
    if [ "$_old_rc_file" = "$RC_FILE" ] && [ "$_old_rc_created" = "true" ]; then
      RC_CREATED=true
    fi
  fi
  remove_managed_block "$RC_FILE"
  _escaped_home="$(printf '%s' "$LIGHT_HOME_DIR" | sed "s/'/'\\\\''/g")"
  append_text "$RC_FILE" <<EOF
$MARKER_START
export LIGHT_HOME='$_escaped_home'
case ":\$PATH:" in
  *":\$LIGHT_HOME/bin:"*) ;;
  *) export PATH="\$LIGHT_HOME/bin:\$PATH" ;;
esac
$MARKER_END
EOF
  PATH_APPLIED=true
fi

# 4) 写安装清单（最后覆盖；不记录清单自身与临时文件）
MANIFEST="$LIGHT_HOME_DIR/$MANIFEST_NAME"
NOW="$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || date '+%Y-%m-%dT%H:%M:%S')"
{
  printf 'schema=%s\n' "$SCHEMA"
  printf 'light_home=%s\n' "$(json_escape "$LIGHT_HOME_DIR")"
  printf 'package_dir=%s\n' "$(json_escape "$PACKAGE_DIR")"
  printf 'installed_at=%s\n' "$NOW"
  printf 'path_applied=%s\n' "$PATH_APPLIED"
  printf 'rc_file=%s\n' "$(json_escape "$RC_FILE")"
  printf 'rc_created=%s\n' "$RC_CREATED"
  printf 'marker_start=%s\n' "$MARKER_START"
  printf 'marker_end=%s\n' "$MARKER_END"
  printf 'manual_hint=%s\n' "$(json_escape "$MANUAL_HINT")"
  cat "$BODY_TMP"
} > "$MANIFEST"
rm -f "$BODY_TMP"

if [ "$NO_PATH" -eq 1 ]; then
  printf 'indep_install: 已安装到 %s（未修改 PATH）\n' "$LIGHT_HOME_DIR"
  printf '手动配置 PATH：\n'
  printf '  export LIGHT_HOME=%s\n' "'$LIGHT_HOME_DIR'"
  printf '  export PATH="$LIGHT_HOME/bin:$PATH"\n'
  printf '或重新运行并去掉 --no-path，自动写入 shell 配置托管块。\n'
else
  printf 'indep_install: 已安装到 %s；PATH 已写入 %s（新开 shell 或 source 后生效）\n' "$LIGHT_HOME_DIR" "$RC_FILE"
  printf '  source %s\n' "$RC_FILE"
  printf '  light --version\n'
fi
