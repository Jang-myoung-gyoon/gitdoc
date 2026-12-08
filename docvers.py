"""Published docvers command. The parser and handlers live in gitdoc.entrypoints.cli.commands."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.entrypoints.cli import commands

if __name__ == "__main__":
    sys.exit(commands.main())
else:
    sys.modules[__name__] = commands
