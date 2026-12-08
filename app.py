"""Published local web launcher that browser_viewer starts. Routes live in gitdoc.entrypoints.web.app."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.entrypoints.web import app

if __name__ == "__main__":
    app.main()
else:
    sys.modules[__name__] = app
