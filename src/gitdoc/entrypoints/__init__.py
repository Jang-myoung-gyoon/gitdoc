"""Interface handlers for the CLI, local web, MCP and desktop bridge.

``cli``, ``web``, ``mcp`` and ``desktop_bridge`` own the argument parser, Flask routes and
resources, MCP tool schemas and the JSON-lines loop. The published launchers (``docvers.py``,
``app.py``, ``mcp_server.py``, ``desktop/bridge.py``) only delegate here. Entry points may import
``gitdoc.bootstrap`` and inner layers, but no inner layer may import this package. Revision
workflows (history, comparison, branches, restore) go through the ``gitdoc.bootstrap`` use cases,
and format previews and exports go through ``gitdoc.entrypoints.formats``. Interface modules own
protocol-specific errors and results.

Handlers still call the engine modules at the root of the source checkout or installed engine
folder (``store``, ``editing``, ``preview`` …). The layout is the same in both places
(``<root>/src/gitdoc``), so the root is added to the import path when an entry point is
started as ``python -m gitdoc.entrypoints.<name>``.
"""

import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[3]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.append(str(ENGINE_ROOT))
