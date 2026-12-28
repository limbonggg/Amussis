"""Shared ``cmd_review`` runtime stubs for flag tests."""

from __future__ import annotations

from types import SimpleNamespace

import amussis.app.commands.review.cmd as review_cmd
from amussis.base.config import ConfigView


def stub_review_runtime(monkeypatch) -> None:
    """Replace the review command runtime and language resolution with stubs."""
    monkeypatch.setattr(
        review_cmd,
        "command_runtime",
        lambda _args, **_kwargs: SimpleNamespace(
            state_path=None,
            state={},
            config={},
            settings=ConfigView.from_mapping({}),
        ),
    )
    monkeypatch.setattr(
        review_cmd,
        "resolve_lang",
        lambda _args, **_kwargs: SimpleNamespace(name="python"),
    )
