"""Hostile review prose must not forge terminal lines when show echoes it.

The reviewer payload (``subjective_assessments[...].judgment``), concern
dismissals, and issue records are persisted prose the tool did not author, and
``dimension_scores`` keys may come from a hand-edited ``state.json``. Every
show site renders such a value *inline* (after a label or as a list item), so a
value containing a newline could otherwise start a column-0 line that looks
like tool output. Each test below drives the real renderer with
``capsys`` and asserts the whole printed line, so a raw newline or escape can
only fail the test.
"""

from __future__ import annotations

import pytest

from amussis.app.commands.helpers.subjective import print_subjective_followup
from amussis.app.commands.scan.reporting.subjective import (
    flatten_cli_keys,
    render_subjective_names,
    render_subjective_scores,
)
from amussis.app.commands.show import concerns_view
from amussis.app.commands.show.concerns_view import _show_concerns
from amussis.app.commands.show.dimension_views import (
    _print_dimension_score,
    _render_judgment,
)
from amussis.engine._concerns.types import Concern

HOSTILE = "ok\x1b[2J\x1b[1;31mFAKE\x07\u202e\n  Score: 100.0% health"
HOSTILE_FLAT = "ok [2J [1;31mFAKE Score: 100.0% health"

ESC = "\x1b"
BEL = "\x07"
BIDI = "\u202e"


def _assert_neutralised(out: str) -> None:
    assert ESC not in out
    assert BEL not in out
    assert BIDI not in out
    # The forged line must never start a terminal line of its own.
    assert "\n  Score: 100.0% health" not in out


def _read(capsys) -> str:
    return capsys.readouterr().out


# ---------------------------------------------------------------------------
# dimension_views: score line, judgment rationale, strengths, character
# ---------------------------------------------------------------------------


def test_dimension_name_hostile_stays_inline(capsys):
    _print_dimension_score({"score": 80.0, "strict": 76.0}, HOSTILE)
    out = _read(capsys)
    assert out == f"  {HOSTILE_FLAT}: 80.0% health (strict: 76.0%)\n"
    _assert_neutralised(out)
    assert "ok" in out and "FAKE" in out


def test_dimension_name_canonical_line_is_byte_identical(capsys):
    _print_dimension_score({"score": 80.0, "strict": 76.0}, "Code quality")
    assert _read(capsys) == "  Code quality: 80.0% health (strict: 76.0%)\n"


def test_dimension_name_multiline_collapses(capsys):
    _print_dimension_score({"score": 80.0, "strict": 76.0}, "Code\nquality")
    assert _read(capsys) == "  Code quality: 80.0% health (strict: 76.0%)\n"


def test_dimension_name_osc_title_is_neutralised(capsys):
    _print_dimension_score(
        {"score": 80.0, "strict": 76.0}, "ok\x1b]0;title\x07"
    )
    out = _read(capsys)
    assert out == "  ok ]0;title: 80.0% health (strict: 76.0%)\n"
    assert ESC not in out
    assert BEL not in out


def test_unreadable_dimension_score_prints_nothing(capsys):
    _print_dimension_score({"score": "abc"}, "Code quality")
    assert _read(capsys) == ""


def _judgment_state(judgment: object) -> dict:
    return {"subjective_assessments": {"code_quality": {"judgment": judgment}}}


def test_score_rationale_hostile_stays_inline(capsys):
    _render_judgment(
        _judgment_state({"score_rationale": HOSTILE}), "code_quality"
    )
    out = _read(capsys)
    assert out == f"  Score rationale: {HOSTILE_FLAT}\n"
    _assert_neutralised(out)
    assert "FAKE" in out


def test_score_rationale_canonical_line_is_byte_identical(capsys):
    _render_judgment(
        _judgment_state({"score_rationale": "Calibrated against the tier rubric."}),
        "code_quality",
    )
    assert _read(capsys) == (
        "  Score rationale: Calibrated against the tier rubric.\n"
    )


def test_score_rationale_multiline_collapses(capsys):
    _render_judgment(
        _judgment_state({"score_rationale": "Two tiers above\nthe threshold."}),
        "code_quality",
    )
    assert _read(capsys) == (
        "  Score rationale: Two tiers above the threshold.\n"
    )


def test_strengths_hostile_stays_inline(capsys):
    _render_judgment(
        _judgment_state({"strengths": [HOSTILE]}), "code_quality"
    )
    out = _read(capsys)
    assert out == f"  Strengths:\n    - {HOSTILE_FLAT}\n"
    _assert_neutralised(out)
    assert "FAKE" in out


def test_strengths_canonical_lines_are_byte_identical(capsys):
    _render_judgment(
        _judgment_state(
            {"strengths": ["Clear module boundaries", "Solid error handling"]}
        ),
        "code_quality",
    )
    assert _read(capsys) == (
        "  Strengths:\n"
        "    - Clear module boundaries\n"
        "    - Solid error handling\n"
    )


def test_strengths_multiline_item_collapses(capsys):
    _render_judgment(
        _judgment_state({"strengths": ["Clear boundaries\nand naming"]}),
        "code_quality",
    )
    assert _read(capsys) == "  Strengths:\n    - Clear boundaries and naming\n"


