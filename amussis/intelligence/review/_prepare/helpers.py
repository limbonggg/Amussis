"""Helpers used by holistic review preparation."""

from __future__ import annotations

from typing import Any

HOLISTIC_WORKFLOW = [
    "Read .amussis/query.json for context, excerpts, and investigation batches",
    "For each batch: explore the codebase freely from this dimension's perspective; evaluate the batch's dimension (each batch covers exactly one dimension; batches are independent — parallelize)",
    "Cross-reference issues with the sibling_behavior and convention data",
    "IMPORTANT: issues must be defects only — never positive observations. High scores capture quality; issues capture problems.",
    "Write ALL issues to issues.json — do NOT fix code before importing. Import creates tracked state entries that let amussis correlate fixes to issues.",
    "Batches are agent-ready prompts: run them outside amussis with your LLM/agent of choice",
    "Import your findings: `amussis review --import issues.json --scan-after-import` (issues only; scores require trusted provenance or `--manual-override --attest` for provisional imports)",
    "AFTER importing: run `amussis show review --status open` to see the work queue, then fix each issue in code and `amussis plan resolve <id>`",
]


def append_full_sweep_batch(
    *,
    batches: list[dict[str, Any]],
    dims: list[str],
    all_files: list[str],
    lang: Any,
    max_files: int | None = None,
) -> None:
    """Append an optional cross-cutting full-codebase batch."""
    del all_files, lang, max_files
    if not dims:
        return
    batches.append(
        {
            "name": "Full Codebase Sweep",
            "dimensions": list(dims),
            "why": "thorough default: evaluate cross-cutting quality across all production files",
        }
    )
