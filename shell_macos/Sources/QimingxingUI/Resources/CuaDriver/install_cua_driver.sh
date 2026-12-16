#!/usr/bin/env bash
# Install the pinned cua-driver runtime for Qimingxing.
#
# This script ships inside Qimingxing.app (Resources/CuaDriver) and is also the
# CLI entry point through scripts/install_cua_driver.sh. Qimingxing is
# distributed without a Developer ID and is not notarized, so the app never
# downloads and executes a runtime by itself: installing is always an explicit
# user action, either from Settings (which runs this bundled script) or from a
# terminal.
#
# The script pins one upstream release by SHA-256, installs into the user's
# Application Support directory, re-signs the binary with the local Qimingxing
# certificate when available, and records installed.json for the host.
#
# Usage:
#   install_cua_driver.sh            # install or update to the pinned version
#   install_cua_driver.sh --force    # reinstall and re-sign even if already at pinned version
#   install_cua_driver.sh --check    # report platform, pin and install state
#   install_cua_driver.sh --uninstall
#
# Environment overrides:
#   CUA_DRIVER_ROOT           install root (default: ~/Library/Application Support/Qimingxing/runtime/cua-driver)
#   CUA_DRIVER_SIGN_CERT      codesign identity (default: "Qimingxing Local Code Signing")
#   CUA_DRIVER_ALLOW_ADHOC=1  allow ad-hoc signing when the local certificate is missing

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIN_FILE="${SCRIPT_DIR}/cua_driver_pin.json"
RUNTIME_ROOT="${CUA_DRIVER_ROOT:-$HOME/Library/Application Support/Qimingxing/runtime/cua-driver}"
LOCAL_CERT="${CUA_DRIVER_SIGN_CERT:-Qimingxing Local Code Signing}"
SIGN_ID="com.qimingxing.runtime.cua-driver"
TMP_DIR=""

cleanup() {
    if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
        rm -rf "$TMP_DIR"
    fi
}
trap cleanup EXIT

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

note() {
    printf '%s\n' "$*"
}

need() {
    command -v "$1" >/dev/null 2>&1 || die "缺少命令：$1"
}

# The pin file is a flat JSON object maintained by this repository. Parsing it
# with sed keeps the installer independent of python3 / jq on the user machine.
pin_value() {
    [[ -f "$PIN_FILE" ]] || die "找不到固定版本清单：${PIN_FILE}"
    local key="$1" value
    value="$(sed -n "s/^[[:space:]]*\"${key}\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$PIN_FILE" | head -n 1)"
    [[ -n "$value" ]] || die "固定版本清单缺少字段：${key}"
    printf '%s' "$value"
}

check_macos() {
    local min_macos="$1"
    local raw major
    raw="$(sw_vers -productVersion)"
    major="${raw%%.*}"
    if (( major < ${min_macos%%.*} )); then
        die "cua-driver 需要 macOS ${min_macos} 或更高，当前为 ${raw}"
    fi
    note "macOS ${raw} ✓"
}

check_arch() {
    case "$(uname -m)" in
        arm64|x86_64) note "架构 $(uname -m) ✓（使用 darwin-universal 资产）" ;;
        *) die "不支持的架构：$(uname -m)" ;;
    esac
}

installed_binary() {
    printf '%s/bin/cua-driver' "$RUNTIME_ROOT"
}

report_state() {
    local bin
    bin="$(installed_binary)"
    if [[ -x "$bin" ]]; then
        note "已安装：${bin}"
        if codesign -dv --verbose=2 "$bin" 2>&1 | grep -q "Identifier=${SIGN_ID}"; then
            note "签名标识：${SIGN_ID} ✓"
        else
            note "签名标识：与期望不符（TCC 授权可能在升级后失效）"
        fi
        if ! "$bin" --version >/dev/null 2>&1; then
            note "提示：二进制当前无法执行，请检查 Gatekeeper 与签名状态"
        fi
    else
        note "未安装：${bin}"
    fi
}

write_installed_manifest() {
    local version="$1" sha256="$2" signed="$3" binary_sha
    binary_sha="$(shasum -a 256 "$(installed_binary)" | awk '{print $1}')"
    mkdir -p "$RUNTIME_ROOT"
    local manifest="${RUNTIME_ROOT}/installed.json"
    umask 077
    cat > "${manifest}.tmp" <<EOF
{
  "version": "${version}",
  "asset_sha256": "${sha256}",
  "binary_sha256": "${binary_sha}",
  "signed_identifier": "${SIGN_ID}",
  "signed_with_local_certificate": ${signed},
  "installed_at": "$(date -u +"%Y-%m-%dT%H:%M:%SZ")",
  "binary_path": "$(installed_binary)"
}
EOF
    mv -f "${manifest}.tmp" "$manifest"
    chmod 0600 "$manifest"
}

