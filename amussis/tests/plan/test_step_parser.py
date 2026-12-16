"""Plan step parsing and formatting through the public ``plan_ops`` facade."""

from __future__ import annotations

from amussis.engine.plan_ops import (
    format_steps,
    normalize_step,
    parse_steps_file,
    step_summary,
)


def test_parse_steps_file_parses_detail_and_refs() -> None:
    parsed = parse_steps_file(
        "\n".join(
            [
                "1. First task",
                "   Add detail line one.",
                "   Add detail line two.",
                "   Refs: issue-1, issue-2",
                "",
                "2. Second task",
                "   Refs: issue-3",
            ]
        )
    )

    assert len(parsed) == 2
    assert parsed[0]["title"] == "First task"
    assert parsed[0]["detail"] == "Add detail line one.\nAdd detail line two."
    assert parsed[0]["issue_refs"] == ["issue-1", "issue-2"]
    assert parsed[1]["title"] == "Second task"
    assert parsed[1]["issue_refs"] == ["issue-3"]


def test_format_steps_renders_done_detail_and_refs() -> None:
    rendered = format_steps(
        [
            {"title": "Do thing", "done": True, "detail": "line a\nline b", "issue_refs": ["x", "y"]},
            {"title": "Second step"},
        ]
    )

    assert "1. [x] Do thing" in rendered
    assert "   line a" in rendered
    assert "   line b" in rendered
    assert "   Refs: x, y" in rendered
    assert "2. Second step" in rendered


def test_normalize_step_and_summary_handle_structured_steps() -> None:
    assert normalize_step({"title": "world"}) == {"title": "world"}
    assert step_summary({"title": "world"}) == "world"


def test_parse_steps_file_appends_detail_and_resets_state_between_steps() -> None:
    parsed = parse_steps_file(
        "\n".join(
            [
                "1. Do thing",
                "   line one",
                "   line two",
                "2. Next task",
            ]
        )
    )

    assert parsed == [
        {"title": "Do thing", "detail": "line one\nline two"},
        {"title": "Next task"},
    ]


def test_parse_steps_file_parses_refs_and_detail_lines() -> None:
    parsed = parse_steps_file(
        "\n".join(
            [
                "1. Demo",
                "   Refs: a, b , c",
                "   additional detail",
            ]
        )
    )

    assert parsed[0]["issue_refs"] == ["a", "b", "c"]
    assert parsed[0]["detail"] == "additional detail"


def test_format_steps_handles_structured_and_invalid_steps() -> None:
    rendered = format_steps(
        [
            {
                "title": "Task",
                "done": True,
                "detail": "a\nb",
                "issue_refs": ["x"],
            }
        ]
    )

    assert rendered == "1. [x] Task\n   a\n   b\n   Refs: x\n"
    assert format_steps([{"title": "Task"}, 123]) == "1. Task\n\n"


def test_parse_steps_file_ignores_noise_before_first_header() -> None:
    parsed = parse_steps_file(
        "\n".join(
            [
                "noise line",
                "  still noise",
                "1. Real step",
                "   detail",
                "unindented ignored",
            ]
        )
    )

    assert parsed == [{"title": "Real step", "detail": "detail"}]
