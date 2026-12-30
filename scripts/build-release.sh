#!/usr/bin/env bash
# Build the extension zip from what is committed (HEAD), so nothing untracked or local gets in.
# Usage: build-release.sh [output-dir]   (default: dist/)
# Writes <output-dir>/chrome-bridge-for-hermes-extension-<manifest version>.zip, manifest.json at its root.
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:-dist}
version=$(git show HEAD:extension/manifest.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
mkdir -p "$out"
zip="$out/chrome-bridge-for-hermes-extension-$version.zip"
rm -f "$zip"
git archive --format=zip -o "$zip" HEAD:extension
echo "$zip"
