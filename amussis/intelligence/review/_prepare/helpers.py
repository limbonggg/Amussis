"""Helpers used by holistic review preparation."""

from __future__ import annotations

from typing import Any

HOLISTIC_WORKFLOW = [
    "Read the blind packet announced by prepare for context, investigation batches, and prompts; do NOT read the full packet it was split from — its score anchors contaminate the review",
    "For each batch: explore its scope and evaluate EVERY dimension in its dimensions list using that dimension's evidence_files entry in evidence_by_dimension (legacy single-dimension batches use evidence_files directly; batches are independent — parallelize)",
    "Copy the blind packet SHA-256 printed by prepare into reviewed_packet.packet_sha256 in issues.json; without it expected coverage remains unknown",
    "Cross-reference issues with the sibling_behavior and convention data",
    "IMPORTANT: issues must be defects only — never positive observations. High scores capture quality; issues capture problems.",
    "Write ALL issues to issues.json — do NOT fix code before importing. Import creates tracked state entries that let amussis correlate fixes to issues.",
    "Batches are agent-ready prompts: run them outside amussis with your LLM/agent of choice",
    "Import your findings: `amussis review --import issues.json --scan-after-import` (issues only; scores require trusted provenance or `--manual-override --attest` for provisional imports)",
    "AFTER importing: run `amussis next` for workflow items, then `amussis plan triage` (strategize first: `amussis plan triage --stage-prompt strategize`, through `--complete`), then execute via `amussis next` — do not fix/resolve review items before triage",
]


def append_full_sweep_batch(
    *,
    batches: list[dict[str, Any]],
    dims: list[str],
    scoped_file_count: int | None = None,
) -> None:
    """Append an optional cross-cutting full-codebase batch.

    The sweep deliberately carries no file list: enumerable evidence belongs to
    the per-dimension batches. When *scoped_file_count* is provided the sweep
    declares its scope instead, so a reader can tell "review everything that
    survived scope filtering" apart from an unstated default.
    """
    if not dims:
        return
    batch: dict[str, Any] = {
        "name": "Full Codebase Sweep",
        "dimensions": list(dims),
        "why": "thorough default: evaluate cross-cutting quality across all production files",
    }
    if scoped_file_count is not None:
        batch["evidence_scope"] = "all_scoped_files"
        batch["scoped_file_count"] = scoped_file_count
    batches.append(batch)