do_install() {
    local force="${1:-0}"
    [[ "${EUID}" -ne 0 ]] || die "不要用 sudo 运行：运行时安装在当前用户目录下"
    need curl
    need shasum
    need tar
    need codesign

    local version tag asset url sha256 min_macos
    version="$(pin_value version)"
    tag="$(pin_value tag)"
    asset="$(pin_value asset)"
    url="$(pin_value url)"
    sha256="$(pin_value sha256)"
    min_macos="$(pin_value min_macos)"

    check_macos "$min_macos"
    check_arch

    local target
    target="$(installed_binary)"
    if [[ "$force" != "1" ]] && [[ -x "$target" ]] && "$target" --version 2>/dev/null | grep -q "$version"; then
        note "已安装固定版本 ${version}，无需重复安装"
        report_state
        return 0
    fi

    TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/qmx-cua-driver.XXXXXX")"
    local archive="${TMP_DIR}/${asset}"
    note "下载 ${tag}/${asset} …"
    curl -fL --retry 3 --retry-delay 2 --proto '=https' --tlsv1.2 \
        -o "$archive" "$url" || die "下载失败：$url"

    local actual
    actual="$(shasum -a 256 "$archive" | awk '{print $1}')"
    [[ "$actual" == "$sha256" ]] || die "SHA-256 不匹配：期望 ${sha256}，实际 ${actual}"
    note "SHA-256 ✓"

    # Reject archives that contain anything but the expected single binary.
    local listing
    listing="$(tar -tzf "$archive")"
    if printf '%s\n' "$listing" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
        die "归档包含不安全路径"
    fi
    local entries
    entries="$(printf '%s\n' "$listing" | grep -Ev '/$' || true)"
    [[ "$(printf '%s\n' "$entries" | wc -l | tr -d ' ')" == "1" ]] || die "归档应只包含一个文件"
    [[ "$(basename "$entries")" == "cua-driver" ]] || die "归档中的文件不是 cua-driver：$entries"

    tar -xzf "$archive" -C "$TMP_DIR" --no-same-owner --no-same-permissions
    local extracted="${TMP_DIR}/${entries}"
    [[ -f "$extracted" && ! -L "$extracted" ]] || die "解压结果不是普通文件"

    mkdir -p "${RUNTIME_ROOT}/bin" "${RUNTIME_ROOT}/versions/${version}"
    install -m 0755 "$extracted" "${RUNTIME_ROOT}/versions/${version}/cua-driver"

    local signed=false
    if security find-identity -v -p codesigning 2>/dev/null | grep -Fq "$LOCAL_CERT"; then
        codesign --force --options runtime --identifier "$SIGN_ID" \
            --sign "$LOCAL_CERT" "${RUNTIME_ROOT}/versions/${version}/cua-driver"
        signed=true
        note "已用本机证书重签名：${LOCAL_CERT}"
    elif [[ "${CUA_DRIVER_ALLOW_ADHOC:-0}" == "1" ]]; then
        codesign --force --identifier "$SIGN_ID" \
            --sign - "${RUNTIME_ROOT}/versions/${version}/cua-driver"
        note "警告：未找到本机证书，已使用 ad-hoc 签名；升级后 TCC 授权可能失效"
    else
        die "未找到本机证书 ${LOCAL_CERT}；如需 ad-hoc 签名请设置 CUA_DRIVER_ALLOW_ADHOC=1"
    fi

    # Fixed executable path keeps the TCC requirement stable across upgrades.
    cp "${RUNTIME_ROOT}/versions/${version}/cua-driver" "${RUNTIME_ROOT}/bin/.cua-driver.new"
    chmod 0755 "${RUNTIME_ROOT}/bin/.cua-driver.new"
    mv -f "${RUNTIME_ROOT}/bin/.cua-driver.new" "$target"

    write_installed_manifest "$version" "$sha256" "$signed"

    note "已安装：${target}"
    report_state
    cat <<'TIPS'

下一步（一次性）：
  1. 系统设置 → 隐私与安全性 → 辅助功能：加入或启用 cua-driver；
  2. 系统设置 → 隐私与安全性 → 屏幕录制：同样授权 cua-driver；
  3. 回到启明星「设置 → 知识与扩展 → 桌面控制」点击「重新检测」。

说明：授权主体是实际执行动作的二进制。若系统把权限记到 cua-driver 上，
请对上述路径授权；若记到 Qimingxing 上，则无需重复授权。
TIPS
}

do_uninstall() {
    if [[ ! -d "$RUNTIME_ROOT" ]]; then
        note "未安装，无需卸载"
        return 0
    fi
    rm -rf "$RUNTIME_ROOT"
    note "已删除 ${RUNTIME_ROOT}"
    note "系统设置中的辅助功能 / 屏幕录制授权条目需要手动移除。"
}

case "${1:---install}" in
    --check)
        version="$(pin_value version)"
        tag="$(pin_value tag)"
        min_macos="$(pin_value min_macos)"
        note "固定版本：${version}（${tag}）"
        note "最低系统：macOS ${min_macos}"
        check_macos "$min_macos"
        check_arch
        report_state
        ;;
    --uninstall)
        do_uninstall
        ;;
    --force)
        do_install 1
        ;;
    --install)
        do_install 0
        ;;
    *)
        die "未知参数：$1（可用：--check / --force / --uninstall）"
        ;;
esac
