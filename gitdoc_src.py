"""Make the src/ product package importable from root entry points and compatibility modules.

Source checkouts and installed engine folders share the layout ``<root>/src/gitdoc``,
so the CLI, desktop bridge, local web and MCP server resolve the same package.
"""

import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parent / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
