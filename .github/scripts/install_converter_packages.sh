#!/usr/bin/env bash
set -euo pipefail

action=${1:?expected update or install}
profile=${2:?expected office, office-image or reader}
log_dir=${RUNNER_TEMP:?RUNNER_TEMP must name an isolated directory}/gitdoc-converters
mkdir -p "$log_dir"
packages=(poppler-utils fonts-nanum)
case "$profile" in
  office-image) packages+=(libreoffice-writer libreoffice-impress libreoffice-calc python3-venv) ;;
  office) packages+=(libreoffice-writer libreoffice-impress libreoffice-calc) ;;
  reader) ;;
  *) printf 'Unknown converter profile %s\n' "$profile" >&2; exit 2 ;;
esac

case "$action" in
  update) limit=150s; arguments=(-o APT::Update::Error-Mode=any update) ;;
  install) limit=300s; arguments=(install --yes "${packages[@]}") ;;
  *) printf 'Unknown package operation %s\n' "$action" >&2; exit 2 ;;
esac

apt=(apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=25 -o Acquire::https::Timeout=25)
if (( EUID != 0 )); then apt=(sudo -n "${apt[@]}"); fi

for attempt in 1 2; do
  log="$log_dir/$profile-$action-$attempt.log"
  printf 'Starting apt %s for %s, attempt %s, timeout %s\n' "$action" "$profile" "$attempt" "$limit"
  if timeout --kill-after=10s "$limit" "${apt[@]}" "${arguments[@]}" 2>&1 | tee "$log"; then
    exit 0
  else
    codes=("${PIPESTATUS[@]}")
  fi
  if (( codes[1] != 0 )); then exit "${codes[1]}"; fi
  code=${codes[0]}
  printf 'apt %s exited %s. Log: %s\n' "$action" "$code" "$log" >&2
  # A second attempt is limited to recognizable transport/server errors.
  if grep -Eqi 'NO_PUBKEY|EXPKEYSIG|not signed|Hash Sum mismatch|Unable to locate package|unmet dependencies' "$log" ||
     ! grep -Eqi 'Temporary failure resolving|Connection (failed|timed out|reset|refused)|Could not connect|(^|[^0-9])(429|502|503|504)[[:space:]]' "$log" ||
     (( attempt == 2 )); then
    exit "$code"
  fi
  sleep 10
done
