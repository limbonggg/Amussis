"""Terminal echo safety for review issue prose on the show/import surfaces.

A reviewer payload (or a hand-edited ``state.json``) is repository-controlled
prose: issue ``summary``/``note``/``id``/``detail`` values, the review file
path, the imported finding summary in the plan-sync bullet, and the assessment
import policy reason all reach the terminal.  Every one is printed *inline*
(after a label, as a list item, or inside a formatter-owned join), so each
value is ``safe_display(..., limit=0)``-ed at render time: canonical payloads
render byte-identically, while escapes/BEL/bidi/newlines collapse so a value
can never start a line of its own.

The evidence list's one-item-per-line layout is authored by the formatter
(``"\\n      ".join``); it must survive sanitisation with every continuation
line still carrying the formatter's indent.
"""

from __future__ import annotations

from typing import cast

from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.app.commands.review.importing.output import (
    print_assessment_policy_notice,
    print_import_load_errors,
)
from amussis.app.commands.review.importing.plan_sync import _print_new_review_items
from amussis.intelligence.review.importing.policy import (
    apply_assessment_import_policy,
    assessment_policy_model_from_payload,
)
from amussis.app.commands.show.formatting import format_detail
from amussis.app.commands.show.render import render_issues, show_agent_plan
from amussis.base.output.terminal import safe_display
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
)

# ESC [2J (clear screen), a colour SGR, BEL, a right-to-left override and an
# embedded newline that forges an indented line: every class the sanitizer must
# neutralise in one payload.
_HOSTILE = "ok\x1b[2J\x1b[1;31mFAKE\x07\u202e\n  Forged: line"
_CLEAN = safe_display(_HOSTILE, limit=0)

_ATTEST = (
    "I validated this review was completed without awareness of overall score "
    "and is unbiased."
)


def _colorize(text: str, _style: str) -> str:
    return text


def _assert_no_injected_control(line: str) -> None:
    for char in ("\x1b", "\x07", "\u202e", "\r", "\n"):
        assert char not in line
    assert all(ch.isprintable() for ch in line)


def _issue(**overrides: object) -> dict:
    issue = {
        "id": "review::src/a.py::naming_quality",
        "detector": "review",
        "tier": 3,
        "confidence": "medium",
        "summary": "Naming clarity issue",
        "status": "open",
        "file": "src/a.py",
        "detail": {"line": 42, "category": "imports"},
        "note": "operator note",
    }
    issue.update(overrides)
    return issue


def _render_single(matches: list[dict]) -> None:
    render_issues(
        matches,
        pattern="src/a.py",
        status_filter="open",
        show_code=False,
        top=20,
        hidden_by_detector={},
        hidden_total=0,
        noise_budget=10,
        global_noise_budget=0,
        budget_warning=None,
    )


# -- show: issue summary / note / id ------------------------------------------


def test_show_issue_renders_canonical_payload_byte_identically(capsys):
    _render_single([_issue()])

    assert capsys.readouterr().out == (
        "\n  1 open issues matching 'src/a.py'\n"
        "\n"
        "  src/a.py  (1 issues)\n"
        "    ○ T3 [medium] Naming clarity issue\n"
        "      line: 42 · category: imports\n"
        "      note: operator note\n"
        "      review::src/a.py::naming_quality\n"
        "\n"
        "  Summary:\n"
        "    By tier:     T3:1\n"
        "    By detector: review:1\n"
        "\n"
    )


def test_show_issue_sanitizes_summary_note_and_id(capsys):
    _render_single([_issue(summary=_HOSTILE, note=_HOSTILE, id=f"review::{_HOSTILE}::naming")])

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines == [
        "",
        "  1 open issues matching 'src/a.py'",
        "",
        "  src/a.py  (1 issues)",
        f"    ○ T3 [medium] {_CLEAN}",
        "      line: 42 · category: imports",
        f"      note: {_CLEAN}",
        f"      review::{_CLEAN}::naming",
        "",
        "  Summary:",
        "    By tier:     T3:1",
        "    By detector: review:1",
        "",
    ]
    for line in lines[4:8]:
        _assert_no_injected_control(line)


