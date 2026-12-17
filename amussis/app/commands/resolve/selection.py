"""Validation and preflight helpers for resolve command flows."""

from __future__ import annotations

import argparse
from dataclasses import dataclass

from amussis import state as state_mod
from amussis.app.commands.helpers.attestation import (
    show_attestation_requirement,
    validate_attestation,
)
from amussis.base.enums import Status
from amussis.base.exception_sets import UsageError


@dataclass(frozen=True)
class ResolveOutcome:
    """Actual result of one resolve mutation, independent of query.json."""

    resolved: tuple[str, ...]
    next_command: str
    bypassed_gates: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolveQueryContext:
    patterns: list[str]
    status: str
    resolved: list[str]
    next_command: str
    prev_overall: float | None
    prev_objective: float | None
    prev_strict: float | None
    prev_verified: float | None
    attestation: str | None
    narrative: dict
    state: dict


def _validate_resolve_inputs(args: argparse.Namespace, attestation: str | None) -> None:
    if args.status == Status.OPEN:
        return
    if not validate_attestation(attestation):
        show_attestation_requirement("Manual resolve")
        raise UsageError("Manual resolve requires a valid attestation.")


def _previous_score_snapshot(state: dict) -> state_mod.ScoreSnapshot:
    """Load a score snapshot for comparison after resolve operations."""
    return state_mod.score_snapshot(state)

