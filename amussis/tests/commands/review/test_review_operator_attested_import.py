"""``--operator-attested`` is the durable recovery path for unsigned batches.

A blind packet prepared without ``AMUSSIS_REVIEW_ANCHOR_KEY`` carries no
HMAC provenance, so ``--attested-external`` can never verify it and the
``workflow::import-scores`` queue item never clears. The operator who ran
that blind review vouches for it retroactively instead: same attestation
phrases, no provenance or runner requirement, durable (never provisional)
scores, and an audit entry that keeps the unverified provenance reason on
the record.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import amussis.app.commands.review.cmd as review_cmd
from amussis.app.commands.review.importing.cmd import do_import
from amussis.app.commands.review.importing.flags import ReviewImportConfig
from amussis.app.commands.scan.workflow import merge_scan_results
from amussis.app.commands.scan.workflow_reporting import ScanRuntime
from amussis.base.config import ConfigView
from amussis.base.discovery.file_paths import rel
from amussis.base.exception_sets import EXIT_USAGE, CommandError
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.engine.plan_state import (
    WORKFLOW_IMPORT_SCORES_ID,
    empty_plan,
    load_plan,
    plan_path_for_state,
    save_plan,
)
from amussis.intelligence.review.importing.parse import (
    ImportParseOptions,
    ImportPayloadLoadError,
    load_import_issues_data,
)
from amussis.intelligence.review.importing.policy import assessment_mode_label
from amussis.state import empty_state as build_empty_state
from amussis.state_io import load_state

_ATTEST = (
    "I validated this review was completed without awareness of overall "
    "score and is unbiased."
)


@contextmanager
def unsigned_blind_packet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Path, str]]:
    """The unsigned sibling of ``anchored_blind_packet``: same retained
    packet bytes, but no anchor key in the environment and no HMAC for the
    payload to declare — the batch a review prepared without
    ``AMUSSIS_REVIEW_ANCHOR_KEY`` actually produces.
    """
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True, exist_ok=True)
    blind_packet = packet_dir / "review_packet_blind.json"
    blind_packet.write_text(
        json.dumps(
            {
                "command": "review",
                "dimensions": ["naming_quality"],
                # Default prepare carries retrospective history; operator
                # attestation is the explicit durable recovery path for it.
                "retrospective": True,
                "retrospective_max_issues": 30,
                "retrospective_max_batch_items": 20,
            }
        ),
        encoding="utf-8",
    )
    packet_bytes = blind_packet.read_bytes()
    monkeypatch.delenv("AMUSSIS_REVIEW_ANCHOR_KEY", raising=False)
    with (
        patch("amussis.intelligence.review.runtime.paths.PROJECT_ROOT", tmp_path),
        patch(
            "amussis.intelligence.review.runtime.paths.REVIEW_PACKET_DIR",
            packet_dir,
        ),
    ):
        yield blind_packet, hashlib.sha256(packet_bytes).hexdigest()


def _unsigned_payload(packet_path: Path, packet_sha256: str) -> dict:
    return {
        "issues": [],
        "assessments": {"naming_quality": 100},
        "dimension_judgment": {"naming_quality": {"dimension_character": "clean", "score_rationale": "evidence based fixture"}},
        "dimension_notes": {"naming_quality": {"issues_preventing_higher_score": "residual debt"}},
        "provenance": {
            "kind": "blind_review_batch_import",
            "blind": True,
            "runner": "claude",
            "packet_path": str(packet_path),
            "packet_sha256": packet_sha256,
        },
    }


def _lang() -> MagicMock:
    lang = MagicMock()
    lang.name = "typescript"
    return lang


def _write_payload(tmp_path: Path, payload: dict, name: str = "issues.json") -> Path:
    issues_path = tmp_path / name
    issues_path.write_text(json.dumps(payload))
    return issues_path


def test_operator_attested_is_trusted_and_labelled_unverified():
    assert "operator_attested" in TRUSTED_ASSESSMENT_MODES
    assert assessment_mode_label({"mode": "operator_attested"}) == (
        "operator-attested (durable scores, unverified provenance)"
    )
    from amussis.engine.assessment_modes import (
        assessment_provenance_label,
        is_verified_review_mode,
    )

    assert assessment_provenance_label("operator_attested") == (
        "operator_attested_unverified"
    )
    assert is_verified_review_mode("operator_attested") is False


@pytest.mark.parametrize("attest", [None, "", "   "])
def test_operator_attested_requires_nonempty_attest(tmp_path, attest):
    """Operator-attested needs a non-empty --attest (presence only).

    Any plain statement now satisfies it; the old mandatory phrases
    ('without awareness', 'unbiased') were echoable theater.
    """
    payload = {"issues": [], "assessments": {"naming_quality": 100}}
    issues_path = _write_payload(tmp_path, payload)

    with pytest.raises(ImportPayloadLoadError) as excinfo:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                operator_attested=True,
                manual_attest=attest,
            ),
        )

    message = str(excinfo.value)
    assert "--operator-attested requires a non-empty --attest" in message


@pytest.mark.parametrize(
    ("extra_options", "message"),
    [
        ({"manual_override": True}, "--operator-attested cannot be combined with --manual-override"),
        (
            {"attested_external": True},
            "--operator-attested cannot be combined with --attested-external",
        ),
        (
            {"allow_partial": True},
            "--operator-attested cannot be combined with --allow-partial",
        ),
    ],
)
def test_operator_attested_conflicting_flags_are_refused(tmp_path, extra_options, message):
    payload = {"issues": [], "assessments": {"naming_quality": 100}}
    issues_path = _write_payload(tmp_path, payload)

    with pytest.raises(ImportPayloadLoadError) as excinfo:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(
                operator_attested=True,
                manual_attest=_ATTEST,
                **extra_options,
            ),
        )

    assert message in str(excinfo.value)


def _stub_review_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        review_cmd,
        "command_runtime",
        lambda _args, **_kwargs: SimpleNamespace(
            state_path=None,
            state={},
            config={},
            settings=ConfigView.from_mapping({}),
        ),
    )
    monkeypatch.setattr(
        review_cmd,
        "resolve_lang",
        lambda _args: SimpleNamespace(name="python"),
    )


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"manual_override": True}, "--operator-attested cannot be combined with --manual-override"),
        (
            {"attested_external": True},
            "--operator-attested cannot be combined with --attested-external",
        ),
        (
            {"allow_partial": True},
            "--operator-attested cannot be combined with --allow-partial",
        ),
    ],
)
def test_cmd_review_operator_attested_conflicts_are_usage_errors(monkeypatch, extra, message):
    _stub_review_runtime(monkeypatch)
    args = SimpleNamespace(
        path=None,
        import_file="issues.json",
        operator_attested=True,
        attest=_ATTEST,
        **extra,
    )

    with pytest.raises(CommandError) as excinfo:
        review_cmd.cmd_review(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert message in excinfo.value.message


@pytest.mark.parametrize(
    ("mode_options", "attest", "message"),
    [
        (
            {"operator_attested": True},
            None,
            "--operator-attested requires a non-empty --attest",
        ),
        (
            {"attested_external": True},
            None,
            "--attested-external requires a non-empty --attest",
        ),
        ({"manual_override": True}, None, "--manual-override requires --attest"),
    ],
)
def test_score_modes_refuse_junk_attest_even_without_assessments(
    tmp_path, mode_options, attest, message
):
    """An assessment-free payload must not launder a missing --attest.

    The no-assessments early return used to fire before the mode validation,
    so an explicitly chosen score mode silently degraded to issues-only.
    (Any non-empty --attest now satisfies the mode check; presence only.)
    """
    payload = {"issues": [], "assessments": {}}
    issues_path = _write_payload(tmp_path, payload)

    with pytest.raises(ImportPayloadLoadError) as excinfo:
        load_import_issues_data(
            str(issues_path),
            options=ImportParseOptions(manual_attest=attest, **mode_options),
        )

    assert message in str(excinfo.value)


def test_operator_attested_unsigned_batch_applies_durable_scores_and_clears_queue(
    tmp_path, monkeypatch
):
    with unsigned_blind_packet(tmp_path, monkeypatch) as (blind_packet, packet_sha256):
        payload = _unsigned_payload(blind_packet, packet_sha256)
        issues_path = _write_payload(tmp_path, payload, "incoming_scores.json")
        state_file = tmp_path / "state.json"

        state = build_empty_state()
        state["assessment_import_audit"] = [
            {
                "mode": "issues_only",
                "trusted": False,
                "timestamp": "2020-01-01T00:00:00+00:00",
                "import_file": str(issues_path),
            }
        ]

        plan = empty_plan()
        plan["queue_order"] = [WORKFLOW_IMPORT_SCORES_ID]
        plan["refresh_state"] = {
            "pending_import_scores": {
                "timestamp": "2020-01-01T00:00:00+00:00",
                "import_file": str(issues_path),
                "normalized_import_file": str(issues_path.resolve()),
                "packet_sha256": packet_sha256,
            }
        }
        plan_path = plan_path_for_state(state_file)
        save_plan(plan, plan_path)

        do_import(
            str(issues_path),
            state,
            _lang(),
            state_file,
            import_config=ReviewImportConfig(
                operator_attested=True,
                manual_attest=_ATTEST,
            ),
        )

    saved = state["subjective_assessments"]["naming_quality"]
    assert saved["score"] == 100
    assert saved["source"] != "manual_override"
    assert "provisional_override" not in saved
    assert "provisional_until_scan" not in saved

    audit = state["assessment_import_audit"]
    assert audit[-1]["mode"] == "operator_attested"
    assert audit[-1]["provenance_label"] == "operator_attested_unverified"
    assert audit[-1]["attest"] == _ATTEST
    assert audit[-1]["trusted"] is True
    assert audit[-1]["operator_attested"] is True
    assert audit[-1]["provisional"] is False
    assert audit[-1]["reason"].startswith(
        "operator-attested import without verified provenance (durable scores)"
    )
    # The unverified basis stays on the record verbatim.
    assert "missing or invalid packet_hmac in provenance" in audit[-1]["reason"]

    saved_plan = load_plan(plan_path)
    assert WORKFLOW_IMPORT_SCORES_ID not in saved_plan["queue_order"]
    assert "pending_import_scores" not in saved_plan.get("refresh_state", {})


def test_operator_attested_scores_survive_scan_provisional_expiry(tmp_path, monkeypatch):
    """The scan that expires a manual override must leave operator-attested
    scores alone: they carry no provisional stamp to expire."""
    with unsigned_blind_packet(tmp_path, monkeypatch) as (blind_packet, packet_sha256):
        payload = _unsigned_payload(blind_packet, packet_sha256)
        issues_path = _write_payload(tmp_path, payload)
        state_file = tmp_path / "state.json"

        state = build_empty_state()
        do_import(
            str(issues_path),
            state,
            _lang(),
            state_file,
            import_config=ReviewImportConfig(
                operator_attested=True,
                manual_attest=_ATTEST,
            ),
        )

    # A manual override on a sibling dimension, expiring on the next scan,
    # proves the expiry path actually runs during this scan merge.
    scan_state = load_state(state_file)
    scan_state["scan_path"] = rel(str(tmp_path))
    scan_state["subjective_assessments"]["logic_clarity"] = {
        "score": 40.0,
        "source": "manual_override",
        "assessed_at": "2020-01-01T00:00:00+00:00",
        "provisional_override": True,
        "provisional_until_scan": int(scan_state.get("scan_count", 0)) + 1,
    }

    runtime = ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_file,
        state=scan_state,
        path=tmp_path,
        config={
            "ignore": [],
            "needs_rescan": False,
            "holistic_max_age_days": 30,
        },
        settings=ConfigView.from_mapping(
            {
                "ignore": [],
                "needs_rescan": False,
                "holistic_max_age_days": 30,
            }
        ),
        lang=None,
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )
    merge_scan_results(runtime, [], potentials={}, codebase_metrics=None)

    assessments = load_state(state_file)["subjective_assessments"]

    expired = assessments["logic_clarity"]
    assert expired["placeholder"] is True
    assert expired["score"] == 0.0
    assert expired["source"] == "scan_reset_subjective"

    surviving = assessments["naming_quality"]
    assert surviving["score"] == 100
    assert surviving.get("placeholder") is not True
    assert "provisional_override" not in surviving
    assert "provisional_until_scan" not in surviving
