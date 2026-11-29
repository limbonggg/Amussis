"""Packet-supplied dimension names never reach a log or terminal surface raw.

Each test drives one echo site in ``batch/core_normalize.py``, ``batch/scope.py``,
``batch/execution_results.py``, ``batch/orchestrator.py``, ``external.py`` or the
review-import path (``importing/parse.py``, ``importing/output.py``,
``contracts_validation.py``, ``holistic.py``, ``holistic_cache.py``) and pins
three properties at once: the rendered text carries no control characters (the
visible text survives), a canonical name renders byte-identically, and the
gating decision itself is unchanged. Stored and returned data keeps the raw
name; only the render is sanitized.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.review import external
from amussis.app.commands.review.batch import (
    execution_results,
    orchestrator,
)
from amussis.intelligence.review.batch import (
    core_normalize,
    scope,
)
from amussis.app.commands.review.batch.execution import (
    LoadOrPreparePacketRequest,
)
from amussis.app.commands.review.importing import cmd as importing_cmd
from amussis.app.commands.review.importing import output as importing_output
from amussis.intelligence.review.importing import parse as importing_parse
from amussis.base.exception_sets import (
    CommandError,
    PacketValidationError,
    UsageError,
)
from amussis.intelligence.review.importing import holistic as holistic_import
from amussis.intelligence.review.importing import holistic_cache
from amussis.intelligence.review.importing import per_file
from amussis.intelligence.review.importing.contracts_validation import (
    validate_review_issue_payload,
)

HOSTILE = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\nx"
# ``safe_display`` turns every non-printable character into a space and then
# collapses whitespace, so the newline can no longer split the echoed line.
_CLEAN_HOSTILE = "[2J [1;31mFAKE x"
_CANONICAL = "naming_quality"
_CORE_LOGGER = "amussis.intelligence.review.batch.core_normalize"

_NOTE = {
    "evidence": ["naming is consistent across the package"],
    "impact_scope": "module",
    "fix_scope": "single_edit",
    "confidence": "high",
    "issues_preventing_higher_score": "",
}

_JUDGMENT = {
    "strengths": ["consistent module layout"],
    "dimension_character": "Naming is mostly uniform with a few drifts.",
    "score_rationale": (
        "Shared helpers keep readable names while a handful of call sites "
        "drift, so the score reflects a minor inconsistency instead of a "
        "systemic problem."
    ),
}


def _assert_control_free(text: str) -> None:
    """Assert no raw control characters survive in a rendered surface."""
    for char in ("\x1b", "\x07", "\u202e", "\r"):
        assert char not in text, f"raw {char!r} in {text!r}"


def _assert_sanitized_echo(text: str) -> None:
    """Assert the hostile name's controls are neutralised, visible text kept."""
    _assert_control_free(text)
    assert _CLEAN_HOSTILE in text


def _colorize(text: str, _tone: str) -> str:
    return text


def _batch_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "assessments": {},
        "dimension_notes": {},
        "dimension_judgment": {},
        "issues": [],
    }
    payload.update(overrides)
    return payload


def _normalize_batch(payload: dict[str, object]):
    return core_normalize.normalize_batch_result(
        payload,
        {_CANONICAL},
        max_batch_issues=5,
        abstraction_sub_axes=(),
    )


def _warning_message(
    caplog, needle: str, *, logger_name: str = _CORE_LOGGER
) -> str:
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == logger_name and needle in record.getMessage()
    ]
    assert len(messages) == 1, messages
    message = messages[0]
    assert "\n" not in message
    return message


def test_assessment_outside_scope_warning_sanitizes_name(caplog) -> None:
    payload = _batch_payload(assessments={HOSTILE: 90.0, "logic_clarity": 80.0})

    with caplog.at_level(logging.WARNING, logger=_CORE_LOGGER):
        assessments, *_ = _normalize_batch(payload)

    # Both out-of-scope assessments are still dropped, as before the change.
    assert assessments == {}
    message = _warning_message(caplog, "dropping assessment")
    _assert_sanitized_echo(message)
    assert f"{_CLEAN_HOSTILE}, logic_clarity" in message


