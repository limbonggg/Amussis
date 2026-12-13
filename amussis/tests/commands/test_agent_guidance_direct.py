"""Direct tests for honest labeled agent-guidance rendering."""

from __future__ import annotations

from amussis.base.output.agent_guidance import print_agent_guidance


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
