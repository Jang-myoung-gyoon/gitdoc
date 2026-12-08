"""Interface handlers for the CLI, local web, MCP and desktop bridge.

The existing interface modules remain at their published paths (docvers.py, app.py,
mcp_server.py, desktop/bridge.py) and reach revision writes through ``gitdoc.bootstrap``.
Their handlers move here in the interface migration step; entry points may import
``gitdoc.bootstrap`` and inner layers but no inner layer may import this package.
"""
