"""Published MCP stdio server that agent registrations start. Tools live in gitdoc.entrypoints.mcp.server."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.entrypoints.mcp import server

if __name__ == "__main__":
    server.main()
else:
    sys.modules[__name__] = server
