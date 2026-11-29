"""External cloud-review session helpers for review command."""

from __future__ import annotations

import json
import secrets
import shlex
import subprocess  # nosec B404
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.runner.codex_batch import (
    FollowupScanDeps,
    run_followup_scan,
)
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import (
    EXIT_FAILURE,
    CommandError,
    PlanGateBlockedError,
    UsageError,
)
from amussis.base.output.terminal import colorize, format_name_list
from amussis.base.prompt_text import single_line
from amussis.engine._state.resolution import coerce_assessment_score
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import scored_dimensions_for_lang

from .batch.orchestrator import FOLLOWUP_SCAN_TIMEOUT_SECONDS
from amussis.intelligence.review.batch.scope import (
    enforce_trusted_import_coverage_gate,
    normalize_dimension_list,
)
from .importing.cmd import do_import, do_validate_import
from .importing.flags import ReviewImportConfig
from amussis.intelligence.review.packet.build import (
    build_external_submit_next_command,
    build_review_packet_payload,
    resolve_review_packet_context,
)
from .packet.build import write_review_packet_snapshot
from .prompt_sections import (
    build_batch_context,
    explode_to_single_dimension,
    join_non_empty_sections,
    render_batch_identity_block,
    render_dimension_context_block,
    render_dimension_deferral_context,
    render_dimension_prompts_block,
    render_historical_focus,
    render_judgment_findings_section,
    render_mechanical_concern_signals,
    render_scan_evidence_note,
    render_scope_enums,
    render_scoring_frame,
    render_task_requirements,
)
from amussis.intelligence.review.untrusted import render_untrusted_data_notice
from .runner_packets import run_identity, run_stamp, sha256_file
from .runtime.setup import setup_lang_concrete
from amussis.intelligence.review.runtime.paths import (
    blind_packet_path as _blind_packet_path,
)
from amussis.intelligence.review.runtime.paths import (
    external_session_root as _external_session_root,
)
from amussis.intelligence.review.runtime.paths import (
    review_packet_dir as _review_packet_dir,
)
from amussis.intelligence.review.runtime.paths import (
    runtime_project_root as _runtime_project_root,
)
from amussis.intelligence.review.runtime.paths import (
    validate_path_token,
)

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
    # ``ext_`` prefix plus the per-run identity: the same token names this
    # session's blind packet, so it has to be unique per session and not merely
    # per second.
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
    # Canonical form, not the raw argument: ``_session_file`` below and the
    # ``payload_id`` comparison both have to use the same string the packet
    # was named with, or a padded id reads as a missing session.
    session_id = _validate_session_id(session_id)
    path = _session_file(session_id)
    payload = _load_json_object(path, label="session")
    payload_id = str(payload.get("session_id", "")).strip()
    if payload_id != session_id:
        raise UsageError(
            f"Error: session id mismatch in {path} (expected {session_id}, found {payload_id or '<missing>'}).",
        )
    return path, payload


def _prepare_packet_snapshot(
    args,
    state: dict,
    lang,
    *,
    config: dict[str, Any],
    stamp: str,
) -> tuple[dict[str, Any], Path, Path]:
    """Prepare holistic review packet and persist immutable+blind snapshots.

    ``stamp`` must identify this session, not merely this second: the blind
    packet is what the session's provenance hash points at, so a path shared
    with any other session lets a later ``--external-start`` overwrite it and
    makes the earlier reviewer's honest submission look untrusted.
    """
    context = resolve_review_packet_context(args)
    next_command = build_external_submit_next_command(context)
    try:
        packet = build_review_packet_payload(
            state=state,
            lang=lang,
            config=config,
            context=context,
            next_command=next_command,
            setup_lang_fn=setup_lang_concrete,
        )
    except ValueError as exc:
        msg = str(exc).strip()
        if not msg:
            msg = f"no files found at path '{context.path}'. Nothing to review."
        raise CommandError(msg, exit_code=1) from exc

    blind_target = _blind_packet_path(stamp=stamp)
    packet_path, blind_path = write_review_packet_snapshot(
        packet,
        stamp=stamp,
        review_packet_dir_override=_review_packet_dir(),
        blind_path_override=blind_target,
        safe_write_text_fn=safe_write_text,
    )
    # Published after the write, and never inside the snapshot: the packet
    # artifacts describe the review, the location belongs to ``query.json``.
    # The session record has carried it since ``944063e77c``; query.json now
    # carries it too, so nothing downstream has to guess the filename.
    packet["blind_packet_path"] = str(blind_path)
    write_query(packet)
    return packet, packet_path, blind_path


