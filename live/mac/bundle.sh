#!/usr/bin/env bash
# --preview builds a separate .build/LivePreview.app, never Live.app.
set -euo pipefail
cd "$(dirname "$0")"
test -x .build/release/Live || { echo 'First run swift build -c release' >&2; exit 1; }
name=Live
destination=Live.app
identity="${LIVE_SIGN_IDENTITY:-}"
if [[ "$#" == 1 && "$1" == --preview ]]; then
    name=LivePreview
    destination=".build/$name.app"
    # Stable identity when explicitly configured. A failed signature must never fall back.
    identity="${LIVE_PREVIEW_SIGN_IDENTITY:--}"
    if [[ -L "$destination" ]] || pgrep -x "$name" >/dev/null; then
        echo 'Refusing to replace a symlink or a running preview.' >&2
        exit 1
    fi
elif [[ "$#" != 0 ]]; then
    echo 'Usage: bundle.sh [--preview]' >&2
    exit 1
fi
if [[ -z "$identity" ]]; then
    identity="$(security find-identity -v -p codesigning | awk '/Apple Development|Developer ID Application/ && !id {id=$2} END {print id}')"
fi
stage="$(mktemp -d .bundle.XXXXXXXX)"
trap 'rm -rf "$stage"' EXIT
app="$stage/$name.app"
mkdir -p "$app/Contents/MacOS"
cp Info.plist "$app/Contents/"
if [[ "$name" == LivePreview ]]; then
    plutil -replace CFBundleIdentifier -string dev.openlive.mac.preview "$app/Contents/Info.plist"
    plutil -replace CFBundleName -string "$name" "$app/Contents/Info.plist"
    plutil -replace CFBundleExecutable -string "$name" "$app/Contents/Info.plist"
fi
cp .build/release/Live "$app/Contents/MacOS/$name"
plutil -lint "$app/Contents/Info.plist"
codesign --force --sign "${identity:--}" "$app"
codesign --verify --strict "$app"
rm -rf "$destination"
mv "$app" "$destination"
