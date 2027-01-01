#!/usr/bin/env bash
# Build a native macOS .app for the GoldCage Server Visual Control Panel:
# - When `swiftc` is available: compiles a native AppKit + WKWebView macOS binary so BOTH the
#   control panel and remote desktop windows run under your custom Dock icon (no Chrome icon!)
#   with automatic HTTP Basic Auth fill.
# - Fallback (no `swiftc`): uses built-in `osacompile` Mach-O applet + Chrome App Mode.
# - Generates a native Retina macOS squircle AppIcon.icns from any PNG/JPG.
#
# Usage:
#   ./mac/build-remote-app.sh [--name "GoldCage Server"] [--icon docs/assets/remote-client-icon.png]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

APP_NAME="GoldCage Server"
ICON_PATH="$REPO_ROOT/docs/assets/remote-client-icon.png"
OUT_DIR="/Applications"
PANEL_PORT="18765"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --name)       APP_NAME="$2"; shift 2 ;;
    --icon)       ICON_PATH="$2"; shift 2 ;;
    --out-dir)    OUT_DIR="$2"; shift 2 ;;
    --panel-port) PANEL_PORT="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--name 'GoldCage Server'] [--icon path.png] [--out-dir /Applications]"
      exit 0
      ;;
    *) echo "Unknown argument: $1" >&2; exit 1 ;;
  esac
done

[[ -f "$ICON_PATH" ]] || { echo "Error: icon file not found: $ICON_PATH" >&2; exit 1; }
[[ -f "$REPO_ROOT/server/panel/server.py" ]] || { echo "Error: server/panel/server.py missing" >&2; exit 1; }

SAFE_ID="$(printf '%s' "$APP_NAME" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9-]/-/g')"
APP_PATH="${OUT_DIR}/${APP_NAME}.app"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

# 1. Build Retina .icns
ICONSET="$WORK_DIR/AppIcon.iconset"
mkdir -p "$ICONSET"
sips -s format png -z 1024 1024 "$ICON_PATH" --out "$WORK_DIR/icon_1024.png" >/dev/null
for sz in 16 32 128 256 512; do
  sips -z "$sz" "$sz" "$WORK_DIR/icon_1024.png" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
  sz2=$((sz * 2))
  sips -z "$sz2" "$sz2" "$WORK_DIR/icon_1024.png" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$WORK_DIR/AppIcon.icns"

rm -rf "$APP_PATH"

if command -v swiftc >/dev/null 2>&1 && [[ -f "$REPO_ROOT/server/panel/mac_app.swift" ]]; then
  # 2A. Native Swift AppKit + WKWebView macOS binary (custom Dock icon for both panel & desktop!)
  mkdir -p "$APP_PATH/Contents/MacOS" "$APP_PATH/Contents/Resources/panel"
  swiftc -O -framework AppKit -framework WebKit \
    "$REPO_ROOT/server/panel/mac_app.swift" \
    -o "$APP_PATH/Contents/MacOS/${SAFE_ID}"

  cp "$WORK_DIR/AppIcon.icns" "$APP_PATH/Contents/Resources/AppIcon.icns"
  cp "$REPO_ROOT/server/panel/server.py" "$APP_PATH/Contents/Resources/panel/server.py"
  cp "$REPO_ROOT/server/panel/index.html" "$APP_PATH/Contents/Resources/panel/index.html"
  chmod +x "$APP_PATH/Contents/MacOS/${SAFE_ID}" "$APP_PATH/Contents/Resources/panel/server.py"

  cat > "$APP_PATH/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_CN</string>
    <key>CFBundleDisplayName</key>
    <string>${APP_NAME}</string>
    <key>CFBundleExecutable</key>
    <string>${SAFE_ID}</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>local.goldcage.panel.${SAFE_ID}</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>${APP_NAME}</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsLocalNetworking</key>
        <true/>
    </dict>
</dict>
</plist>
PLIST
  MODE="native Swift WKWebView"
else
  # 2B. Fallback: osacompile Mach-O applet + Chrome App Mode
  osacompile -o "$APP_PATH" \
    -e 'do shell script "/bin/bash " & quoted form of ((POSIX path of (path to me)) & "Contents/Resources/launch.sh") & " >/dev/null 2>&1 &"'
  rm -f "$APP_PATH/Contents/Resources/applet.icns"
  cp "$WORK_DIR/AppIcon.icns" "$APP_PATH/Contents/Resources/applet.icns"
  /usr/libexec/PlistBuddy -c "Set :CFBundleName '${APP_NAME}'" "$APP_PATH/Contents/Info.plist" 2>/dev/null || true
  /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string '${APP_NAME}'" "$APP_PATH/Contents/Info.plist" 2>/dev/null || \
    /usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName '${APP_NAME}'" "$APP_PATH/Contents/Info.plist"
  mkdir -p "$APP_PATH/Contents/Resources/panel"
  cp "$REPO_ROOT/server/panel/server.py" "$APP_PATH/Contents/Resources/panel/server.py"
  cp "$REPO_ROOT/server/panel/index.html" "$APP_PATH/Contents/Resources/panel/index.html"
  chmod +x "$APP_PATH/Contents/Resources/panel/server.py"
  cat > "$APP_PATH/Contents/Resources/launch.sh" <<LAUNCHER
#!/bin/bash
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
RESOURCES_DIR="\$(cd "\$(dirname "\$0")" && pwd)"
STATE_DIR="\$HOME/.config/goldcage-server"
mkdir -p "\$STATE_DIR"
GOLDCAGE_PANEL_PORT="${PANEL_PORT}" nohup /usr/bin/python3 "\$RESOURCES_DIR/panel/server.py" >>"\$STATE_DIR/panel.log" 2>&1 </dev/null &
sleep 1
open "http://127.0.0.1:${PANEL_PORT}/"
LAUNCHER
  chmod +x "$APP_PATH/Contents/Resources/launch.sh"
  MODE="osacompile fallback"
fi

codesign --force --deep --sign - "$APP_PATH" >/dev/null 2>&1 || true
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP_PATH" >/dev/null 2>&1 || true
touch "$APP_PATH"
echo "✓ Built ${MODE} app: $APP_PATH"
