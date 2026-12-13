"""Direct tests for honest labeled agent-guidance rendering."""

from __future__ import annotations

import amussis.app.commands.next.render as render_mod
import amussis.app.commands.next.render_nudges as nudges_mod
from amussis.base.output.agent_guidance import (
    SUBJECTIVE_REVIEW_GUIDANCE,
    print_agent_guidance,
)


def _rendered_guidance(out: str) -> str:
    """Guidance lines with labels stripped and wrapping rejoined."""
    lines = [
        line.removeprefix("amussis ─ ").strip()
        for line in out.splitlines()
        if line.startswith("amussis ─ ")
    ]
    return " ".join(" ".join(lines).split())


def test_print_agent_guidance_labels_every_line(capsys) -> None:
    print_agent_guidance("short message")
    out = capsys.readouterr().out

    lines = [line for line in out.splitlines() if line.strip()]
    assert lines
    # Every rendered line carries the tool-authorship label — no line
    # can be mistaken for a harness-rendered user turn.
    assert all(line.startswith("amussis ─ ") for line in lines)
    assert "short message" in out


def test_print_agent_guidance_renders_no_user_turn_box(capsys) -> None:
    print_agent_guidance("message body")
    out = capsys.readouterr().out

    for glyph in ("┌", "┐", "└", "┘", "│"):
        assert glyph not in out


def test_subjective_guidance_renders_identically_at_both_sites(capsys) -> None:
    """The rendered item and the resolution hint share one guidance source."""
    expected = " ".join(SUBJECTIVE_REVIEW_GUIDANCE.split())

    render_mod._render_subjective_dimension(
        {
            "detail": {
                "dimension_name": "readability",
                "strict_score": 72.0,
            },
            "primary_command": "amussis review --prepare",
        },
        explain=False,
    )
    assert expected in _rendered_guidance(capsys.readouterr().out)

    nudges_mod.render_single_item_resolution_hint(
        [
            {
                "id": "subjective_review::readability",
                "kind": "issue",
                "work_item_kind": "assessment_request",
                "detail": {"dimension": "readability"},
                "primary_command": (
                    "amussis review --prepare --dimensions readability"
                ),
            }
        ]
    )
    assert expected in _rendered_guidance(capsys.readouterr().out)


def test_print_agent_guidance_wraps_long_text(capsys) -> None:
    text = (
        "This is a deliberately long sentence that should wrap across "
        "multiple lines, each carrying the label prefix so the wrapping "
        "never invents unlabeled lines."
    )
    print_agent_guidance(text)
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]

    assert len(lines) >= 3
    assert "deliberately long sentence" in out
    assert all(line.startswith("amussis ─ ") for line in lines)
