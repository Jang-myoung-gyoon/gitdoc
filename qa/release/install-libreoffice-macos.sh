#!/usr/bin/env bash
set -euo pipefail

version=26.8.3
# The Document Foundation's SHA-256 for the Apple Silicon DMG updated on 2026-11-28.
sha256=66524a2350123ab7dfd48c76be86f3e8e371fb2e2acb606cd0e734e9aa455454
name="LibreOffice_${version}_MacOS_aarch64.dmg"
work="$(mktemp -d "${RUNNER_TEMP}/gitdoc-office.XXXXXXXX")"
image="$work/$name"
mount="$work/image"
app="$work/LibreOffice.app"
office="$app/Contents/MacOS/soffice"

curl --fail --show-error --silent --location --proto '=https' --proto-redir '=https' \
  --retry 2 --output "$image" \
  "https://download.documentfoundation.org/libreoffice/stable/$version/mac/aarch64/$name"
printf '%s  %s\n' "$sha256" "$image" | shasum -a 256 --check

mkdir "$mount"
hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$mount" "$image" </dev/null
trap 'hdiutil detach "$mount"' EXIT
ditto "$mount/LibreOffice.app" "$app"
hdiutil detach "$mount"
trap - EXIT
rm "$image"
if [[ ! -x "$office" ]]; then
  printf 'LibreOffice executable is unavailable at %s\n' "$office" >&2
  exit 1
fi
printf 'soffice=%s\n' "$office" >> "$GITHUB_OUTPUT"
