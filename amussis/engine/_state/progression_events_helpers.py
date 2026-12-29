"""Pure helpers extracted from progression event builders."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_sequence
from amussis.engine.contracts.issues import is_synthetic_id


def _extract_dimension_notes(import_payload: dict[str, Any]) -> dict[str, str]:
    dim_notes: dict[str, str] = {}
    raw_notes = import_payload.get("dimension_notes")
    if not isinstance(raw_notes, dict):
        return dim_notes
    for dim_key, note_data in raw_notes.items():
        if not isinstance(note_data, dict):
            continue
        evidence = note_data.get("evidence")
        if isinstance(evidence, list) and evidence:
            dim_notes[dim_key] = str(evidence[0])[:200]
    return dim_notes


def _extract_issue_summaries(
    import_payload: dict[str, Any],
) -> list[dict[str, str]]:
    issue_summaries: list[dict[str, str]] = []
    raw_issues = import_payload.get("issues")
    if not isinstance(raw_issues, list):
        return issue_summaries
    for issue in raw_issues[:50]:
        if isinstance(issue, dict):
            issue_summaries.append(
                {
                    "dimension": str(issue.get("dimension", "")),
                    "summary": str(issue.get("summary", ""))[:200],
                    "confidence": str(issue.get("confidence", "")),
                }
            )
    return issue_summaries


def _extract_provenance(import_payload: dict[str, Any]) -> dict[str, str]:
    prov: dict[str, str] = {}
    raw_prov = import_payload.get("provenance")
    if not isinstance(raw_prov, dict):
        return prov
    for prov_key in ("kind", "runner", "packet_sha256"):
        val = raw_prov.get(prov_key)
        if isinstance(val, str) and val:
            prov[prov_key] = val
    return prov


def _queue_bucket(item: str) -> str:
    if not is_synthetic_id(item):
        return "objective"
    return item.split("::", 1)[0] or "synthetic"


def _skipped_queue_ids(plan: dict[str, Any]) -> set[str]:
    skipped = plan.get("skipped")
    return set(skipped.keys()) if isinstance(skipped, dict) else set()


def _dimension_deltas(
    current_dims: Mapping[str, Any],
    prev_dimension_scores: Mapping[str, Any],
) -> dict[str, float]:
    deltas: dict[str, float] = {}
    for dim_key, cur in current_dims.items():
        prev_dim = prev_dimension_scores.get(dim_key, {})
        if not isinstance(prev_dim, Mapping):
            prev_dim = {}
        cur_strict = coerce_number(cur.get("strict"))
        prev_strict = coerce_number(prev_dim.get("strict"))
        if cur_strict is not None and prev_strict is not None:
            deltas[dim_key] = round(cur_strict - prev_strict, 2)
    return deltas


def _apply_prev_dimension_deltas(
    payload: dict[str, Any], prev_dimension_scores: dict[str, Any] | None
) -> None:
    if not prev_dimension_scores:
        return
    payload["prev_dimension_scores"] = prev_dimension_scores
    deltas = _dimension_deltas(payload["dimension_scores"], prev_dimension_scores)
    if deltas:
        payload["dimension_deltas"] = deltas


def _verdict_counts(plan: dict[str, Any]) -> dict[str, int]:
    dispositions = coerce_mapping(
        coerce_mapping(plan.get("epic_triage_meta")).get("issue_dispositions")
    )
    verdict_counts: dict[str, int] = {}
    for disp in dispositions.values():
        if not isinstance(disp, dict):
            continue
        verdict = disp.get("verdict")
        if isinstance(verdict, str):
            verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
    return verdict_counts


def _cluster_summaries(clusters: dict[str, Any]) -> list[dict[str, Any]]:
    cluster_summaries: list[dict[str, Any]] = []
    for name, cluster in clusters.items():
        if not isinstance(cluster, dict):
            continue
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        if not issue_ids:
            continue
        cluster_summaries.append(
            {
                "name": name,
                "thesis": str(
                    cluster.get("thesis") or cluster.get("description") or ""
                )[:200],
                "issue_count": len(issue_ids),
            }
        )
    return cluster_summaries
