#!/usr/bin/env bash
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )/.." && pwd )"
cd "$DIR"

echo "=== Packaging G-Spot into macOS .dmg ==="

APP_NAME="G-Spot"
VERSION="1.0.1"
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
