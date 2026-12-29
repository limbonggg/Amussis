"""Shared state builders for status-command tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import amussis.app.commands.status.cmd as status_cmd_mod
from amussis.base.config import ConfigView
from amussis.state_io import empty_state

SCAN_TIME = "2026-01-01T00:00:00+00:00"


def make_runtime(
    *, state: dict | None = None, config: dict | None = None
) -> SimpleNamespace:
    """The command runtime stub shared by status-command tests."""
    raw_config = config if config is not None else {}
    return SimpleNamespace(
        state=state if state is not None else empty_state(),
        config=raw_config,
        settings=ConfigView.from_mapping(raw_config),
        state_path=None,
    )


def scan_entry(scan_count: int = 1) -> dict:
    """The persisted metadata a completed scan writes for one language."""
    return {
        "scan_count": scan_count,
        "last_scan": SCAN_TIME,
        "scan_path": ".",
    }


def scan_metadata(lang: str = "python", *, scan_count: int = 1) -> dict:
    """Persisted scan metadata holding one completed language scan."""
    return {"source": "scan", lang: scan_entry(scan_count)}


def open_smell_record(fid: str, lang: str, file: str) -> dict:
    """One open tier-3 smells work item in persisted state shape."""
    return {
        "id": fid,
        "detector": "smells",
        "file": file,
        "lang": lang,
        "status": "open",
        "tier": 3,
    }


def stub_status_command(
    monkeypatch: Any,
    state: dict | None = None,
    config: dict | None = None,
    *,
    runtime: SimpleNamespace | None = None,
    scorecard: list[dict] | None = None,
    suppression: dict | None = None,
    gate: Any = None,
) -> SimpleNamespace:
    """Stub the status command's runtime and reporting collaborators."""
    if runtime is not None and (state is not None or config is not None):
        raise ValueError("runtime cannot be combined with state or config")
    resolved = (
        runtime if runtime is not None else make_runtime(state=state, config=config)
    )
    patches: dict[str, Any] = {
        "command_runtime": lambda _args, **_kwargs: resolved,
        "scorecard_dimensions_payload": lambda *_args, **_kwargs: (
            [] if scorecard is None else scorecard
        ),
        "suppression_metrics": lambda _state: (
            {} if suppression is None else suppression
        ),
        "require_issue_inventory": gate if gate is not None else (lambda _state: None),
    }
    for attr, replacement in patches.items():
        monkeypatch.setattr(status_cmd_mod, attr, replacement)
    return resolved
