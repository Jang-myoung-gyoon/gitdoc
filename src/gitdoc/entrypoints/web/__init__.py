"""Loopback browser interface: Flask routes (``app``), the optional Axum launcher
(``local_web``), and the ``templates/`` and ``static/`` resources the routes serve.

The published ``app.py`` launcher and ``python -m gitdoc.entrypoints.web`` both run ``app.main``.
The Rust Axum front end lives in ``apps/local-web`` and forwards to this Flask application.
"""
