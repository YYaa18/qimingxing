#!/usr/bin/env bash
# CLI wrapper for the installer that ships inside Qimingxing.app.
#
# The canonical script and version pin live in
# shell_macos/Sources/QimingxingUI/Resources/CuaDriver/ so the app and the CLI
# always run the same code; this wrapper keeps the documented scripts/ path and
# forwards all arguments.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${ROOT}/shell_macos/Sources/QimingxingUI/Resources/CuaDriver/install_cua_driver.sh"

[[ -f "$TARGET" ]] || { printf 'error: 找不到安装脚本：%s\n' "$TARGET" >&2; exit 1; }
exec /bin/bash "$TARGET" "$@"
