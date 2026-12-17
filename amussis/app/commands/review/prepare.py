"""Prepare flow for review command."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.query import write_query
from amussis.base.coercions import coerce_positive_int
from amussis.base.discovery.file_paths import safe_write_text
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.base.exception_sets import (
    EXIT_FAILURE,
    JSON_PARSE_EXCEPTIONS,
    CommandError,
    UsageError,
)
from amussis.base.output.terminal import colorize, format_name_list

from amussis.intelligence.review.packet.build import (
    ReviewPacketContext,
    build_review_packet_payload,
    build_import_next_command,
)
from amussis.intelligence.review.blind_packet import blind_workflow
from amussis.intelligence.review.dimensions.parse import parse_dimension_list
from amussis.intelligence.review.importing.policy import (
    BLIND_PROVENANCE_KIND,
    REVIEW_ANCHOR_ENV,
    packet_hmac_hex,
    review_anchor_key,
)
from amussis.intelligence.review.runtime.paths import runtime_project_root
from .packet.build import run_identity, write_review_packet_snapshot
from .runtime.setup import setup_lang_concrete
from amussis.intelligence.review.runtime.paths import (
    blind_packet_path,
    review_packet_dir,
)


def resolve_review_packet_context(args: object) -> ReviewPacketContext:
    """Parse shared packet options from CLI args."""
    dimensions = parse_dimension_list(args)
    retrospective = bool(getattr(args, "retrospective", True))
    retrospective_max_issues = coerce_positive_int(
        getattr(args, "retrospective_max_issues", None),
        default=30,
        minimum=1,
    )
    retrospective_max_batch_items = coerce_positive_int(
        getattr(args, "retrospective_max_batch_items", None),
        default=20,
        minimum=1,
    )
    return ReviewPacketContext(
        path=Path(getattr(args, "path", ".") or "."),
        state_path=(
            Path(getattr(args, "state"))
            if getattr(args, "state", None)
            else None
        ),
        dimensions=dimensions,
        retrospective=retrospective,
        retrospective_max_issues=retrospective_max_issues,
        retrospective_max_batch_items=retrospective_max_batch_items,
    )


def do_prepare(
    args,
    state,
    lang,
    _state_path,
    *,
    config: dict,
) -> None:
    """Prepare mode: build the blind packet and its sanitized query artifact."""
    context = resolve_review_packet_context(args)
    next_command = build_import_next_command(context)

    try:
        data = build_review_packet_payload(
            state=state,
            lang=lang,
            config=config,
            context=context,
            next_command=next_command,
            setup_lang_fn=setup_lang_concrete,
        )
    except ValueError as exc:
        msg = str(exc).strip()
        if msg and not msg.startswith("no files found at path"):
            # A malformed packet or context is a tool/config failure, not a
            # wrong scan path; the --path remedy below would misdirect the fix.
            raise CommandError(msg, exit_code=EXIT_FAILURE) from exc
        if not msg:
            msg = f"no files found at path '{context.path}'. Nothing to review."
        scan_path = (
            scan_path_of(state) if isinstance(state, dict) else None
        )
        if scan_path:
            msg += (
                f"\nHint: your last scan used --path {scan_path}. "
                f"Try: amussis review --prepare --path {scan_path}"
            )
        else:
            msg += "\nHint: pass --path <dir> matching the path used during scan."
        # No files at the named path is pure user input (the wrong --path
        # was scanned last): exit 2 like every other missing-path refusal,
        # not the malformed-packet failure above .
        raise UsageError(msg) from exc

    stamp = run_identity()
    blind_path = blind_packet_path(stamp=stamp)
    blind_payload = _write_blind_packet_snapshot(
        data, blind_path=blind_path, stamp=stamp
    )
    blind_bytes = blind_path.read_bytes()
    data["blind_packet_sha256"] = hashlib.sha256(blind_bytes).hexdigest()
    key = review_anchor_key()
    if key is None:
        print(
            colorize(
                f"\n  WARNING: {REVIEW_ANCHOR_ENV} is unset or shorter than 32 "
                "characters; the blind packet has no HMAC anchor. This batch "
                "cannot verify via --attested-external. Findings can still be "
                "imported. To apply durable assessment scores, either set "
                f"{REVIEW_ANCHOR_ENV} to at least 32 characters BEFORE running "
                "the review and prepare again, or use "
                "`--operator-attested --attest \"<why>\"` as an explicit "
                "unverified durable recovery path — scores on the operator's "
                "vouching, not certified or independent evidence.",
                "yellow",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )
    else:
        digest = packet_hmac_hex(blind_bytes, key)
        safe_write_text(blind_path.with_suffix(".hmac"), digest + "\n")
        data["blind_packet_hmac"] = digest
    data["blind_packet_path"] = str(blind_path)
    # The session_baseline was stamped onto the packet by
    # packet/build.py during build_review_packet_payload; the printed
    # provenance template below exposes it for the import drift guard.
    write_query(
        _prepare_query_payload(
            blind_payload,
            data,
            blind_path=blind_path,
            next_command=next_command,
        )
    )
    _print_prepare_summary(
        data,
        next_command=next_command,
        retrospective=context.retrospective,
        blind_path=blind_path,
    )


def _prepare_query_payload(
    blind_payload: dict[str, Any],
    data: dict[str, Any],
    *,
    blind_path: Path,
    next_command: str,
) -> dict[str, Any]:
    """Return the prepare query artifact: blind projection plus metadata.

    The blind packet is already anchor-free; only tiny operational fields
    are added on top of it. Full-packet extras (narrative, score snapshots,
    contracts, contexts, history, scan evidence) never enter query.json.
    """
    payload = dict(blind_payload)
    payload["blind_packet_path"] = str(blind_path)
    packet_sha = data.get("blind_packet_sha256")
    if isinstance(packet_sha, str) and packet_sha:
        payload["blind_packet_sha256"] = packet_sha
    packet_hmac = data.get("blind_packet_hmac")
    if isinstance(packet_hmac, str) and packet_hmac:
        payload["blind_packet_hmac"] = packet_hmac
    payload["next_command"] = next_command
    baseline = data.get("session_baseline")
    if isinstance(baseline, dict) and baseline:
        payload["session_baseline"] = baseline
    return payload


def _write_blind_packet_snapshot(
    data: dict[str, Any], *, stamp: str, blind_path: Path
) -> dict[str, Any]:
    """Persist the blind packet snapshot and prove it matches the query.

    ``review --prepare`` is the documented first step for every blind-review
    workflow, and the guidance a reviewer is handed points at the path this
    command prints and stores as ``query.json["blind_packet_path"]``.  Leaving
    the write to the batch/external flows meant that file either did not exist
    after step 1 or was a leftover from an earlier run whose dimensions no
    longer matched the packet in ``query.json``.  The name carries ``stamp``
    so a second prepare cannot overwrite the packet a first run's reviewer was
    handed.
    """
    try:
        written_blind_path = write_review_packet_snapshot(
            data,
            stamp=stamp,
            review_packet_dir_override=review_packet_dir(),
            blind_path_override=blind_path,
            safe_write_text_fn=safe_write_text,
        )
    except OSError as exc:
        raise CommandError(
            f"Error: could not write the blind review packet to {blind_path}: {exc}",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        ) from exc
    return _verify_blind_packet_matches_query(written_blind_path, data)


def _verify_blind_packet_matches_query(
    blind_path: Path, data: dict[str, Any]
) -> dict[str, Any]:
    """Refuse a blind packet that does not describe the packet just prepared."""
    try:
        blind_payload = json.loads(blind_path.read_text())
    except JSON_PARSE_EXCEPTIONS as exc:
        raise CommandError(
            f"Error: could not read back the blind review packet {blind_path}: {exc}",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        ) from exc
    if not isinstance(blind_payload, dict):
        raise CommandError(
            f"Error: blind review packet {blind_path} is not a JSON object.",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        )
    expected = _dimension_key(data.get("dimensions"))
    written = _dimension_key(blind_payload.get("dimensions"))
    if expected != written:
        raise CommandError(
            "Error: the blind review packet does not match the prepared packet "
            f"(dimensions {written!r} on disk vs {expected!r} prepared). "
            "Rerun `amussis review --prepare` so reviewers read this run's packet.",
            exit_code=1,
            details={"blind_packet_path": str(blind_path)},
        )
    return blind_payload


def _dimension_key(raw: object) -> tuple[str, ...] | None:
    """Return a comparable, order-insensitive key for a packet dimension list."""
    if not isinstance(raw, list):
        return None
    return tuple(sorted({str(item).strip() for item in raw if str(item).strip()}))

def _invalid_dimension_notices(data: dict) -> list[str]:
    """Return one notice per source of dimensions the language does not define.

    The packet's ``invalid_dimensions`` carries names it was asked for that
    the language defines nowhere: no rubric, no scorecard entry. Two sources
    exist, and those are the two the producer writes
    (``prepare_holistic_orchestration``): ``requested`` (CLI/API request) and
    ``default`` (the language's default list). There is deliberately no
    ``config`` source — no writer emits it, and a reader that accepts one
    documents a wiring that does not exist.

    The CLI prepare door refuses unknown names before a packet can exist
    (``intelligence/review/dimensions/parse.py``), so on that path the field
    is empty; this warning is the belt-and-braces surface for a direct API
    caller handing ``prepare_holistic_review_payload`` names the language has
    no rubric for.
    Those names still get a synthesized batch with no files
    (``prepare_batches_builders``). What the coverage gate then does depends
    on the name: if the language scores it (a default dimension whose rubric
    is missing), the gate demands its assessment; if it does not, the gate
    excludes it and says so. The message
    therefore cannot claim one outcome for every name.
    """
    raw = data.get("invalid_dimensions")
    if not isinstance(raw, dict):
        return []
    notices: list[str] = []
    for source in ("requested", "default"):
        values = raw.get(source)
        if not isinstance(values, list):
            continue
        names = sorted({str(value).strip() for value in values if str(value).strip()})
        if names:
            notices.append(f"{source}: {format_name_list(names)}")
    return notices

def _print_prepare_summary(
    data: dict, *, next_command: str, retrospective: bool, blind_path: Path,
) -> None:
    """Print the prepare summary to the terminal."""
    total = data.get("total_files", 0)
    batches = data.get("investigation_batches", [])
    print(colorize(f"\n  Holistic review prepared: {total} files in codebase", "bold"))
    if retrospective:
        print(
            colorize(
                "  Retrospective mode enabled: this packet is NOT blind "
                "(historical issue context is stripped and never persisted); "
                "--attested-external refuses it. Re-prepare with "
                "--no-retrospective for a blind packet.",
                "dim",
            )
        )
    invalid_notices = _invalid_dimension_notices(data)
    if invalid_notices:
        print(
            colorize(
                "\n  WARNING: no review rubric is defined for these dimensions;"
                " their batches will be empty, and any name the language still"
                " scores is demanded by the coverage gate:",
                "yellow",
            )
        )
        for notice in invalid_notices:
            print(colorize(f"    {notice}", "yellow"))
    if batches:
        print(
            colorize(
                "\n  Investigation batches (independent — can run in parallel):", "bold"
            )
        )
        for i, batch in enumerate(batches, 1):
            print(
                colorize(
                    f"    {i}. {batch['name']} — {batch['why']}",
                    "dim",
                )
            )
    print(colorize(f"\n  Blind packet: {blind_path}", "bold"))
    print(
        colorize(
            "  Reviewers must read that file only (score-anchoring fields are stripped).",
            "dim",
        )
    )
    packet_sha = data.get("blind_packet_sha256")
    if isinstance(packet_sha, str) and packet_sha:
        print(colorize(f"  Blind packet SHA-256: {packet_sha}", "bold"))
        print(
            colorize(
                "  Copy that hex into reviewed_packet.packet_sha256 in issues.json "
                "so coverage joins to this exact packet; without it coverage "
                "expectations are honestly unknown.",
                "dim",
            )
        )
    hmac_digest = data.get("blind_packet_hmac")
    if hmac_digest:
        print(colorize(f"  Blind packet HMAC: {hmac_digest}", "bold"))
        print(
            colorize(
                "  Copy that hex into provenance.packet_hmac in issues.json; "
                "the importer recomputes the HMAC over the exact retained "
                "packet bytes with the operator key (it never reads the .hmac file).",
                "dim",
            )
        )
    if hmac_digest and isinstance(packet_sha, str) and packet_sha:
        if retrospective:
            print(
                colorize(
                    "  NOTE: retrospective context was enabled, so this "
                    "provenance block is NOT valid for --attested-external "
                    "(a retrospective review is not blind). Re-prepare with "
                    "--no-retrospective for an attested-external import, or "
                    "recover with `--operator-attested --attest \"<why>\"` as "
                    "an explicit unverified durable recovery path (scores on "
                    "the operator's vouching — not certified or independent "
                    "evidence).",
                    "yellow",
                )
            )
        else:
            print(
                colorize(
                    "  Trusted import (--attested-external) needs this exact "
                    "provenance block in issues.json — every field required:",
                    "dim",
                )
            )
        try:
            display_path = blind_path.resolve().relative_to(
                runtime_project_root().resolve()
            )
        except ValueError:
            display_path = blind_path
        _baseline = data.get("session_baseline")
        _baseline_json = (
            json.dumps(_baseline, sort_keys=True)
            if isinstance(_baseline, dict) and _baseline
            else None
        )
        _prov_lines = [
            '    "provenance": {',
            f'      "kind": {json.dumps(BLIND_PROVENANCE_KIND)},',
            '      "blind": true,',
            '      "runner": "external",',
            f'      "packet_sha256": {json.dumps(packet_sha)},',
            f'      "packet_hmac": {json.dumps(str(hmac_digest))},',
            f'      "packet_path": {json.dumps(str(display_path))},',
            f'      "retrospective": {json.dumps(bool(retrospective))},',
        ]
        if _baseline_json is not None:
            _prov_lines.append(f'      "session_baseline": {_baseline_json}')
        else:
            # No baseline captured: drop the trailing comma line-correctly.
            _prov_lines[-1] = _prov_lines[-1].rstrip(",")
        _prov_lines.append("    }")
        for prov_line in _prov_lines:
            print(colorize(prov_line, "dim"))
        print(
            colorize(
                "  The same anchor key must be set at import time; without "
                "packet_path the importer cannot locate the retained packet.",
                "dim",
            )
        )
    print(colorize("\n  Workflow:", "bold"))
    for step_i, step in enumerate(blind_workflow(data.get("workflow", [])), 1):
        print(colorize(f"    {step_i}. {step}", "dim"))
    n_batches = len(data.get("investigation_batches", []))
    print(
        colorize(
            "\n  AGENT PLAN — review the prepared batches, then import the findings:",
            "yellow",
        )
    )
    print(
        colorize(
            f"  1. Review each investigation batch in this blind packet ({n_batches} batch(es))",
            "dim",
        )
    )
    print(
        colorize(
            "     with your LLM/agent of choice (batches are independent — parallelize)",
            "dim",
        )
    )
    print(
        colorize(
            "  2. Write ALL issues to issues.json (defects only; no fixes before import)",
            "dim",
        )
    )
    print(
        colorize(
            "  3. Import: `amussis review --import issues.json --scan-after-import`",
            "dim",
        )
    )
    print(
        colorize(
            "  4. Emergency only: `--manual-override --attest \"<why>\"` (provisional; expires at the second scan after import)",
            "dim",
        )
    )
    print(
        colorize(
            "\n  → Blind packet written. Batches are pre-defined — do NOT regroup dimensions yourself.",
            "cyan",
        )
    )


__all__ = ["do_prepare"]