def _build_template_payload(packet: dict[str, Any], *, session_id: str, token: str) -> dict[str, Any]:
    dimensions = [
        dim
        for dim in packet.get("dimensions", [])
        if isinstance(dim, str) and dim.strip()
    ]
    return {
        "session": {
            "id": session_id,
            "token": token,
        },
        "assessments": {dim: 0 for dim in dimensions},
        "dimension_notes": {},
        "dimension_judgment": {},
        "context_updates": {},
        "issues": [],
    }


def _build_claude_launch_prompt(
    *,
    session_id: str,
    token: str,
    blind_path: Path,
    template_path: Path,
    output_path: Path,
    packet: dict[str, Any],
) -> str:
    """Build a copy/paste-ready prompt for a Claude blind reviewer subagent."""
    # The three paths derive from the project root, which a POSIX filesystem
    # may name with U+2028 or any other ``str.splitlines`` boundary. This
    # header sits above every fence and is copied verbatim into a subagent, so
    # each path is rendered as one line rather than interpolated raw.
    header = (
        "# Claude Blind Reviewer Launch Prompt\n\n"
        "You are an isolated blind reviewer. Do not use prior chat context, "
        "prior score history, or target-score anchoring.\n\n"
        f"Session id: {single_line(session_id)}\n"
        f"Session token: {single_line(token)}\n"
        f"Blind packet: {single_line(blind_path)}\n"
        f"Template JSON: {single_line(template_path)}\n"
        f"Output JSON path: {single_line(output_path)}\n\n"
    )

    raw_batches = packet.get("investigation_batches", [])
    if not isinstance(raw_batches, list):
        raw_batches = []
    raw_dim_prompts = packet.get("dimension_prompts")
    dim_prompts: dict[str, dict[str, object]] = (
        raw_dim_prompts if isinstance(raw_dim_prompts, dict) else {}
    )
    batches = explode_to_single_dimension(
        [b for b in raw_batches if isinstance(b, dict)],
        dimension_prompts=dim_prompts or None,
    )

    all_dims: set[str] = set()
    combined_cap = 0
    batch_sections: list[str] = []
    for i, batch in enumerate(batches):
        ctx = build_batch_context(batch, i)
        all_dims.update(ctx.dimension_set)
        combined_cap += ctx.issues_cap
        dimension_contexts = batch.get("dimension_contexts")

        section = (
            f"--- Batch {i + 1} ---\n"
            + render_untrusted_data_notice()
            + render_batch_identity_block(
                batch_index=i + 1,
                name=ctx.name,
                rationale=ctx.rationale,
            )
        )
        section += render_dimension_prompts_block(
            ctx.dimensions,
            ctx.dimension_prompts or dim_prompts,
        )
        section += render_dimension_context_block(
            ctx.dimensions,
            dimension_contexts if isinstance(dimension_contexts, dict) else {},
        )
        section += render_historical_focus(batch)
        section += render_dimension_deferral_context(batch)
        section += render_mechanical_concern_signals(batch)
        section += render_judgment_findings_section(batch)
        batch_sections.append(section)

    if not combined_cap:
        combined_cap = 10

    output_schema = (
        "Output schema:\n"
        "{\n"
        '  "session": {"id": "<preserve from template>", "token": "<preserve from template>"},\n'
        '  "assessments": {"<dimension>": <0-100 with one decimal place>},\n'
        '  "dimension_notes": {\n'
        '    "<dimension>": {\n'
        '      "evidence": ["specific code observations"],\n'
        '      "impact_scope": "local|module|subsystem|codebase",\n'
        '      "fix_scope": "single_edit|multi_file_refactor|architectural_change",\n'
        '      "confidence": "high|medium|low"\n'
        "    }\n"
        "  },\n"
        '  "dimension_judgment": {\n'
        '    "<dimension>": {\n'
        '      "dimension_character": "2-3 sentences characterizing the overall nature of this dimension, synthesizing both positive characteristics and defects",\n'
        '      "score_rationale": "2-3 sentences explaining the score, referencing global anchors"\n'
        "    }\n"
        "  },\n"
        '  "issues": [{\n'
        '    "dimension": "<dimension>",\n'
        '    "identifier": "short_id",\n'
        '    "summary": "one-line defect summary",\n'
        '    "related_files": ["relative/path.py"],\n'
        '    "evidence": ["specific code observation"],\n'
        '    "suggestion": "concrete fix recommendation",\n'
        '    "confidence": "high|medium|low",\n'
        '    "impact_scope": "local|module|subsystem|codebase",\n'
        '    "fix_scope": "single_edit|multi_file_refactor|architectural_change",\n'
        '    "root_cause_cluster": "optional_cluster_name",\n'
        '    "concern_verdict": "confirmed|dismissed  // for concern signals only",\n'
        '    "concern_fingerprint": "abc123  // required when dismissed; copy from signal fingerprint",\n'
        '    "reasoning": "why dismissed  // optional, for dismissed only"\n'
        "  }],\n"
        '  "context_updates": {\n'
        '    "<dimension>": {\n'
        '      "add": [{"header": "short label", "description": "why this is the way it is", "settled": true|false, "positive": true|false}],\n'
        '      "remove": ["header of insight to remove"],\n'
        '      "settle": ["header of insight to mark as settled"],\n'
        '      "unsettle": ["header of insight to unsettle"]\n'
        "    }  // omit or leave empty when no context changes\n"
        "  }\n"
        "}\n\n"
    )

    session_requirements = (
        "Session requirements:\n"
        f"1. Keep `session.id` exactly `{session_id}`.\n"
        f"2. Keep `session.token` exactly `{token}`.\n"
        "3. Do not include provenance metadata (CLI injects canonical provenance).\n"
    )

    from amussis.engine._plan.policy.execution_constraints import render_constraints
    from amussis.engine.plan_state import load_policy_result, render_policy_block

    policy_result = load_policy_result()
    policy_text = render_policy_block(policy_result.policy)
    if not policy_result.ok:
        print(
            colorize(
                f"  Warning: ignoring malformed project policy ({policy_result.message or 'unknown error'}).",
                "yellow",
            )
        )
    constraints_text = render_constraints(
        header="## Execution Constraints\n\nNever suggest changes that:",
    )

    return join_non_empty_sections(
        header,
        *batch_sections,
        policy_text,
        constraints_text,
        render_scoring_frame(),
        render_scan_evidence_note(),
        render_task_requirements(issues_cap=combined_cap, dim_set=all_dims),
        render_scope_enums(),
        output_schema,
        session_requirements,
    )


