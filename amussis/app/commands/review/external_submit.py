"""External review submit command: canonical provenance and coverage gate."""

from __future__ import annotations

import json
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Any

from amussis.app.commands.runner.codex_batch import (
    FollowupScanDeps,
    run_followup_scan_or_raise,
)
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import (
    CommandError,
    UsageError,
)
from amussis.base.output.terminal import colorize, format_name_list
from amussis.engine._state.resolution import coerce_assessment_score
from amussis.intelligence.review.batch.scope import (
    enforce_trusted_import_coverage_gate,
    normalize_dimension_list,
)
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import scored_dimensions_for_lang
from amussis.intelligence.review.runtime.paths import (
    runtime_project_root as _runtime_project_root,
)

from .batch.orchestrator import FOLLOWUP_SCAN_TIMEOUT_SECONDS
from .external_session import (
    EXTERNAL_ATTEST_TEXT,
    _EXTERNAL_SUPPORTED_RUNNERS,
    _ensure_session_not_expired,
    _ensure_session_open,
    _iso_seconds,
    _load_json_object,
    _session_payload,
    _utc_now,
)
from .importing.cmd import do_import, do_validate_import
from .importing.flags import ReviewImportConfig
from .runner_packets import run_stamp


def _canonical_external_payload(
    raw_payload: dict[str, Any],
    *,
    session: dict[str, Any],
) -> dict[str, Any]:
    """Return import payload with canonical provenance and required session token."""
    session_meta = raw_payload.get("session")
    if not isinstance(session_meta, dict):
        raise UsageError(
            "Error: external reviewer payload must include top-level `session` object."
            ' Expected: {"session":{"id":"...","token":"..."},"assessments":{...},"issues":[...]}',
        )

    payload_id = str(session_meta.get("id", "")).strip()
    payload_token = str(session_meta.get("token", "")).strip()
    expected_id = str(session.get("session_id", "")).strip()
    expected_token = str(session.get("token", "")).strip()
    if payload_id != expected_id or payload_token != expected_token:
        raise UsageError(
            "Error: session id/token mismatch in external reviewer payload."
            " Regenerate output using the session template/instructions.",
        )

    payload = {
        key: value
        for key, value in raw_payload.items()
        if key not in {"session", "provenance"}
    }
    payload["provenance"] = {
        "kind": "blind_review_batch_import",
        "blind": True,
        "runner": str(session.get("runner", "claude")),
        "session_id": str(session.get("session_id", "")),
        "created_at": _iso_seconds(_utc_now()),
        "packet_path": str(session.get("blind_packet_path", "")),
        "packet_sha256": str(session.get("packet_sha256", "")),
    }
    return payload


