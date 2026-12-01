"""External cloud-review session helpers for review command."""

from __future__ import annotations

import json
import secrets
import shlex
from datetime import timedelta
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.query import write_query
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import (
    CommandError,
    UsageError,
)
from amussis.base.output.terminal import colorize
from amussis.base.prompt_text import single_line
from amussis.intelligence.review.packet.build import (
    build_external_submit_next_command,
    build_review_packet_payload,
    resolve_review_packet_context,
)
from amussis.intelligence.review.runtime.paths import (
    blind_packet_path as _blind_packet_path,
)
from amussis.intelligence.review.runtime.paths import (
    external_session_root as _external_session_root,
)
from amussis.intelligence.review.runtime.paths import (
    review_packet_dir as _review_packet_dir,
)
from amussis.intelligence.review.untrusted import render_untrusted_data_notice

from .external_session import (
    EXTERNAL_ATTEST_TEXT,
    _EXTERNAL_SUPPORTED_RUNNERS,
    _ensure_session_not_expired,
    _ensure_session_open,
    _iso_seconds,
    _load_json_object,
    _parse_iso,
    _session_dir,
    _session_file,
    _session_id,
    _session_payload,
    _utc_now,
    _validate_session_id,
)
from .external_submit import (
    _canonical_external_payload,
    _enforce_external_coverage_gate,
    _imported_assessment_dimensions,
    _session_packet_dimensions,
    do_external_submit,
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
from .runner_packets import sha256_file
from .runtime.setup import setup_lang_concrete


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


__all__ = ["do_external_start", "do_external_submit", "EXTERNAL_ATTEST_TEXT"]
