"""Shared in-process CLI invocation for command contract tests."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

import amussis.cli as cli_mod


def invoke_main_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    *,
    cwd: Path,
    project: Path | None,
    argv: Sequence[str],
) -> int:
    """Run the real CLI in-process and return its exit code.

    ``cwd`` and ``project`` are separate so a test can scan a project root
    from an unrelated working directory via ``AMUSSIS_ROOT``.
    """
    monkeypatch.chdir(cwd)
    if project is not None:
        monkeypatch.setenv("AMUSSIS_ROOT", str(project))
    else:
        monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
    monkeypatch.setattr(sys, "argv", ["amussis", *argv])
    try:
        cli_mod.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0