def test_dimension_judgment_warning_sanitizes_name(caplog) -> None:
    payload = _batch_payload(
        assessments={_CANONICAL: 90.0},
        dimension_notes={_CANONICAL: _NOTE},
        dimension_judgment={
            _CANONICAL: _JUDGMENT,
            HOSTILE: _JUDGMENT,
            "logic_clarity": _JUDGMENT,
        },
    )

    with caplog.at_level(logging.WARNING, logger=_CORE_LOGGER):
        result = _normalize_batch(payload)

    # The assessed dimension's judgment is kept; the others are still ignored.
    assert set(result[0]) == {_CANONICAL}
    assert set(result[3]) == {_CANONICAL}
    message = _warning_message(caplog, "ignoring dimension_judgment")
    _assert_sanitized_echo(message)
    assert f"{_CLEAN_HOSTILE}, logic_clarity" in message


def test_context_updates_warning_sanitizes_name(caplog) -> None:
    update = {"add": [{"header": "stale header", "description": "outside scope"}]}
    payload = _batch_payload(
        context_updates={HOSTILE: update, "logic_clarity": update},
    )

    with caplog.at_level(logging.WARNING, logger=_CORE_LOGGER):
        result = _normalize_batch(payload)

    # Out-of-scope context updates are still dropped entirely.
    assert result[5] == {}
    message = _warning_message(caplog, "ignoring context_updates")
    _assert_sanitized_echo(message)
    assert f"{_CLEAN_HOSTILE}, logic_clarity" in message


def test_ensure_packet_dimensions_scored_sanitizes_stale_names() -> None:
    with pytest.raises(PacketValidationError) as excinfo:
        scope.ensure_packet_dimensions_scored(
            packet_dims=[HOSTILE, "logic_clarity"],
            scored_dims=[_CANONICAL],
            lang_name="python",
            source="selected packet batches",
            allow_partial=False,
        )

    message = str(excinfo.value)
    assert "\n" not in message
    _assert_sanitized_echo(message)
    assert f"{_CLEAN_HOSTILE}, logic_clarity" in message
    # The scored set is package data and still renders byte-identically.
    assert "Valid dimensions: naming_quality" in message

    # Same gate as before: a fully scored packet passes, --allow-partial opts
    # out of the refusal.
    scope.ensure_packet_dimensions_scored(
        packet_dims=[_CANONICAL],
        scored_dims=[_CANONICAL],
        lang_name="python",
        source="selected packet batches",
        allow_partial=False,
    )
    scope.ensure_packet_dimensions_scored(
        packet_dims=[HOSTILE],
        scored_dims=[_CANONICAL],
        lang_name="python",
        source="selected packet batches",
        allow_partial=True,
    )


def test_skipped_stale_batches_notice_sanitizes_names(capsys) -> None:
    scope.print_skipped_stale_batches_notice(
        stale_dims=[HOSTILE, "logic_clarity"],
        skipped_count=2,
        colorize_fn=_colorize,
    )
    out = capsys.readouterr().out
    _assert_sanitized_echo(out)
    assert "skipped 2 selected batch(es)" in out

    scope.print_skipped_stale_batches_notice(
        stale_dims=[_CANONICAL],
        skipped_count=1,
        colorize_fn=_colorize,
    )
    canonical = capsys.readouterr().out
    assert f"score: {_CANONICAL}. A score outside the scored set" in canonical


def test_preflight_dimension_scope_notice_sanitizes_names(capsys) -> None:
    scope.print_preflight_dimension_scope_notice(
        selected_dims=[_CANONICAL],
        scored_dims=[_CANONICAL, HOSTILE, "logic_clarity"],
        explicit_selection=True,
        scan_path=".",
        colorize_fn=_colorize,
    )
    out = capsys.readouterr().out
    _assert_sanitized_echo(out)
    assert "targets 1/3 scored subjective dimensions" in out

    scope.print_preflight_dimension_scope_notice(
        selected_dims=[_CANONICAL],
        scored_dims=[_CANONICAL, "logic_clarity"],
        explicit_selection=True,
        scan_path=".",
        colorize_fn=_colorize,
    )
    canonical = capsys.readouterr().out
    assert "Missing from this run: logic_clarity" in canonical
    assert "--dimensions logic_clarity`" in canonical


def test_import_dimension_coverage_notice_sanitizes_names(capsys) -> None:
    missing = scope.print_import_dimension_coverage_notice(
        assessed_dims=[_CANONICAL],
        scored_dims=[_CANONICAL, HOSTILE, "logic_clarity"],
        scan_path=".",
        colorize_fn=_colorize,
    )
    # The returned list is data, not a render: the raw spelling is preserved.
    assert missing == [HOSTILE, "logic_clarity"]

    out = capsys.readouterr().out
    _assert_sanitized_echo(out)
    assert f"{_CLEAN_HOSTILE}, logic_clarity" in out
    assert f"Still missing: {_CLEAN_HOSTILE}, logic_clarity" in out