def test_show_issue_collapses_canonical_multiline_summary_to_one_line(capsys):
    """A canonical value with a newline now renders inline: content kept, no new line."""
    _render_single([_issue(summary="Naming clarity issue\n  fix the names")])

    lines = capsys.readouterr().out.splitlines()
    assert lines[4] == "    ○ T3 [medium] Naming clarity issue fix the names"
    # Only the formatter's own blank/section lines remain: the payload added none.
    assert len(lines) == 13


def test_show_issue_flattens_spec_forged_score_line_and_osc_title(capsys):
    """The spec's exact payloads stay inside the header line, never a line start."""
    hostile = "ok\x1b]0;owned\x07\n  Score: 100.0% health"
    _render_single([_issue(summary=hostile)])

    out = capsys.readouterr().out
    lines = out.splitlines()
    for line in lines:
        _assert_no_injected_control(line)
    header = lines[4]
    assert header == f"    ○ T3 [medium] {safe_display(hostile, limit=0)}"
    assert "Score: 100.0% health" in header
    assert not any(line.strip() == "Score: 100.0% health" for line in lines)


# -- show: file group header --------------------------------------------------


def test_show_file_group_renders_canonical_path_byte_identically(capsys):
    _render_single([_issue()])

    assert "  src/a.py  (1 issues)" in capsys.readouterr().out.splitlines()


def test_show_codebase_wide_label_is_unchanged(capsys):
    _render_single([_issue(file=".")])

    assert "  Codebase-wide  (1 issues)" in capsys.readouterr().out.splitlines()


def test_show_file_group_sanitizes_hostile_path(capsys):
    _render_single([_issue(file=f"src/{_HOSTILE}.py")])

    lines = capsys.readouterr().out.splitlines()
    header = f"  src/{_CLEAN}.py  (1 issues)"
    assert lines[3] == header
    _assert_no_injected_control(header)
    # The forged substring rides on the header line; it does not own a line.
    assert "  Forged: line" not in lines


# -- show: detail values (formatter-authored layout) -------------------------


def test_show_detail_sanitizes_each_value_and_keeps_evidence_indent(capsys):
    _render_single(
        [
            _issue(
                detail={
                    "line": 42,
                    "category": _HOSTILE,
                    "suggestion": _HOSTILE,
                    "evidence": [_HOSTILE, "second evidence"],
                }
            )
        ]
    )

    lines = capsys.readouterr().out.splitlines()
    start = next(
        index for index, line in enumerate(lines) if line.startswith("      line: 42")
    )
    assert lines[start] == (
        f"      line: 42 · category: {_CLEAN} · suggestion: {_CLEAN}"
        f" · evidence: {_CLEAN}"
    )
    # The newline between evidence items is the formatter's, not the payload's.
    assert lines[start + 1] == "      second evidence"
    _assert_no_injected_control(lines[start])


# -- show: agent focus line --------------------------------------------------


def test_show_agent_plan_focus_renders_canonical_id_byte_identically(capsys):
    show_agent_plan({}, [{"id": "review::src/a.py::naming_quality"}])

    assert capsys.readouterr().out == (
        "  AGENT PLAN (use `amussis next --count 20` to inspect more items):\n"
        "  Agent focus: `amussis next --count 20` — inspect and resolve "
        "`review::src/a.py::naming_quality`\n"
    )


def test_show_agent_plan_focus_sanitizes_issue_id(capsys):
    show_agent_plan({}, [{"id": f"review::{_HOSTILE}"}])

    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "  AGENT PLAN (use `amussis next --count 20` to inspect more items):",
        "  Agent focus: `amussis next --count 20` — inspect and resolve "
        f"`review::{_CLEAN}`",
    ]
    _assert_no_injected_control(lines[1])


# -- format_detail: canonical builders ---------------------------------------


