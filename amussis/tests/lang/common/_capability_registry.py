"""Shared fixture restoring capability registries after probe tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from amussis.languages._framework.generic_support import capabilities


@pytest.fixture
def restore_capability_registries() -> Iterator[None]:
    """Restore tool-label / spec-ownership registries after a probe test.

    ``generic_lang`` writes ``capabilities._TOOL_LABELS`` and
    ``capabilities._SPEC_OWNERS`` keyed on the plugin name. The shared
    ``clean_generic_registry`` fixture restores the language / detector /
    policy / hook registries but not these two, so a test that re-registers a
    real plugin name would otherwise leak its synthetic tool label into every
    later test in the process.
    """
    labels = dict(capabilities._TOOL_LABELS)
    owners = dict(capabilities._SPEC_OWNERS)
    yield
    capabilities._TOOL_LABELS.clear()
    capabilities._TOOL_LABELS.update(labels)
    capabilities._SPEC_OWNERS.clear()
    capabilities._SPEC_OWNERS.update(owners)
