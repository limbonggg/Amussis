"""Resolve request validation helpers."""

from __future__ import annotations

import argparse

from amussis.base.enums import Status
from amussis.base.exception_sets import CommandError, EXIT_USAGE, UsageError
from amussis.engine.state_api import (
    FORBIDDEN_CALLER_EVIDENCE_FIELDS,
    normalize_operator_verdict,
    normalize_resolution_status,
    normalize_verdict_reason,
)

from .selection import _validate_resolve_inputs


def _validate_verdict_inputs(args: argparse.Namespace) -> None:
    """Fail closed on caller-stamped evidence and untyped verdicts."""
    injected = sorted(
        field
        for field in FORBIDDEN_CALLER_EVIDENCE_FIELDS
        if getattr(args, field, None) is not None
    )
    if injected:
        raise UsageError(
            "Caller-supplied reconciliation evidence is not accepted: "
            + ", ".join(injected)
            + ". Only a covering scan may write those fields."
        )
    verdict_raw = getattr(args, "verdict", None)
    reason_raw = getattr(args, "verdict_reason", None)
    try:
        if verdict_raw is not None or reason_raw is not None:
            verdict = normalize_operator_verdict(verdict_raw)
            reason = normalize_verdict_reason(reason_raw)
            args.verdict = verdict
            args.verdict_reason = reason
            args.status = verdict
        else:
            args.status = normalize_resolution_status(
                getattr(args, "status", Status.FIXED)
            )
    except ValueError as exc:
        raise UsageError(str(exc)) from exc


def _validate_fixed_note(args: argparse.Namespace) -> bool:
    """A ``fixed`` resolve needs a non-empty operator note (presence only)."""
    if args.status != Status.FIXED:
        return True
    note = getattr(args, "note", None)
    return bool(isinstance(note, str) and note.strip())


def validate_resolve_request(args: argparse.Namespace) -> str | None:
    _validate_verdict_inputs(args)
    attestation = getattr(args, "attest", None)
    _validate_resolve_inputs(args, attestation)
    if not _validate_fixed_note(args):
        raise CommandError(
            "--status fixed requires --note describing the fix.",
            exit_code=EXIT_USAGE,
        )
    return attestation


__all__ = [
    "_validate_fixed_note",
    "_validate_verdict_inputs",
    "validate_resolve_request",
]
