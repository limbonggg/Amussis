"""Gate refusals must name the stage that actually blocks the flow.

``require_prerequisite`` declares only the *immediate* prerequisites of a stage
(:data:`TRIAGE_STAGE_PREREQUISITES`), so ``strategize`` is a *transitive*
prerequisite of ``organize`` and ``enrich``.  When strategize is the real gap,
every loop iteration passes and the function used to fall through to
``next(iter(messages.values()))`` — naming whichever prerequisite the caller
happened to insert first, and emitting that pair's text verbatim even though it
was written for a different flow.

The honest answer is ``compute_triage_progress(...).current_stage``, which walks
the full chain.  These pins hold that, hold the declared-prerequisite lanes
byte-for-byte (their text is operator-visible stderr), and hold that an
incomplete ``messages`` map refuses instead of raising ``KeyError``.
"""

from __future__ import annotations

import itertools

import pytest

from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.triage.validation.decision_messages import DecisionMessage
from amussis.engine._plan.triage.validation.stage_decisions import require_prerequisite

STAGES_ORDER = ("strategize", "observe", "reflect", "organize", "enrich", "sense-check", "commit")
BLAMABLE = STAGES_ORDER + ("commit",)

OBSERVE_FOR_REFLECT = (
    "  Cannot reflect: observe stage not complete.",
    '  Run: amussis plan triage --stage observe --report "..."',
)
OBSERVE_FOR_ORGANIZE = (
    "  Cannot organize: observe stage not complete.",
    '  Run: amussis plan triage --stage observe --report "..."',
)
REFLECT_FOR_ORGANIZE = (
    "  Cannot organize: reflect stage not complete.",
    '  Run: amussis plan triage --stage reflect --report "..."',
)
ORGANIZE_FOR_ENRICH = (
    "  Cannot enrich: organize stage not confirmed.",
    "  Run: amussis plan triage --confirm organize",
)
SENSE_CHECK_FOR_COMMIT = (
    "  Cannot commit: sense-check stage not complete.",
    '  Run: amussis plan triage --stage sense-check --report "..."',
)


def record(stage: str, confirmed: bool = True) -> dict:
    entry = {"stage": stage, "report": "x" * 200, "recorded_at": "t"}
    if confirmed:
        entry["confirmed_at"] = "t"
    return entry


def emitted_lines(stages: dict, flow: str, messages: dict) -> list[str]:
    """Collect the refusal lines the decision core would render."""
    emitted: list[DecisionMessage] = []
    ok = require_prerequisite(stages, flow=flow, messages=messages, emit=emitted.append)
    assert not ok, f"expected a refusal for flow={flow!r} with stages={sorted(stages)}"
    return [message.text for message in emitted]


def blamed_stages(lines: list[str]) -> list[str]:
    joined = "\n".join(lines)
    return [stage for stage in BLAMABLE if f"{stage} stage not complete" in joined]


class TestTransitivePrerequisiteGap:
    """strategize absent, every *declared* prerequisite satisfied."""

    @pytest.fixture
    def organize_stages(self) -> dict:
        return {"observe": record("observe"), "reflect": record("reflect")}

    @pytest.fixture
    def enrich_stages(self) -> dict:
        return {
            "observe": record("observe"),
            "reflect": record("reflect"),
            "organize": record("organize"),
        }

    def test_organize_blames_strategize_not_a_prerequisite_that_passed(
        self, organize_stages: dict
    ) -> None:
        lines = emitted_lines(
            organize_stages, flow="organize", messages={"observe": OBSERVE_FOR_ORGANIZE, "reflect": REFLECT_FOR_ORGANIZE}
        )
        assert blamed_stages(lines) == ["strategize"]

    def test_enrich_blames_strategize_not_a_prerequisite_that_passed(
        self, enrich_stages: dict
    ) -> None:
        lines = emitted_lines(
            enrich_stages,
            flow="enrich",
            messages={"observe": OBSERVE_FOR_ORGANIZE, "reflect": REFLECT_FOR_ORGANIZE, "organize": ORGANIZE_FOR_ENRICH},
        )
        assert blamed_stages(lines) == ["strategize"]

    def test_remedy_names_the_incomplete_stage_and_is_not_a_replay_of_a_passed_one(
        self, organize_stages: dict
    ) -> None:
        """The hint must send the operator to strategize, not back to observe."""
        lines = emitted_lines(
            organize_stages, flow="organize", messages={"observe": OBSERVE_FOR_ORGANIZE, "reflect": REFLECT_FOR_ORGANIZE}
        )
        assert len(lines) == 2
        assert lines[1].startswith("  Run: ")
        assert "--stage strategize" in lines[1]
        assert "--stage observe" not in lines[1]

    @pytest.mark.parametrize("reverse", [False, True])
    def test_blame_is_independent_of_message_map_order(self, organize_stages: dict, reverse: bool) -> None:
        """``next(iter(messages.values()))`` made this order-dependent."""
        pairs = [("observe", OBSERVE_FOR_ORGANIZE), ("reflect", REFLECT_FOR_ORGANIZE)]
        if reverse:
            pairs.reverse()
        lines = emitted_lines(organize_stages, flow="organize", messages=dict(pairs))
        assert blamed_stages(lines) == ["strategize"]

    def test_every_permutation_of_the_message_map_produces_identical_text(
        self, enrich_stages: dict
    ) -> None:
        """Stronger than the parametrize: no ordering may change a single byte."""
        pairs = [
            ("observe", OBSERVE_FOR_ORGANIZE),
            ("reflect", REFLECT_FOR_ORGANIZE),
            ("organize", ORGANIZE_FOR_ENRICH),
        ]
        outputs = {
            tuple(emitted_lines(enrich_stages, flow="enrich", messages=dict(perm)))
            for perm in itertools.permutations(pairs)
        }
        assert len(outputs) == 1, f"refusal text varied with map order: {outputs}"