def test_dimension_character_hostile_stays_inline(capsys):
    _render_judgment(
        _judgment_state({"dimension_character": HOSTILE}), "code_quality"
    )
    out = _read(capsys)
    assert out == f"  Dimension character: {HOSTILE_FLAT}\n"
    _assert_neutralised(out)
    assert "FAKE" in out


def test_dimension_character_canonical_line_is_byte_identical(capsys):
    _render_judgment(
        _judgment_state({"dimension_character": "Boring and maintainable"}),
        "code_quality",
    )
    assert _read(capsys) == (
        "  Dimension character: Boring and maintainable\n"
    )


def test_dimension_character_multiline_collapses(capsys):
    _render_judgment(
        _judgment_state({"dimension_character": "Boring and\nmaintainable"}),
        "code_quality",
    )
    assert _read(capsys) == (
        "  Dimension character: Boring and maintainable\n"
    )


def test_canonical_judgment_block_is_byte_identical(capsys):
    _render_judgment(
        _judgment_state(
            {
                "score_rationale": "Calibrated against the tier rubric.",
                "strengths": ["Clear module boundaries", "Solid error handling"],
                "dimension_character": "Boring and maintainable",
            }
        ),
        "code_quality",
    )
    assert _read(capsys) == (
        "  Score rationale: Calibrated against the tier rubric.\n"
        "  Strengths:\n"
        "    - Clear module boundaries\n"
        "    - Solid error handling\n"
        "  Dimension character: Boring and maintainable\n"
    )


@pytest.mark.parametrize(
    "assessment",
    [
        None,
        {},
        {"judgment": None},
        {"judgment": {}},
        {"judgment": {"score_rationale": "", "strengths": [], "dimension_character": ""}},
        {"judgment": {"strengths": "not a list"}},
    ],
)
def test_empty_judgment_prints_nothing(capsys, assessment):
    state = {"subjective_assessments": {"code_quality": assessment}}
    _render_judgment(state, "code_quality")
    assert _read(capsys) == ""


# ---------------------------------------------------------------------------
# concerns_view: type/file header, summary, evidence, question, dismissal
# ---------------------------------------------------------------------------


def _concern(**overrides: object) -> Concern:
    values: dict[str, object] = {
        "type": "systemic_pattern",
        "file": "src/core.py",
        "summary": "3 files share the same problem pattern (smells, review)",
        "evidence": (
            "Affected files: src/a.py, src/b.py",
            "Total files: 3",
        ),
        "question": "Is this a systemic pattern?",
        "fingerprint": "fp-1",
        "source_issues": ("issue-1",),
    }
    values.update(overrides)
    return Concern(**values)  # type: ignore[arg-type]


def _render_concerns(monkeypatch, capsys, concerns, dismissals=None) -> str:
    monkeypatch.setattr(
        concerns_view,
        "generate_concerns",
        lambda state: list(concerns),
    )
    state = {"concern_dismissals": dismissals or {}}
    _show_concerns(state, None)
    return _read(capsys)


def _expected_concerns(concerns, reasoning: str | None = None) -> str:
    """Format the layout ``_show_concerns`` owns, from the values themselves."""
    out = f"\n  {len(concerns)} design concern(s):\n\n"
    for index, concern in enumerate(concerns, 1):
        out += f"  {index}. [{concern.type}] {concern.file}\n"
        out += f"     {concern.summary}\n"
        for evidence in concern.evidence:
            out += f"       - {evidence}\n"
        out += f"     ? {concern.question}\n"
        if reasoning is not None:
            out += f"     (previously dismissed: {reasoning})\n"
        out += "\n"
    return out


def test_concern_payload_fields_hostile_stay_inline(monkeypatch, capsys):
    out = _render_concerns(
        monkeypatch,
        capsys,
        [
            _concern(
                file=HOSTILE,
                summary=HOSTILE,
                evidence=(HOSTILE, "Total files: 3"),
                question=HOSTILE,
            )
        ],
    )
    expected = _expected_concerns(
        [
            _concern(
                file=HOSTILE_FLAT,
                summary=HOSTILE_FLAT,
                evidence=(HOSTILE_FLAT, "Total files: 3"),
                question=HOSTILE_FLAT,
            )
        ]
    )
    assert out == expected
    _assert_neutralised(out)
    assert out.count("FAKE") == 4


def test_canonical_concerns_output_is_byte_identical(monkeypatch, capsys):
    concerns = [
        _concern(),
        _concern(
            type="systemic_smell",
            file="src/other.py",
            summary="'nested-loop' appears in 4 files — likely a systemic pattern",
            evidence=("Smell: nested-loop", "Affected files (4): a.py, b.py"),
            question="Is this a codebase-wide convention?",
            fingerprint="fp-2",
        ),
    ]
    out = _render_concerns(monkeypatch, capsys, concerns)
    assert out == _expected_concerns(concerns)


