#!/usr/bin/env bash
# Build an unsigned Release .ipa ready to import and sign in SideStore.
#
# Why unsigned? Free Apple Personal Teams cannot export Ad-Hoc .ipa files from
# Xcode Organizer; SideStore re-signs the .app bundle on-device with your free
# Apple ID and refreshes it every 7 days.
#
# Usage:
#   cd src/ios && ./scripts/build_unsigned_ipa.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IOS_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
BUILD_DIR="${IOS_DIR}/build"
DERIVED_DIR="${BUILD_DIR}/DerivedData"
PAYLOAD_DIR="${BUILD_DIR}/Payload"
IPA_PATH="${BUILD_DIR}/OpenStrap-unsigned.ipa"

cd "$IOS_DIR"

if [[ ! -f "Config/Secrets.xcconfig" ]]; then
  echo "ERROR: Config/Secrets.xcconfig not found. Copy Config/Secrets.example.xcconfig first." >&2
  exit 1
fi

echo "==> Generating Xcode project via XcodeGen..."
xcodegen generate

echo "==> Building Release (generic/platform=iOS, unsigned)..."
xcodebuild \
  -project WhoopApp.xcodeproj \
  -scheme WhoopApp \
  -configuration Release \
  -destination "generic/platform=iOS" \
  -derivedDataPath "$DERIVED_DIR" \
  CODE_SIGNING_ALLOWED=NO \
  CODE_SIGNING_REQUIRED=NO \
  CODE_SIGN_IDENTITY="" \
  build

APP_PATH="${DERIVED_DIR}/Build/Products/Release-iphoneos/WhoopApp.app"
if [[ ! -d "$APP_PATH" ]]; then
  echo "ERROR: Built .app not found at ${APP_PATH}" >&2
  exit 1
fi

echo "==> Packaging ${IPA_PATH}..."
rm -rf "$PAYLOAD_DIR" "$IPA_PATH"
mkdir -p "$PAYLOAD_DIR"
cp -R "$APP_PATH" "$PAYLOAD_DIR/"

(
  cd "$BUILD_DIR"
  zip -qry "$(basename "$IPA_PATH")" Payload
)

rm -rf "$PAYLOAD_DIR"
echo "==> Done: ${IPA_PATH} ($(du -h "$IPA_PATH" | cut -f1))"
