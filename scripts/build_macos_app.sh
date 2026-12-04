#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${ROOT_DIR}/dist"
APP_NAME="Qimingxing"
if [[ -f "${ROOT_DIR}/version.txt" ]]; then
  APP_VERSION="$(tr -d '[:space:]' < "${ROOT_DIR}/version.txt")"
else
  APP_VERSION="1.0.1"
fi
BUNDLE_ID="com.qimingxing.desktop"
APP_BUNDLE="${DIST_DIR}/${APP_NAME}.app"
INSTALL_PATH="/Applications/${APP_NAME}.app"
TARGET_ARCH="${QMX_ARCH:-$(uname -m)}"

DO_INSTALL=0
DO_DMG=0
while (( $# > 0 )); do
  case "$1" in
    --install) DO_INSTALL=1 ;;
    --dmg) DO_DMG=1 ;;
    --arch)
      if (( $# < 2 )); then
        echo "❌ --arch 需要指定架构 (arm64 或 x86_64)" >&2
        exit 1
      fi
      TARGET_ARCH="$2"
      shift
      ;;
    --arch=*)
      TARGET_ARCH="${1#--arch=}"
      ;;
    -h|--help)
      cat <<'EOF'
Usage: scripts/build_macos_app.sh [--install] [--dmg] [--arch arm64|x86_64]
  --install     Install built Qimingxing.app to /Applications/Qimingxing.app
  --dmg         Create distributable drag-and-drop DMG in dist/
  --arch        Target macOS architecture: arm64 or x86_64 (default: current machine via uname -m, or QMX_ARCH)
  Env QMX_CODESIGN_IDENTITY  Optional codesign identity (default: "Qimingxing Local Code Signing" if trusted, else ad-hoc)
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
  shift
done

case "${TARGET_ARCH}" in
  arm64|x86_64) ;;
  *)
    echo "❌ 不支持的架构: ${TARGET_ARCH}（仅支持 arm64 或 x86_64）" >&2
    exit 1
    ;;
esac

DMG_PATH="${DIST_DIR}/${APP_NAME}-${APP_VERSION}-${TARGET_ARCH}.dmg"

VENV_PY="${ROOT_DIR}/.venv/bin/python"
if [[ ! -x "${VENV_PY}" ]]; then
  echo "❌ 未找到虚拟环境 Python: ${VENV_PY}" >&2
  exit 1
fi

REAL_PY="$("${VENV_PY}" -c 'import os, sys; print(os.path.realpath(sys.executable))')"
PY_HOME="$(cd "$(dirname "${REAL_PY}")/.." && pwd)"
SITE_SRC="${ROOT_DIR}/.venv/lib/python3.12/site-packages"

if [[ ! -d "${PY_HOME}" || ! -d "${SITE_SRC}" ]]; then
  echo "❌ 未找到可用的 Python 运行时或 site-packages: ${PY_HOME} | ${SITE_SRC}" >&2
  exit 1
fi

PY_ARCHS="$(lipo -archs "${REAL_PY}" 2>/dev/null || true)"
if [[ -n "${PY_ARCHS}" ]] && ! grep -qw "${TARGET_ARCH}" <<< "${PY_ARCHS}"; then
  echo "❌ 虚拟环境 Python 架构 (${PY_ARCHS}) 与目标架构 (${TARGET_ARCH}) 不匹配。" >&2
  echo "   请在 ${TARGET_ARCH} macOS 环境中准备对应的 .venv 后再构建。" >&2
  exit 1
fi

echo "📦 开始构建 ${APP_NAME}.app (v${APP_VERSION})"
echo "   Arch:       ${TARGET_ARCH}"
echo "   Source:     ${ROOT_DIR}"
echo "   Python:     ${PY_HOME}"