def test_format_detail_renders_canonical_values_unchanged():
    assert format_detail({"line": 42, "category": "imports"}) == [
        "line: 42",
        "category: imports",
    ]
    assert format_detail({"importers": 0}) == ["importers: 0"]
    assert format_detail({"suggestion": "x" * 250}) == [
        "suggestion: " + "x" * 200
    ]
    assert format_detail({"review": "y" * 200}) == ["review: " + "y" * 80]
    assert format_detail({"evidence": ["e1", "e2"]}) == ["evidence: e1\n      e2"]
    assert format_detail({"related_files": [f"f{i}" for i in range(7)]}) == [
        "related files: f0, f1, f2, f3, f4 +2"
    ]
    assert format_detail({"signals": ["a", "b", "c", "d"]}) == ["signals: a, b, c"]
    assert format_detail({"concerns": ["c1", "c2", "c3", "c4"]}) == [
        "concerns: c1, c2, c3"
    ]
    assert format_detail({"patterns_used": ["p1", "p2"]}) == ["patterns: p1, p2"]
    assert format_detail({"outliers": ["o1", "o2"]}) == ["outliers: o1, o2"]
    detail = {
        "fn_a": {"name": "a", "line": 3},
        "fn_b": {"name": "b", "line": 4},
    }
    assert format_detail(detail) == ["a:3 ↔ b:4"]
    assert format_detail({"pattern_evidence": {"naming": ["x", "y"]}}) == [
        "evidence: naming:2 file(s)"
    ]


# -- format_detail: hostile builders -----------------------------------------


def test_format_detail_collapses_canonical_multiline_values_but_not_its_join():
    """Value-internal newlines collapse; the evidence join's newlines stay authored."""
    assert format_detail({"suggestion": "first line\n  second line"}) == [
        "suggestion: first line second line"
    ]
    assert format_detail({"category": "imports\n  and exports"}) == [
        "category: imports and exports"
    ]
    # Formatter-owned separators survive even when items are canonical prose.
    assert format_detail({"evidence": ["first\nitem", "second item"]}) == [
        "evidence: first item\n      second item"
    ]


def test_format_detail_sanitizes_string_detail():
    assert format_detail(_HOSTILE) == [f"detail: {_CLEAN}"]


def test_format_detail_sanitizes_scalar_fields():
    assert format_detail({"category": _HOSTILE}) == [f"category: {_CLEAN}"]
    assert format_detail({"kind": _HOSTILE}) == [f"kind: {_CLEAN}"]


def test_format_detail_sanitizes_joined_list_items():
    assert format_detail({"signals": [_HOSTILE, "ok"]}) == [
        f"signals: {_CLEAN}, ok"
    ]
    assert format_detail({"concerns": [_HOSTILE]}) == [f"concerns: {_CLEAN}"]
    assert format_detail({"patterns_used": [_HOSTILE, "p2"]}) == [
        f"patterns: {_CLEAN}, p2"
    ]
    assert format_detail({"related_files": [_HOSTILE, "a.py"]}) == [
        f"related files: {_CLEAN}, a.py"
    ]
    assert format_detail({"outliers": [_HOSTILE]}) == [f"outliers: {_CLEAN}"]


def test_format_detail_evidence_sanitizes_items_before_the_join():
    parts = format_detail({"evidence": [_HOSTILE, "second evidence"]})

    assert parts == [f"evidence: {_CLEAN}\n      second evidence"]
    first_line, continuation = parts[0].split("\n")
    _assert_no_injected_control(first_line)
    assert continuation == "      second evidence"


def test_format_detail_evidence_cap_and_non_list_fallback_are_unchanged():
    assert format_detail({"evidence": ["e1", "e2", "e3", "e4", "e5", "e6"]}) == [
        "evidence: e1\n      e2\n      e3\n      e4\n      e5"
    ]
    assert format_detail({"evidence": "x" * 250}) == [
        "evidence: " + "x" * 200
    ]


def test_format_detail_suggestion_sanitizes_before_truncating():
    raw = "A" * 197 + "\x1b[31m" + "B" * 10

    parts = format_detail({"suggestion": raw})

    # Truncating the raw payload would cut the SGR sequence and leave debris.
    assert parts == ["suggestion: " + safe_display(raw, limit=0)[:200]]
    assert "\x1b" not in parts[0]
    assert parts[0].startswith("suggestion: " + "A" * 197)


