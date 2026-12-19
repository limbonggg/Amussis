"""Parser wiring for gate, trend, and state subcommands."""

from __future__ import annotations

import pytest

from amussis.cli import create_parser


def test_gate_parser_wires_policy_thresholds_state_and_output() -> None:
    args = create_parser().parse_args(
        [
            "gate",
            "--policy",
            ".amussis/gate.json",
            "--min-strict",
            "85",
            "--min-objective",
            "70",
            "--max-t1",
            "2",
            "--max-open",
            "10",
            "--max-coverage-warnings",
            "1",
            "--state",
            ".amussis/state-python.json",
            "--format",
            "json",
        ]
    )
    assert args.command == "gate"
    assert args.policy == ".amussis/gate.json"
    assert args.min_strict == 85.0
    assert args.min_objective == 70.0
    assert args.max_t1 == 2
    assert args.max_open == 10
    assert args.max_coverage_warnings == 1
    assert args.state == ".amussis/state-python.json"
    assert args.format == "json"


def test_trend_parser_wires_window_state_and_json_flag() -> None:
    args = create_parser().parse_args(
        ["trend", "--window", "5", "--state", ".amussis/state-python.json", "--json"]
    )
    assert args.command == "trend"
    assert args.window == 5
    assert args.state == ".amussis/state-python.json"
    assert args.json is True


def test_state_parser_wires_parent_and_subcommand_state_flag() -> None:
    parent_args = create_parser().parse_args(
        ["state", "--state", ".amussis/state-python.json", "stats", "--json"]
    )
    assert parent_args.command == "state"
    assert parent_args.state_action == "stats"
    assert parent_args.state == ".amussis/state-python.json"
    assert parent_args.json is True

    sub_args = create_parser().parse_args(
        [
            "state",
            "migrate",
            "--state",
            ".amussis/state-python.json",
            "--to",
            "sqlite",
            "--force",
        ]
    )
    assert sub_args.command == "state"
    assert sub_args.state_action == "migrate"
    assert sub_args.state == ".amussis/state-python.json"
    assert sub_args.to == "sqlite"
    assert sub_args.force is True
    assert sub_args.compact is False


def test_review_parser_wires_init_key_and_dimension_trust_flags() -> None:
    args = create_parser().parse_args(
        [
            "review",
            "--init-key",
            "--force",
            "--trust-dimensions",
            ".amussis/dimensions.json",
            "--untrust-dimensions",
            ".amussis/old-dimensions.json",
        ]
    )
    assert args.command == "review"
    assert args.init_key is True
    assert args.force is True
    assert args.trust_dimensions == ".amussis/dimensions.json"
    assert args.untrust_dimensions == ".amussis/old-dimensions.json"


def test_state_parser_requires_action_and_valid_target_backend() -> None:
    parser = create_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["state"])
    with pytest.raises(SystemExit):
        parser.parse_args(["state", "migrate", "--to", "yaml"])
