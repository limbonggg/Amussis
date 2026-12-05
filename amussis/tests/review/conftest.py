"""Shared pytest fixtures for review tests."""

from __future__ import annotations

import pytest

import amussis.app.commands.review.importing.cmd as review_import_cmd
import amussis.app.commands.review.importing.plan_sync as review_import_plan_sync
import amussis.engine._plan.persistence as plan_persistence
import amussis.engine.plan_state as plan_mod
from amussis.tests.review.shared_review_fixtures import (
    empty_state,
    mock_lang,
    mock_lang_with_zones,
    sample_issues_data,
    state_with_issues,
)


@pytest.fixture(autouse=True)
def _isolate_plan(monkeypatch):
    """Prevent review tests from touching the real .amussis/plan.json.

    The review import modules bind ``has_living_plan`` into their own
    namespaces at import time, so patching the source module alone leaves those
    call sites reading the developer's plan. Patch every alias.
    """
    for module in (
        plan_persistence,
        plan_mod,
        review_import_cmd,
        review_import_plan_sync,
    ):
        monkeypatch.setattr(
            module, "has_living_plan", lambda *_args, **_kwargs: False
        )


__all__ = [
    "empty_state",
    "mock_lang",
    "mock_lang_with_zones",
    "sample_issues_data",
    "state_with_issues",
]
