#!/usr/bin/env bash
set -euo pipefail

deps=${GITDOC_BROWSER_DEPS:?expected browser dependency directory}
export PLAYWRIGHT_BROWSERS_PATH="$deps/chromium"
export NODE_PATH="$deps/node_modules"

product_check() {
    local name=$1
    shift
    local evidence=()
    if [[ -n "${DOCVERS_QA_ARTIFACTS:-}" ]]; then
        evidence=(--evidence "$DOCVERS_QA_ARTIFACTS/$name-engine-audit.json")
    fi
    python -B -m qa.engine_contracts.product_tests "${evidence[@]}" "$@"
}

case "${1:-}" in
    install)
        mkdir -p "$deps"
        python -m pip install --no-cache-dir -r requirements.txt -r requirements-mcp.txt
        npm install --prefix "$deps" --no-save --no-package-lock playwright@1.63.0
        node "$NODE_PATH/playwright/cli.js" install --with-deps chromium
        chmod -R a+rX "$deps"
        ;;
    test)
        product_check browser-workspace -- discover -s tests -p test_browser_workspace.py -v
        product_check browser-wsgi --command -- \
            python -B -m qa.release.web.check_local_contract --wsgi
        product_check browser-scroll --command -- node tests/test_browser_scroll.cjs
        ;;
    *)
        printf 'Usage: %s install|test\n' "$0" >&2
        exit 2
        ;;
esac