def do_external_start(args, state, lang, *, config: dict[str, Any] | None = None) -> None:
    """Start an external review session with CLI-issued provenance context."""
    config = config or {}
    runner = str(getattr(args, "external_runner", "claude")).strip().lower()
    if runner not in _EXTERNAL_SUPPORTED_RUNNERS:
        raise UsageError(
            f"Error: unsupported external runner '{runner}'. Supported: claude.",
        )
    ttl_hours = int(getattr(args, "session_ttl_hours", 24) or 0)
    if ttl_hours <= 0:
        raise UsageError("Error: --session-ttl-hours must be > 0.")

    # The session id is created first so the packet artifacts it owns can be
    # scoped to it; two sessions in the same second must not share a blind
    # packet (its hash is the submission's provenance).
    now = _utc_now()
    expires = now + timedelta(hours=ttl_hours)
    session_id = _session_id()
    token = secrets.token_hex(16)

    packet, packet_path, blind_path = _prepare_packet_snapshot(
        args,
        state,
        lang,
        config=config,
        stamp=session_id,
    )
    packet_hash = sha256_file(blind_path)
    if not isinstance(packet_hash, str):
        raise CommandError(f"Error: failed to hash blind packet: {blind_path}")

    session_dir = _session_dir(session_id)
    session_dir.mkdir(parents=True, exist_ok=True)

    template_payload = _build_template_payload(packet, session_id=session_id, token=token)
    template_path = session_dir / "review_result.template.json"
    instructions_path = session_dir / "reviewer_instructions.md"
    launch_prompt_path = session_dir / "claude_launch_prompt.md"
    output_path = session_dir / "review_result.json"
    session_path = _session_file(session_id)

    session_payload = {
        "session_id": session_id,
        "status": "open",
        "runner": runner,
        "created_at": _iso_seconds(now),
        "expires_at": _iso_seconds(expires),
        "ttl_hours": ttl_hours,
        "token": token,
        "attest": EXTERNAL_ATTEST_TEXT,
        "packet_path": str(packet_path),
        "blind_packet_path": str(blind_path),
        "packet_sha256": packet_hash,
        "template_path": str(template_path),
        "launch_prompt_path": str(launch_prompt_path),
        "instructions_path": str(instructions_path),
        "expected_output_path": str(output_path),
    }
    safe_write_text(session_path, json.dumps(session_payload, indent=2) + "\n")
    safe_write_text(template_path, json.dumps(template_payload, indent=2) + "\n")
    safe_write_text(
        launch_prompt_path,
        _build_claude_launch_prompt(
            session_id=session_id,
            token=token,
            blind_path=blind_path,
            template_path=template_path,
            output_path=output_path,
            packet=packet,
        )
        + "\n",
    )

    instructions = "\n".join(
        [
            "# External Blind Review Session",
            "",
            f"Session id: {session_id}",
            f"Session token: {token}",
            f"Blind packet: {blind_path}",
            f"Template output: {template_path}",
            f"Claude launch prompt: {launch_prompt_path}",
            f"Expected reviewer output: {output_path}",
            "",
            "Happy path:",
            "1. Open the Claude launch prompt file and paste it into a context-isolated subagent task.",
            "2. Reviewer writes JSON output to the expected reviewer output path.",
            "3. Submit with the printed --external-submit command.",
            "",
            "Reviewer output requirements:",
            "1. Return JSON with top-level keys: session, assessments, issues.",
            f"2. session.id must be `{session_id}`.",
            f"3. session.token must be `{token}`.",
            "4. Include issues with required schema fields (dimension/identifier/summary/related_files/evidence/suggestion/confidence).",
            "5. Use the blind packet only (no score targets or prior context).",
        ]
    )
    safe_write_text(instructions_path, instructions + "\n")

    submit_cmd = (
        "amussis review --external-submit "
        f"--session-id {session_id} --import {output_path}"
    )
    submit_with_scan_cmd = f"{submit_cmd} --scan-after-import"
    print(colorize("\n  External review session started.", "bold"))
    print(colorize(f"  Runner: {runner}", "dim"))
    print(colorize(f"  Session id: {session_id}", "dim"))
    print(colorize(f"  Session expires: {session_payload['expires_at']}", "dim"))
    print(colorize(f"  Immutable packet: {packet_path}", "dim"))
    print(colorize(f"  Blind packet: {blind_path}", "dim"))
    print(colorize(f"  Session file: {session_path}", "dim"))
    print(colorize(f"  Reviewer template: {template_path}", "dim"))
    print(colorize(f"  Claude launch prompt: {launch_prompt_path}", "dim"))
    print(colorize(f"  Reviewer instructions: {instructions_path}", "dim"))
    print(colorize("\n  Next steps:", "yellow"))
    print(
        colorize(
            f"  1. Open launch prompt: `cat {shlex.quote(str(launch_prompt_path))}`",
            "dim",
        )
    )
    print(colorize(f"  2. Reviewer output target: `{output_path}`", "dim"))
    print(colorize(f"  3. Submit results: `{submit_cmd}`", "dim"))
    print(colorize(f"  4. Optional auto-rescan: `{submit_with_scan_cmd}`", "dim"))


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
            # Compare against the same canonical keys the importer stores, so a
            # ``naming-quality`` packet entry is not reported missing when the
            # reviewer answered ``naming_quality``.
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
        # Same coercion the importer uses, so the gate counts exactly the
        # dimensions ``store_assessments`` will be able to score.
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
    # The warning whitelist and the demand set must both match the scoring
    # whitelist the importer applies (``scored_dimensions_for_lang`` =
    # ``load_dimensions_for_lang``'s dimension list, not the prompt map). A
    # payload scoring a name the language does not score — one an override
    # gives a rubric but the scored list omits — is warned about here;
    # otherwise it is refused only later, at import, after the operator spent
    # the external review.
    scored_dimensions = [
        normalize_dimension_name(dimension)
        for dimension in scored_dimensions_for_lang(lang_name)
        if isinstance(dimension, str)
    ]
    scored_set = set(scored_dimensions)
    # An unresolved language leaves the scored set empty; fall back to the
    # session packet's declared scope so every reviewed name stays known
    # instead of flooding the warning with false positives.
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

    # The gate may only demand dimensions the current language data scores:
    # a packet's metadata can outlive that data (override edited or removed
    # between session start and submit), and demanding an assessment the import
    # validator refuses would make the submit unwinnable after the review work.
    # With an unresolved language (empty scored set) keep the original demand
    # rather than dropping the coverage guarantee vacuously.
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
        # This attestation is ours, not the operator's: the flag-conflict
        # rules must not refuse --allow-partial for a flag nobody typed.
        external_submit=True,
    )

    if dry_run:
        do_validate_import(
            str(canonical_path),
            lang,
            import_config=_import_config,
        )
        return

    # The trusted-import path refuses partial coverage before it writes state;
    # the external path must apply the same contract, otherwise a reviewer that
    # scored nothing exits 0 and the score silently does not move.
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
        code = run_followup_scan(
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
        )
        if code != 0:
            # A child's status must never become ours: it can be any value,
            # including one this CLI uses for a different meaning (PLAN-D §3.4).
            raise CommandError(
                f"External review exited with code {code}",
                exit_code=EXIT_FAILURE,
                details={"child_exit_code": code},
            )

    # The import's own side effects are done (session marked submitted, follow-up
    # scan run); only now can a failed badge refresh fail the command.
    if isinstance(pending_error, CommandError):
        raise pending_error


__all__ = ["do_external_start", "do_external_submit", "EXTERNAL_ATTEST_TEXT"]
