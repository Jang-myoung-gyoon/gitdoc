# Reproduce GitDoc validation artifacts

Use macOS and a Python 3.12 virtual environment with the dependencies from
`requirements.txt`, `requirements-desktop.txt`, and `requirements-mcp.txt`.
Set `PYTHON` to that environment's absolute interpreter path. Run the setup
from the assigned checkout. Use a fresh fixture for each repetition.

```sh
repo=$PWD
base=8d8e72e8068f79aa0d08ba76b8dd26220045b5a2
fixture=$(mktemp -d "${TMPDIR:-/tmp}/gitdoc-artifacts.XXXXXX")
mkdir -p "$fixture/source" "$fixture/profile" "$fixture/test-tmp"
git archive "$base" | tar -xf - -C "$fixture/source"
# For a candidate comparison, run this loop before changing directories.
# for file in tests/test_branch_split.py tests/test_blank_documents.py \
#             tests/test_version_storage.py packaging/smoke.py; do
#   cp "$repo/$file" "$fixture/source/$file"
# done
cd "$fixture/source"
```

## Python tests

```sh
run_tests() {
  env -i PATH=/usr/bin:/bin HOME="$fixture/profile" TMPDIR="$fixture/test-tmp" \
    DOCVERS_DB="$fixture/qa.sqlite3" PYTHONDONTWRITEBYTECODE=1 \
    "$PYTHON" -m unittest discover -s tests "$@" -v
}
run_tests -p 'test_branch*.py'
run_tests -p 'test_version_storage.py'
run_tests -p 'test_desktop_review.py'
run_tests -p 'test_blank_documents.py' -k mcp
find . -name '*.pyc' -print | sort
find "$fixture/test-tmp" -type f -print
```

The tests create their own SQLite databases and sample documents under
`test-tmp/` and remove them at test teardown. At the baseline, the branch
split test's MCP stdio child wrote 30 bytecode files under `__pycache__/`
and `desktop/__pycache__/` on both runs. The MCP SDK filters inherited
environment variables, including `PYTHONDONTWRITEBYTECODE`, unless the test
includes them in the child environment. The candidate passes `-B` explicitly
to the test MCP subprocesses. The same commands left zero bytecode files
or temporary test files on both candidate runs. Twelve tests passed per
run. The Hangul MCP round trip requires `rhwp` and was skipped locally.

## macOS package assembly

```sh
mkdir "$fixture/native"
touch "$fixture/native/gitdoc-desktop" "$fixture/native/gitdoc-pdf"
printf 'synthetic archive\n' > "$fixture/sparkle.tar.xz"
GITDOC_NATIVE_DIR="$fixture/native" GITDOC_SPARKLE_ARCHIVE="$fixture/sparkle.tar.xz" \
  sh -x packaging/macos.sh --assemble-only > "$fixture/assemble.log" 2>&1
# Expected exit 1 from Sparkle archive verification.
find dist -print | sort
```

The intentionally invalid local archive keeps the assembly probe offline.
Both runs produced the same partial `dist/macos/GitDoc.app` layout,
including `Contents/Info.plist` and `Contents/Resources/GitDoc.icns`,
plus `dist/cache/`. The shell trace identifies the package assembler
as their producer. Native compilation, signing, disk image generation,
and Windows packaging were outside this probe.

## Installed package smoke check

Assemble a synthetic installation with the source engine, a copied Python
executable, and placeholder native binaries. Use `--skip-native` for this
fixture. A normally assembled package continues to use the full check.

```sh
install="$fixture/GitDoc.app"
app="$install/Contents/Resources/app"
runtime="$install/Contents/Resources/python"
mkdir -p "$app/desktop" "$install/Contents/MacOS" "$fixture/smoke-tmp"
cp ./*.py "$app/"
cp desktop/*.py "$app/desktop/"
cp -R gitdoc "$app/"
cp -R assets static templates "$app/"
cp desktop/Info.plist "$install/Contents/"
cp desktop/icons/GitDoc.icns "$install/Contents/Resources/"
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' desktop/native/Cargo.toml | head -n 1)
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $version" \
  -c "Set :CFBundleVersion $version" "$install/Contents/Info.plist"
printf '%s\n' "$version" > "$app/PACKAGED"
for binary in GitDoc gitdoc-ocr gitdoc-desktop gitdoc-pdf; do
  touch "$install/Contents/MacOS/$binary"
done
"$PYTHON" -B -m venv --copies "$runtime"
"$runtime/bin/python3" -B -m pip install -r requirements.txt \
  -r requirements-desktop.txt -r requirements-mcp.txt
TMPDIR="$fixture/smoke-tmp" "$runtime/bin/python3" -B packaging/smoke.py \
  "$app" "$install" --skip-native
# Force a failure after creating the synthetic database.
sed '/^    main()$/i\
    initialize()\
    raise SystemExit("synthetic smoke failure")
' desktop/bridge.py > "$app/desktop/bridge.py"
TMPDIR="$fixture/smoke-tmp" "$runtime/bin/python3" -B packaging/smoke.py \
  "$app" "$install" --skip-native
# Expected exit 1 from the bridge workspace request.
find "$fixture/smoke-tmp" -mindepth 1 -print
```

The successful smoke run checks persistence by writing the synthetic
document through the bridge and reading it back through the CLI. At the
baseline, both forced failures left
`gitdoc-smoke-home-*/Library/Application Support/GitDoc/documents.sqlite3`,
created by the bridge in a profile allocated by `packaging/smoke.py`.
The candidate prints its `gitdoc-smoke-*` profile path before the bridge
starts and removes the profile and samples together. The destination was
empty after both successful checks and both forced failures. Local smoke
verification used cached dependencies with lxml 6.2.1.
