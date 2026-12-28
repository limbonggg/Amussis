"""Shared command-runtime stub for plan command tests."""

from __future__ import annotations

from types import SimpleNamespace

import amussis.app.commands.plan.cmd as plan_cmd


def install_plan_runtime(
    monkeypatch, *, last_scan: str | None = "2025-01-01"
) -> None:
    """Install a minimal ``command_runtime`` stub for ``cmd_plan_output``."""
    monkeypatch.setattr(
        plan_cmd,
        "command_runtime",
        lambda args: SimpleNamespace(
            state={"issues": {}, "last_scan": last_scan},
            config={},
        ),
    )