def test_capped_preview_keeps_one_suffix_and_truncates_long_name(capsys) -> None:
    long_name = "d" * 80
    missing_names = [
        "custom_0",
        "custom_1",
        "custom_2",
        "custom_3",
        long_name,
        "custom_5",
    ]

    scope.print_import_dimension_coverage_notice(
        assessed_dims=[_CANONICAL],
        scored_dims=[_CANONICAL, *missing_names],
        scan_path=".",
        colorize_fn=_colorize,
    )

    still_missing = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("  Still missing:")
    ]
    assert len(still_missing) == 1
    assert still_missing[0].endswith("…, +1 more")
    assert "custom_5" not in still_missing[0]
    assert still_missing[0].count("+1 more") == 1


def test_trusted_import_coverage_gate_sanitizes_preview(capsys) -> None:
    with pytest.raises(UsageError) as excinfo:
        scope.enforce_trusted_import_coverage_gate(
            missing_dims=[HOSTILE],
            selected_dims=[HOSTILE],
            allow_partial=False,
            scan_path=".",
            colorize_fn=_colorize,
        )

    err = capsys.readouterr().err
    _assert_sanitized_echo(err)
    assert f"Missing dimensions: {_CLEAN_HOSTILE}" in err
    # The refusal itself is unchanged.
    assert "blocked due to incomplete selected-dimension coverage" in str(excinfo.value)

    # --allow-partial still short-circuits the refusal.
    scope.enforce_trusted_import_coverage_gate(
        missing_dims=[HOSTILE],
        selected_dims=[HOSTILE],
        allow_partial=True,
        scan_path=".",
        colorize_fn=_colorize,
    )
    override = capsys.readouterr().out
    assert "Coverage override" in override
    assert "\x1b" not in override

    with pytest.raises(UsageError):
        scope.enforce_trusted_import_coverage_gate(
            missing_dims=["logic_clarity"],
            selected_dims=["logic_clarity"],
            allow_partial=False,
            scan_path=".",
            colorize_fn=_colorize,
        )
    assert "Missing dimensions: logic_clarity" in capsys.readouterr().err


def test_merge_results_unscored_warning_sanitizes_names(tmp_path, capsys) -> None:
    output = tmp_path / "holistic_issues_merged.json"

    def write_text(path: Path, contents: str) -> None:
        path.write_text(contents, encoding="utf-8")

    merged_path, missing = execution_results.merge_and_write_results(
        merge_batch_results_fn=lambda _results: {"assessments": {}, "issues": []},
        build_import_provenance_fn=lambda **_kwargs: {},
        batch_results=[{"assessments": {}}],
        batches=[{"name": "slice-1"}],
        successful_indexes=[0],
        packet={"dimensions": [HOSTILE, _CANONICAL]},
        packet_dimensions=[HOSTILE, _CANONICAL],
        scored_dimensions=["logic_clarity"],
        scan_path=".",
        runner="codex",
        prompt_packet_path=tmp_path / "packet.json",
        stamp="test-run",
        run_dir=tmp_path,
        safe_write_text_fn=write_text,
        colorize_fn=_colorize,
    )

    assert merged_path == output
    # Neither selected dimension is scored, so nothing is demanded (unchanged).
    assert missing == []
    coverage = json.loads(output.read_text(encoding="utf-8"))["assessment_coverage"]
    assert coverage["selected_dimensions"] == [HOSTILE, _CANONICAL]
    assert coverage["unscored_selected_dimensions"] == [HOSTILE, _CANONICAL]
    assert coverage["missing_selected_dimensions"] == []

    out = capsys.readouterr().out
    _assert_sanitized_echo(out)
    assert f"{_CLEAN_HOSTILE}, {_CANONICAL}. An assessment merged" in out


# ---------------------------------------------------------------------------
# Follow-up echo sites outside the batch modules.
# ---------------------------------------------------------------------------


