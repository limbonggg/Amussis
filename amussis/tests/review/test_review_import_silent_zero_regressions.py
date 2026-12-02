"""Regressions: a malformed review payload must never score nothing silently.

Three silent-zero paths are covered here:

* the external (LLM CLI) submit path skipped the trusted-import coverage gate,
  so a partial payload exited 0 and the score never moved;
* unknown dimension keys were dropped by batch normalization without a word;
* the holistic review cache was stamped "reviewed" even when the import carried
  no usable score, so the next run skipped the dimensions never reviewed.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from amussis.app.commands.review import external as external_mod
from amussis.app.commands.review import external_submit as external_submit_mod
from amussis.intelligence.review.runtime import paths as runtime_paths_mod
from amussis.intelligence.review.batch.core_normalize import normalize_batch_result
from amussis.base.exception_sets import UsageError
from amussis.intelligence.review.importing.holistic import import_holistic_issues
from amussis.state import empty_state as build_empty_state

_SESSION_ID = "ext_zero"
_TOKEN = "secret-token"
_PACKET_DIMENSIONS = ["naming_quality", "logic_clarity"]


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _write_session(
    tmp_path: Path, *, packet_dimensions: list[str] | None = None
) -> Path:
    """Create an open external session whose packet covers two dimensions."""
    dimensions = list(
        _PACKET_DIMENSIONS if packet_dimensions is None else packet_dimensions
    )
    session_dir = tmp_path / "sessions" / _SESSION_ID
    session_dir.mkdir(parents=True, exist_ok=True)
    packet_path = tmp_path / "packets" / "holistic_packet.json"
    packet_path.parent.mkdir(parents=True, exist_ok=True)
    packet_path.write_text(json.dumps({"dimensions": dimensions}))
    blind_path = tmp_path / "packets" / "review_packet_blind.json"
    blind_path.write_text(json.dumps({"command": "review", "dimensions": dimensions}))
    blind_sha256 = hashlib.sha256(blind_path.read_bytes()).hexdigest()
    session_path = session_dir / "session.json"
    session_path.write_text(
        json.dumps(
            {
                "session_id": _SESSION_ID,
                "status": "open",
                "runner": "claude",
                "created_at": _iso(datetime.now(UTC)),
                "expires_at": _iso(datetime.now(UTC) + timedelta(hours=2)),
                "token": _TOKEN,
                "attest": external_mod.EXTERNAL_ATTEST_TEXT,
                "packet_path": str(packet_path),
                "blind_packet_path": str(blind_path),
                "packet_sha256": blind_sha256,
            }
        )
    )
    return session_path


def _submit(
    tmp_path: Path,
    monkeypatch,
    *,
    payload: dict,
    allow_partial: bool = False,
    state: dict | None = None,
    do_import_fn=None,
    packet_dimensions: list[str] | None = None,
):
    session_path = _write_session(tmp_path, packet_dimensions=packet_dimensions)
    review_result = tmp_path / "review_result.json"
    review_result.write_text(json.dumps(payload))
    monkeypatch.setattr(runtime_paths_mod, "EXTERNAL_SESSION_ROOT", tmp_path / "sessions")
    imported = MagicMock()
    monkeypatch.setattr(
        external_submit_mod, "do_import", do_import_fn if do_import_fn is not None else imported
    )
    lang = MagicMock()
    lang.name = "python"
    state = build_empty_state() if state is None else state
    external_mod.do_external_submit(
        import_file=str(review_result),
        session_id=_SESSION_ID,
        state=state,
        lang=lang,
        state_file=tmp_path / "state.json",
        config={},
        allow_partial=allow_partial,
        scan_path=".",
    )
    return state, imported, session_path


def _payload(
    *,
    assessments: dict,
    issues: list[dict] | None = None,
    dimension_notes: dict | None = None,
) -> dict:
    return {
        "session": {"id": _SESSION_ID, "token": _TOKEN},
        "assessments": assessments,
        "dimension_notes": dimension_notes or {},
        "issues": issues or [],
    }


def test_partial_external_payload_is_refused_and_leaves_cache_unstamped(
    tmp_path, monkeypatch, capsys
):
    state = build_empty_state()
    imported = MagicMock()

    with pytest.raises(UsageError) as exc_info:
        _submit(
            tmp_path,
            monkeypatch,
            payload=_payload(assessments={"naming_quality": 80.0}),
            state=state,
            do_import_fn=imported,
        )

    assert exc_info.value.exit_code == 2
    stderr = capsys.readouterr().err
    assert "Missing dimensions" in stderr
    assert "logic_clarity" in stderr
    imported.assert_not_called()
    assert "holistic" not in state.get("review_cache", {})


def test_zero_result_external_payload_is_refused(tmp_path, monkeypatch, capsys):
    with pytest.raises(UsageError) as exc_info:
        _submit(tmp_path, monkeypatch, payload=_payload(assessments={}))

    assert exc_info.value.exit_code == 2
    stderr = capsys.readouterr().err
    assert "naming_quality" in stderr
    assert "logic_clarity" in stderr


def test_session_without_packet_metadata_warns_instead_of_faking_coverage(
    tmp_path, monkeypatch, capsys
):
    _state, imported, _session_path = _submit(
        tmp_path,
        monkeypatch,
        payload=_payload(assessments={"naming_quality": 80.0}),
        packet_dimensions=[],
    )

    imported.assert_called_once()
    assert "cannot verify review coverage" in capsys.readouterr().err


def test_unknown_external_dimension_is_named_in_a_warning(tmp_path, monkeypatch, capsys):
    _state, imported, _session_path = _submit(
        tmp_path,
        monkeypatch,
        payload=_payload(
            assessments={
                "naming_quality": 80.0,
                "logic_clarity": 75.0,
                "code_quality": 90.0,
            }
        ),
    )
    imported.assert_called_once()
    stderr = capsys.readouterr().err
    assert "unknown dimension" in stderr
    assert "code_quality" in stderr


def test_cut_prompt_only_external_dimension_is_named_in_a_warning(
    tmp_path, monkeypatch, capsys
):
    """A former prompt-only name is flagged at submit time, not only at import.

    ``comment_quality`` used to carry a rubric in the shared dimension data
    while no language scored it, so the old warning whitelist (the prompt map)
    treated it as known and the payload was refused only later, at import. The
    rubric is cut and the whitelist is the scored dimension set now, so the
    name is flagged here — before the operator believes the external review
    landed.
    """
    with pytest.raises(UsageError):
        _submit(
            tmp_path,
            monkeypatch,
            payload=_payload(
                assessments={
                    "naming_quality": 80.0,
                    "comment_quality": 75.0,
                }
            ),
        )

    stderr = capsys.readouterr().err
    assert "unknown dimension" in stderr
    assert "comment_quality" in stderr


def test_unscored_selected_dimension_is_not_demanded(tmp_path, monkeypatch, capsys):
    """A packet dimension the language no longer scores is not demanded.

    The session packet can outlive the language data (override edited or
    removed between start and submit). Demanding an assessment for such a
    dimension is unsatisfiable — the import validator refuses the key — so the
    gate demands only the dimensions the current language data scores.
    """
    _state, imported, _session_path = _submit(
        tmp_path,
        monkeypatch,
        payload=_payload(assessments={"naming_quality": 80.0}),
        packet_dimensions=["naming_quality", "comment_quality"],
    )
    imported.assert_called_once()
    assert capsys.readouterr().err == ""


def test_allow_partial_keeps_the_override_contract(tmp_path, monkeypatch, capsys):
    _state, imported, _session_path = _submit(
        tmp_path,
        monkeypatch,
        payload=_payload(assessments={"naming_quality": 80.0}),
        allow_partial=True,
    )

    imported.assert_called_once()
    captured = capsys.readouterr()
    assert "Coverage override" in captured.out
    assert "--allow-partial" in captured.out


def test_allow_partial_external_submit_imports_the_partial_scores(
    tmp_path, monkeypatch, capsys
):
    """--allow-partial is the advertised coverage override and must work.

    The coverage gate printed an override banner naming ``--allow-partial`` and
    then the import was refused because the gate's own injected attestation was
    treated as if the operator had typed ``--attested-external``. The escape
    hatch the user is told to use has to reach the end of the pipeline.
    """
    from amussis.app.commands.review.importing.cmd import do_import as real_do_import

    state, _imported, _session_path = _submit(
        tmp_path,
        monkeypatch,
        payload=_payload(assessments={"naming_quality": 100.0}),
        allow_partial=True,
        do_import_fn=real_do_import,
    )

    captured = capsys.readouterr()
    assert "Coverage override" in captured.out
    assert "--attested-external" not in captured.err
    assert state["subjective_assessments"]["naming_quality"]["score"] == 100.0

def _write_attested_payload(tmp_path, *, assessments: dict) -> str:
    """Write a payload carrying valid blind provenance for attested imports."""
    blind_path = tmp_path / "review_packet_blind.json"
    blind_path.write_text(json.dumps({"command": "review"}))
    payload_path = tmp_path / "issues.json"
    payload_path.write_text(
        json.dumps(
            {
                "issues": [],
                "assessments": assessments,
                "provenance": {
                    "kind": "blind_review_batch_import",
                    "blind": True,
                    "runner": "claude",
                    "packet_sha256": hashlib.sha256(blind_path.read_bytes()).hexdigest(),
                    "packet_path": str(blind_path),
                },
            }
        )
    )
    return str(payload_path)

_ATTEST = (
    "I validated this review was completed without awareness of overall score "
    "and is unbiased."
)

def test_typed_attested_external_with_allow_partial_is_still_refused(tmp_path):
    """The refusal survives for the combination the operator actually typed."""
    from amussis.intelligence.review.importing.parse import (
        ImportParseOptions,
        ImportPayloadLoadError,
        load_import_issues_data,
    )

    payload_file = _write_attested_payload(
        tmp_path, assessments={"naming_quality": 100.0}
    )

    with pytest.raises(ImportPayloadLoadError) as exc_info:
        load_import_issues_data(
            payload_file,
            options=ImportParseOptions(
                lang_name="python",
                attested_external=True,
                allow_partial=True,
                manual_attest=_ATTEST,
            ),
        )

    message = str(exc_info.value)
    assert "--attested-external" in message
    assert "--allow-partial" in message

def test_external_submit_exempts_only_the_injected_attestation(tmp_path):
    """The same payload imports once the attestation is marked CLI-injected."""
    from amussis.intelligence.review.importing.parse import (
        ImportParseOptions,
        load_import_issues_data,
    )

    payload_file = _write_attested_payload(
        tmp_path, assessments={"naming_quality": 100.0}
    )

    parsed = load_import_issues_data(
        payload_file,
        options=ImportParseOptions(
            lang_name="python",
            attested_external=True,
            allow_partial=True,
            external_submit=True,
            manual_attest=_ATTEST,
        ),
    )

    assert parsed["assessments"]["naming_quality"] == 100.0

def _import_for_real(import_path, state, lang, _state_file, import_config=None):
    """Stand-in for ``do_import`` that exercises the real holistic importer."""
    payload = json.loads(Path(import_path).read_text())
    import_holistic_issues(payload, state, lang.name)


def test_allow_partial_zero_result_import_leaves_cache_unstamped(tmp_path, monkeypatch):
    state, _imported, _session_path = _submit(
        tmp_path,
        monkeypatch,
        payload=_payload(assessments={}),
        allow_partial=True,
        do_import_fn=_import_for_real,
    )

    assert "holistic" not in state.get("review_cache", {})


def test_complete_external_payload_imports_and_stamps_as_before(tmp_path, monkeypatch):
    issue = {
        "dimension": "naming_quality",
        "identifier": "vague_helper_names",
        "summary": "Helper names hide the side effect they trigger",
        "related_files": ["src/helpers.py"],
        "evidence": ["load_state both reads and rewrites the state document."],
        "suggestion": "Rename to load_and_migrate_state.",
        "confidence": "high",
    }
    state, _imported, _session_path = _submit(
        tmp_path,
        monkeypatch,
        payload=_payload(
            assessments={"naming_quality": 72.0, "logic_clarity": 81.0},
            issues=[issue],
            dimension_notes={
                "naming_quality": {
                    "evidence": ["load_state both reads and rewrites the state."],
                    "impact_scope": "module",
                    "fix_scope": "single_edit",
                    "confidence": "high",
                },
                "logic_clarity": {
                    "evidence": ["two handlers use inverted predicates."],
                    "impact_scope": "module",
                    "fix_scope": "single_edit",
                    "confidence": "medium",
                },
            },
        ),
        do_import_fn=_import_for_real,
    )

    holistic = state["review_cache"]["holistic"]
    assert holistic["issue_count"] == 1
    assert holistic["reviewed_at"]
    assert set(holistic) == {"reviewed_at", "file_count_at_review", "issue_count"}
    assert state["subjective_assessments"]["naming_quality"]["score"] == 72.0
    assert state["subjective_assessments"]["logic_clarity"]["score"] == 81.0


def test_zero_result_batch_leaves_review_cache_unchanged():
    state = build_empty_state()
    state["review_cache"] = {
        "files": {"src/a.py": {"reviewed_at": "2026-01-01T00:00:00+00:00"}},
        "holistic": {
            "reviewed_at": "2026-01-01T00:00:00+00:00",
            "file_count_at_review": 12,
            "issue_count": 3,
        },
    }
    before = json.loads(json.dumps(state["review_cache"]))

    import_holistic_issues({"issues": [], "assessments": {}}, state, "python")

    assert state["review_cache"] == before


def test_unknown_batch_assessment_dimension_is_named_in_a_warning(caplog):
    payload = {
        "assessments": {"logic_clarity": 90.0, "code_quality": 90.0},
        "dimension_notes": {
            "logic_clarity": {
                "evidence": ["branching logic diverges across handlers"],
                "impact_scope": "module",
                "fix_scope": "single_edit",
                "confidence": "high",
                "issues_preventing_higher_score": "",
            }
        },
        "dimension_judgment": {
            "logic_clarity": {
                "dimension_character": (
                    "Control-flow choices are easy to follow but inconsistent."
                ),
                "score_rationale": (
                    "Branch structure is readable in isolation, yet equivalent "
                    "handlers use incompatible predicate logic that undermines "
                    "coherence."
                ),
            },
            "ghost_dimension": {
                "dimension_character": "This dimension was never assessed.",
                "score_rationale": (
                    "A judgment for a dimension the batch never scored must not "
                    "be imported without saying so."
                ),
            },
        },
        "context_updates": {
            "phantom_dimension": {
                "add": [
                    {
                        "header": "stale header",
                        "description": "belongs to a dimension outside this batch",
                    }
                ]
            }
        },
        "issues": [],
    }

    with caplog.at_level(
        logging.WARNING,
        logger="amussis.intelligence.review.batch.core_normalize",
    ):
        assessments, _issues, _notes, _judgment, _quality, _ctx = normalize_batch_result(
            payload,
            {"logic_clarity"},
            max_batch_issues=5,
            abstraction_sub_axes=(),
        )

    assert set(assessments) == {"logic_clarity"}
    assert "code_quality" in caplog.text
    assert "ghost_dimension" in caplog.text
    assert "phantom_dimension" in caplog.text
