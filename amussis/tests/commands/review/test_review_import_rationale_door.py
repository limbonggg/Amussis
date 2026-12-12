"""CLI-door regressions: a packet's rationale must survive the import door.

``import_holistic_issues`` already accepts and stores ``dimension_judgment``
(``subjective_assessments[dim].judgment``) and ``context_updates``
(``dimension_contexts``). The CLI door feeds it a payload rebuilt by
``_normalize_import_payload_shape``; these tests drive the real command door
(``do_import``) and assert on the persisted state, because the defect was that
the rebuild dropped both fields before the store ever saw them.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from amussis import state as state_mod
from amussis.app.commands.review.importing.cmd import ReviewImportConfig, do_import
from amussis.engine.plan_state import empty_plan, save_plan

_DIMENSION = "naming_quality"


def _packet(*, with_rationale: bool) -> dict:
    """A minimal valid holistic packet, optionally carrying rationale fields."""
    packet: dict = {
        "issues": [],
        "assessments": {_DIMENSION: 92},
        "dimension_notes": {
            _DIMENSION: {
                "evidence": ["Names are mostly precise but drift in places."],
                "issues_preventing_higher_score": "residual alias drift",
            }
        },
    }
    # RV-P2-1: trusted imports always carry judgment; the no-rationale
    # variant differs only by omitting strengths/context_updates.
    packet["dimension_judgment"] = {
        _DIMENSION: (
            {
                "strengths": ["Names are mostly precise."],
                "dimension_character": "Naming is dependable with a few rough edges.",
                "score_rationale": (
                    "Most names communicate intent; a few module-level aliases "
                    "still drift."
                ),
            }
            if with_rationale
            else {
                "dimension_character": "Naming is dependable with rough edges.",
                "score_rationale": "Most names communicate intent.",
            }
        )
    }
    if with_rationale:
        packet["context_updates"] = {
            _DIMENSION: {
                "add": [
                    {
                        "header": "Module aliases drift",
                        "description": "Two modules alias the same concept.",
                    }
                ]
            }
        }
    return packet


def _run_import(tmp_path: Path, packet: dict) -> dict:
    """Drive the real CLI import command against a sandboxed state file."""
    state_file = tmp_path / "state.json"
    state_mod.save_state(state_mod.empty_state(), state_file)
    save_plan(empty_plan(), tmp_path / "plan.json")
    packet_file = tmp_path / "review.json"
    packet_file.write_text(json.dumps(packet), encoding="utf-8")

    error = do_import(
        str(packet_file),
        state_mod.load_state(state_file),
        SimpleNamespace(name="python"),
        state_file,
        import_config=ReviewImportConfig(
            trusted_assessment_source=True,
            trusted_assessment_label="synthetic fixture",
        ),
    )
    assert error is None
    return state_mod.load_state(state_file)


def test_import_door_persists_dimension_judgment_and_context_updates(
    tmp_path: Path,
) -> None:
    persisted = _run_import(tmp_path, _packet(with_rationale=True))

    assessment = persisted["subjective_assessments"][_DIMENSION]
    assert assessment["judgment"] == {
        "strengths": ["Names are mostly precise."],
        "dimension_character": "Naming is dependable with a few rough edges.",
        "score_rationale": (
            "Most names communicate intent; a few module-level aliases still drift."
        ),
    }
    insights = persisted["dimension_contexts"][_DIMENSION]["insights"]
    assert [insight["header"] for insight in insights] == ["Module aliases drift"]


def test_import_door_without_rationale_fields_writes_no_empty_keys(
    tmp_path: Path,
) -> None:
    # RV-P2-1 note: a judgment-less trusted packet is refused at parse,
    # so the "without rationale" packet carries minimal judgment and
    # this pin now covers its remaining half — no context_updates means
    # no dimension_contexts keys are written.
    persisted = _run_import(tmp_path, _packet(with_rationale=False))

    assessment = persisted["subjective_assessments"][_DIMENSION]
    assert assessment["score"] == 92
    assert persisted.get("dimension_contexts", {}) == {}


def test_clean_judgment_accepts_prose_string_strengths() -> None:
    from amussis.intelligence.review.importing.assessments import _clean_judgment

    cleaned = _clean_judgment({"strengths": "Disciplined verb families; facades stay pinned."})

    assert cleaned == {"strengths": ["Disciplined verb families; facades stay pinned."]}


def test_clean_judgment_drops_blank_string_strengths_and_keeps_rationale() -> None:
    from amussis.intelligence.review.importing.assessments import _clean_judgment

    cleaned = _clean_judgment({"strengths": "   ", "score_rationale": "mixed evidence, scored lower"})

    assert cleaned == {"score_rationale": "mixed evidence, scored lower"}