def test_external_unknown_dimension_warning_sanitizes_names(
    tmp_path: Path, capsys
) -> None:
    packet_path = tmp_path / "packet.json"
    packet_path.write_text(
        json.dumps({"dimensions": [_CANONICAL]}), encoding="utf-8"
    )

    external._enforce_external_coverage_gate(
        payload={"assessments": {HOSTILE: 90.0, "comment_quality": 90.0}},
        session={"packet_path": str(packet_path)},
        lang=SimpleNamespace(name="python"),
        allow_partial=True,
        scan_path=".",
    )

    err = capsys.readouterr().err
    warning = [
        line for line in err.splitlines() if "unknown dimension(s)" in line
    ]
    assert len(warning) == 1, err
    _assert_control_free(warning[0])
    # normalize_dimension_name lowercases the hostile spelling and turns the
    # newline into ``_``, so the sanitized echo keeps ``fake _x`` intact.
    assert "[2j [1;31mfake _x, comment_quality" in warning[0]


def _packet_request(dimensions: str) -> LoadOrPreparePacketRequest:
    return LoadOrPreparePacketRequest(
        args=SimpleNamespace(packet=None, dimensions=dimensions),
        state={},
        lang=SimpleNamespace(name="python"),
        config={},
        stamp="test",
    )


def test_run_batches_invalid_dimensions_refusal_sanitizes_names() -> None:
    with pytest.raises(CommandError) as excinfo:
        orchestrator._load_or_prepare_packet(_packet_request(HOSTILE))

    message = str(excinfo.value)
    # An unknown --dimensions value is bad input: exit 2 (usage).
    assert excinfo.value.exit_code == 2
    _assert_control_free(message)
    assert "\n" not in message
    assert "[2j [1;31mfake _x. Valid dimensions: " in message

    # Canonical names still render byte-identically through --dimensions.
    with pytest.raises(CommandError) as canonical_exc:
        orchestrator._load_or_prepare_packet(
            _packet_request("custom_house_style")
        )
    assert (
        "Invalid dimensions for language 'python': custom_house_style. "
        "Valid dimensions: " in str(canonical_exc.value)
    )


def test_low_score_dimension_error_sanitizes_name() -> None:
    with pytest.raises(ValueError) as excinfo:
        core_normalize._enforce_low_score_issues(
            assessments={HOSTILE: 50.0}, issues=[]
        )

    message = str(excinfo.value)
    _assert_control_free(message)
    assert "\n" not in message
    assert f"{_CLEAN_HOSTILE} (threshold" in message

    with pytest.raises(ValueError) as canonical_exc:
        core_normalize._enforce_low_score_issues(
            assessments={_CANONICAL: 50.0}, issues=[]
        )
    assert (
        f"explicit issue: {_CANONICAL} (threshold"
        in str(canonical_exc.value)
    )

    # Same condition: above the threshold nothing is required.
    assert (
        core_normalize._enforce_low_score_issues(
            assessments={_CANONICAL: 90.0}, issues=[]
        )
        is None
    )


def test_issue_validation_dimension_error_sanitizes_name() -> None:
    issue = {
        "dimension": HOSTILE,
        "identifier": "hostile_dimension",
        "summary": "summary",
        "confidence": "high",
        "related_files": ["a.py"],
        "evidence": ["evidence"],
        "suggestion": "suggestion",
    }

    normalized, errors = validate_review_issue_payload(
        issue, label="issues[0]", allowed_dimensions={_CANONICAL}
    )
    assert normalized is None
    assert len(errors) == 1
    _assert_sanitized_echo(errors[0])
    assert "is not allowed" in errors[0]

    canonical_issue = {**issue, "dimension": "logic_clarity"}
    _, canonical_errors = validate_review_issue_payload(
        canonical_issue, label="issues[0]", allowed_dimensions={_CANONICAL}
    )
    assert canonical_errors == [
        "issues[0].dimension 'logic_clarity' is not allowed"
    ]

    # Same gate: an allowed dimension still validates and is returned.
    allowed_issue = {**issue, "dimension": _CANONICAL}
    allowed, allowed_errors = validate_review_issue_payload(
        allowed_issue, label="issues[0]", allowed_dimensions={_CANONICAL}
    )
    assert allowed_errors == []
    assert allowed is not None