echo "🔨 编译 Swift 原生 macOS 壳 (shell_macos, ${TARGET_ARCH})..."
(cd "${ROOT_DIR}/shell_macos" && swift build -c release --arch "${TARGET_ARCH}")
SWIFT_BIN="$(cd "${ROOT_DIR}/shell_macos" && swift build -c release --arch "${TARGET_ARCH}" --show-bin-path)/Qimingxing"
if [[ ! -x "${SWIFT_BIN}" ]]; then
  echo "❌ 未找到编译后的 Swift 可执行文件: ${SWIFT_BIN}" >&2
  exit 1
fi

rm -rf "${APP_BUNDLE}"
mkdir -p \
  "${APP_BUNDLE}/Contents/MacOS" \
  "${APP_BUNDLE}/Contents/Resources/app" \
  "${APP_BUNDLE}/Contents/Resources/LiveDocEditor" \
  "${APP_BUNDLE}/Contents/Resources/zh-Hans.lproj"

if [[ -f "${ROOT_DIR}/shell_macos/Sources/QimingxingUI/Resources/LiveDocEditor/index.html" ]]; then
  cp "${ROOT_DIR}/shell_macos/Sources/QimingxingUI/Resources/LiveDocEditor/index.html" \
    "${APP_BUNDLE}/Contents/Resources/LiveDocEditor/index.html"
fi
SWIFT_BIN_DIR="$(dirname "${SWIFT_BIN}")"
if [[ -d "${SWIFT_BIN_DIR}/Qimingxing_QimingxingUI.bundle" ]]; then
  cp -R "${SWIFT_BIN_DIR}/Qimingxing_QimingxingUI.bundle" \
    "${APP_BUNDLE}/Contents/Resources/Qimingxing_QimingxingUI.bundle"
fi

TMP_WORK="$(mktemp -d)"
trap 'rm -rf "${TMP_WORK}"' EXIT

# 1. Build AppIcon.icns on an Obsidian macOS squircle tile
echo "🎨 生成 AppIcon.icns..."
ICONSET_DIR="${TMP_WORK}/AppIcon.iconset"
mkdir -p "${ICONSET_DIR}"

"${VENV_PY}" - "${ROOT_DIR}/assets/app_icon.png" "${ICONSET_DIR}" <<'PY'
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

sprite_path = Path(sys.argv[1])
iconset_dir = Path(sys.argv[2])

SIZE = 1024
MARGIN = 92
TILE_SIZE = SIZE - 2 * MARGIN
RADIUS = 192

mask = Image.new("L", (SIZE, SIZE), 0)
mdraw = ImageDraw.Draw(mask)
mdraw.rounded_rectangle([MARGIN, MARGIN, SIZE - MARGIN, SIZE - MARGIN], radius=RADIUS, fill=255)

shadow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
sdraw = ImageDraw.Draw(shadow)
sdraw.rounded_rectangle([MARGIN, MARGIN + 14, SIZE - MARGIN, SIZE - MARGIN + 14], radius=RADIUS, fill=(0, 0, 0, 125))
shadow = shadow.filter(ImageFilter.GaussianBlur(24))

grad = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
gpx = grad.load()
top_rgb = (14, 18, 27)
bot_rgb = (24, 32, 50)
for y in range(SIZE):
    t = max(0.0, min(1.0, (y - MARGIN) / max(1, TILE_SIZE)))
    r = int(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * t)
    g = int(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * t)
    b = int(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * t)
    for x in range(SIZE):
        gpx[x, y] = (r, g, b, 255)

tile = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
tile.paste(grad, (0, 0), mask)

glow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
gdraw = ImageDraw.Draw(glow)
gdraw.ellipse([262, 230, 762, 730], fill=(56, 189, 248, 42))
glow = glow.filter(ImageFilter.GaussianBlur(64))
tile.alpha_composite(glow)
tile = Image.composite(tile, Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0)), mask)

# Render bespoke calligraphic MorningStar mark at 4x supersampling so AppIcon.icns
# always matches the unified brand logo with crisp vector edges.
def cubic_bezier(p0, p1, p2, p3, scale, steps=48):
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3)*p0[0] + 3*(mt**2)*t*p1[0] + 3*mt*(t**2)*p2[0] + (t**3)*p3[0]
        y = (mt**3)*p0[1] + 3*(mt**2)*t*p1[1] + 3*mt*(t**2)*p2[1] + (t**3)*p3[1]
        pts.append((x * scale, y * scale))
    return pts

