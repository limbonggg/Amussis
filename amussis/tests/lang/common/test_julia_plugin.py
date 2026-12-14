"""Julia plugin must not register a source-mutating formatter tool.

JuliaFormatter's ``format(".")`` rewrites user source in place, which a
read-only scan must never do outside autofix/rollback. Julia therefore
registers tool-less: no detect command, no tool phase, and its capability
report honestly lists linting as missing.
"""

from __future__ import annotations

from amussis.languages import get_lang
from amussis.languages._framework.generic_support.capabilities import (
    capability_report,
    tool_phase_labels,
)


def test_julia_registers_no_formatter_detect_command() -> None:
    cfg = get_lang("julia")
    assert "julia_format" not in cfg.detect_commands
    assert not cfg.detect_commands


def test_julia_registers_no_formatter_tool_phase() -> None:
    cfg = get_lang("julia")
    labels = [phase.label for phase in cfg.phases]
    assert "JuliaFormatter" not in labels
    assert tool_phase_labels(cfg) == ()


def test_julia_loads_and_reports_linting_missing() -> None:
    cfg = get_lang("julia")
    report = capability_report(cfg)
    assert report is not None
    _present, missing = report
    assert "linting" in missing
