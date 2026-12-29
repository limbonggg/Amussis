"""Shared payload builders and assertions for review-import tests."""

from __future__ import annotations

from pathlib import Path

from amussis.engine.state_api import potential_value


def blind_provenance(
    blind_packet: Path | None,
    packet_hash: str,
    packet_hmac: str,
    *,
    runner: str = "claude",
    packet_sha256: str | None = None,
    include_hmac: bool = True,
) -> dict:
    provenance: dict = {
        "kind": "blind_review_batch_import",
        "blind": True,
        "runner": runner,
    }
    if blind_packet is not None:
        provenance["packet_path"] = str(blind_packet)
    provenance["packet_sha256"] = (
        packet_hash if packet_sha256 is None else packet_sha256
    )
    if include_hmac:
        provenance["packet_hmac"] = packet_hmac
    return provenance


def dimension_judgment(
    character: str = "mixed",
    rationale: str = "evidence based test fixture",
) -> dict:
    return {
        "naming_quality": {
            "dimension_character": character,
            "score_rationale": rationale,
        }
    }


def dimension_notes(
    issues_preventing_higher_score: str = "residual generic names in two modules",
) -> dict:
    return {
        "naming_quality": {
            "issues_preventing_higher_score": issues_preventing_higher_score
        }
    }


def blind_assessment_payload(
    blind_packet: Path | None,
    packet_hash: str,
    packet_hmac: str,
    *,
    score: int = 100,
    issues: list[dict] | None = None,
    include_judgment: bool = True,
    judgment_character: str = "mixed",
    notes: str | None = None,
    runner: str = "claude",
    packet_sha256: str | None = None,
    include_hmac: bool = True,
) -> dict:
    payload: dict = {
        "issues": [] if issues is None else issues,
        "assessments": {"naming_quality": score},
    }
    if include_judgment:
        payload["dimension_judgment"] = dimension_judgment(
            judgment_character, "evidence based test fixture"
        )
    if notes is not None:
        payload["dimension_notes"] = dimension_notes(notes)
    payload["provenance"] = blind_provenance(
        blind_packet,
        packet_hash,
        packet_hmac,
        runner=runner,
        packet_sha256=packet_sha256,
        include_hmac=include_hmac,
    )
    return payload


def review_issue_entry(
    *,
    file: str = "src/foo.ts",
    dimension: str = "naming_quality",
    identifier: str = "x",
    summary: str = "bad name",
    confidence: str = "high",
) -> dict:
    return {
        "file": file,
        "dimension": dimension,
        "identifier": identifier,
        "summary": summary,
        "confidence": confidence,
    }


def assert_review_potentials_preserved(
    potentials: dict, *, unused: int, smells: int
) -> None:
    assert potentials["unused"] == unused
    assert potentials["smells"] == smells
    review = potentials.get("review")
    assert review is not None
    assert potential_value(review) > 0
    assert review["unit"] == "file"
    assert review["scope"] == "project"
    assert review["complete"] is True
