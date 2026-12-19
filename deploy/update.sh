#!/usr/bin/env bash
set -Eeuo pipefail

trap 'printf "执行失败（第 %s 行），已停止。\n" "$LINENO" >&2' ERR

die() {
    printf '错误：%s\n' "$*" >&2
    exit 1
}

# 显式路径相对于调用目录解析。单独的文件名优先使用原发布目录。
[[ $# -ge 1 ]] || die "用法：bash update.sh <安装包路径.tar.gz> [更新脚本参数]"
package=$1
shift
release_dir="$HOME/progress_releases"
if [[ "$package" != */* && -f "$release_dir/$package" ]]; then
    package="$release_dir/$package"
fi
[[ "$package" == *.tar.gz ]] || die "请提供 .tar.gz 安装包"
[[ -f "$package" ]] || die "找不到安装包：$package"
[[ "$package" == /* ]] || package="$PWD/$package"

checksum="${package}.sha256"
release=$(basename -- "$package" .tar.gz)
[[ -f "$checksum" ]] || die "找不到校验文件：$checksum"

printf '\n[1/3] 校验 SHA-256：%s\n' "$package"

# 读取配套校验文件中的摘要，明确校验本次指定的安装包。
expected_sha=$(awk 'NR == 1 {print $1}' "$checksum")
[[ "$expected_sha" =~ ^[0-9a-fA-F]{64}$ ]] ||
    die "SHA-256 校验文件格式不正确。"

actual=$(sha256sum < "$package")
[[ "${expected_sha,,}" == "${actual%% *}" ]] || die "安装包 SHA-256 校验失败"

printf '\n[2/3] 解压安装包\n'

# 每次使用全新目录，避免覆盖以前解压的源码。
mkdir -p -- "$release_dir"
extract_dir="$(mktemp -d -- "$release_dir/${release}.unpack.XXXXXX")"
printf '解压位置：%s\n' "$extract_dir"

tar --extract --gzip \
    --file="$package" \
    --directory="$extract_dir" \
    --no-same-owner

# 改名后的压缩包仍使用包内原始目录。
shopt -s nullglob dotglob
roots=("$extract_dir"/*)
(( ${#roots[@]} == 1 )) && [[ -d "${roots[0]}" && ! -L "${roots[0]}" ]] ||
    die "安装包应包含唯一的发布目录"
cd -- "${roots[0]}"

[[ -f ./deploy/update_release.py ]] ||
    die "安装包内缺少 deploy/update_release.py"
[[ -f ./release-manifest.json ]] ||
    die "安装包内缺少 release-manifest.json"

printf '\n[3/3] 执行服务器更新\n'
printf '发布源目录：%s\n' "$PWD"

sudo python3 ./deploy/update_release.py "$@"

printf '\n更新命令执行成功。发布源保留在：%s\n' "$PWD"
