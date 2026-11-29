"""Terminal echoes of assessment-store dimension names.

``subjective_assessments`` / ``dimension_scores`` keys are persisted inside the
scanned repository (``.amussis/state.json``) and reach the loader verbatim,
so every one of them is repository-controlled input. Echoed raw, a name
carrying ANSI escapes, a BEL, a bidi override or a newline can clear the
operator's screen or forge output lines.

Each test below drives the real surface and pins three things at once: the
rendered line carries no control characters, the visible text survives, and the
condition the surface was already gating on is unchanged. Canonical names
(``[a-z0-9_]``) must render byte-identically to before, which is why those
tests assert whole lines rather than substrings.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.app.commands.resolve.render import _print_subjective_reset_hint
from amussis.app.commands.review.importing.output import print_assessments_summary
from amussis.app.commands.review.preflight import review_rerun_preflight
from amussis.app.commands.scan.cmd import _print_expired_provisional_overrides
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import safe_display

# ESC [2J (clear screen), a colour code, BEL, a right-to-left override and an
# embedded newline: every class of character the sanitizer must neutralise.
_HOSTILE = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\nx"
_CLEAN = safe_display(_HOSTILE)

_QUEUE_CONTEXT = "amussis.app.commands.review.preflight.queue_context"


def _colorize(text: str, _color: str) -> str:
    return text


def _assert_neutralised(text: str) -> None:
    """The hostile spelling must reach the terminal neutralised, not raw."""
    assert "FAKE" in text, "the visible payload must survive sanitisation"
    for char in ("\x1b", "\x07", "\u202e"):
        assert char not in text
    for line in text.split("\n"):
        assert all(char.isprintable() for char in line)


# -- review import: the assessments summary -----------------------------------


def test_assessments_summary_sanitizes_store_key(capsys):
    print_assessments_summary(
        {"subjective_assessments": {_HOSTILE: {"score": 82.0}}},
        colorize_fn=_colorize,
    )
    out = capsys.readouterr().out
    _assert_neutralised(out)
    assert out == f"\n  Assessments: {_CLEAN} 82.0\n"


def test_assessments_summary_canonical_line_unchanged(capsys):
    print_assessments_summary(
        {"subjective_assessments": {"naming_quality": {"score": 82.0}}},
        colorize_fn=_colorize,
    )
    assert capsys.readouterr().out == "\n  Assessments: naming quality 82.0\n"


@pytest.mark.parametrize("payload", [82, 0, None, ["naming_quality"]])
def test_assessments_summary_reads_non_mapping_payload_as_unknown_score(
    capsys, payload
):
    """A bare number/None/list must not raise ``TypeError: not subscriptable``."""
    print_assessments_summary(
        {"subjective_assessments": {"naming_quality": payload}},
        colorize_fn=_colorize,
    )
    assert capsys.readouterr().out == "\n  Assessments: naming quality ?\n"


def test_assessments_summary_caps_long_store(capsys):
    assessments = {f"dim_{index:02d}": {"score": 50.0} for index in range(7)}
    print_assessments_summary(
        {"subjective_assessments": assessments},
        colorize_fn=_colorize,
    )
    out = capsys.readouterr().out
    assert out == (
        "\n  Assessments: dim 00 50.0, dim 01 50.0, dim 02 50.0, "
        "dim 03 50.0, dim 04 50.0, +2 more\n"
    )


@pytest.mark.parametrize("payload", [{}, None, ["naming_quality"], "raw"])
def test_assessments_summary_keeps_empty_store_early_return(capsys, payload):
    print_assessments_summary(
        {"subjective_assessments": payload},
        colorize_fn=_colorize,
    )
    assert capsys.readouterr().out == ""


# -- review preflight: the blocked-rerun scored-dimensions line ----------------


def _make_args(**overrides) -> SimpleNamespace:
    defaults = {
        "force_review_rerun": False,
        "dimensions": None,
        "run_batches": False,
        "external_start": False,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _mock_queue_context(objective_count: int = 1) -> SimpleNamespace:
    snapshot = SimpleNamespace(
        objective_execution_count=objective_count,
        objective_backlog_count=0,
        all_postflight_review_items=(),
        phase=None,
    )
    return SimpleNamespace(snapshot=snapshot)


def _blocked_preflight(state: dict) -> CommandError:
    with patch(_QUEUE_CONTEXT, return_value=_mock_queue_context(1)):
        with pytest.raises(CommandError) as excinfo:
            review_rerun_preflight(state, _make_args())
    return excinfo.value


def test_preflight_scored_dimensions_sanitizes_store_key(capsys):
    error = _blocked_preflight(
        {"subjective_assessments": {_HOSTILE: {"score": 82.0}}}
    )
    err = capsys.readouterr().err
    _assert_neutralised(err)
    assert error.exit_code == 3
    assert "Blocked: rerun requires drained backlog" in err
    assert f"  Scored dimensions: {_CLEAN}\n" in err


def test_preflight_scored_dimensions_canonical_line_unchanged(capsys):
    error = _blocked_preflight(
        {"subjective_assessments": {"naming_quality": {"score": 82.0}}}
    )
    err = capsys.readouterr().err
    assert error.exit_code == 3
    assert "  Scored dimensions: naming_quality\n" in err


def test_preflight_scored_dimensions_caps_preview(capsys):
    assessments = {f"dim_{index:02d}": {"score": 50.0} for index in range(7)}
    _blocked_preflight({"subjective_assessments": assessments})
    err = capsys.readouterr().err
    assert (
        "  Scored dimensions: dim_00, dim_01, dim_02, dim_03, dim_04, +2 more\n"
        in err
    )


def test_preflight_scored_dimensions_still_gated_on_truthy_score(capsys):
    """An unstored/unscored name still does not open the rerun gate."""
    with patch(_QUEUE_CONTEXT, return_value=_mock_queue_context(3)):
        review_rerun_preflight(
            {"subjective_assessments": {_HOSTILE: {"score": 0}}}, _make_args()
        )
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == ""


# -- review preflight: the cleared-stale-markers line --------------------------


def _stale_state(key: str) -> dict:
    return {
        "subjective_assessments": {
            key: {
                "score": 0.0,
                "needs_review_refresh": True,
                "stale_since": "2026-01-01",
                "refresh_reason": "scan",
            }
        }
    }


def test_preflight_cleared_markers_sanitizes_store_key(tmp_path, capsys):
    state = _stale_state(_HOSTILE)
    review_rerun_preflight(
        state,
        _make_args(),
        state_file=tmp_path / "state.json",
        save_fn=lambda *_args: None,
    )
    captured = capsys.readouterr()
    _assert_neutralised(captured.err)
    assert f"  Cleared stale review markers: {_CLEAN}\n" in captured.err
    # Advisory is prose, not payload: stdout stays a clean machine channel.
    assert captured.out == ""
    # The clearing itself is unchanged.
    stored = state["subjective_assessments"][_HOSTILE]
    assert "needs_review_refresh" not in stored
    assert "stale_since" not in stored
    assert "refresh_reason" not in stored


def test_preflight_cleared_markers_canonical_line_unchanged(tmp_path, capsys):
    state = _stale_state("naming_quality")
    saved: list[Path] = []
    review_rerun_preflight(
        state,
        _make_args(),
        state_file=tmp_path / "state.json",
        save_fn=lambda _state, path: saved.append(path),
    )
    captured = capsys.readouterr()
    assert captured.err == "  Cleared stale review markers: naming_quality\n"
    assert captured.out == ""
    assert saved == [tmp_path / "state.json"]


def test_preflight_cleared_markers_only_prints_when_state_was_cleared(
    tmp_path, capsys
):
    state = {
        "subjective_assessments": {
            "naming_quality": {"score": 0.0, "needs_review_refresh": False}
        }
    }
    saved: list[Path] = []
    review_rerun_preflight(
        state,
        _make_args(),
        state_file=tmp_path / "state.json",
        save_fn=lambda _state, path: saved.append(path),
    )
    assert capsys.readouterr().out == ""
    assert saved == []


# -- resolve: the subjective reset hint ---------------------------------------


def _resolve_state(dimensions: list[str]) -> tuple[dict, list[str]]:
    work_items = {
        f"review::dim{index}": {
            "detector": "review",
            "status": "fixed",
            "detail": {"dimension": dimension},
        }
        for index, dimension in enumerate(dimensions)
    }
    state = {
        "work_items": work_items,
        "subjective_assessments": {
            dimension: {"score": 50.0} for dimension in dimensions
        },
    }
    return state, list(work_items)


def _hint_output(state: dict, resolved: list[str], capsys) -> str:
    _print_subjective_reset_hint(
        args=argparse.Namespace(),
        state=state,
        all_resolved=resolved,
        prev_subjective_scores={},
    )
    return capsys.readouterr().out


def test_resolve_hint_canonical_lines_unchanged(capsys):
    state, resolved = _resolve_state(["naming_quality"])
    out = _hint_output(state, resolved, capsys)
    assert out == (
        "  Subjective scores unchanged — re-run review for updated scores: "
        "naming_quality\n"
        "  Next subjective step: `amussis review --prepare --dimensions "
        "naming_quality --force-review-rerun`\n"
    )


def test_resolve_hint_sanitizes_dimension_name(capsys):
    state, resolved = _resolve_state([_HOSTILE])
    out = _hint_output(state, resolved, capsys)
    _assert_neutralised(out)
    assert _HOSTILE not in out
    assert f"re-run review for updated scores: {_CLEAN}\n" in out
    assert f"--dimensions {_CLEAN} --force-review-rerun`\n" in out


def test_resolve_hint_command_lists_every_dimension_without_preview(capsys):
    dimensions = [
        "contract_coherence",
        "logic_clarity",
        "naming_quality",
        "type_safety",
    ]
    state, resolved = _resolve_state(dimensions)
    out = _hint_output(state, resolved, capsys)
    shown_line, command_line = out.splitlines()
    assert shown_line.endswith(
        "contract_coherence, logic_clarity, naming_quality, +1 more"
    )
    assert command_line == (
        "  Next subjective step: `amussis review --prepare --dimensions "
        "contract_coherence,logic_clarity,naming_quality,type_safety "
        "--force-review-rerun`"
    )
    assert "+" not in command_line


def test_resolve_hint_gate_unchanged(capsys):
    """Only review findings whose dimension is a stored key trigger the hint."""
    state = {
        "work_items": {
            "review::other": {
                "detector": "review",
                "status": "fixed",
                "detail": {"dimension": "other_dimension"},
            }
        },
        "subjective_assessments": {_HOSTILE: {"score": 50.0}},
    }
    assert _hint_output(state, ["review::other"], capsys) == ""

    state_without_store = {"work_items": state["work_items"]}
    assert _hint_output(state_without_store, ["review::other"], capsys) == ""


# -- scan: the expired provisional-override report ----------------------------


def _expired_output(keys: list[str], capsys) -> str:
    _print_expired_provisional_overrides(
        SimpleNamespace(expired_provisional_keys=keys)
    )
    return capsys.readouterr().out


def test_expired_override_canonical_line_unchanged(capsys):
    out = _expired_output(["naming_quality"], capsys)
    assert out == (
        "  * Provisional override expired: Naming quality reset to unmeasured "
        "(a manual-override score lasts one scan)\n"
    )


def test_expired_override_fallback_label_unchanged(capsys):
    """A catalog miss still renders the key's display spelling, as before."""
    out = _expired_output(["custom_dimension"], capsys)
    assert out == (
        "  * Provisional override expired: custom dimension reset to unmeasured "
        "(a manual-override score lasts one scan)\n"
    )


def test_expired_override_sanitizes_fallback_label(capsys):
    out = _expired_output([_HOSTILE], capsys)
    _assert_neutralised(out)
    assert _HOSTILE not in out
    assert f"  * Provisional override expired: {_CLEAN} reset to unmeasured" in out


def test_expired_override_joins_every_label(capsys):
    keys = [f"dim_{index}" for index in range(6)] + ["naming_quality"]
    out = _expired_output(keys, capsys)
    assert (
        "dim 0, dim 1, dim 2, dim 3, dim 4, dim 5, Naming quality" in out
    )
    assert "+" not in out


def test_expired_override_stays_quiet_when_nothing_expired(capsys):
    assert _expired_output([], capsys) == ""