def _session_packet_dimensions(session: dict[str, Any]) -> list[str]:
    """Return the dimensions the session's packet asked the reviewer to score.

    The immutable packet is authoritative; the blind packet (which the reviewer
    was given) is the fallback because it is always written at session start.
    An empty result means the session predates packet metadata and coverage
    cannot be verified from it.
    """
    for key in ("packet_path", "blind_packet_path"):
        raw = session.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            payload = json.loads(Path(raw).read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        dimensions = normalize_dimension_list(payload.get("dimensions"))
        if dimensions:
            return normalize_dimension_list(
                [
                    normalize_dimension_name(dimension)
                    for dimension in dimensions
                ]
            )
    return []


def _imported_assessment_dimensions(payload: dict[str, Any]) -> set[str]:
    """Return dimensions carrying a usable score in one external payload."""
    assessments = payload.get("assessments")
    if not isinstance(assessments, dict):
        return set()
    dimensions: set[str] = set()
    for raw_dimension, value in assessments.items():
        if not isinstance(raw_dimension, str) or not raw_dimension.strip():
            continue
        if coerce_assessment_score(value) is None:
            continue
        dimensions.add(normalize_dimension_name(raw_dimension))
    return dimensions


def _enforce_external_coverage_gate(
    *,
    payload: dict[str, Any],
    session: dict[str, Any],
    lang,
    allow_partial: bool,
    scan_path: str,
) -> None:
    """Refuse a partial external review exactly like the trusted import path.

    A reviewer that scores only some of the packet's dimensions must not be
    imported silently: the score would not move and the untouched dimensions
    would look reviewed. Unknown dimension keys are named so a typo does not
    disappear behind a generic coverage error.
    """
    selected_dimensions = _session_packet_dimensions(session)
    if not selected_dimensions:
        print(
            colorize(
                "  Warning: cannot verify review coverage — this session has no "
                "packet dimension metadata.",
                "yellow",
            ),
            file=sys.stderr,
        )
        return

    imported_dimensions = _imported_assessment_dimensions(payload)
    lang_name = str(getattr(lang, "name", "") or "")
    scored_dimensions = [
        normalize_dimension_name(dimension)
        for dimension in scored_dimensions_for_lang(lang_name)
        if isinstance(dimension, str)
    ]
    scored_set = set(scored_dimensions)
    known_dimensions = scored_set or set(selected_dimensions)
    unknown_dimensions = sorted(
        dimension
        for dimension in imported_dimensions
        if dimension not in known_dimensions
    )
    if unknown_dimensions:
        print(
            colorize(
                "  Warning: external reviewer payload scored unknown dimension(s): "
                f"{format_name_list(unknown_dimensions)}",
                "yellow",
            ),
            file=sys.stderr,
        )

    demanded_dimensions = (
        [dimension for dimension in selected_dimensions if dimension in scored_set]
        if scored_set
        else list(selected_dimensions)
    )
    missing_dimensions = [
        dimension
        for dimension in demanded_dimensions
        if dimension not in imported_dimensions
    ]
    enforce_trusted_import_coverage_gate(
        missing_dims=missing_dimensions,
        selected_dims=demanded_dimensions,
        allow_partial=allow_partial,
        scan_path=scan_path,
        colorize_fn=colorize,
    )


def do_external_submit(
    *,
    import_file: str,
    session_id: str,
    state: dict,
    lang,
    state_file,
    config: dict[str, Any] | None = None,
    allow_partial: bool = False,
    scan_after_import: bool = False,
    scan_path: str = ".",
    dry_run: bool = False,
) -> None:
    """Submit external reviewer output via session, adding canonical provenance."""
    config = config or {}
    session_path, session = _session_payload(session_id)
    _ensure_session_open(session)
    _ensure_session_not_expired(session)

    if str(session.get("runner", "")).strip().lower() not in _EXTERNAL_SUPPORTED_RUNNERS:
        raise CommandError(
            "Error: only Claude external sessions currently support durable score submit.",
        )

    issues_path = Path(import_file)
    raw_payload = _load_json_object(issues_path, label="external issues")
    canonical_payload = _canonical_external_payload(raw_payload, session=session)

    stamp = run_stamp()
    session_dir = session_path.parent
    canonical_path = session_dir / f"canonical_import_{stamp}.json"
    safe_write_text(canonical_path, json.dumps(canonical_payload, indent=2) + "\n")

    _import_config = ReviewImportConfig(
        config=config,
        allow_partial=allow_partial,
        attested_external=True,
        manual_attest=str(session.get("attest", EXTERNAL_ATTEST_TEXT)),
        external_submit=True,
    )

    if dry_run:
        do_validate_import(
            str(canonical_path),
            lang,
            import_config=_import_config,
        )
        return

    _enforce_external_coverage_gate(
        payload=canonical_payload,
        session=session,
        lang=lang,
        allow_partial=allow_partial,
        scan_path=scan_path,
    )

    pending_error = do_import(
        str(canonical_path),
        state,
        lang,
        state_file,
        import_config=_import_config,
    )

    submitted_at = _iso_seconds(_utc_now())
    session["status"] = "submitted"
    session["submitted_at"] = submitted_at
    session["submitted_input_file"] = str(issues_path)
    session["submitted_canonical_file"] = str(canonical_path)
    safe_write_text(session_path, json.dumps(session, indent=2) + "\n")

    if scan_after_import:
        run_followup_scan_or_raise(
            lang_name=lang.name,
            scan_path=scan_path,
            state_file=state_file,
            deps=FollowupScanDeps(
                project_root=_runtime_project_root(),
                timeout_seconds=FOLLOWUP_SCAN_TIMEOUT_SECONDS,
                python_executable=sys.executable,
                subprocess_run=subprocess.run,
                timeout_error=subprocess.TimeoutExpired,
                colorize_fn=colorize,
            ),
            error_message="External review exited with code {code}",
        )

    if isinstance(pending_error, CommandError):
        raise pending_error
