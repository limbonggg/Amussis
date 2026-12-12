"""The seven triage stage names have exactly one owner.

``engine/_plan/constants.py`` owns ``TRIAGE_STAGE_NAMES``; every other
module derives its stage-ordered data from that tuple instead of restating
the vocabulary. A restated copy can drift in only one place (the historical
``stage_queue.STAGE_ORDER`` dropped ``commit`` and ``sync/triage.py`` kept a
parallel tuple), so these pins assert derivation, not just equal values.
"""

from __future__ import annotations

TRIAGE_STAGE_NAMES_EXPECTED = (
    "strategize",
    "observe",
    "reflect",
    "organize",
    "enrich",
    "sense-check",
    "commit",
)

TRIAGE_PRE_COMMIT_EXPECTED = tuple(
    name for name in TRIAGE_STAGE_NAMES_EXPECTED if name != "commit"
)


def test_pre_commit_vocabulary_is_derived() -> None:
    from amussis.engine._plan.schema import constants
    from amussis.engine import plan_triage

    assert constants.TRIAGE_PRE_COMMIT_STAGE_NAMES == TRIAGE_PRE_COMMIT_EXPECTED
    assert plan_triage.TRIAGE_PRE_COMMIT_STAGE_NAMES == TRIAGE_PRE_COMMIT_EXPECTED


def test_prompt_modules_share_the_pre_commit_object() -> None:
    from amussis.engine._plan.schema.constants import TRIAGE_PRE_COMMIT_STAGE_NAMES
    from amussis.app.commands.plan.triage.prompts import (
        stage_prompts_instruction_shared,
        stage_prompts_validation,
    )

    assert stage_prompts_instruction_shared._STAGES is TRIAGE_PRE_COMMIT_STAGE_NAMES
    assert stage_prompts_validation._STAGES is TRIAGE_PRE_COMMIT_STAGE_NAMES


def test_completion_validation_uses_the_owner_constant() -> None:
    from amussis.engine._plan.schema.constants import TRIAGE_PRE_COMMIT_STAGE_NAMES
    from amussis.engine._plan.triage.validation import completion_decisions

    assert completion_decisions.TRIAGE_PRE_COMMIT_STAGE_NAMES is TRIAGE_PRE_COMMIT_STAGE_NAMES

def test_constants_owns_the_ordered_vocabulary() -> None:
    from amussis.engine._plan.schema import constants

    assert constants.TRIAGE_STAGE_NAMES == TRIAGE_STAGE_NAMES_EXPECTED
    assert constants.TRIAGE_STAGE_IDS == tuple(
        f"triage::{name}" for name in constants.TRIAGE_STAGE_NAMES
    )
    assert list(constants.TRIAGE_STAGE_ORDER) == list(constants.TRIAGE_STAGE_NAMES)


def test_playbook_labels_follow_the_owner_order() -> None:
    from amussis.engine._plan.schema.constants import TRIAGE_STAGE_NAMES
    from amussis.engine._plan.triage import playbook

    assert tuple(name for name, _label in playbook.TRIAGE_STAGE_LABELS) == TRIAGE_STAGE_NAMES
    assert sorted(playbook._MANUAL_STAGE_COMMANDS) == sorted(TRIAGE_STAGE_NAMES)


def test_stage_queue_order_is_the_owner_minus_commit() -> None:
    from amussis.engine._plan.schema.constants import TRIAGE_STAGE_NAMES
    from amussis.engine._plan.triage import stage_queue

    assert stage_queue.STAGE_ORDER == [
        name for name in TRIAGE_STAGE_NAMES if name != "commit"
    ]


def test_resolve_workflow_vocabulary_is_derived() -> None:
    from amussis.engine._plan.schema.constants import TRIAGE_STAGE_NAMES
    from amussis.engine.plan_ops import (
        required_triage_stages,
        triage_gate_stage_order,
    )
    from amussis.app.commands.plan.override import resolve_workflow

    expected = set(TRIAGE_STAGE_NAMES) - {"sense-check"}
    assert set(resolve_workflow.STAGE_COACHING) == expected
    assert required_triage_stages() == expected
    assert triage_gate_stage_order() == [
        name
        for name in TRIAGE_STAGE_NAMES
        if name not in {"strategize", "sense-check"}
    ]


def test_facade_reexports_the_vocabulary() -> None:
    from amussis.engine import plan_triage

    assert plan_triage.TRIAGE_STAGE_NAMES == TRIAGE_STAGE_NAMES_EXPECTED