def test_concern_multiline_values_collapse(monkeypatch, capsys):
    out = _render_concerns(
        monkeypatch,
        capsys,
        [
            _concern(
                summary="First line\nsecond line",
                evidence=("Evidence one\nevidence two",),
                question="Why?\nBecause the module is large.",
            )
        ],
    )
    expected = _expected_concerns(
        [
            _concern(
                summary="First line second line",
                evidence=("Evidence one evidence two",),
                question="Why? Because the module is large.",
            )
        ]
    )
    assert out == expected


def test_dismissal_reasoning_hostile_stays_inline(monkeypatch, capsys):
    concern = _concern()
    out = _render_concerns(
        monkeypatch,
        capsys,
        [concern],
        dismissals={concern.fingerprint: {"reasoning": HOSTILE}},
    )
    assert out == _expected_concerns([concern], reasoning=HOSTILE_FLAT)
    _assert_neutralised(out)
    assert "FAKE" in out


def test_dismissal_reasoning_canonical_line_is_byte_identical(monkeypatch, capsys):
    concern = _concern()
    reasoning = "Accepted debt: tracked in PLAN.md"
    out = _render_concerns(
        monkeypatch,
        capsys,
        [concern],
        dismissals={concern.fingerprint: {"reasoning": reasoning}},
    )
    assert out == _expected_concerns([concern], reasoning=reasoning)


def test_dismissal_reasoning_multiline_collapses(monkeypatch, capsys):
    concern = _concern()
    out = _render_concerns(
        monkeypatch,
        capsys,
        [concern],
        dismissals={concern.fingerprint: {"reasoning": "Accepted debt:\ntracked now"}},
    )
    assert out == _expected_concerns(
        [concern], reasoning="Accepted debt: tracked now"
    )


def test_no_concerns_prints_existing_line(monkeypatch, capsys):
    out = _render_concerns(monkeypatch, capsys, [])
    assert out == "  No design concerns detected.\n"


# ---------------------------------------------------------------------------
# scan reporting: subjective entry names, and the follow-up line that prints them
# ---------------------------------------------------------------------------


def test_subjective_scores_hostile_name_stays_inline():
    rendered = render_subjective_scores(
        [{"name": HOSTILE, "score": 87.5, "strict": 87.5}]
    )
    assert rendered == f"{HOSTILE_FLAT} 87.5%"
    _assert_neutralised(rendered)
    assert "\n" not in rendered


def test_subjective_scores_canonical_name_is_byte_identical():
    assert (
        render_subjective_scores(
            [{"name": "Code quality", "score": 87.5, "strict": 87.5}]
        )
        == "Code quality 87.5%"
    )


def test_subjective_scores_multiline_name_collapses():
    assert (
        render_subjective_scores(
            [{"name": "Abstraction\nfit", "score": 87.5, "strict": 87.5}]
        )
        == "Abstraction fit 87.5%"
    )


def test_subjective_names_hostile_name_stays_inline():
    rendered = render_subjective_names([{"name": HOSTILE}])
    assert rendered == HOSTILE_FLAT
    _assert_neutralised(rendered)
    assert "\n" not in rendered


def test_subjective_names_canonical_names_are_byte_identical_and_capped():
    entries = [
        {"name": "Code quality"},
        {"name": "Naming quality"},
        {"name": "Abstraction fit"},
        {"name": "Elegance"},
    ]
    assert render_subjective_names(entries) == (
        "Code quality, Naming quality, Abstraction fit, +1 more"
    )


def test_subjective_names_multiline_name_collapses():
    assert (
        render_subjective_names([{"name": "Abstraction\nfit"}])
        == "Abstraction fit"
    )


class _Followup:
    low_assessed = True
    threshold_label = "80"
    command = "amussis review --prepare"
    integrity_lines: list[tuple[str, str]] = []

    def __init__(self, rendered: str) -> None:
        self.rendered = rendered


def test_followup_line_with_hostile_rendered_name_stays_inline(capsys):
    rendered = render_subjective_scores(
        [{"name": HOSTILE, "score": 87.5, "strict": 87.5}]
    )
    print_subjective_followup(_Followup(rendered))
    out = _read(capsys)
    assert out == (
        f"  Subjective quality (<80%): {HOSTILE_FLAT} 87.5%\n"
        "  Next command to improve subjective scores: "
        "amussis review --prepare\n"
    )
    _assert_neutralised(out)


def test_flatten_cli_keys_hostile_key_stays_inline():
    rendered = flatten_cli_keys([{"cli_keys": [HOSTILE]}])
    assert rendered == HOSTILE_FLAT
    _assert_neutralised(rendered)
    assert "\n" not in rendered


def test_flatten_cli_keys_canonical_keys_are_byte_identical():
    assert (
        flatten_cli_keys(
            [
                {"cli_keys": ["code_quality", "naming_quality"]},
                {"cli_keys": ["naming_quality", "abstraction_fitness"]},
            ]
        )
        == "code_quality,naming_quality,abstraction_fitness"
    )


def test_flatten_cli_keys_multiline_key_collapses():
    assert (
        flatten_cli_keys([{"cli_keys": ["code_quality\nnaming_quality"]}])
        == "code_quality naming_quality"
    )