def build_poly(start, segments, scale):
    pts = [(start[0] * scale, start[1] * scale)]
    cur = start
    for seg in segments:
        if seg[0] == "C":
            _, c1, c2, end = seg
            pts.extend(cubic_bezier(cur, c1, c2, end, scale))
            cur = end
        elif seg[0] == "L":
            _, end = seg
            pts.append((end[0] * scale, end[1] * scale))
            cur = end
    return pts

SUP = 2048
SC = SUP / 512.0
mark_hi = Image.new("RGBA", (SUP, SUP), (0, 0, 0, 0))
md = ImageDraw.Draw(mark_hi)
p1 = build_poly((114, 176), [
    ("C", (140, 168), (158, 144), (168, 104)),
    ("C", (170, 96),  (176, 96),  (178, 104)),
    ("C", (186, 142), (200, 162), (234, 166)),
    ("C", (242, 167), (242, 174), (234, 177)),
    ("C", (198, 190), (186, 208), (186, 244)),
    ("C", (186, 252), (178, 252), (174, 244)),
    ("C", (162, 214), (148, 202), (128, 198)),
    ("C", (122, 197), (122, 190), (130, 189)),
    ("C", (150, 189), (166, 198), (178, 220)),
    ("C", (180, 194), (192, 178), (214, 170)),
    ("C", (188, 164), (176, 146), (170, 124)),
    ("C", (162, 152), (144, 172), (118, 182)),
    ("C", (110, 184), (108, 178), (114, 176)),
], SC)
p2 = build_poly((248, 138), [
    ("C", (242, 137), (242, 145), (248, 147)),
    ("C", (296, 156), (318, 194), (316, 238)),
    ("L", (336, 274)),
    ("C", (340, 282), (338, 288), (328, 291)),
    ("L", (310, 295)),
    ("C", (305, 306), (310, 315), (305, 324)),
    ("C", (299, 340), (276, 348), (246, 342)),
    ("L", (234, 396)),
    ("C", (232, 404), (242, 406), (246, 398)),
    ("L", (256, 356)),
    ("C", (288, 362), (314, 352), (320, 332)),
    ("C", (326, 322), (320, 314), (326, 305)),
    ("L", (344, 301)),
    ("C", (358, 297), (360, 284), (352, 270)),
    ("L", (334, 234)),
    ("C", (336, 184), (308, 144), (248, 138)),
], SC)
md.polygon(p1, fill=(245, 245, 247, 255))
md.polygon(p2, fill=(245, 245, 247, 255))
bbox = mark_hi.getbbox()
if bbox:
    mark_hi = mark_hi.crop(bbox)
max_dim = int(TILE_SIZE * 0.66)
scale_fit = min(max_dim / mark_hi.width, max_dim / mark_hi.height)
new_w = max(1, int(round(mark_hi.width * scale_fit)))
new_h = max(1, int(round(mark_hi.height * scale_fit)))
avatar = mark_hi.resize((new_w, new_h), Image.Resampling.LANCZOS)
ax = (SIZE - new_w) // 2
ay = (SIZE - new_h) // 2
tile.alpha_composite(avatar, (ax, ay))

canvas = Image.alpha_composite(shadow, tile)

sizes = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]
for fname, px in sizes:
    resized = canvas if px == SIZE else canvas.resize((px, px), Image.Resampling.LANCZOS)
    resized.save(iconset_dir / fname, format="PNG")
PY

iconutil -c icns "${ICONSET_DIR}" -o "${APP_BUNDLE}/Contents/Resources/AppIcon.icns"

