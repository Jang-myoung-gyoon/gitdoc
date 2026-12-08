"""Published ``python -m desktop.bridge`` launcher that the native window starts.

The operations and the JSON-lines loop live in gitdoc.entrypoints.desktop_bridge.server.
"""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.entrypoints.desktop_bridge import server

if __name__ == "__main__":
    server.main()
else:
    sys.modules[__name__] = server
