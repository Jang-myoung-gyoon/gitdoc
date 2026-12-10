"""JSON-lines interface for the native GitDoc window: operation handlers and the stdio loop
(``server``).

The Rust desktop app starts ``python -m desktop.bridge``; that published launcher and
``python -m gitdoc.entrypoints.desktop_bridge`` both run ``server.main``.
"""
