#!/bin/bash
# Builds "Ezra Studio.app" in ~/Applications: double-click it to start Ezra's UI.
# Run again any time to rebuild (for example after moving the repo).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
APP="$HOME/Applications/Ezra Studio.app"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$HOME/Applications"
sed "s|__REPO__|$REPO|" "$HERE/launcher.applescript" > "$WORK/launcher.applescript"
rm -rf "$APP"
osacompile -s -o "$APP" "$WORK/launcher.applescript"   # -s: stay open, so Quit works

# Icon: SVG -> PNG -> .icns
qlmanage -t -s 1024 -o "$WORK" "$HERE/icon.svg" >/dev/null 2>&1
SET="$WORK/applet.iconset"; mkdir "$SET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$WORK/icon.svg.png" --out "$SET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$WORK/icon.svg.png" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o "$APP/Contents/Resources/applet.icns"

PL="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier com.samsto4.ezra-studio" "$PL" 2>/dev/null \
  || /usr/libexec/PlistBuddy -c "Add :CFBundleIdentifier string com.samsto4.ezra-studio" "$PL"
/usr/libexec/PlistBuddy -c "Set :CFBundleName Ezra Studio" "$PL" 2>/dev/null || true
codesign --force --deep -s - "$APP" >/dev/null 2>&1
touch "$APP"
echo "Built: $APP"
