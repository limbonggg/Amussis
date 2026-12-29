"""Direct tests for review parser group builder."""

from __future__ import annotations

import argparse

import amussis.app.cli_support.parser_groups_admin_review as review_group_mod
from amussis.tests.commands._parser_group_test_helpers import parse_command


def test_add_review_parser_registers_review_command_with_core_flags() -> None:
    args = parse_command(
        review_group_mod._add_review_parser,
        ["review", "--prepare", "--dimensions", "naming_quality"],
    )
    assert args.command == "review"
    assert args.prepare is True
    assert args.dimensions == "naming_quality"


def test_add_review_parser_invokes_each_option_group_builder_once(monkeypatch) -> None:
    parser = argparse.ArgumentParser(prog="amussis")
    sub = parser.add_subparsers(dest="command")
    calls: list[str] = []

    monkeypatch.setattr(
        review_group_mod,
        "_add_core_options",
        lambda p: calls.append("core"),
    )
    monkeypatch.setattr(
        review_group_mod,
        "_add_trust_options",
        lambda p: calls.append("trust"),
    )
    monkeypatch.setattr(
        review_group_mod,
        "_add_postprocessing_options",
        lambda p: calls.append("post"),
    )

    review_group_mod._add_review_parser(sub)
    assert calls == ["core", "trust", "post"]
    assert len(calls) == 3
    assert calls[0] == "core"
    assert calls[-1] == "post"
    assert "trust" in calls
