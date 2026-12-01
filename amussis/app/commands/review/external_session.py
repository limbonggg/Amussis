"""Shared external-review session lookup, lifecycle guards, and attest text."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from amussis.base.exception_sets import (
    PlanGateBlockedError,
    UsageError,
)
from amussis.intelligence.review.runtime.paths import (
    external_session_root as _external_session_root,
)
from amussis.intelligence.review.runtime.paths import (
    validate_path_token,
)

from .runner_packets import run_identity

EXTERNAL_ATTEST_TEXT = (
    "I validated this review was completed without awareness of overall score and is unbiased."
)
_EXTERNAL_SUPPORTED_RUNNERS = {"claude"}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso_seconds(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_iso(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _session_id() -> str:
    return f"ext_{run_identity()}"


def _session_dir(session_id: str) -> Path:
    return _external_session_root() / session_id


def _session_file(session_id: str) -> Path:
    return _session_dir(session_id) / "session.json"


def _validate_session_id(session_id: str) -> str:
    """Return the canonical session id, refusing one that escapes its directory.

    The identical token names this session's blind packet, so the guard is the
    shared one in ``runtime_paths`` — one implementation, one error shape, and
    no way for the two checks to drift apart.

    Callers MUST bind the return value.  The session directory, its
    ``session.json`` and the blind packet inside it are all named by this one
    token, and the validator normalises surrounding whitespace: deriving some
    of them from the raw argument and some from the validated one would give a
    padded ``--session-id`` two distinct identities in the same session.
    """
    return validate_path_token(session_id, label="--session-id")


def _load_json_object(path: Path, *, label: str) -> dict[str, Any]:
    if not path.exists():
        raise UsageError(f"Error: {label} not found: {path}")
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise UsageError(f"Error: failed reading {label}: {exc}") from exc
    if not isinstance(payload, dict):
        raise UsageError(f"Error: {label} must contain a JSON object.")
    return payload


def _session_payload(session_id: str) -> tuple[Path, dict[str, Any]]:
    session_id = _validate_session_id(session_id)
    path = _session_file(session_id)
    payload = _load_json_object(path, label="session")
    payload_id = str(payload.get("session_id", "")).strip()
    if payload_id != session_id:
        raise UsageError(
            f"Error: session id mismatch in {path} (expected {session_id}, found {payload_id or '<missing>'}).",
        )
    return path, payload


def _ensure_session_open(session: dict[str, Any]) -> None:
    status = str(session.get("status", "open")).strip().lower()
    if status == "open":
        return
    raise PlanGateBlockedError(
        f"Error: session is not open (status={status or 'unknown'}). Start a new session with --external-start.",
    )


def _ensure_session_not_expired(session: dict[str, Any]) -> None:
    expires_at = _parse_iso(session.get("expires_at"))
    if expires_at is None:
        raise PlanGateBlockedError(
            "Error: session metadata is missing/invalid expires_at.",
        )
    now = _utc_now()
    if now <= expires_at:
        return
    raise PlanGateBlockedError(
        f"Error: session expired at {session.get('expires_at')}. Start a new session with --external-start.",
    )
