"""Shared ruff availability probe for ruff-backed Python detector tests."""

from __future__ import annotations

import importlib.util
import shutil

import pytest

RUFF_AVAILABLE = (
    shutil.which("ruff") is not None or importlib.util.find_spec("ruff") is not None
)
needs_ruff = pytest.mark.skipif(not RUFF_AVAILABLE, reason="ruff not installed")

__all__ = ["RUFF_AVAILABLE", "needs_ruff"]