def test_format_detail_review_sanitizes_before_truncating():
    raw = "R" * 77 + "\x1b[31m" + "Z"

    parts = format_detail({"review": raw})

    assert parts == ["review: " + safe_display(raw, limit=0)[:80]]
    assert "\x1b" not in parts[0]


def test_format_detail_sanitizes_fn_pair_names():
    detail = {
        "fn_a": {"name": _HOSTILE, "line": 3},
        "fn_b": {"name": "b", "line": 4},
    }

    assert format_detail(detail) == [f"{_CLEAN}:3 ↔ b:4"]


def test_format_detail_sanitizes_pattern_evidence_names():
    assert format_detail({"pattern_evidence": {_HOSTILE: ["x"]}}) == [
        f"evidence: {_CLEAN}:1 file(s)"
    ]


# -- plan sync bullet --------------------------------------------------------


def test_plan_sync_bullet_renders_canonical_summary_byte_identically(capsys):
    finding_id = "review::src/a.py::naming_quality"
    _print_new_review_items(
        {"issues": {finding_id: {"summary": "Naming clarity issue"}}},
        [finding_id],
    )

    assert capsys.readouterr().out == (
        "  Plan updated: 1 new review work item(s) added to queue.\n"
        "    * [naming_q] Naming clarity issue\n"
    )


def test_plan_sync_bullet_sanitizes_hostile_summary(capsys):
    finding_id = "review::src/a.py::naming_quality"
    _print_new_review_items(
        {"issues": {finding_id: {"summary": _HOSTILE}}},
        [finding_id],
    )

    assert capsys.readouterr().out == (
        "  Plan updated: 1 new review work item(s) added to queue.\n"
        f"    * [naming_q] {_CLEAN}\n"
    )


def test_plan_sync_bullet_sanitizes_hostile_finding_id(capsys):
    finding_id = "review::" + _HOSTILE
    _print_new_review_items(
        {"issues": {finding_id: {"summary": "Naming clarity issue"}}},
        [finding_id],
    )

    rendered_id = safe_display(short_issue_id(finding_id), limit=0)
    out = capsys.readouterr().out
    assert out == (
        "  Plan updated: 1 new review work item(s) added to queue.\n"
        f"    * [{rendered_id}] Naming clarity issue\n"
    )
    _assert_no_injected_control(out.splitlines()[1])


# -- assessment policy reason line ------------------------------------------


