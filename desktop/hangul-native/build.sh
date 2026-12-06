#!/bin/sh
# Compile this private binary in a copy of the pinned rhwp Cargo workspace.
set -eu
if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
    echo "usage: $0 /path/to/rhwp-v0.9.0-source /path/to/gitdoc-hangul-native [/absolute/path/to/Skia-archive]" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
source=$(cd "$1" && pwd)
output=$2
grep -qx 'version = "0.9.0"' "$source/Cargo.toml"
stage=$(mktemp -d "${TMPDIR:-/tmp}/gitdoc-rhwp-build.XXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/source"
tar --exclude ./target --exclude ./.git -C "$source" -cf "$stage/source.tar" .
tar -C "$stage/source" -xf "$stage/source.tar"
rm "$stage/source.tar"
cp "$here/src/main.rs" "$stage/source/src/bin/gitdoc-hangul-native.rs"
cp "$here/src/draft.rs" "$stage/source/src/bin/draft.rs"
cp "$here/src/font_catalog.rs" "$stage/source/src/bin/font_catalog.rs"
cp "$here/src/body_insert.rs" "$stage/source/src/bin/body_insert.rs"
python3 - "$stage/source" "$here/editor-geometry.rs" <<'PY'
from pathlib import Path
import sys

workspace = Path(sys.argv[1])
path = workspace / "src/document_core/queries/rendering.rs"
source = path.read_text()
marker = "    pub fn build_page_layer_tree("
if "pub fn editor_page_geometry(" not in source:
    assert source.count(marker) == 1, "rhwp page tree API differs from v0.9.0"
    i = source.rindex("    ///", 0, source.index(marker))
    path.write_text(source[:i] + Path(sys.argv[2]).read_text() + "\n" + source[i:])
with (workspace / "Cargo.toml").open("a") as manifest:
    manifest.write('\n[[bin]]\nname = "gitdoc-hangul-native"\npath = "src/bin/gitdoc-hangul-native.rs"\n')
PY
target=aarch64-apple-darwin
build_target="${GITDOC_HANGUL_TARGET_DIR:-$stage/target}"
features=native-skia
if [ "$#" -eq 3 ]; then
    # Packaging supplies a verified archive. Fail if Skia cannot consume it.
    export SKIA_BINARIES_URL="file://$3"
    features="$features,skia-safe/no-compile"
fi
CARGO_TARGET_DIR="$build_target" CARGO_PROFILE_RELEASE_LTO=false CARGO_PROFILE_RELEASE_OPT_LEVEL=2 \
    "${CARGO:-cargo}" build --manifest-path "$stage/source/Cargo.toml" --locked --release \
    --target "$target" --features "$features" --bin gitdoc-hangul-native
install -m 0755 "$build_target/$target/release/gitdoc-hangul-native" "$output"
