"""Tests for --no-budget flag on show command."""

from __future__ import annotations

import argparse

from amussis.app.commands.show.scope import resolve_noise
from amussis.base.config import ConfigView


class TestNoBudgetFlag:
    def test_no_budget_returns_all_issues(self):
        """When no_budget=True, all matches are surfaced and nothing is hidden."""
        matches = [
            {"id": f"f{i}", "detector": "review", "summary": f"issue {i}"}
            for i in range(50)
        ]
        surfaced, hidden, budget, global_budget, warning = resolve_noise(
            ConfigView.from_mapping({}),
            matches,
            no_budget=True,
        )
        assert len(surfaced) == 50
        assert hidden == {}
        assert budget == 0
        assert global_budget == 0
        assert warning is None

    def test_no_budget_flag_parsed(self):
        """The --no-budget flag is parsed correctly by argparse."""
        from amussis.app.cli_support.parser_groups import _add_show_parser

        parent = argparse.ArgumentParser()
        sub = parent.add_subparsers()
        _add_show_parser(sub)

        args = parent.parse_args(["show", "review", "--no-budget"])
        assert getattr(args, "no_budget", False) is True

    def test_default_budget_still_applies(self):
        """Without no_budget, the normal budget logic runs."""
        matches = [
            {"id": f"f{i}", "detector": "review", "summary": f"issue {i}"}
            for i in range(50)
        ]
        surfaced, hidden, budget, global_budget, warning = resolve_noise(
            ConfigView.from_mapping({}),
            matches,
        )
        assert len(surfaced) == 10
        assert hidden == {"review": 40}
        assert budget == 10
        assert global_budget == 0
        assert warning is None