class TestDeclaredPrerequisiteLanesArePreserved:
    """The fix touches only the terminal fallback and the missing-key guard."""

    def test_missing_declared_prerequisite_keeps_its_exact_text(self) -> None:
        lines = emitted_lines({}, flow="reflect", messages={"observe": OBSERVE_FOR_REFLECT})
        assert lines == list(OBSERVE_FOR_REFLECT)

    def test_unconfirmed_declared_prerequisite_keeps_its_exact_text(self) -> None:
        stages = {
            "observe": record("observe"),
            "reflect": record("reflect"),
            "organize": record("organize", confirmed=False),
        }
        lines = emitted_lines(
            stages,
            flow="enrich",
            messages={"observe": OBSERVE_FOR_ORGANIZE, "reflect": REFLECT_FOR_ORGANIZE, "organize": ORGANIZE_FOR_ENRICH},
        )
        assert lines == list(ORGANIZE_FOR_ENRICH)

    def test_blocked_reason_lane_keeps_its_text_and_its_run_prefix(self) -> None:
        """Folding the emit pairs into a helper must not drop the ``  Run: `` margin."""
        stages = {
            "strategize": record("strategize"),
            "observe": record("observe"),
            "reflect": record("reflect"),
            "organize": record("organize", confirmed=False),
            "sense-check": record("sense-check"),
        }
        lines = emitted_lines(stages, flow="commit", messages={"sense-check": SENSE_CHECK_FOR_COMMIT})
        assert lines == [
            (
                "  Make steps executor-ready (detail, refs) blocked until "
                "Defer contradictions, cluster, & prioritize is confirmed."
            ),
            "  Run: amussis plan triage --confirm organize",
        ]


class TestIncompleteMessageMap:
    """A gate refusal must never surface as a traceback."""

    def test_missing_key_refuses_instead_of_raising_keyerror(self) -> None:
        """Caller forgot a key (or a prerequisite gained no message): still exit 3."""
        lines = emitted_lines({}, flow="reflect", messages={"strategize": ("  unrelated", "  Run: x")})
        assert blamed_stages(lines) == ["observe"]
        assert lines[1].startswith("  Run: ")
        assert "--stage observe" in lines[1]

    def test_empty_message_map_still_refuses_with_a_named_stage(self) -> None:
        lines = emitted_lines({}, flow="organize", messages={})
        assert blamed_stages(lines) == ["observe"]


class TestGenericFallback:
    def test_unknown_flow_blames_nobody(self) -> None:
        """All stages recorded: refusing must not accuse a stage that just passed."""
        stages = {stage: record(stage) for stage in STAGES_ORDER}
        lines = emitted_lines(stages, flow="bogus-flow", messages={"observe": OBSERVE_FOR_ORGANIZE})
        assert lines == ["Cannot bogus-flow: prerequisites are not satisfied."]


class TestRealCallers:
    """The two production consumers, through the raising app-layer wrapper."""

    def test_organize_caller_raises_exit_three_blaming_strategize(self) -> None:
        from amussis.app.commands.plan.triage.stages.organize import (
            _require_reflect_stage_for_organize,
        )

        stages = {"observe": record("observe"), "reflect": record("reflect")}
        with pytest.raises(PlanGateBlockedError) as excinfo:
            _require_reflect_stage_for_organize(stages)
        assert excinfo.value.exit_code == 3
        assert blamed_stages([str(excinfo.value)]) == ["strategize"]
        assert str(excinfo.value).splitlines()[0].strip() == "Cannot organize: strategize stage not complete."

    def test_enrich_caller_raises_exit_three_blaming_strategize(self) -> None:
        from amussis.app.commands.plan.triage.validation.enrich_rendering import (
            _require_organize_stage_for_enrich,
        )

        stages = {
            "observe": record("observe"),
            "reflect": record("reflect"),
            "organize": record("organize"),
        }
        with pytest.raises(PlanGateBlockedError) as excinfo:
            _require_organize_stage_for_enrich(stages)
        assert excinfo.value.exit_code == 3
        assert blamed_stages([str(excinfo.value)]) == ["strategize"]
        assert str(excinfo.value).splitlines()[0].strip() == "Cannot enrich: strategize stage not complete."

    def test_a_complete_chain_still_passes(self) -> None:
        """The fix must not turn a passing gate into a refusal."""
        from amussis.app.commands.plan.triage.stages.organize import (
            _require_reflect_stage_for_organize,
        )

        stages = {
            "strategize": record("strategize"),
            "observe": record("observe"),
            "reflect": record("reflect"),
        }
        assert _require_reflect_stage_for_organize(stages) is True
