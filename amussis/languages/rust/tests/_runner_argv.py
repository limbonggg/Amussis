"""Render runner argv for assertions independently of executable resolution."""

from __future__ import annotations

from pathlib import Path


def argv_text(args: list[str]) -> str:
    """Return a runner argv as a command string for assertions.

    ``resolve_command_argv`` rewrites ``argv[0]`` to the absolute path of the
    resolved binary on Windows (PATHEXT lookup for shims such as ``cargo.EXE``,
    #714), so the program name is reduced to its stem here.  Assertions keep
    pinning the subcommand and flags they exist to protect while staying
    platform-independent.
    """
    if args[:2] == ["/bin/sh", "-lc"]:
        return args[2]
    return " ".join([Path(args[0]).stem, *args[1:]])
