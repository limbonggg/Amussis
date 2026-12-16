"""Direct tests for review packet blinding and subjective import guardrails."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis.app.commands.review.importing.output import (
    print_assessment_mode_banner,
    print_import_load_errors,
)
from amussis.intelligence.review.importing.parse import (
    ImportParseOptions,
    ImportPayloadLoadError,
    load_import_issues_data,
)
from amussis.intelligence.review.importing.policy import assessment_mode_label

from amussis.tests.review.shared_review_fixtures import anchored_blind_packet


def _colorize(text: str, _style: str) -> str:
    return text


def _render_import_load_error(
    exc: ImportPayloadLoadError,
    *,
    import_file: Path | str,
    capsys,
) -> str:
    print_import_load_errors(
        exc.errors,
        import_file=str(import_file),
        colorize_fn=_colorize,
    )
    return capsys.readouterr().err


def test_assessment_mode_label_mappings():
    assert assessment_mode_label({"mode": "trusted_internal"}) == (
        "trusted internal (durable scores)"
    )
    assert assessment_mode_label({"mode": "attested_external"}) == (
        "attested external (durable scores)"
    )
    assert assessment_mode_label({"mode": "manual_override"}) == (
        "manual override (provisional scores)"
    )
    assert assessment_mode_label({"mode": "issues_only"}) == (
        "issues-only (assessments skipped)"
    )


def test_print_assessment_mode_banner_for_issues_only(capsys):
    print_assessment_mode_banner(
        {"mode": "issues_only", "assessments_present": True},
        colorize_fn=_colorize,
    )
    out = capsys.readouterr().out
    assert "Assessment import mode: issues-only (assessments skipped)" in out


def test_import_untrusted_assessments_are_dropped_by_default(tmp_path):
    payload = {
        "issues": [],
        "assessments": {
            "naming_quality": 95,
            "logic_clarity": {"score": 92},
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(str(issues_path), options=ImportParseOptions())
    assert parsed["assessments"] == {}
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "issues_only"
    assert policy["trusted"] is False


def test_import_manual_override_requires_attestation(tmp_path, capsys):
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(manual_override=True),
        )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "--manual-override requires --attest" in err


def test_import_manual_override_allows_untrusted_assessments(tmp_path):
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(
            manual_override=True,
            manual_attest="Manual review calibrated after independent audit.",
        ),
    )
    assert parsed["assessments"]["naming_quality"] == 95
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "manual_override"


def test_import_manual_override_rejects_allow_partial_combo(tmp_path, capsys):
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                allow_partial=True,
                manual_override=True,
                manual_attest="operator note",
            ),
        )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "--manual-override cannot be combined with --allow-partial" in err


def test_import_config_allows_clean_config_only_path(tmp_path):
    payload = {"issues": [], "assessments": {"naming_quality": 95}}
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(manual_override=True, manual_attest="manual override ok"),
    )
    assert parsed["assessments"]["naming_quality"] == 95


def test_import_attested_external_requires_nonempty_attest(tmp_path, capsys):
    """A missing --attest refuses before provenance is even consulted."""
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 100},
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                attested_external=True,
                manual_attest="",
            ),
        )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "--attested-external requires a non-empty --attest" in err
    assert "Hint: rerun with the required attestation template" in err
    assert "review --validate-import" in err


def test_import_attested_external_rejects_untrusted_provenance(tmp_path, capsys):
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 100},
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                attested_external=True,
                manual_attest=(
                    "I validated this review was completed without awareness of overall score "
                    "and is unbiased."
                ),
            ),
        )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "--attested-external requires valid blind packet provenance" in err
    assert "Hint: if provenance is valid, rerun with" in err
    assert "Issues-only fallback" in err


def test_import_attested_external_accepts_claude_blind_provenance(tmp_path, monkeypatch):
    with anchored_blind_packet(tmp_path, monkeypatch) as (
        blind_packet,
        packet_hash,
        packet_hmac,
    ):
        payload = {
            "issues": [],
            "assessments": {"naming_quality": 100},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "mixed",
                    "score_rationale": "evidence based test fixture",
                }
            },
            "dimension_notes": {
                "naming_quality": {"issues_preventing_higher_score": "residual generic names in two modules"}
            },
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "claude",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
                "packet_hmac": packet_hmac,
            },
        }
        issues_path = tmp_path / "issues.json"
        issues_path.write_text(json.dumps(payload))

        parsed = load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                attested_external=True,
                manual_attest=(
                    "I validated this review was completed without awareness of overall score "
                    "and is unbiased."
                ),
                drift_packet=json.loads(blind_packet.read_text(encoding="utf-8")),
            ),
        )
    assert parsed["assessments"]["naming_quality"] == 100
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "attested_external"
    assert policy["trusted"] is True
    assert policy["provenance_label"] == "verified_blind_packet"


def _attested_payload(
    blind_packet: Path, packet_hash: str, packet_hmac: str
) -> dict:
    return {
        "issues": [],
        "assessments": {"naming_quality": 100},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
        "provenance": {
            "kind": "blind_review_batch_import",
            "blind": True,
            "runner": "claude",
            "packet_path": str(blind_packet),
            "packet_sha256": packet_hash,
            "packet_hmac": packet_hmac,
        },
    }


@pytest.mark.parametrize(
    ("fixture_kwargs", "message"),
    [
        ({"include_contract": False}, "lacks a valid boolean retrospective contract"),
        ({"retrospective": True}, "reviewed packet carried retrospective history"),
    ],
)
def test_import_attested_external_refuses_contaminated_or_legacy_packet(
    tmp_path, monkeypatch, capsys, fixture_kwargs, message
):
    with anchored_blind_packet(tmp_path, monkeypatch, **fixture_kwargs) as (
        blind_packet,
        packet_hash,
        packet_hmac,
    ):
        issues_path = tmp_path / "issues.json"
        issues_path.write_text(
            json.dumps(_attested_payload(blind_packet, packet_hash, packet_hmac))
        )
        drift_packet = json.loads(blind_packet.read_text(encoding="utf-8"))
        with pytest.raises(ImportPayloadLoadError) as exc:
            load_import_issues_data(
                str(issues_path),
                options=ImportParseOptions(
                    attested_external=True,
                    manual_attest=(
                        "I validated this review was completed without awareness "
                        "of overall score and is unbiased."
                    ),
                    drift_packet=drift_packet,
                ),
            )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert message in err


def test_import_attested_external_rejects_empty_attestation(
    tmp_path, capsys, monkeypatch
):
    """Attested-external needs a non-empty operator --attest.

    (The old negation-aware phrase matching -- refusing an attestation
    that negated 'without awareness'/'unbiased' -- was phrase theater:
    trust here comes from the blind-packet provenance, not the wording.)
    """
    with anchored_blind_packet(tmp_path, monkeypatch) as (
        blind_packet,
        packet_hash,
        packet_hmac,
    ):
        payload = {
            "issues": [],
            "assessments": {"naming_quality": 100},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "claude",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
                "packet_hmac": packet_hmac,
            },
        }
        issues_path = tmp_path / "issues.json"
        issues_path.write_text(json.dumps(payload))

        with pytest.raises(ImportPayloadLoadError) as exc:
            load_import_issues_data(
                str(issues_path),
                options=ImportParseOptions(
                    attested_external=True,
                    manual_attest="   ",
                ),
            )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "--attested-external requires a non-empty --attest" in err


def test_import_attested_external_accepts_any_harness_runner(
    tmp_path, capsys, monkeypatch
):
    """The runner field is self-reported metadata, not a harness allowlist.

    Trust comes from the blind-packet HMAC, its SHA-256, blind=true, and the
    attestation; a review produced by any harness with valid provenance must
    import trusted scores.
    """
    with anchored_blind_packet(tmp_path, monkeypatch) as (
        blind_packet,
        packet_hash,
        packet_hmac,
    ):
        payload = {
            "issues": [],
            "assessments": {"naming_quality": 100},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
            "dimension_notes": {
                "naming_quality": {
                    "issues_preventing_higher_score": (
                        "No naming findings in the fixture evidence set."
                    )
                }
            },
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "codex",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
                "packet_hmac": packet_hmac,
            },
        }
        issues_path = tmp_path / "issues.json"
        issues_path.write_text(json.dumps(payload))

        parsed = load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                attested_external=True,
                manual_attest=(
                    "I validated this review was completed without awareness of overall score "
                    "and is unbiased."
                ),
                drift_packet=json.loads(blind_packet.read_text(encoding="utf-8")),
            ),
        )
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "attested_external"
    assert policy["provenance_label"] == "verified_blind_packet"
    assert policy["trusted"] is True
    assert parsed["assessments"] == {"naming_quality": 100}


def test_import_external_opencode_provenance_still_defaults_to_issues_only(
    tmp_path, monkeypatch
):
    with anchored_blind_packet(tmp_path, monkeypatch) as (
        blind_packet,
        packet_hash,
        packet_hmac,
    ):
        payload = {
            "issues": [
                {
                    "dimension": "naming_quality",
                    "identifier": "process_data",
                    "summary": "Function name is generic for a payment-reconciliation path.",
                    "related_files": ["src/service.ts"],
                    "evidence": ["Name does not describe side effects or domain operation."],
                    "suggestion": "Rename to reconcile_customer_payment.",
                    "confidence": "high",
                }
            ],
            "assessments": {"naming_quality": 95},
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "opencode",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
                "packet_hmac": packet_hmac,
            },
        }
        issues_path = tmp_path / "issues.json"
        issues_path.write_text(json.dumps(payload))

        parsed = load_import_issues_data(str(issues_path), options=ImportParseOptions())
    assert parsed["assessments"] == {}
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "issues_only"
    assert policy["trusted"] is False
    assert "cannot self-attest trust" in policy["reason"]


def test_import_attested_external_rejects_allow_partial_combo(tmp_path, capsys):
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 100},
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                attested_external=True,
                manual_attest=(
                    "I validated this review was completed without awareness of overall score "
                    "and is unbiased."
                ),
                allow_partial=True,
            ),
        )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "--attested-external cannot be combined with --allow-partial" in err


def test_import_external_trusted_provenance_still_defaults_to_issues_only(
    tmp_path, monkeypatch
):
    with anchored_blind_packet(tmp_path, monkeypatch) as (
        blind_packet,
        packet_hash,
        packet_hmac,
    ):
        payload = {
            "issues": [
                {
                    "dimension": "naming_quality",
                    "identifier": "process_data",
                    "summary": "Function name is generic for a payment-reconciliation path.",
                    "related_files": ["src/service.ts"],
                    "evidence": ["Name does not describe side effects or domain operation."],
                    "suggestion": "Rename to reconcile_customer_payment.",
                    "confidence": "high",
                }
            ],
            "assessments": {"naming_quality": 95},
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "codex",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
                "packet_hmac": packet_hmac,
            },
        }
        issues_path = tmp_path / "issues.json"
        issues_path.write_text(json.dumps(payload))

        parsed = load_import_issues_data(str(issues_path), options=ImportParseOptions())
    assert parsed["assessments"] == {}
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "issues_only"
    assert policy["trusted"] is False
    assert "cannot self-attest trust" in policy["reason"]


def test_import_trusted_internal_source_applies_assessments(tmp_path):
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 100},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
        "dimension_notes": {
            "naming_quality": {"issues_preventing_higher_score": "residual generic names in two modules"}
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(
            trusted_assessment_source=True,
            trusted_assessment_label="internal batch import test",
        ),
    )
    assert parsed["assessments"]["naming_quality"] == 100
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "trusted_internal"
    assert policy["trusted"] is True
    assert policy["reason"] == "internal batch import test"


def test_import_hash_mismatch_falls_back_to_issues_only(tmp_path, monkeypatch):
    with anchored_blind_packet(tmp_path, monkeypatch) as (blind_packet, _hash, _hmac):
        wrong_hash = "0" * 64

        payload = {
            "issues": [],
            "assessments": {"naming_quality": 95},
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "codex",
                "packet_path": str(blind_packet),
                # no packet_hmac: the sha256 gate must fire before the HMAC gate
                "packet_sha256": wrong_hash,
            },
        }
        issues_path = tmp_path / "issues.json"
        issues_path.write_text(json.dumps(payload))

        parsed = load_import_issues_data(str(issues_path), options=ImportParseOptions())
    assert parsed["assessments"] == {}
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "issues_only"
    assert "hash mismatch" in policy["reason"]
    assert "cannot self-attest trust" in policy["reason"]


def test_import_dimension_feedback_without_trusted_provenance_still_drops_assessment(
    tmp_path,
):
    payload = {
        "issues": [
            {
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Generic name",
                "related_files": ["src/example.ts"],
                "evidence": ["Function name is ambiguous across invoice flow"],
                "suggestion": "Rename to reconcile_invoice",
                "confidence": "medium",
            }
        ],
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(str(issues_path), options=ImportParseOptions())
    assert parsed["assessments"] == {}
    assert parsed["_assessment_policy"]["mode"] == "issues_only"


def test_import_rejects_issues_missing_schema_fields(tmp_path, capsys):
    payload = {
        "issues": [
            {
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Generic name",
                "suggestion": "Rename to reconcile_invoice",
                "confidence": "medium",
            }
        ],
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(lang_name="typescript"),
        )
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "schema validation failed" in err
    assert "related_files" in err
    assert "evidence" in err


def test_import_rejects_invalid_assessments_shape(tmp_path, capsys):
    payload = {
        "issues": [],
        "assessments": ["naming_quality", 95],
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(str(issues_path), options=ImportParseOptions())
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "assessments must be an object when provided" in err


def test_import_rejects_invalid_reviewed_files_shape(tmp_path, capsys):
    payload = {
        "issues": [],
        "reviewed_files": "src/a.py",
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    with pytest.raises(ImportPayloadLoadError) as exc:
        load_import_issues_data(str(issues_path), options=ImportParseOptions())
    err = _render_import_load_error(exc.value, import_file=issues_path, capsys=capsys)
    assert "reviewed_files must be an array when provided" in err


def test_import_allow_partial_bypasses_schema_gate(tmp_path):
    payload = {
        "issues": [
            {
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Generic name",
                "suggestion": "Rename to reconcile_invoice",
                "confidence": "medium",
            }
        ],
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(lang_name="typescript", allow_partial=True),
    )
    assert parsed["assessments"] == {}
    assert parsed["_assessment_policy"]["mode"] == "issues_only"


def test_import_accepts_perfect_assessment_without_feedback(tmp_path):
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 100},
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(str(issues_path), options=ImportParseOptions())
    assert parsed["assessments"] == {}
    assert parsed["_assessment_policy"]["mode"] == "issues_only"


def test_import_trusted_internal_accepts_dimension_notes_feedback(tmp_path):
    payload = {
        "issues": [],
        "dimension_notes": {
            "naming_quality": {
                "evidence": ["Names in payment flow are generic and overloaded."],
                "impact_scope": "module",
                "fix_scope": "multi_file_refactor",
                "confidence": "high",
                "issues_preventing_higher_score": "residual generic names in two modules",
            }
        },
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(
            trusted_assessment_source=True,
            trusted_assessment_label="internal batch import test",
        ),
    )
    assert parsed["assessments"]["naming_quality"] == 95
    policy = parsed.get("_assessment_policy", {})
    assert policy["mode"] == "trusted_internal"


def test_import_trusted_internal_accepts_sub100_without_feedback(tmp_path, capsys):
    """A sub-100 score needs no forced feedback evidence.

    Judgment presence (kept) is the verdict check; the old <100 feedback
    minimum pressured reviewers to pad evidence notes for a dimension
    they honestly scored 95 with zero findings.
    """
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 95},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(
            trusted_assessment_source=True,
            trusted_assessment_label="internal batch import test",
        ),
    )
    assert parsed["assessments"]["naming_quality"] == 95


def test_import_trusted_internal_accepts_low_score_without_issue(tmp_path, capsys):
    """A low score needs no forced same-dimension issue.

    The old <85 minimum pressured reviewers to package a judgment into
    a queue issue (with suggestion) even when the honest report is
    notes + rationale. Issues actually present are still
    schema-validated; none need be invented.
    """
    payload = {
        "issues": [],
        "dimension_notes": {
            "naming_quality": {
                "evidence": ["Naming drifts in key workflows."],
                "impact_scope": "module",
                "fix_scope": "multi_file_refactor",
                "confidence": "high",
            }
        },
        "assessments": {"naming_quality": 80},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(
            trusted_assessment_source=True,
            trusted_assessment_label="internal batch import test",
        ),
    )
    assert parsed["assessments"]["naming_quality"] == 80


def test_import_trusted_internal_accepts_low_score_with_issue(tmp_path):
    payload = {
        "issues": [
            {
                "dimension": "naming_quality",
                "identifier": "payment_flow_names",
                "summary": "Generic names in payment flow hide intent",
                "related_files": ["src/payments/service.ts"],
                "evidence": ["processData is used for invoice reconciliation logic"],
                "suggestion": "rename processData to reconcileInvoiceFlow",
                "confidence": "high",
            }
        ],
        "assessments": {"naming_quality": 80},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "mixed",
                "score_rationale": "evidence based test fixture",
            }
        },
    }
    issues_path = tmp_path / "issues.json"
    issues_path.write_text(json.dumps(payload))

    parsed = load_import_issues_data(
        str(issues_path),
        options=ImportParseOptions(
            trusted_assessment_source=True,
            trusted_assessment_label="internal batch import test",
        ),
    )
    assert parsed["assessments"]["naming_quality"] == 80

