#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Error: scripts/build_mac.sh must be run on macOS." >&2
  exit 1
fi

APP_DISPLAY_NAME="Web Database Viewer"
BUNDLE_ID="${BUNDLE_ID:-com.dbviewer.desktop}"
VERSION="${VERSION:-1.0.0}"
ARCH="$(uname -m)"
PYTHON="${PYTHON:-python3}"
VENV_DIR="$ROOT_DIR/.build-venv"
WORK_DIR="$ROOT_DIR/build/pyinstaller"
PYI_DIST_DIR="$ROOT_DIR/build/dist"
DMG_STAGE_DIR="$ROOT_DIR/build/dmg"
FINAL_DIST_DIR="$ROOT_DIR/dist"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Error: python3 not found. Install Python 3 first (e.g. brew install python)." >&2
  exit 1
fi

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  echo "Creating build virtualenv at $VENV_DIR..."
  "$PYTHON" -m venv "$VENV_DIR"
fi

echo "Installing desktop build dependencies..."
"$VENV_DIR/bin/pip" install --upgrade pip >/dev/null
"$VENV_DIR/bin/pip" install -r "$ROOT_DIR/requirements-desktop.txt"

echo "Bundling app with PyInstaller..."
rm -rf "$WORK_DIR" "$PYI_DIST_DIR" "$DMG_STAGE_DIR"
mkdir -p "$FINAL_DIST_DIR"

ICON_ARGS=()
if [[ -f "$ROOT_DIR/build/icon.icns" ]]; then
  ICON_ARGS=(--icon "$ROOT_DIR/build/icon.icns")
elif [[ -f "$ROOT_DIR/static/icon.icns" ]]; then
  ICON_ARGS=(--icon "$ROOT_DIR/static/icon.icns")
fi

"$VENV_DIR/bin/pyinstaller" \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "$APP_DISPLAY_NAME" \
  --osx-bundle-identifier "$BUNDLE_ID" \
  --workpath "$WORK_DIR" \
  --distpath "$PYI_DIST_DIR" \
  --specpath "$WORK_DIR" \
  --add-data "$ROOT_DIR/templates:templates" \
  --add-data "$ROOT_DIR/static:static" \
  --hidden-import webview.platforms.cocoa \
  --hidden-import psycopg \
  --hidden-import pymysql \
  --collect-binaries psycopg_binary \
  --collect-data webview \
  "${ICON_ARGS[@]}" \
  "$ROOT_DIR/desktop.py"

APP_BUNDLE="$FINAL_DIST_DIR/$APP_DISPLAY_NAME.app"
rm -rf "$APP_BUNDLE"
cp -R "$PYI_DIST_DIR/$APP_DISPLAY_NAME.app" "$APP_BUNDLE"

DMG_FILE="$FINAL_DIST_DIR/Web-Database-Viewer-${VERSION}-${ARCH}.dmg"
rm -f "$DMG_FILE"

if command -v hdiutil >/dev/null 2>&1; then
  echo "Creating .dmg installer..."
  mkdir -p "$DMG_STAGE_DIR"
  cp -R "$APP_BUNDLE" "$DMG_STAGE_DIR/"
  ln -s /Applications "$DMG_STAGE_DIR/Applications"
  hdiutil create \
    -volname "$APP_DISPLAY_NAME" \
    -srcfolder "$DMG_STAGE_DIR" \
    -ov \
    -format UDZO \
    "$DMG_FILE" >/dev/null
fi

echo ""
echo "Built app: $APP_BUNDLE"
if [[ -f "$DMG_FILE" ]]; then
  echo "Built dmg: $DMG_FILE"
fi
echo ""
echo "Note: Since this local build is unsigned, if macOS blocks opening it, run:"
echo "  xattr -cr \"/Applications/$APP_DISPLAY_NAME.app\""
