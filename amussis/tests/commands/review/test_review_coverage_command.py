"""Contract tests for the read-only ``review --coverage`` inspection.

The persisted coverage entry is the whole input: the import door freezes the
packet's expected evidence list alongside the self-report, so display time
needs no ``query.json`` (the import rewrites it with its outcome payload).

Each case pins a consumer-visible answer: the columns a reviewer reads, the
honest ``—`` degradation for legacy/contradictory state, the 0..1 machine
ratio, the runner-usage summary, the scan gate, and the read-only promise.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

import amussis.app.commands.review.cmd as review_cmd
import amussis.state as state_mod
from amussis.app.commands.review.coverage import cmd_review_coverage
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    ScanRequiredError,
    UsageError,
)
from amussis.cli import create_parser
from amussis.intelligence.review.dimensions.data import scored_dimensions_for_lang

_LANG = SimpleNamespace(name="python")


def _entry(
    *,
    files_read: list[str],
    files_expected: int | None,
    evidence: object = None,
    imported_at: str = "2026-12-08T10:00:00Z",
) -> dict:
    entry = {
        "files_read": files_read,
        "files_expected": files_expected,
        "self_reported": True,
        "imported_at": imported_at,
        "reviewed_scan_count": 3,
    }
    if evidence is not None:
        entry["expected_evidence_files"] = evidence
    return entry


def _run(state: dict, *, fmt: str = "terminal") -> None:
    args = SimpleNamespace(format=fmt, json=fmt == "json")
    cmd_review_coverage(args, state, _LANG)


def _cells(line: str) -> list[str]:
    return re.split(r"\s{2,}", line.strip())


def _reject_json_constant(value: str) -> object:
    raise AssertionError(f"non-standard JSON constant emitted: {value}")


def _state_with_usage() -> dict:
    return {
        "scan_count": 3,
        "last_scan": "2026-12-07T09:00:00Z",
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["src/a.py", "src/b.py"],
                files_expected=4,
                evidence=["src/a.py", "src/b.py", "src/c.py", "src/d.py"],
            ),
        },
        "subjective_assessments": {"naming_quality": {"score": 80}},
        "runner_usage": {
            "batch one": {"model": "m1", "tokens_in": 10, "wall_seconds": 1.5},
            "batch two": {"model": "m2", "tokens_out": 20},
        },
    }


def test_terminal_table_reports_self_reported_columns(capsys) -> None:
    state = _state_with_usage()

    _run(state)

    lines = capsys.readouterr().out.splitlines()
    assert "self-reported by reviewers; not proof of reading" in lines[0]
    assert _cells(lines[2]) == [
        "naming_quality",
        "4",
        "2",
        "50%",
        "yes",
        "2026-12-08T10:00:00Z",
    ]


def test_overlap_counts_only_files_the_packet_listed(capsys) -> None:
    """A read outside the manifest must not inflate the ratio."""
    state = {
        "scan_count": 3,
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["a.py", "b.py", "unexpected.py"],
                files_expected=4,
                evidence=["a.py", "b.py", "c.py", "d.py"],
            ),
        },
    }

    _run(state)

    row = _cells(capsys.readouterr().out.splitlines()[2])
    assert row[2] == "3"
    assert row[3] == "50%"


def test_truncated_packet_caps_achievable_coverage(capsys) -> None:
    """The expected count includes truncated files the reviewer never saw."""
    state = {
        "scan_count": 3,
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["a.py", "b.py", "c.py", "d.py"],
                files_expected=6,
                evidence=["a.py", "b.py", "c.py", "d.py"],
            ),
        },
    }

    _run(state, fmt="json")

    payload = json.loads(capsys.readouterr().out)
    assert payload["dimensions"]["naming_quality"]["coverage_ratio"] == 0.6667
    assert payload["dimensions"]["naming_quality"]["read"] == 4


def test_positive_expected_with_empty_evidence_list_reads_as_zero(capsys) -> None:
    """Contradictory legacy shape: a positive count with nothing listed is 0%."""
    state = {
        "scan_count": 3,
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["a.py"], files_expected=2, evidence=[]
            ),
        },
    }

    _run(state, fmt="json")

    entry = json.loads(capsys.readouterr().out)["dimensions"]["naming_quality"]
    assert entry["coverage_ratio"] == 0.0
    assert entry["read"] == 1


def test_contradictory_expected_count_never_exceeds_100_percent(capsys) -> None:
    """A persisted count below the frozen list must not fabricate 300%."""
    state = {
        "scan_count": 3,
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["a.py", "b.py", "c.py"],
                files_expected=1,
                evidence=["a.py", "b.py", "c.py"],
            ),
        },
    }

    _run(state, fmt="json")
    entry = json.loads(capsys.readouterr().out)["dimensions"]["naming_quality"]
    assert entry["expected"] == 1
    assert entry["read"] == 3
    assert entry["coverage_ratio"] == 1.0

    _run(state)
    row = _cells(capsys.readouterr().out.splitlines()[2])
    assert row[1] == "1"
    assert row[3] == "100%"


def test_contradictory_expected_count_uses_the_frozen_list_denominator(
    capsys,
) -> None:
    """The honest denominator is the packet's recorded list, not a clamp.

    A reader who saw only one of the three listed files gets 1/3, not 1/1:
    clamping the numerator would credit reads the self-report never made.
    """
    state = {
        "scan_count": 3,
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["a.py"],
                files_expected=1,
                evidence=["a.py", "b.py", "c.py"],
            ),
        },
    }

    _run(state, fmt="json")

    entry = json.loads(capsys.readouterr().out)["dimensions"]["naming_quality"]
    assert entry["expected"] == 1
    assert entry["coverage_ratio"] == 0.3333


@pytest.mark.parametrize(
    "entry",
    [
        _entry(files_read=["a.py"], files_expected=None),
        _entry(files_read=["a.py"], files_expected=4),
        _entry(files_read=["a.py"], files_expected=4, evidence="not-a-list"),
    ],
    ids=["null-count", "legacy-no-list", "legacy-non-list"],
)
def test_unknown_or_legacy_shape_degrades_to_dashes(entry, capsys) -> None:
    state = {"scan_count": 3, "dimension_coverage": {"naming_quality": entry}}

    _run(state)
    terminal_row = _cells(capsys.readouterr().out.splitlines()[2])
    assert terminal_row[3] == "—"

    _run(state, fmt="json")
    payload = json.loads(capsys.readouterr().out)
    assert payload["dimensions"]["naming_quality"]["coverage_ratio"] is None


def test_json_envelope_shape_and_runner_usage_passthrough(capsys) -> None:
    state = _state_with_usage()

    _run(state, fmt="json")

    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "review-coverage"
    assert payload["dimensions"] == {
        "naming_quality": {
            "expected": 4,
            "read": 2,
            "coverage_ratio": 0.5,
            "assessed": True,
            "packet_binding": "none",
            "imported_at": "2026-12-08T10:00:00Z",
            "self_reported": True,
        }
    }
    assert payload["runner_usage"] == state["runner_usage"]
    assert payload["scan_metadata"] == {
        "scan_count": 3,
        "last_scan": "2026-12-07T09:00:00Z",
    }


def test_corrupt_runner_usage_emits_only_standard_finite_json(capsys) -> None:
    """Hand-edited bool/NaN/Infinity must not become numeric JSON fields."""
    state = {
        "scan_count": 3,
        "runner_usage": {
            "bad": {
                "model": "m",
                "tokens_in": True,
                "tokens_out": float("nan"),
                "wall_seconds": float("inf"),
            },
            "negative": {"tokens_in": -1, "wall_seconds": -0.5},
            "not-an-object": [1, 2],
            "good": {"tokens_in": 10, "wall_seconds": 1.5},
        },
    }

    _run(state, fmt="json")

    payload = json.loads(
        capsys.readouterr().out, parse_constant=_reject_json_constant
    )
    assert payload["runner_usage"] == {
        "bad": {"model": "m"},
        "negative": {},
        "good": {"tokens_in": 10, "wall_seconds": 1.5},
    }
    json.dumps(payload, allow_nan=False)


def test_terminal_usage_line_is_a_count_not_the_metadata(capsys) -> None:
    state = _state_with_usage()

    _run(state)

    out = capsys.readouterr().out
    assert "runner usage: 2 batches reported (see --format json)" in out
    assert "tokens_in" not in out
    assert "batch one" not in out


@pytest.mark.parametrize(
    "state",
    [
        {},
        {"version": 5, "scan_metadata": {"python": {"scan_count": 0}}},
        {"version": 5, "scan_metadata": {"python": {"scan_count": True}}},
        {"version": 5, "scan_metadata": {"python": {"scan_count": "three"}}},
    ],
    ids=["absent", "zero", "bool", "string"],
)
def test_no_positive_scan_count_refuses_with_exit_3(state, capsys) -> None:
    with pytest.raises(ScanRequiredError) as excinfo:
        _run(state, fmt="json")

    assert excinfo.value.exit_code == EXIT_BLOCKED == 3
    assert excinfo.value.code == "blocked"
    assert excinfo.value.document_emitted is True
    assert json.loads(capsys.readouterr().out) == {
        "error": {
            "code": "blocked",
            "exit_code": 3,
            "message": "No scans yet. Run: amussis scan",
            "details": {},
        }
    }


def test_no_scan_terminal_mode_keeps_stdout_clean(capsys) -> None:
    with pytest.raises(ScanRequiredError) as excinfo:
        _run({"scan_count": 0})

    assert excinfo.value.document_emitted is False
    assert capsys.readouterr().out == ""


def test_empty_coverage_is_data_not_a_gate(capsys) -> None:
    state = {"scan_count": 3, "last_scan": None}

    _run(state)
    lines = capsys.readouterr().out.splitlines()
    assert "self-reported by reviewers; not proof of reading" in lines[0]
    assert "No coverage imports recorded yet." in lines

    _run(state, fmt="json")
    payload = json.loads(capsys.readouterr().out)
    assert payload["dimensions"] == {}
    assert payload["runner_usage"] == {}
    assert payload["scan_metadata"] == {"scan_count": 3, "last_scan": None}


def test_rows_follow_scored_order_then_extras_alphabetically(capsys) -> None:
    coverage = {
        "zzz_custom": _entry(files_read=[], files_expected=None),
        "aaa_custom": _entry(files_read=[], files_expected=None),
        "design_coherence": _entry(files_read=[], files_expected=None),
        "naming_quality": _entry(files_read=[], files_expected=None),
    }
    state = {"scan_count": 3, "dimension_coverage": coverage}

    _run(state, fmt="json")

    order = list(json.loads(capsys.readouterr().out)["dimensions"])
    assert order[:2] == ["naming_quality", "design_coherence"]
    assert order[-2:] == ["aaa_custom", "zzz_custom"]
    assert set(order) == set(coverage)
    assert order == [
        dim for dim in scored_dimensions_for_lang("python") if dim in coverage
    ] + ["aaa_custom", "zzz_custom"]


@pytest.mark.parametrize(
    ("assessment", "assessed"),
    [
        ({"score": 80}, True),
        ({"placeholder": True, "score": 0}, False),
        ({"source": "scan_reset_subjective"}, False),
        ({"reset_by": "scan_reset_subjective"}, False),
        ("not-a-mapping", False),
        (None, False),
    ],
    ids=["real", "placeholder", "source-reset", "reset-by", "non-dict", "missing"],
)
def test_assessed_column_ignores_placeholders(assessment, assessed, capsys) -> None:
    subjective = (
        {} if assessment is None else {"naming_quality": assessment}
    )
    state = {
        "scan_count": 3,
        "dimension_coverage": {
            "naming_quality": _entry(files_read=[], files_expected=None),
        },
        "subjective_assessments": subjective,
    }

    _run(state, fmt="json")

    payload = json.loads(capsys.readouterr().out)
    assert payload["dimensions"]["naming_quality"]["assessed"] is assessed


def _stub_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        review_cmd,
        "command_runtime",
        lambda _args, **_kwargs: SimpleNamespace(
            state_path=None,
            state={},
            config={},
            settings={},
        ),
    )
    monkeypatch.setattr(
        review_cmd,
        "resolve_lang",
        lambda _args, **_kwargs: SimpleNamespace(name="python"),
    )


@pytest.mark.parametrize(
    ("flags", "other_flag"),
    [
        (["--coverage", "--merge"], "--merge"),
        (["--coverage", "--import", "issues.json"], "--import"),
        (["--coverage", "--validate-import", "issues.json"], "--validate-import"),
        (["--coverage", "--prepare"], "--prepare"),
    ],
)
def test_coverage_is_mutually_exclusive_with_other_modes(
    monkeypatch, flags: list[str], other_flag: str
) -> None:
    _stub_runtime(monkeypatch)
    args = create_parser().parse_args(["review", *flags])

    with pytest.raises(UsageError) as excinfo:
        review_cmd.cmd_review(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--coverage" in excinfo.value.message
    assert other_flag in excinfo.value.message


def test_parser_accepts_coverage_and_both_json_spellings() -> None:
    parser = create_parser()

    formatted = parser.parse_args(["review", "--coverage", "--format", "json"])
    assert formatted.coverage is True
    assert formatted.format == "json"

    aliased = parser.parse_args(["review", "--coverage", "--json"])
    assert aliased.coverage is True
    assert aliased.json is True


def test_coverage_command_is_read_only(tmp_path, monkeypatch, capsys) -> None:
    """A coverage read must not rewrite the state file or enter prepare."""
    state = _state_with_usage()
    state_file = tmp_path / "state-python.json"
    state_file.write_text(json.dumps(state))
    runtime = SimpleNamespace(
        state=state_mod.load_state(state_file),
        state_path=state_file,
        config={},
        settings={},
    )
    before = state_file.read_bytes()
    monkeypatch.setattr(
        review_cmd, "command_runtime", lambda _args, **_kwargs: runtime
    )
    monkeypatch.setattr(
        review_cmd,
        "resolve_lang",
        lambda _args, **_kwargs: SimpleNamespace(name="python"),
    )
    entered: list[str] = []
    monkeypatch.setattr(
        review_cmd,
        "review_rerun_preflight",
        lambda *args, **kwargs: entered.append("preflight"),
    )
    monkeypatch.setattr(
        review_cmd,
        "do_prepare",
        lambda *args, **kwargs: entered.append("prepare"),
    )

    review_cmd.cmd_review(create_parser().parse_args(["review", "--coverage"]))

    assert state_file.read_bytes() == before
    assert entered == []
    assert "self-reported by reviewers" in capsys.readouterr().out


def _hostile_state() -> dict:
    """State as a hand-edit or crafted artifact could leave it on disk."""
    forged_row = "clean\n  fake_dimension        999     999   100%       yes"
    return {
        "scan_count": 3,
        "last_scan": "2026-12-07T09:00:00Z",
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["src/a.py"],
                files_expected=1,
                evidence=["src/a.py"],
                imported_at="2026-12-08T10:00:00Z\x1b[2J\n  injected_row",
            ),
            forged_row + "\x1b[2J": _entry(
                files_read=["src/b.py"],
                files_expected=1,
                evidence=["src/b.py"],
            ),
        },
        "subjective_assessments": {"naming_quality": {"score": 80}},
    }


def test_terminal_cells_cannot_forge_rows_or_control_the_screen(capsys) -> None:
    """Persisted strings are echoed sanitized: no ESC, no newline, no new rows."""
    _run(_hostile_state())

    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "\r" not in out
    # The hostile payloads survive only as collapsed mid-line fragments of
    # their own sanitized cell: no output line may *begin* with the text the
    # newline injection tried to promote into a forged table row.
    for line in out.splitlines():
        stripped = line.strip()
        assert not stripped.startswith("fake_dimension")
        assert not stripped.startswith("injected_row")


def test_terminal_row_count_is_not_inflated_by_newline_injection(capsys) -> None:
    """Newlines inside persisted values cannot add lines to the table."""
    state = _hostile_state()
    _run(state)
    hostile_out_lines = len(capsys.readouterr().out.splitlines())

    # Same shape, but every string clean: the injected newlines must not have
    # added a single line compared with the honest rendering.
    clean_state = {
        "scan_count": 3,
        "last_scan": "2026-12-07T09:00:00Z",
        "dimension_coverage": {
            "naming_quality": _entry(
                files_read=["src/a.py"], files_expected=1, evidence=["src/a.py"]
            ),
            "extra_clean": _entry(
                files_read=["src/b.py"], files_expected=1, evidence=["src/b.py"]
            ),
        },
        "subjective_assessments": {"naming_quality": {"score": 80}},
    }
    _run(clean_state)
    clean_out_lines = len(capsys.readouterr().out.splitlines())

    assert hostile_out_lines == clean_out_lines


def test_json_output_preserves_persisted_strings_exactly(capsys) -> None:
    """Sanitizing is a terminal concern only; the machine document is exact."""
    state = _hostile_state()
    evil_key = next(k for k in state["dimension_coverage"] if k != "naming_quality")

    _run(state, fmt="json")

    payload = json.loads(capsys.readouterr().out)
    assert evil_key in payload["dimensions"]
    assert payload["dimensions"]["naming_quality"]["imported_at"] == (
        "2026-12-08T10:00:00Z\x1b[2J\n  injected_row"
    )
