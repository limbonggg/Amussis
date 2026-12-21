"""The strategize command the dashboard prints must be copy-pasteable.

The Ingest line renders ``triage_manual_stage_command("strategize")``. It used
to double-quote the JSON example (``'"{"score_trend":...}"'``), so the pasted
argument kept the outer quotes and failed JSON parsing, and it omitted the
required guidance fields, so even unquoted it failed the briefing gate.
"""

from __future__ import annotations

import json
import shlex

from amussis.app.cli_support.parser import create_parser
from amussis.engine._plan.triage.playbook import triage_manual_stage_command

_REQUIRED_BRIEFING_FIELDS = (
    "score_trend",
    "debt_trend",
    "executive_summary",
    "observe_guidance",
    "reflect_guidance",
    "organize_guidance",
    "sense_check_guidance",
)


def test_strategize_manual_command_is_shell_safe_and_complete() -> None:
    command = triage_manual_stage_command("strategize")
    assert '"' not in command

    tokens = shlex.split(command)
    assert tokens[:3] == ["amussis", "plan", "triage"]

    args = create_parser(langs=[], detector_names=[]).parse_args(tokens[1:])
    assert args.stage == "strategize"

    if args.report is not None:
        briefing = json.loads(args.report)
        assert not [
            field
            for field in _REQUIRED_BRIEFING_FIELDS
            if not briefing.get(field)
        ]
        assert briefing.get("focus_dimensions")
    else:
        assert args.report_file
