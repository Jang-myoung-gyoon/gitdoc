#!/usr/bin/env bash
set -euo pipefail

deps=${GITDOC_BROWSER_DEPS:?expected browser dependency directory}
export PLAYWRIGHT_BROWSERS_PATH="$deps/chromium"
export DOCVERS_RHWP="$deps/rhwp"
export NODE_PATH="$deps/node_modules"

case "${1:-}" in
    install)
        mkdir -p "$deps"
        python -m pip install --no-cache-dir -r requirements.txt -r requirements-mcp.txt openpyxl==3.1.5
        npm install --prefix "$deps" --no-save --no-package-lock playwright@1.63.0
        node "$NODE_PATH/playwright/cli.js" install --with-deps chromium
        temporary=$(mktemp -d)
        trap 'rm -rf "$temporary"' EXIT
        curl --fail --location --retry 3 -o "$temporary/rhwp.tar.gz" \
            https://github.com/edwardkim/rhwp/releases/download/v0.9.0/rhwp-v0.9.0-linux-x86_64.tar.gz
        echo "837910d858162537f3f04b35ae8f5ad65fb42cc8e3582b1e174ce605b6ac7952  $temporary/rhwp.tar.gz" | sha256sum --check
        mkdir "$deps/rhwp-distribution"
        tar -xzf "$temporary/rhwp.tar.gz" -C "$deps/rhwp-distribution"
        rhwp=$(find "$deps/rhwp-distribution" -type f -name rhwp -print -quit)
        test -x "$rhwp"
        ln -s "${rhwp#"$deps"/}" "$DOCVERS_RHWP"
        "$DOCVERS_RHWP" --version
        chmod -R a+rX "$deps"
        ;;
    test)
        python -m unittest discover -s tests -p test_browser_workspace.py -v
        node tests/test_browser_scroll.cjs
        ;;
    *)
        printf 'Usage: %s install|test\n' "$0" >&2
        exit 2
        ;;
esac