# 2. Write Info.plist (LSUIElement = true, native Qimingxing binary as CFBundleExecutable)
cat > "${APP_BUNDLE}/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>zh_CN</string>
	<key>CFBundleDisplayName</key>
	<string>启明星</string>
	<key>CFBundleExecutable</key>
	<string>Qimingxing</string>
	<key>CFBundleIconFile</key>
	<string>AppIcon</string>
	<key>CFBundleIdentifier</key>
	<string>${BUNDLE_ID}</string>
	<key>CFBundleInfoDictionaryVersion</key>
	<string>6.0</string>
	<key>CFBundleName</key>
	<string>${APP_NAME}</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>${APP_VERSION}</string>
	<key>CFBundleVersion</key>
	<string>${APP_VERSION}</string>
	<key>LSMinimumSystemVersion</key>
	<string>13.0</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSHighResolutionCapable</key>
	<true/>
	<key>NSMicrophoneUsageDescription</key>
	<string>启明星需要使用麦克风进行按住说话语音识别 (PTT)。</string>
	<key>NSSpeechRecognitionUsageDescription</key>
	<string>启明星使用本地语音识别将您的按住说话内容实时转为文字。</string>
	<key>NSScreenCaptureUsageDescription</key>
	<string>启明星在您主动请求“看屏”时采集当前屏幕画面以辅助问答分析。</string>
	<key>NSAppleEventsUsageDescription</key>
	<string>启明星需要与 macOS 备忘录、日历、提醒事项、邮件、浏览器及访达联动。</string>
	<key>NSCalendarsUsageDescription</key>
	<string>启明星使用系统原生 EventKit 读取与创建您的日历日程，减少自动化权限打扰。</string>
	<key>NSCalendarsFullAccessUsageDescription</key>
	<string>启明星使用系统原生 EventKit 读取与创建您的日历日程，减少自动化权限打扰。</string>
	<key>NSRemindersUsageDescription</key>
	<string>启明星使用系统原生 EventKit 查看、新建和勾选完成您的提醒事项。</string>
	<key>NSRemindersFullAccessUsageDescription</key>
	<string>启明星使用系统原生 EventKit 查看、新建和勾选完成您的提醒事项。</string>
	<key>NSServices</key>
	<array>
		<dict>
			<key>NSMenuItem</key>
			<dict>
				<key>default</key>
				<string>用启明星改写</string>
			</dict>
			<key>NSMessage</key>
			<string>rewriteSelection</string>
			<key>NSPortName</key>
			<string>Qimingxing</string>
			<key>NSSendTypes</key>
			<array>
				<string>NSStringPboardType</string>
			</array>
		</dict>
		<dict>
			<key>NSMenuItem</key>
			<dict>
				<key>default</key>
				<string>用启明星解释</string>
			</dict>
			<key>NSMessage</key>
			<string>explainSelection</string>
			<key>NSPortName</key>
			<string>Qimingxing</string>
			<key>NSSendTypes</key>
			<array>
				<string>NSStringPboardType</string>
			</array>
		</dict>
		<dict>
			<key>NSMenuItem</key>
			<dict>
				<key>default</key>
				<string>用启明星总结</string>
			</dict>
			<key>NSMessage</key>
			<string>summarizeSelection</string>
			<key>NSPortName</key>
			<string>Qimingxing</string>
			<key>NSSendTypes</key>
			<array>
				<string>NSStringPboardType</string>
			</array>
		</dict>
	</array>
</dict>
</plist>
EOF

cat > "${APP_BUNDLE}/Contents/Resources/zh-Hans.lproj/InfoPlist.strings" <<'EOF'
"CFBundleDisplayName" = "启明星";
"CFBundleName" = "启明星";
EOF

plutil -lint "${APP_BUNDLE}/Contents/Info.plist"

# 3. Install native Swift binary
cp "${SWIFT_BIN}" "${APP_BUNDLE}/Contents/MacOS/Qimingxing"
chmod +x "${APP_BUNDLE}/Contents/MacOS/Qimingxing"

