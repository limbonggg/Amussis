"""The strategize command the dashboard prints must be copy-pasteable.

The Ingest line renders ``triage_manual_stage_command("strategize")``. It used
to double-quote the JSON example (``'"{"score_trend":...}"'``), so the pasted
argument kept the outer quotes and failed JSON parsing. It then pointed at a
``strategist-briefing.json`` file the operator was never told to create; the
command now uses the documented inline ``--report`` placeholder instead.
"""

from __future__ import annotations

import shlex

from amussis.app.cli_support.parser import create_parser
from amussis.engine._plan.triage.playbook import triage_manual_stage_command


def test_strategize_manual_command_uses_inline_placeholder_not_missing_file() -> None:
    command = triage_manual_stage_command("strategize")

    tokens = shlex.split(command)
    assert tokens[:3] == ["amussis", "plan", "triage"]

    args = create_parser(langs=[], detector_names=[]).parse_args(tokens[1:])
    assert args.stage == "strategize"
    assert args.report_file is None
    assert args.report is not None
    assert args.report.startswith("<") and args.report.endswith(">")
    assert "strategist-briefing.json" not in command
