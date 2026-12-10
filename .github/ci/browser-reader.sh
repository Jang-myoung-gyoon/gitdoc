#!/usr/bin/env bash
set -euo pipefail

deps=${GITDOC_BROWSER_DEPS:?expected browser dependency directory}
export PLAYWRIGHT_BROWSERS_PATH="$deps/chromium"
export NODE_PATH="$deps/node_modules"

case "${1:-}" in
    install)
        mkdir -p "$deps"
        python -m pip install --no-cache-dir -r requirements.txt -r requirements-mcp.txt
        npm install --prefix "$deps" --no-save --no-package-lock playwright@1.63.0
        node "$NODE_PATH/playwright/cli.js" install --with-deps chromium
        chmod -R a+rX "$deps"
        ;;
    test)
        python -B -m qa.engine_contracts.product_tests -- discover -s tests -p test_browser_workspace.py -v
        python -B -m qa.engine_contracts.product_tests --command -- \
            python -B -m qa.release.web.check_local_contract --wsgi
        python -B -m qa.engine_contracts.product_tests --command -- node tests/test_browser_scroll.cjs
        ;;
    *)
        printf 'Usage: %s install|test\n' "$0" >&2
        exit 2
        ;;
esac
