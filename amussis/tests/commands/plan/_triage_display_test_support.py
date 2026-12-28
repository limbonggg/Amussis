"""Shared monkeypatch helpers for triage display rendering tests."""

from __future__ import annotations

from typing import Any


def patch_display_helpers(
    monkeypatch: Any,
    module: Any,
    *,
    shorten_issue_ids: bool = False,
) -> None:
    """Patch a triage display module's terminal helpers to plain text."""
    monkeypatch.setattr(module, "colorize", lambda text, _style: text)
    if shorten_issue_ids:
        monkeypatch.setattr(module, "short_issue_id", lambda fid: fid.split("::")[-1])


__all__ = ["patch_display_helpers"]