def test_import_feedback_missing_lists_sanitize_dimensions() -> None:
    low_score_errors = importing_parse._validate_feedback_requirements(
        {"assessments": {HOSTILE: 50.0}, "issues": [], "dimension_notes": {}},
        override_enabled=False,
        override_attest=None,
    )
    assert len(low_score_errors) == 1
    _assert_control_free(low_score_errors[0])
    assert "\n" not in low_score_errors[0]
    assert "[2j [1;31mfake _x (50.0)" in low_score_errors[0]

    # 90.0 is above the low-score threshold but below the feedback threshold,
    # so this exercises the second join in the same function.
    feedback_errors = importing_parse._validate_feedback_requirements(
        {"assessments": {HOSTILE: 90.0}, "issues": [], "dimension_notes": {}},
        override_enabled=False,
        override_attest=None,
    )
    assert len(feedback_errors) == 1
    _assert_control_free(feedback_errors[0])
    assert "[2j [1;31mfake _x (90.0)" in feedback_errors[0]

    canonical_errors = importing_parse._validate_feedback_requirements(
        {"assessments": {_CANONICAL: 90.0}, "issues": [], "dimension_notes": {}},
        override_enabled=False,
        override_attest=None,
    )
    assert "Missing: naming_quality (90.0)" in canonical_errors[0]

    # A name longer than the 60-char name cap is truncated, but the score
    # suffix is not: the producer caps the name only and the join does not cap
    # the assembled entry a second time.
    long_name = HOSTILE + "z" * 60
    long_errors = importing_parse._validate_feedback_requirements(
        {"assessments": {long_name: 50.0}, "issues": [], "dimension_notes": {}},
        override_enabled=False,
        override_attest=None,
    )
    assert len(long_errors) == 1
    _assert_control_free(long_errors[0])
    assert "[2j [1;31mfake _x" in long_errors[0]
    assert long_errors[0].endswith(" (50.0)")
    assert "… (50.0)" in long_errors[0]


def test_skipped_validation_details_sanitize_identifier_and_errors(
    capsys,
) -> None:
    long_error = (
        "invalid issues[12].related_files[0].path must be a repository-relative "
        "string"
    )
    diff = {
        "skipped": 1,
        "skipped_details": [
            {
                "index": 0,
                "identifier": HOSTILE,
                "missing": [
                    f"invalid dimension: {HOSTILE}",
                    "confidence",
                    long_error,
                ],
            }
        ],
    }

    importing_output.print_skipped_validation_details(
        diff, colorize_fn=_colorize
    )

    out = capsys.readouterr().out
    _assert_sanitized_echo(out)
    lines = [line for line in out.splitlines() if "invalid dimension" in line]
    assert len(lines) == 1, out
    assert f"#0 ({_CLEAN_HOSTILE}): missing confidence; " in lines[0]
    assert f"invalid dimension: {_CLEAN_HOSTILE}" in lines[0]
    # A diagnostic is a message, not a name: the 60-char name cap must not cut
    # it, or the operator loses the field path the message exists to name.
    assert lines[0].endswith(long_error)

    canonical_diff = {
        "skipped": 1,
        "skipped_details": [
            {"index": 0, "identifier": "abc", "missing": ["confidence"]}
        ],
    }
    importing_output.print_skipped_validation_details(
        canonical_diff, colorize_fn=_colorize
    )
    canonical_out = capsys.readouterr().out
    assert "#0 (abc): missing confidence" in canonical_out

    # Same gate: nothing is printed when nothing was skipped.
    importing_output.print_skipped_validation_details(
        {**diff, "skipped": 0}, colorize_fn=_colorize
    )
    assert capsys.readouterr().out == ""


