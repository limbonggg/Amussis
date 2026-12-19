"""Run shellcheck over discovered shell sources as a direct argv.

Launched by the bash plugin's tool spec via
:func:`amussis.languages._framework.generic_parts.tool_runner.python_module_launcher`
so no shell, pipeline or ``xargs`` participates in resolving executables:
the scanned tree is the working directory, and a shell would resolve
secondary commands (``find``, ``xargs``, ``shellcheck``) from it.
"""

from __future__ import annotations

import sys
from pathlib import Path

from amussis.base.discovery.source import find_source_files
from amussis.base.exec_resolution import resolve_tool_path
from amussis.base.process_runner import run_bounded

_TIMEOUT_SECONDS = 120


def main() -> int:
    root = Path.cwd()
    shellcheck = resolve_tool_path("shellcheck", root)
    if shellcheck is None:
        print(
            "shellcheck not found on PATH outside the project root",
            file=sys.stderr,
        )
        return 127
    files = find_source_files(".", [".sh", ".bash"])
    if not files:
        return 0
    result = run_bounded(
        [shellcheck, "-f", "gcc", *files],
        cwd=root,
        scan_root=root,
        timeout=_TIMEOUT_SECONDS,
    )
    sys.stdout.write(result.stdout or "")
    sys.stderr.write(result.stderr or "")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
