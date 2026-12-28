"""Canonical shared triage workflow labels and command snippets."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.engine._plan.schema.constants import TRIAGE_STAGE_NAMES

_STAGE_LABEL_TEXT: tuple[str, ...] = (
    "Analyse cross-cycle trends & set strategic focus",
    "Analyse issues & spot contradictions",
    "Form strategy & present to user",
    "Defer contradictions, cluster, & prioritize",
    "Make steps executor-ready (detail, refs)",
    "Verify accuracy, structure & value",
    "Write strategy & confirm",
)
TRIAGE_STAGE_LABELS: tuple[tuple[str, str], ...] = tuple(
    zip(TRIAGE_STAGE_NAMES, _STAGE_LABEL_TEXT, strict=True)
)

TRIAGE_CMD_STRATEGIZE = (
    'amussis plan triage --stage strategize --report "<json briefing>"'
)
TRIAGE_CMD_OBSERVE = (
    'amussis plan triage --stage observe --report '
    '"analysis of themes and root causes..."'
)
TRIAGE_CMD_REFLECT = (
    'amussis plan triage --stage reflect --report '
    '"comparison against completed work..."'
)
TRIAGE_CMD_ORGANIZE = (
    'amussis plan triage --stage organize --report '
    '"summary of organization and priorities..."'
)
TRIAGE_CMD_ENRICH = (
    'amussis plan triage --stage enrich --report '
    '"summary of enrichment work done..."'
)
TRIAGE_CMD_SENSE_CHECK = (
    'amussis plan triage --stage sense-check --report '
    '"summary of sense-check findings..."'
)
TRIAGE_CMD_COMPLETE = 'amussis plan triage --complete --strategy "execution plan..."'
TRIAGE_CMD_COMPLETE_VERBOSE = (
    "amussis plan triage --complete --strategy "
    '"execution plan with priorities and verification..."'
)
TRIAGE_CMD_CONFIRM_EXISTING = (
    'amussis plan triage --confirm-existing --note "..." --strategy "..."'
)
TRIAGE_CMD_CLUSTER_CREATE = 'amussis plan cluster create <name> --description "..."'
TRIAGE_CMD_CLUSTER_ADD = "amussis plan cluster add <name> <issue-patterns>"
TRIAGE_CMD_CLUSTER_ENRICH = (
    'amussis plan cluster update <name> --description "..." --steps '
    '"step 1" "step 2"'
)
TRIAGE_CMD_CLUSTER_ENRICH_COMPACT = (
    'amussis plan cluster update <name> --description "..." --steps '
    '"step1" "step2"'
)
TRIAGE_CMD_CLUSTER_STEPS = (
    'amussis plan cluster update <name> --steps "step 1" "step 2"'
)

_PROMPTABLE_STAGES = frozenset(
    stage_name for stage_name, _label in TRIAGE_STAGE_LABELS if stage_name != "commit"
)
_MANUAL_STAGE_COMMANDS: dict[str, str] = dict(
    zip(
        TRIAGE_STAGE_NAMES,
        (
            TRIAGE_CMD_STRATEGIZE,
            TRIAGE_CMD_OBSERVE,
            TRIAGE_CMD_REFLECT,
            TRIAGE_CMD_ORGANIZE,
            TRIAGE_CMD_ENRICH,
            TRIAGE_CMD_SENSE_CHECK,
            TRIAGE_CMD_COMPLETE,
        ),
        strict=True,
    )
)


@dataclass(frozen=True)
class StagePrerequisite:
    """One required upstream stage for a triage workflow seam."""

    stage_name: str
    require_confirmation: bool = False


@dataclass(frozen=True)
class StageReadiness:
    """Readiness state for one triage stage."""

    name: str
    recorded: bool
    confirmed: bool


@dataclass(frozen=True)
class TriageProgress:
    """Canonical stage progression snapshot for display and validation."""

    stages: tuple[StageReadiness, ...]
    current_stage: str | None
    blocked_reason: str | None
    next_command: str | None
    completed_count: int
    confirmed_count: int


TRIAGE_STAGE_PREREQUISITES: dict[str, tuple[StagePrerequisite, ...]] = {
    "strategize": (),
    "observe": (StagePrerequisite("strategize"),),
    "reflect": (StagePrerequisite("observe"),),
    "organize": (
        StagePrerequisite("observe"),
        StagePrerequisite("reflect"),
    ),
    "enrich": (
        StagePrerequisite("observe"),
        StagePrerequisite("reflect"),
        StagePrerequisite("organize", require_confirmation=True),
    ),
    "sense-check": (
        StagePrerequisite("enrich", require_confirmation=True),
    ),
    "commit": (
        StagePrerequisite("sense-check"),
    ),
}

TRIAGE_STAGE_DEPENDENCIES: dict[str, set[str]] = {
    stage: {prerequisite.stage_name for prerequisite in prerequisites}
    for stage, prerequisites in TRIAGE_STAGE_PREREQUISITES.items()
}

_STAGE_LABEL_BY_NAME = dict(TRIAGE_STAGE_LABELS)


def _confirm_stage_command(stage_name: str) -> str:
    return f"amussis plan triage --confirm {stage_name}"


def _first_unmet_prerequisite(
    stage_name: str,
    recorded: dict[str, bool],
    confirmed: dict[str, bool],
) -> StagePrerequisite | None:
    for prerequisite in TRIAGE_STAGE_PREREQUISITES[stage_name]:
        if not recorded.get(prerequisite.stage_name, False):
            return prerequisite
        if prerequisite.require_confirmation and not confirmed.get(prerequisite.stage_name, False):
            return prerequisite
    return None


def _stage_readiness(
    stage_map: dict,
) -> tuple[list[StageReadiness], dict[str, bool], dict[str, bool]]:
    readiness: list[StageReadiness] = []
    recorded: dict[str, bool] = {}
    confirmed: dict[str, bool] = {}
    for stage_name, _label in TRIAGE_STAGE_LABELS:
        payload = stage_map.get(stage_name, {})
        is_recorded = isinstance(payload, dict) and stage_name in stage_map
        is_confirmed = (
            bool(payload.get("confirmed_at")) if isinstance(payload, dict) else False
        )
        readiness.append(
            StageReadiness(
                name=stage_name,
                recorded=is_recorded,
                confirmed=is_confirmed,
            )
        )
        recorded[stage_name] = is_recorded
        confirmed[stage_name] = is_confirmed
    return readiness, recorded, confirmed


def _next_stage_progress(
    recorded: dict[str, bool],
    confirmed: dict[str, bool],
) -> tuple[str | None, str | None, str | None]:
    for stage_name, label in TRIAGE_STAGE_LABELS:
        if recorded[stage_name]:
            continue
        missing = _first_unmet_prerequisite(stage_name, recorded, confirmed)
        if missing is None:
            return stage_name, None, triage_manual_stage_command(stage_name)
        prerequisite_label = _STAGE_LABEL_BY_NAME.get(
            missing.stage_name, missing.stage_name
        )
        if missing.require_confirmation and recorded.get(missing.stage_name, False):
            blocked_reason = f"{label} blocked until {prerequisite_label} is confirmed."
            return None, blocked_reason, _confirm_stage_command(missing.stage_name)
        blocked_reason = f"{label} blocked until {prerequisite_label} is recorded."
        return None, blocked_reason, triage_manual_stage_command(missing.stage_name)
    return None, None, None


def compute_triage_progress(stages_data: dict) -> TriageProgress:
    """Return canonical triage-stage progression for display and validation.

    The stored stage map is read as-is. This function used to synthesize a
    ``strategize`` record (``confirmed_at: "legacy"``) whenever a later stage
    was present without it, so a run that never did strategize displayed it as
    confirmed and every prerequisite chain started from a stage that had not
    happened. The stored map is the only honest view.
    """
    stage_map = stages_data if isinstance(stages_data, dict) else {}
    readiness, recorded, confirmed = _stage_readiness(stage_map)
    current_stage, blocked_reason, next_command = _next_stage_progress(
        recorded, confirmed
    )
    return TriageProgress(
        stages=tuple(readiness),
        current_stage=current_stage,
        blocked_reason=blocked_reason,
        next_command=next_command,
        completed_count=sum(1 for stage in readiness if stage.recorded),
        confirmed_count=sum(1 for stage in readiness if stage.confirmed),
    )


def triage_stage_prompt_command(stage: str) -> str:
    """Return the command that prints the current prompt for one stage.

    The prompt is the input an external LLM/agent reviews for the stage; the
    ingest step is the matching manual stage command
    (:func:`triage_manual_stage_command`).
    """
    resolved_stage = str(stage).strip().lower()
    if resolved_stage not in _PROMPTABLE_STAGES:
        supported = ", ".join(sorted(_PROMPTABLE_STAGES))
        raise ValueError(f"Unsupported triage stage: {stage!r}. Valid: {supported}")
    return f"amussis plan triage --stage-prompt {resolved_stage}"


def triage_manual_stage_command(stage: str) -> str:
    """Return the manual fallback command for a triage stage."""
    resolved_stage = str(stage).strip().lower()
    if resolved_stage not in _MANUAL_STAGE_COMMANDS:
        supported = ", ".join(sorted(_MANUAL_STAGE_COMMANDS))
        raise ValueError(f"Unsupported triage stage: {stage!r}. Valid: {supported}")
    return _MANUAL_STAGE_COMMANDS[resolved_stage]


__all__ = [
    "StagePrerequisite",
    "StageReadiness",
    "TriageProgress",
    "TRIAGE_STAGE_DEPENDENCIES",
    "TRIAGE_STAGE_LABELS",
    "TRIAGE_STAGE_PREREQUISITES",
    "TRIAGE_CMD_CLUSTER_ADD",
    "TRIAGE_CMD_CLUSTER_CREATE",
    "TRIAGE_CMD_CLUSTER_ENRICH",
    "TRIAGE_CMD_CLUSTER_ENRICH_COMPACT",
    "TRIAGE_CMD_CLUSTER_STEPS",
    "TRIAGE_CMD_COMPLETE",
    "TRIAGE_CMD_SENSE_CHECK",
    "TRIAGE_CMD_STRATEGIZE",
    "TRIAGE_CMD_COMPLETE_VERBOSE",
    "TRIAGE_CMD_CONFIRM_EXISTING",
    "TRIAGE_CMD_ENRICH",
    "TRIAGE_CMD_OBSERVE",
    "TRIAGE_CMD_ORGANIZE",
    "TRIAGE_CMD_REFLECT",
    "compute_triage_progress",
    "triage_manual_stage_command",
    "triage_stage_prompt_command",
]
