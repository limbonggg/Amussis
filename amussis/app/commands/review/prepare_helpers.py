"""Summary-rendering helpers for the review prepare flow."""

from __future__ import annotations

import json
from pathlib import Path

from amussis.base.output.terminal import colorize
from amussis.intelligence.review.blind_packet import blind_workflow
from amussis.intelligence.review.importing.policy import BLIND_PROVENANCE_KIND
from amussis.intelligence.review.packet.policy import (
    PACKET_MODE_BLIND,
    PACKET_MODE_RETROSPECTIVE,
    history_carried_verdicts,
    packet_carries_retrospective,
    packet_import_mode_message,
)
from amussis.intelligence.review.runtime.paths import runtime_project_root


def _print_retrospective_status(
    retrospective: bool,
    history_carried: bool,
    prior_verdicts: bool,
) -> None:
    if not retrospective:
        print(
            colorize(
                "  Retrospective context disabled: no historical review issues "
                "injected into packet.",
                "dim",
            )
        )
        return
    if history_carried:
        message = (
            "Retrospective context enabled: historical review issues "
            "injected into packet."
        )
    elif prior_verdicts:
        message = (
            "Retrospective context enabled: packet metadata marks prior "
            "verdicts; attested-external import is refused."
        )
    else:
        message = (
            "Retrospective context enabled: no prior review verdicts were "
            "found; the packet remains blind for import trust."
        )
    print(colorize(f"  {message}", "dim"))


def _packet_mode(data: dict, prior_verdicts: bool) -> str:
    packet_mode = data.get("review_packet_mode")
    if packet_mode not in (PACKET_MODE_BLIND, PACKET_MODE_RETROSPECTIVE):
        packet_mode = (
            PACKET_MODE_RETROSPECTIVE if prior_verdicts else PACKET_MODE_BLIND
        )
    return str(packet_mode)


def _print_packet_context(data: dict, prior_verdicts: bool) -> None:
    packet_mode = _packet_mode(data, prior_verdicts)
    print(colorize(f"  Packet context: {packet_mode}", "dim"))
    print(
        colorize(
            f"  {packet_import_mode_message(prior_verdicts=prior_verdicts)}",
            "dim",
        )
    )


def _print_invalid_dimension_warnings(invalid_notices: list[str]) -> None:
    if not invalid_notices:
        return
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


def _print_batches(batches: list) -> None:
    if not batches:
        return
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


def _print_blind_packet_header(blind_path: Path) -> None:
    print(colorize(f"\n  Blind packet: {blind_path}", "bold"))
    print(
        colorize(
            "  Reviewers must read that file only (score-anchoring fields are stripped).",
            "dim",
        )
    )


def _print_packet_sha(data: dict) -> None:
    packet_sha = data.get("blind_packet_sha256")
    if not isinstance(packet_sha, str) or not packet_sha:
        return
    print(colorize(f"  Blind packet SHA-256: {packet_sha}", "bold"))
    print(
        colorize(
            "  Copy that hex into reviewed_packet.packet_sha256 in issues.json "
            "so coverage joins to this exact packet; without it coverage "
            "expectations are honestly unknown.",
            "dim",
        )
    )


def _print_packet_hmac(data: dict) -> None:
    hmac_digest = data.get("blind_packet_hmac")
    if not hmac_digest:
        return
    print(colorize(f"  Blind packet HMAC: {hmac_digest}", "bold"))
    print(
        colorize(
            "  Copy that hex into provenance.packet_hmac in issues.json; "
            "the importer recomputes the HMAC over the exact retained "
            "packet bytes with the operator key (it never reads the .hmac file).",
            "dim",
        )
    )


def _provenance_lines(
    data: dict,
    *,
    blind_path: Path,
    packet_sha: str,
    hmac_digest: object,
    retrospective: bool,
) -> list[str]:
    try:
        display_path = blind_path.resolve().relative_to(
            runtime_project_root().resolve()
        )
    except ValueError:
        display_path = blind_path
    baseline = data.get("session_baseline")
    baseline_json = (
        json.dumps(baseline, sort_keys=True)
        if isinstance(baseline, dict) and baseline
        else None
    )
    lines = [
        '    "provenance": {',
        f'      "kind": {json.dumps(BLIND_PROVENANCE_KIND)},',
        '      "blind": true,',
        '      "runner": "external",',
        f'      "packet_sha256": {json.dumps(packet_sha)},',
        f'      "packet_hmac": {json.dumps(str(hmac_digest))},',
        f'      "packet_path": {json.dumps(str(display_path))},',
        f'      "retrospective": {json.dumps(bool(retrospective))},',
    ]
    if baseline_json is not None:
        lines.append(f'      "session_baseline": {baseline_json}')
    else:
        lines[-1] = lines[-1].rstrip(",")
    lines.append("    }")
    return lines


def _print_trusted_import_block(
    data: dict,
    *,
    blind_path: Path,
    retrospective: bool,
) -> None:
    packet_sha = data.get("blind_packet_sha256")
    hmac_digest = data.get("blind_packet_hmac")
    if not (hmac_digest and isinstance(packet_sha, str) and packet_sha):
        return
    print(
        colorize(
            "  Trusted import (--attested-external) needs this exact "
            "provenance block in issues.json — every field required:",
            "dim",
        )
    )
    for prov_line in _provenance_lines(
        data,
        blind_path=blind_path,
        packet_sha=packet_sha,
        hmac_digest=hmac_digest,
        retrospective=retrospective,
    ):
        print(colorize(prov_line, "dim"))
    print(
        colorize(
            "  The same anchor key must be set at import time; without "
            "packet_path the importer cannot locate the retained packet.",
            "dim",
        )
    )


def _print_workflow(data: dict) -> None:
    print(colorize("\n  Workflow:", "bold"))
    for step_i, step in enumerate(blind_workflow(data.get("workflow", [])), 1):
        print(colorize(f"    {step_i}. {step}", "dim"))


def _print_agent_plan(data: dict) -> None:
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
            '  4. Emergency only: `--manual-override --attest "Manual override after reviewing the blind-packet findings."` (provisional; expires at the second scan after import)',
            "dim",
        )
    )
    print(
        colorize(
            "\n  → Blind packet written. Batches are pre-defined — do NOT regroup dimensions yourself.",
            "cyan",
        )
    )


def print_prepare_summary(
    data: dict,
    *,
    retrospective: bool,
    blind_path: Path,
    invalid_notices: list[str],
) -> None:
    total = data.get("total_files", 0)
    batches = data.get("investigation_batches", [])
    print(colorize(f"\n  Holistic review prepared: {total} files in codebase", "bold"))
    history_carried = history_carried_verdicts(
        data.get("historical_review_issues")
    )
    prior_verdicts = packet_carries_retrospective(data)
    _print_retrospective_status(retrospective, history_carried, prior_verdicts)
    _print_packet_context(data, prior_verdicts)
    _print_invalid_dimension_warnings(invalid_notices)
    _print_batches(batches)
    _print_blind_packet_header(blind_path)
    _print_packet_sha(data)
    _print_packet_hmac(data)
    _print_trusted_import_block(
        data, blind_path=blind_path, retrospective=retrospective
    )
    _print_workflow(data)
    _print_agent_plan(data)