# 4. Copy application source (strictly excluding config.yaml, data/, caches)
echo "📂 复制 Brain/Senses/Protocol 应用代码..."
APP_RES="${APP_BUNDLE}/Contents/Resources/app"
APP_ITEMS=(brain senses protocol version.txt config.example.yaml)
for item in "${APP_ITEMS[@]}"; do
  rsync -a \
    --exclude '__pycache__' \
    --exclude '*.pyc' \
    --exclude '*.pyo' \
    --exclude '.DS_Store' \
    --exclude '.pytest_cache' \
    "${ROOT_DIR}/${item}" "${APP_RES}/"
done

# 5. Bundle standalone CPython 3.12 runtime + runtime site-packages
echo "🐍 打包独立 Python 3.12 运行时..."
PY_DEST="${APP_BUNDLE}/Contents/Resources/python"
cp -R "${PY_HOME}" "${PY_DEST}"
# Leading "/" anchors each pattern to the site-packages root. Without it rsync
# matches at every depth and drops real modules — e.g. "_pytest*" removed
# numpy/_pytesttester.py, which made `import numpy` fail inside the bundle.
rsync -a \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '*.pyo' \
  --exclude '.DS_Store' \
  --exclude '/pytest*' \
  --exclude '/_pytest*' \
  --exclude '/pluggy*' \
  --exclude '/iniconfig*' \
  --exclude '/__editable__*' \
  --exclude '/qimingxing*.dist-info' \
  --exclude '/qimingxing.egg-info' \
  --exclude '/PyObjCTest*' \
  --exclude '/pip' \
  --exclude '/pip-*' \
  --exclude '/setuptools' \
  --exclude '/setuptools-*' \
  --exclude '/_distutils_hack' \
  --exclude '/distutils-precedence.pth' \
  "${SITE_SRC}/" "${PY_DEST}/lib/python3.12/site-packages/"

# Drop build-only packages copied with the host Python or venv. The packaged
# Brain/Senses never import pip or pygments; keeping them only inflates the app.
rm -rf \
  "${PY_DEST}/lib/python3.12/site-packages/pip" \
  "${PY_DEST}/lib/python3.12/site-packages/pip-"* \
  "${PY_DEST}/lib/python3.12/site-packages/pygments" \
  "${PY_DEST}/lib/python3.12/site-packages/pygments-"*

# 6. Precompile bytecode, strip quarantine/resource forks and sign
echo "🧹 清理旧字节码缓存..."
find "${APP_BUNDLE}" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "${APP_BUNDLE}" -name "*.pyc" -type f -delete 2>/dev/null || true

# Ship .pyc inside the signed bundle so every launch reads bytecode instead of
# recompiling ~3.7k modules. unchecked-hash keeps the cache valid after rsync
# copies (mtime differs), and the shell still sets PYTHONDONTWRITEBYTECODE=1
# so Python never writes into Resources and invalidates the signature.
echo "⚡ 预编译 Python 字节码..."
PY_RUNTIME="${PY_DEST}/bin/python3.12"
if [[ -x "${PY_RUNTIME}" ]]; then
  env -u PYTHONDONTWRITEBYTECODE -u PYTHONPYCACHEPREFIX \
    "${PY_RUNTIME}" -m compileall -q -j 0 --invalidation-mode unchecked-hash \
    "${APP_RES}" "${PY_DEST}/lib/python3.12" \
    || echo "   ⚠️ 部分模块预编译失败（运行时会按需编译，仅影响启动速度）"
  echo "   .pyc 文件数: $(find "${APP_BUNDLE}" -name '*.pyc' -type f | wc -l | tr -d ' ')"
else
  echo "   ⚠️ 未找到打包 Python 运行时，跳过预编译"
fi

echo "🔏 清理扩展属性并执行本地签名..."
xattr -cr "${APP_BUNDLE}" || true
CODESIGN_IDENTITY="${QMX_CODESIGN_IDENTITY:-Qimingxing Local Code Signing}"
if security find-identity -v -p codesigning 2>/dev/null | grep -Fq "\"${CODESIGN_IDENTITY}\""; then
  echo "   Signing identity: ${CODESIGN_IDENTITY}"
