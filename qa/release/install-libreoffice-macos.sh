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

# HTTPS mirrors from the Document Foundation's per-file mirror list:
# https://download.documentfoundation.org/libreoffice/stable/26.8.3/mac/aarch64/LibreOffice_26.8.3_MacOS_aarch64.dmg.mirrorlist
mirrors=(
  https://ftp.osuosl.org/pub/tdf
  https://mirror.fcix.net/tdf
  https://ftp.gwdg.de/pub/tdf
)
for mirror in "${mirrors[@]}"; do
  url="$mirror/libreoffice/stable/$version/mac/aarch64/$name"
  curl_status=0
  # Disable curlrc and redirects so downloads stay on the listed HTTPS URLs.
  response="$(curl --disable --fail --silent --proto '=https' \
    --connect-timeout 15 --max-time 150 --output "$image" \
    --write-out $'%{http_code}\n%{url_effective}' "$url" 2>/dev/null)" || curl_status=$?
  http_status="${response%%$'\n'*}"
  effective_url="${response#*$'\n'}"
  actual_sha256=unavailable
  if [[ -f "$image" ]] && digest="$(shasum -a 256 < "$image")"; then
    actual_sha256="${digest%% *}"
  fi

  # Log only a known URL. Unexpected URLs and curl diagnostics can carry secrets.
  logged_url=redacted
  if [[ ! "$http_status" =~ ^[0-9]{3}$ ]]; then
    http_status=unavailable
  fi
  if [[ "${effective_url%%[?#]*}" == "$url" ]]; then
    logged_url="$url"
  fi
  if [[ "$curl_status" == 0 && "$http_status" == 200 &&
        "$effective_url" == "$url" && "$actual_sha256" == "$sha256" ]]; then
    printf 'LibreOffice download verified: effective_url=%s sha256=%s\n' "$logged_url" "$actual_sha256"
    break
  fi
  rm -f "$image"
  printf 'LibreOffice download rejected: mirror=%s effective_url=%s curl_status=%s sha256=%s http_status=%s\n' \
    "$mirror" "$logged_url" "$curl_status" "$actual_sha256" "$http_status" >&2
done

if [[ ! -f "$image" ]]; then
  printf 'No approved mirror supplied %s with SHA-256 %s\n' "$name" "$sha256" >&2
  exit 1
fi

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
