"""Shared fixtures for C# language tests."""

from __future__ import annotations

import pytest

import amussis.base.discovery.source as discovery_source_mod


@pytest.fixture
def patch_project_root(monkeypatch):
    """Patch project root via RuntimeContext so all consumers see the override."""
    from amussis.base.runtime_state import current_runtime_context

    ctx = current_runtime_context()

    def _patch(tmp_path):
        monkeypatch.setattr(ctx, "project_root", tmp_path)
        discovery_source_mod.clear_source_file_cache_for_tests()

    return _patch
