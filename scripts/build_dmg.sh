#!/usr/bin/env bash
set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )/.." && pwd )"
cd "$DIR"

echo "=== Packaging G-Spot into macOS .dmg ==="

APP_NAME="G-Spot"
# Single source of truth: gspot/__init__.py.
VERSION="$(sed -nE 's/^__version__ = "([^"]+)"/\1/p' gspot/__init__.py)"
if [ -z "$VERSION" ]; then
  echo "Could not read __version__ from gspot/__init__.py" >&2
  exit 1
fi
DMG_NAME="${APP_NAME}-${VERSION}.dmg"
STAGING_DIR="dist/dmg_staging"
FINAL_DMG="dist/${DMG_NAME}"

# Clean previous staging and dmg
rm -rf "$STAGING_DIR" "$FINAL_DMG" "dist/${APP_NAME}.dmg"
mkdir -p "$STAGING_DIR"

# Copy .app bundle to staging
echo "Copying ${APP_NAME}.app to staging directory..."
cp -R "dist/${APP_NAME}.app" "$STAGING_DIR/"

# Create Applications symlink for drag-and-drop install
echo "Creating /Applications symlink..."
ln -s /Applications "$STAGING_DIR/Applications"

# Create disk image using hdiutil
echo "Creating disk image: ${FINAL_DMG}..."
hdiutil create \
  -volname "${APP_NAME}" \
  -srcfolder "$STAGING_DIR" \
  -ov \
  -format UDZO \
  "$FINAL_DMG"

# Clean up staging
rm -rf "$STAGING_DIR"

echo "=== Successfully built: ${FINAL_DMG} ==="
ls -lh "$FINAL_DMG"