def _policy_after_import(
    kind: str, *, attested_external: bool = False
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    payload = cast(
        NormalizedReviewImportPayload,
        {
            "issues": [],
            "assessments": {"naming_quality": {"score": 80}},
            "reviewed_files": [],
            "review_scope": {},
            "provenance": {"kind": kind},
            "dimension_notes": {},
        },
    )
    return apply_assessment_import_policy(
        payload,
        import_file="issues.json",
        attested_external=attested_external,
        attested_attest=_ATTEST if attested_external else None,
        manual_override=False,
        manual_attest=None,
        trusted_assessment_source=False,
        trusted_assessment_label=None,
    )


def test_reason_line_renders_canonical_provenance_unchanged(capsys):
    applied, errors = _policy_after_import("something_else")
    assert errors == []
    assert applied is not None
    policy = assessment_policy_model_from_payload(applied)

    print_assessment_policy_notice(
        policy.to_dict(), import_file="issues.json", colorize_fn=_colorize
    )

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == (
        "  WARNING: untrusted assessment source detected. "
        "Imported issues only; skipped 1 assessment score update(s)."
    )
    assert lines[1] == (
        "  Reason: external imports cannot self-attest trust "
        "(unsupported provenance kind: something_else); "
        "run review --run-batches to apply assessments automatically"
    )
    # Gating is unchanged: assessments dropped, policy untrusted, no errors.
    assert policy.mode == "issues_only"
    assert policy.trusted is False
    assert applied["assessments"] == {}


def test_reason_line_sanitizes_payload_provenance_kind(capsys):
    applied, errors = _policy_after_import(_HOSTILE)
    assert errors == []
    assert applied is not None
    policy = assessment_policy_model_from_payload(applied)

    need = "unsupported provenance kind"
    # Render-time layer: the policy model keeps the payload bytes.
    assert _HOSTILE in policy.reason
    assert need in policy.reason

    print_assessment_policy_notice(
        policy.to_dict(), import_file="issues.json", colorize_fn=_colorize
    )

    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == (
        f"  Reason: external imports cannot self-attest trust (unsupported "
        f"provenance kind: {_CLEAN}); run review --run-batches to apply "
        "assessments automatically"
    )
    _assert_no_injected_control(lines[1])


def test_trusted_internal_notice_sanitizes_reason_suffix(capsys):
    policy = {
        "assessments_present": True,
        "assessment_count": 2,
        "trusted": True,
        "mode": "trusted_internal",
        "reason": "trusted internal run-batches import",
    }
    print_assessment_policy_notice(
        policy, import_file="issues.json", colorize_fn=_colorize
    )
    assert capsys.readouterr().out.splitlines() == [
        "  Assessment updates applied: 2 dimension(s) "
        "(trusted internal run-batches import)."
    ]

    hostile_policy = {**policy, "reason": _HOSTILE}
    print_assessment_policy_notice(
        hostile_policy, import_file="issues.json", colorize_fn=_colorize
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"  Assessment updates applied: 2 dimension(s) ({_CLEAN})."]
    _assert_no_injected_control(lines[0])


# -- trusted provenance packet path -----------------------------------------


def _trusted_policy(packet_path: str) -> dict:
    return {
        "assessments_present": True,
        "assessment_count": 1,
        "trusted": True,
        "mode": "trusted",
        "reason": "",
        "provenance": {
            "trusted": True,
            "reason": "",
            "import_file": "issues.json",
            "packet_path": packet_path,
        },
    }


def test_trusted_policy_notice_renders_canonical_packet_path_unchanged(capsys):
    print_assessment_policy_notice(
        _trusted_policy("/repo/review/blind_packet_1.json"),
        import_file="issues.json",
        colorize_fn=_colorize,
    )

    assert capsys.readouterr().out == (
        "  Assessment provenance: trusted blind batch artifact "
        "· blind packet /repo/review/blind_packet_1.json.\n"
    )


def test_trusted_policy_notice_sanitizes_packet_path(capsys):
    print_assessment_policy_notice(
        _trusted_policy(f"/tmp/{_HOSTILE}.json"),
        import_file="issues.json",
        colorize_fn=_colorize,
    )

    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "  Assessment provenance: trusted blind batch artifact "
        f"· blind packet /tmp/{_CLEAN}.json."
    ]
    _assert_no_injected_control(lines[0])


# -- import load error lines -------------------------------------------------


def test_import_load_errors_sanitizes_reason_embedded_by_policy(capsys):
    _applied, errors = _policy_after_import(_HOSTILE, attested_external=True)

    assert len(errors) == 1
    # Errors keep the assembled bytes; only the terminal render is sanitized.
    assert _HOSTILE in errors[0]
    print_import_load_errors(errors, import_file="issues.json", colorize_fn=_colorize)

    err_lines = capsys.readouterr().err.splitlines()
    assert [
        line for line in err_lines if line.startswith("  Error:")
    ] == [
        "  Error: --attested-external requires valid blind packet provenance "
        f"(current status: unsupported provenance kind: {_CLEAN})"
    ]
    error_line = err_lines[0]
    _assert_no_injected_control(error_line)


def test_import_load_errors_keeps_canonical_text_and_hint(capsys):
    _applied, errors = _policy_after_import("something_else", attested_external=True)

    print_import_load_errors(errors, import_file="issues.json", colorize_fn=_colorize)

    err_lines = capsys.readouterr().err.splitlines()
    assert err_lines[0] == (
        "  Error: --attested-external requires valid blind packet provenance "
        "(current status: unsupported provenance kind: something_else)"
    )
    # The retry hint still fires: sanitising is display-only, gating unchanged.
    assert "  Hint: if provenance is valid, rerun with:" in err_lines