def test_holistic_rejected_dismissals_warning_sanitizes_fingerprints(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    monkeypatch.setattr(
        holistic_import,
        "load_dimensions_for_lang",
        lambda _name: ([], {_CANONICAL: {}}, "sys"),
        raising=False,
    )
    state: dict = {"issues": {}, "potentials": {}, "review_cache": {}}
    payload = {
        "assessments": {},
        "issues": [
            {"concern_verdict": "dismissed", "concern_fingerprint": HOSTILE},
            {
                "concern_verdict": "dismissed",
                "concern_fingerprint": "real_fingerprint",
            },
        ],
    }

    with caplog.at_level(logging.WARNING, logger=holistic_import.logger.name):
        diff = holistic_import.import_holistic_issues(
            payload, state, "python", project_root=tmp_path
        )

    # Both dismissals are still rejected: the gate is unchanged.
    assert [entry["fingerprint"] for entry in diff["rejected_dismissals"]] == [
        HOSTILE,
        "real_fingerprint",
    ]
    message = _warning_message(
        caplog, "never issued", logger_name=holistic_import.logger.name
    )
    _assert_sanitized_echo(message)
    assert f"{_CLEAN_HOSTILE}, real_fingerprint" in message


def test_holistic_cache_warning_sanitizes_imported_names(caplog) -> None:
    state: dict = {}

    with caplog.at_level(logging.WARNING, logger=holistic_cache.logger.name):
        written = holistic_cache.update_holistic_review_cache(
            state, [], imported_assessments={HOSTILE: 90.0}, lang_name="python"
        )

    assert written is False
    assert state == {}
    message = _warning_message(
        caplog, "no usable dimension score", logger_name=holistic_cache.logger.name
    )
    _assert_sanitized_echo(message)

    caplog.clear()
    canonical_state: dict = {}
    with caplog.at_level(logging.WARNING, logger=holistic_cache.logger.name):
        canonical_written = holistic_cache.update_holistic_review_cache(
            canonical_state,
            [],
            imported_assessments={_CANONICAL: "not-a-number"},
            lang_name="python",
        )
    assert canonical_written is False
    assert canonical_state == {}
    canonical_message = _warning_message(
        caplog, "no usable dimension score", logger_name=holistic_cache.logger.name
    )
    assert "(imported assessments: naming_quality)" in canonical_message


def test_per_file_invalid_dimension_reason_sanitizes_name(
    tmp_path: Path,
) -> None:
    state: dict = {"issues": {}, "potentials": {}, "review_cache": {}}
    payload = {
        "assessments": {},
        "issues": [
            {
                "file": "src/a.py",
                "dimension": HOSTILE,
                "identifier": "hostile_dimension",
                "summary": "summary",
                "confidence": "high",
            }
        ],
    }

    diff = per_file.import_review_issues(
        payload, state, "python", project_root=tmp_path
    )

    # The unknown dimension is still skipped, and the producer's own reason
    # string (consumed by both output.py and cmd.py) is already sanitized.
    assert diff["skipped"] == 1
    [detail] = diff["skipped_details"]
    assert detail["index"] == 0
    assert detail["identifier"] == "hostile_dimension"
    [reason] = detail["missing"]
    assert reason == f"invalid dimension: {_CLEAN_HOSTILE}"

    # Same gate: a scored dimension is imported, not skipped.
    canonical_state: dict = {"issues": {}, "potentials": {}, "review_cache": {}}
    canonical_diff = per_file.import_review_issues(
        {
            "assessments": {},
            "issues": [
                {
                    "file": "src/b.py",
                    "dimension": _CANONICAL,
                    "identifier": "canonical_dimension",
                    "summary": "summary",
                    "confidence": "high",
                }
            ],
        },
        canonical_state,
        "python",
        project_root=tmp_path,
    )
    assert "skipped" not in canonical_diff
    assert canonical_state["issues"]


def test_partial_skip_error_sanitizes_details() -> None:
    long_reason = (
        "invalid issues[12].related_files[0].path must be a repository-relative "
        "string"
    )
    diff = {
        "skipped": 2,
        "skipped_details": [
            {
                "index": 0,
                "identifier": HOSTILE,
                "missing": [f"invalid dimension: {HOSTILE}", "confidence"],
            },
            {"index": 1, "identifier": "abc", "missing": [long_reason]},
        ],
    }

    with pytest.raises(UsageError) as excinfo:
        importing_cmd._raise_on_partial_skip(diff, allow_partial=False)

    message = str(excinfo.value)
    _assert_control_free(message)
    lines = message.splitlines()
    assert lines[0] == "import produced skipped issue(s); refusing partial import."
    assert lines[1] == (
        f"  #0 ({_CLEAN_HOSTILE}): invalid dimension: {_CLEAN_HOSTILE}; confidence"
    )
    # A diagnostic is a message, not a name: the 60-char name cap must not cut
    # it, or the operator loses the field path the message exists to name.
    assert lines[2] == f"  #1 (abc): {long_reason}"
    assert lines[-1] == (
        "Fix the payload and retry, or pass --allow-partial to override."
    )

    # Same gate: no raise when partial imports are allowed or nothing skipped.
    assert importing_cmd._raise_on_partial_skip(diff, allow_partial=True) is None
    assert (
        importing_cmd._raise_on_partial_skip({"skipped": 0}, allow_partial=False)
        is None
    )
