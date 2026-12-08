"""GitDoc product package.

Dependencies point inward only:

* ``domain`` holds business rules and imports nothing outside itself and the standard library.
* ``application`` holds use cases (``use_cases``) and the ports they need (``ports``).
* ``adapters`` implement ports with SQLite storage (``storage``) and the file and format
  engines (``documents``).
* ``entrypoints`` hosts interface handlers; ``bootstrap`` is the only place that assembles
  use cases with concrete adapters for the existing CLI, local web, MCP and desktop bridge.
"""
