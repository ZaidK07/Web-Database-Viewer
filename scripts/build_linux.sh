#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "Error: scripts/build_linux.sh must be run on Linux." >&2
  exit 1
fi

APP_NAME="web-database-viewer"
APP_DISPLAY_NAME="Web Database Viewer"
VERSION="${VERSION:-1.0.0}"
VENV_DIR="$ROOT_DIR/.build-venv"
WORK_DIR="$ROOT_DIR/build/pyinstaller"
PYI_DIST_DIR="$ROOT_DIR/build/dist"
DEB_STAGE_DIR="$ROOT_DIR/build/deb/${APP_NAME}_${VERSION}"
FINAL_DIST_DIR="$ROOT_DIR/dist"

if ! command -v dpkg-deb >/dev/null 2>&1; then
  echo "Error: dpkg-deb not found. Install dpkg first." >&2
  exit 1
fi

ARCH="${ARCH:-$(dpkg --print-architecture)}"
PYTHON="${PYTHON:-/usr/bin/python3}"
if [[ ! -x "$PYTHON" ]]; then
  PYTHON="$(command -v python3 || true)"
fi
if [[ -z "$PYTHON" || ! -x "$PYTHON" ]]; then
  echo "Error: python3 not found." >&2
  exit 1
fi

if ! "$PYTHON" -c "import gi; gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1')" 2>/dev/null \
   && ! "$PYTHON" -c "import gi; gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.0')" 2>/dev/null; then
  cat >&2 <<'EOF'
Error: GTK3 / WebKit2 Python bindings are missing for system Python.
Install them with:
  sudo apt update && sudo apt install -y python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1 python3-venv
(On older Ubuntu/Debian releases, use gir1.2-webkit2-4.0 instead.)
EOF
  exit 1
fi

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  echo "Creating build virtualenv at $VENV_DIR (with system site-packages for GTK/WebKit)..."
  "$PYTHON" -m venv --system-site-packages "$VENV_DIR"
fi

echo "Installing desktop build dependencies..."
"$VENV_DIR/bin/pip" install --upgrade pip >/dev/null
"$VENV_DIR/bin/pip" install -r "$ROOT_DIR/requirements-desktop.txt"

echo "Bundling app with PyInstaller..."
rm -rf "$WORK_DIR" "$PYI_DIST_DIR" "$DEB_STAGE_DIR"
mkdir -p "$FINAL_DIST_DIR"

"$VENV_DIR/bin/pyinstaller" \
  --noconfirm \
  --clean \
  --onedir \
  --name "$APP_NAME" \
  --workpath "$WORK_DIR" \
  --distpath "$PYI_DIST_DIR" \
  --specpath "$WORK_DIR" \
  --add-data "$ROOT_DIR/templates:templates" \
  --add-data "$ROOT_DIR/static:static" \
  --hidden-import webview.platforms.gtk \
  --hidden-import psycopg \
  --hidden-import pymysql \
  --collect-binaries psycopg_binary \
  --collect-data webview \
  "$ROOT_DIR/desktop.py"

echo "Staging .deb package..."
mkdir -p \
  "$DEB_STAGE_DIR/DEBIAN" \
  "$DEB_STAGE_DIR/opt/$APP_NAME" \
  "$DEB_STAGE_DIR/usr/bin" \
  "$DEB_STAGE_DIR/usr/share/applications" \
  "$DEB_STAGE_DIR/usr/share/icons/hicolor/scalable/apps"

cp -a "$PYI_DIST_DIR/$APP_NAME/." "$DEB_STAGE_DIR/opt/$APP_NAME/"

cat > "$DEB_STAGE_DIR/usr/bin/$APP_NAME" <<EOF
#!/usr/bin/env bash
exec /opt/$APP_NAME/$APP_NAME "\$@"
EOF
chmod 755 "$DEB_STAGE_DIR/usr/bin/$APP_NAME"

cat > "$DEB_STAGE_DIR/usr/share/applications/$APP_NAME.desktop" <<EOF
[Desktop Entry]
Name=$APP_DISPLAY_NAME
Comment=Desktop database viewer for MySQL, PostgreSQL, and SQLite
Exec=/usr/bin/$APP_NAME
Icon=$APP_NAME
Terminal=false
Type=Application
Categories=Development;Database;
StartupWMClass=$APP_DISPLAY_NAME
EOF

cp "$ROOT_DIR/static/favicon.svg" "$DEB_STAGE_DIR/usr/share/icons/hicolor/scalable/apps/$APP_NAME.svg"

cat > "$DEB_STAGE_DIR/DEBIAN/control" <<EOF
Package: $APP_NAME
Version: $VERSION
Section: database
Priority: optional
Architecture: $ARCH
Maintainer: Web Database Viewer <noreply@example.com>
Depends: libgtk-3-0, gir1.2-gtk-3.0, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0, libwebkit2gtk-4.1-0 | libwebkit2gtk-4.0-37
Suggests: postgresql-client, default-mysql-client
Description: Desktop database viewer for MySQL, PostgreSQL, and SQLite
 Browse, edit, import, export, and query MySQL, PostgreSQL, and SQLite
 databases in a local desktop window.
EOF

DEB_FILE="$FINAL_DIST_DIR/${APP_NAME}_${VERSION}_${ARCH}.deb"
rm -f "$DEB_FILE"

if dpkg-deb --help 2>&1 | grep -q -- '--root-owner-group'; then
  dpkg-deb --build --root-owner-group "$DEB_STAGE_DIR" "$DEB_FILE"
else
  dpkg-deb --build "$DEB_STAGE_DIR" "$DEB_FILE"
fi

echo ""
echo "Built: $DEB_FILE"
echo "Install with:"
echo "  sudo apt install ./dist/$(basename "$DEB_FILE")"