else
  echo "   ⚠️ 未找到签名身份 \"${CODESIGN_IDENTITY}\"，回退 ad-hoc（TCC 可能在重建后重置）"
  CODESIGN_IDENTITY="-"
fi
# --deep does not reliably sign arbitrary Mach-O files inside the embedded
# Python runtime, so sign every nested Mach-O explicitly — in BOTH the named
# identity and the ad-hoc fallback branch. An unsigned helper is reported to
# TCC as <ID of InvalidCode>, and a bundle whose signature does not validate
# gets killed the moment it touches a protected resource (microphone, speech).
SIGN_FAILURES=0
while IFS= read -r -d '' candidate; do
  if file "${candidate}" | grep -q "Mach-O"; then
    if ! codesign --force --timestamp=none --sign "${CODESIGN_IDENTITY}" "${candidate}" >/dev/null 2>&1; then
      echo "   ⚠️ 签名失败: ${candidate}" >&2
      SIGN_FAILURES=$((SIGN_FAILURES + 1))
    fi
  fi
done < <(find "${APP_BUNDLE}/Contents" -type f -print0)
if (( SIGN_FAILURES > 0 )); then
  echo "❌ ${SIGN_FAILURES} 个嵌套 Mach-O 签名失败，TCC 会把它当作无效代码。" >&2
  exit 1
fi
codesign --force --deep --timestamp=none --sign "${CODESIGN_IDENTITY}" "${APP_BUNDLE}"
codesign --verify --deep --strict --verbose=2 "${APP_BUNDLE}"
# --deep verification skips bare Mach-O helpers under Resources, which is
# exactly what TCC inspects when the embedded Python touches the microphone.
# Verify the interpreter explicitly so a silent signing regression fails here.
# Ad-hoc fallback (CI) has no TCC identity and some hosted runtimes fail
# `--strict` on the bare dylib, so only the named-identity path uses --strict;
# the bundle-level `--deep --strict` check above still runs in both cases.
HELPER_VERIFY=(--verify --strict)
if [[ "${CODESIGN_IDENTITY}" == "-" ]]; then
  HELPER_VERIFY=(--verify)
fi
for helper in \
  "${APP_BUNDLE}/Contents/Resources/python/bin/python3.12" \
  "${APP_BUNDLE}/Contents/Resources/python/lib/libpython3.12.dylib"; do
  if [[ -f "${helper}" ]]; then
    codesign "${HELPER_VERIFY[@]}" "${helper}" || {
      echo "❌ 嵌套二进制签名校验失败: ${helper}" >&2
      exit 1
    }
  fi
done

echo "✅ 构建完成: ${APP_BUNDLE} ($(du -sh "${APP_BUNDLE}" | awk '{print $1}'))"

if (( DO_INSTALL == 1 )); then
  echo "🚀 正在安装到 ${INSTALL_PATH}..."
  rm -rf "${INSTALL_PATH}"
  cp -R "${APP_BUNDLE}" "${INSTALL_PATH}"
  xattr -cr "${INSTALL_PATH}" || true
  codesign --verify --verbose=2 "${INSTALL_PATH}"
  LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
  if [[ -x "${LSREGISTER}" ]]; then
    "${LSREGISTER}" -f "${INSTALL_PATH}" >/dev/null 2>&1 || true
  fi
  echo "✅ 已安装: ${INSTALL_PATH}"
fi

if (( DO_DMG == 1 )); then
  echo "💿 正在制作 DMG 镜像..."
  DMG_STAGE="${TMP_WORK}/dmg_stage"
  mkdir -p "${DMG_STAGE}"
  cp -R "${APP_BUNDLE}" "${DMG_STAGE}/"
  ln -s /Applications "${DMG_STAGE}/Applications"
  rm -f "${DMG_PATH}"
  hdiutil create -volname "启明星 Qimingxing" -srcfolder "${DMG_STAGE}" -ov -format UDZO "${DMG_PATH}" >/dev/null
  echo "✅ DMG 已生成: ${DMG_PATH} ($(du -sh "${DMG_PATH}" | awk '{print $1}'))"
fi
