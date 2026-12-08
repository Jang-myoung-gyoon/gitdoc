#!/bin/sh
# Build or validate the pre-packaging macOS arm64 Hangul worker and Skia notice.
set -eu
cd "$(dirname "$0")/.."

cargo_bin=${CARGO:-$(command -v cargo || printf '%s/.cargo/bin/cargo' "$HOME")}
key_inputs=$(mktemp)
stage=
cleanup() {
    rm -f "$key_inputs"
    if [ -n "$stage" ]; then rm -rf "$stage"; fi
}
trap cleanup EXIT

{
    shasum -a 256 packaging/macos-hangul-worker.sh engines/hangul-native/build.sh \
        engines/hangul-native/editor-geometry.rs
    find engines/hangul-native/src -type f -name '*.rs' -print | LC_ALL=C sort |
        while IFS= read -r source; do shasum -a 256 "$source" || exit 1; done
    "${RUSTC:-rustc}" -vV
    "$cargo_bin" -V
    xcrun --sdk macosx clang --version
    xcrun --sdk macosx --show-sdk-build-version
    printf '%s\n' "${RUSTFLAGS:-}" "${CARGO_ENCODED_RUSTFLAGS:-}" "${CARGO_BUILD_RUSTFLAGS:-}" \
        "${CARGO_TARGET_AARCH64_APPLE_DARWIN_RUSTFLAGS:-}" "${CARGO_TARGET_AARCH64_APPLE_DARWIN_LINKER:-}"
} > "$key_inputs"
key=$(shasum -a 256 "$key_inputs" | cut -d ' ' -f 1)

verified_input() (
    override=$1 name=$2 sha256=$3 url=$4
    archive="${override:-dist/cache/$name}"
    if [ ! -f "$archive" ] && [ -z "$override" ]; then
        download=$(mktemp "dist/cache/.$name.XXXXXX")
        trap 'rm -f "$download"' 0
        printf 'Downloading pinned build input %s\n' "$name" >&2
        /usr/bin/curl -q --fail --location --retry 3 --silent --show-error --proto '=https' \
            --connect-timeout 15 --max-time 120 --output "$download" "$url/$name"
        printf '%s  %s\n' "$sha256" "$download" | shasum -a 256 --check --status || {
            echo "SHA-256 mismatch for downloaded archive: $name" >&2
            exit 1
        }
        mv "$download" "$archive"
    fi
    printf '%s  %s\n' "$sha256" "$archive" | shasum -a 256 --check --status || {
        echo "missing or invalid pinned archive: $archive" >&2
        exit 1
    }
    case "$archive" in
        /*) printf '%s\n' "$archive" ;;
        *) printf '%s\n' "$PWD/$archive" ;;
    esac
)

build_worker() (
    destination=$1
    source_archive=$(verified_input "${GITDOC_RHWP_SOURCE_ARCHIVE:-}" rhwp-source-0.9.0-amo.zip \
        cb210f0ad6f54fe579cade87fa99fae87c85577dc87c8558e49cf1aa23236eea \
        https://github.com/edwardkim/rhwp/releases/download/v0.9.0)
    # Matches the features selected by the upstream Cargo.lock and native-skia feature.
    skia_archive=$(verified_input "${GITDOC_SKIA_ARCHIVE:-}" \
        skia-binaries-ce6727ef251518df37bc-aarch64-apple-darwin-jpegd-jpege-pdf-textlayout.tar.gz \
        114639340a6c2111a2f154129af0a951a323b5feaae0b56465f0d7d37fbbf82b \
        https://github.com/rust-skia/skia-binaries/releases/download/0.156.0)
    source_stage=$(mktemp -d dist/cache/.rhwp-source.XXXXXX)
    trap 'rm -rf "$source_stage"' 0
    ditto -x -k "$source_archive" "$source_stage"
    tar -xOf "$skia_archive" skia-binaries/LICENSE_SKIA > "$destination/LICENSE_SKIA"
    unset DOCS_RS FORCE_SKIA_BINARIES_DOWNLOAD FORCE_SKIA_BUILD SKIA_SOURCE_DIR SKIA_LIBRARY_SEARCH_PATH
    CARGO="$cargo_bin" GITDOC_HANGUL_TARGET_DIR="$PWD/dist/cache/hangul-target" \
        SKIA_DEBUG=0 MACOSX_DEPLOYMENT_TARGET=13.0 \
        sh engines/hangul-native/build.sh "$source_stage/rhwp-source" \
        "$destination/gitdoc-hangul-native" "$skia_archive"
)

manifest() (
    cd "$1"
    printf '%s\n' "$key"
    shasum -a 256 gitdoc-hangul-native LICENSE_SKIA
)

worker_is_valid() {
    directory=$1
    [ -d "$directory" ] && [ ! -L "$directory" ] &&
        [ -f "$directory/gitdoc-hangul-native" ] && [ ! -L "$directory/gitdoc-hangul-native" ] &&
        [ -x "$directory/gitdoc-hangul-native" ] &&
        [ -f "$directory/LICENSE_SKIA" ] && [ ! -L "$directory/LICENSE_SKIA" ] &&
        [ -s "$directory/LICENSE_SKIA" ] &&
        [ -f "$directory/manifest" ] && [ ! -L "$directory/manifest" ] &&
        manifest "$directory" | cmp -s "$directory/manifest" - &&
        [ "$(lipo -archs "$directory/gitdoc-hangul-native")" = arm64 ]
}

case "${1:-}" in
    --key) printf '%s\n' "$key" ;;
    --prepare)
        output=${2:?worker directory required}
        if worker_is_valid "$output"; then
            printf 'Hangul worker cache hit: %s\n' "$key"
            exit 0
        fi
        printf 'Hangul worker cache miss or invalid entry: %s\n' "$key"
        mkdir -p dist/cache "$(dirname "$output")"
        stage=$(mktemp -d "$output.build.XXXXXX")
        build_worker "$stage"
        manifest "$stage" > "$stage/manifest"
        worker_is_valid "$stage"
        rm -rf "$output"
        mv "$stage" "$output"
        ;;
    *) echo "usage: $0 --key | --prepare /absolute/cache/dir" >&2; exit 2 ;;
esac
