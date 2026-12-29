#!/usr/bin/env bash
# Build Live.app from the release binary. Set LIVE_SIGN_IDENTITY=- for an ad hoc build.
set -euo pipefail
cd "$(dirname "$0")"
test -x .build/release/Live || { echo 'First run swift build -c release' >&2; exit 1; }
identity="${LIVE_SIGN_IDENTITY:-}"
if [[ -z "$identity" ]]; then
    identity="$(security find-identity -v -p codesigning | awk '/Apple Development|Developer ID Application/ && !id {id=$2} END {print id}')"
fi
stage="$(mktemp -d .bundle.XXXXXXXX)"
trap 'rm -rf "$stage"' EXIT
app="$stage/Live.app"
mkdir -p "$app/Contents/MacOS"
cp Info.plist "$app/Contents/"
cp .build/release/Live "$app/Contents/MacOS/Live"
plutil -lint "$app/Contents/Info.plist"
codesign --force --sign "${identity:--}" "$app"
codesign --verify --strict "$app"
if [[ -e Live.app || -L Live.app ]]; then
    # A rebuild with '-' has a different designated requirement if any
    # signed bytes change. Preserve the copy that already has TCC access.
    [[ -d Live.app && ! -L Live.app ]] || { echo 'Unexpected Live.app path' >&2; exit 1; }
    codesign --verify --strict Live.app
    requirement() {
        codesign -d -r- "$1" 2>&1 | sed -nE 's/^(# )?designated => (.+)$/\2/p'
    }
    current="$(requirement Live.app)"
    candidate="$(requirement "$app")"
    if [[ -z "$current" || -z "$candidate" ]] ||
       ! codesign --verify --strict -R="$current" "$app" ||
       ! codesign --verify --strict -R="$candidate" Live.app; then
        echo 'Signing identity changed. Kept the existing Live.app and its permissions.' >&2
        echo 'Update the inference service separately or use the same signing identity.' >&2
        exit 1
    fi
    if [[ "$current" == cdhash* ]]; then
        echo 'The same ad hoc build is already installed. Kept Live.app.'
        exit 0
    fi
    backup="$(mktemp -d .previous.XXXXXXXX)"
    mv Live.app "$backup/Live.app"
    if ! mv "$app" Live.app; then
        mv "$backup/Live.app" Live.app
        rmdir "$backup"
        exit 1
    fi
    rm -rf "$backup"
    exit 0
fi
mv "$app" Live.app
