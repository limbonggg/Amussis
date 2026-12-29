"""Shared holistic investigation-context fixtures for review context tests."""

from __future__ import annotations

from typing import Any


def investigation_context(**overrides: Any) -> dict:
    """Return a complete investigation context with the standard sections."""
    ctx: dict[str, Any] = {
        "architecture": {},
        "coupling": {},
        "conventions": {},
        "errors": {"strategy_by_directory": {}},
        "abstractions": {"util_files": []},
        "dependencies": {},
        "testing": {},
        "api_surface": {},
        "structure": {},
    }
    ctx.update(overrides)
    return ctx


def peripheral_root_structure() -> dict:
    """Return a structure section with one peripheral root file."""
    return {
        "root_files": [
            {
                "file": "visualize.py",
                "loc": 300,
                "fan_in": 1,
                "fan_out": 3,
                "role": "peripheral",
            },
        ],
        "directory_profiles": {},
    }
