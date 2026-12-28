"""Shared monkeypatch helpers for visualization output tests."""

from __future__ import annotations

import pytest


def _raise_disk_full(_path, _text):
    raise OSError("disk full")


def stub_visualization_scan(
    monkeypatch: pytest.MonkeyPatch,
    *,
    files: list[dict] | None = None,
) -> None:
    """Keep visualization generation from reading real scan state."""
    monkeypatch.setattr(
        "amussis.app.output.visualize._collect_file_data",
        lambda _path, _lang=None: [] if files is None else files,
    )
    monkeypatch.setattr(
        "amussis.app.output.visualize._build_dep_graph_for_path",
        lambda _path, _lang=None: {},
    )


def stub_failing_visualization_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stub visualization inputs and fail the output write with disk full."""
    stub_visualization_scan(monkeypatch)
    monkeypatch.setattr(
        "amussis.app.output.visualize.safe_write_text",
        _raise_disk_full,
    )
