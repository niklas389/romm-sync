#!/usr/bin/env bash
# Build romm-sync-x86_64.AppImage: a private Python 3.12 with PySide6 and
# qrcode, so nothing needs installing on SteamOS or any other distribution.
#
# Needs: uv (https://docs.astral.sh/uv/), curl. Run from anywhere:
#   packaging/build-appimage.sh [output-dir]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/dist}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
APPDIR="$WORK/romm-sync.AppDir"
PYVER="3.12"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/romm_sync/__init__.py")"

echo ">> Python $PYVER"
UV_PYTHON_INSTALL_DIR="$WORK/python-dl" uv python install "$PYVER" >/dev/null
PYHOME="$(dirname "$(dirname "$(readlink -f "$(UV_PYTHON_INSTALL_DIR="$WORK/python-dl" uv python find "$PYVER")")")")"
mkdir -p "$APPDIR/usr"
cp -a "$PYHOME" "$APPDIR/usr/python"
PY="$APPDIR/usr/python/bin/python3"
rm -f "$APPDIR/usr/python/lib/python$PYVER/EXTERNALLY-MANAGED"

echo ">> romm-sync $VERSION + PySide6"
"$PY" -m pip install --quiet --no-cache-dir --disable-pip-version-check \
  "PySide6-Essentials>=6.6,<7" "qrcode>=7" "$ROOT"

echo ">> trimming"
SITE="$APPDIR/usr/python/lib/python$PYVER/site-packages"
PS="$SITE/PySide6"
# Qt parts the app does not use (it only needs Core, Gui, Widgets, Svg).
rm -rf "$PS"/Qt/qml "$PS"/Qt/translations "$PS"/include "$PS"/typesystems "$PS"/glue \
       "$PS"/scripts "$PS"/doc "$PS"/examples "$PS"/*.pyi "$PS"/assistant "$PS"/designer \
       "$PS"/linguist "$PS"/lupdate "$PS"/lrelease "$PS"/qmlformat "$PS"/qmllint "$PS"/qmlls \
       "$PS"/Qt/libexec "$PS"/Qt/metatypes "$PS"/Qt/plugins/qmltooling "$PS"/Qt/plugins/designer \
       "$PS"/Qt/plugins/sqldrivers "$PS"/Qt/plugins/multimedia "$PS"/Qt/plugins/sceneparsers \
       "$PS"/Qt/plugins/renderers "$PS"/Qt/plugins/geometryloaders
for mod in Qml QmlModels QmlWorkerScript QmlMeta Quick QuickControls2 QuickControls2Impl \
           QuickDialogs2 QuickDialogs2QuickImpl QuickDialogs2Utils QuickLayouts QuickTemplates2 \
           QuickWidgets QuickParticles QuickShapes QuickTest Pdf PdfQuick PdfWidgets Designer \
           DesignerComponents Help Sql Test Concurrent Network NetworkAuth Xml OpenGLWidgets \
           Multimedia MultimediaWidgets SpatialAudio Positioning Charts DataVisualization \
           Graphs 3DCore 3DRender WebChannel WebSockets PrintSupport UiTools ShaderTools \
           Location TextToSpeech VirtualKeyboard Bluetooth Nfc SerialPort Sensors StateMachine \
           RemoteObjects Scxml HttpServer Labs; do
  rm -f "$PS"/Qt/lib/libQt6"$mod".so* "$PS"/Qt"$mod".*.so "$PS"/Qt"$mod".abi3.so
done
rm -rf "$APPDIR/usr/python/lib/python$PYVER/test" "$APPDIR/usr/python/lib/python$PYVER/idlelib" \
       "$APPDIR/usr/python/lib/python$PYVER/tkinter" "$APPDIR/usr/python/include" \
       "$APPDIR/usr/python/share"
find "$APPDIR" -name __pycache__ -type d -prune -exec rm -rf {} +

echo ">> smoke test"
QT_QPA_PLATFORM=offscreen "$PY" -I -c "import romm_sync.gui.app, romm_sync.gui.wrapper; from PySide6.QtWidgets import QApplication; QApplication([])"
"$PY" -I -m romm_sync --version

echo ">> AppDir"
cp "$ROOT/packaging/AppRun" "$APPDIR/AppRun"
chmod +x "$APPDIR/AppRun"
cp "$ROOT/packaging/romm-sync.desktop" "$APPDIR/romm-sync.desktop"
cp "$ROOT/romm_sync/gui/assets/romm-sync.svg" "$APPDIR/romm-sync.svg"
mkdir -p "$APPDIR/usr/share/icons/hicolor/scalable/apps"
cp "$ROOT/romm_sync/gui/assets/romm-sync.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/romm-sync.svg"
QT_QPA_PLATFORM=offscreen "$PY" -I - "$ROOT/romm_sync/gui/assets/romm-sync.svg" "$APPDIR/.DirIcon" <<'PYEOF'
import sys
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
app = QGuiApplication([])
img = QImage(256, 256, QImage.Format.Format_ARGB32)
img.fill(0)
p = QPainter(img)
QSvgRenderer(sys.argv[1]).render(p)
p.end()
img.save(sys.argv[2], "PNG")
PYEOF

echo ">> appimagetool"
TOOL="$WORK/appimagetool"
curl -fsSL -o "$TOOL" \
  https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
chmod +x "$TOOL"
mkdir -p "$OUT"
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 VERSION="$VERSION" \
  "$TOOL" --no-appstream "$APPDIR" "$OUT/romm-sync-x86_64.AppImage" >/dev/null
echo ">> $OUT/romm-sync-x86_64.AppImage ($(du -h "$OUT/romm-sync-x86_64.AppImage" | cut -f1))"
