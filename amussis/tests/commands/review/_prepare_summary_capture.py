"""Shared capture helper for prepare-summary output tests."""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

import amussis.app.commands.review.prepare as prepare_mod


def capture_prepare_summary(data: dict, *, retrospective: bool = False) -> str:
    """Run ``_print_prepare_summary`` on *data* and return stdout."""
    out = io.StringIO()
    with redirect_stdout(out):
        prepare_mod._print_prepare_summary(
            data,
            next_command="amussis review --import issues.json",
            retrospective=retrospective,
            blind_path=Path(".amussis/blind.json"),
        )
    return out.getvalue()
