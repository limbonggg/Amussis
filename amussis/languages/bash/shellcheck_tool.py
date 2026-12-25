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
from amussis.base.exec_resolution import UnsafeToolInvocationError, resolve_tool_path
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
    try:
        result = run_bounded(
            [shellcheck, "-f", "gcc", *files],
            cwd=root,
            scan_root=root,
            timeout=_TIMEOUT_SECONDS,
        )
    except UnsafeToolInvocationError as exc:
        print(f"shellcheck invocation refused: {exc}", file=sys.stderr)
        return 2
    if result.truncated:
        # The kept prefix is syntactically valid, so it would parse as a
        # complete report; the truncation flag is the only evidence it is
        # not. Forward no partial stdout and exit non-zero: the outer runner
        # records reduced coverage instead of trusting a cut-off report.
        print(
            "shellcheck output was truncated; refusing to report a partial result",
            file=sys.stderr,
        )
        return 2
    sys.stdout.write(result.stdout or "")
    sys.stderr.write(result.stderr or "")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
