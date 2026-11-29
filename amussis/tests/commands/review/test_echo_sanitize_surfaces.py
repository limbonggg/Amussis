"""Terminal echoes of state/query.json/packet-supplied dimension names.

A dimension name can come from ``query.json`` (the prepared review artifact),
from a packet's ``invalid_dimensions`` field, or from a direct caller of
``validate_requested_dimensions``. Echoed raw, a name carrying ANSI escapes,
C0/C1 controls, a bidi override or a newline can clear the operator's screen
or forge output lines. Each test below feeds one hostile spelling through the
real surface and pins three things at once: the rendered line carries no
control characters, the visible text survives, and the condition the surface
was already gating on (the rerun-blocked ``CommandError``, the prepare
warning block, the ``UsageError``) is unchanged.

Canonical names (``[a-z0-9_]``) must render byte-identically to before, which
is why the canonical tests assert whole lines rather than substrings.

Already safe, deliberately not edited here: ``external.py``'s
unknown-dimension warning normalises through ``normalize_dimension_name``
first; ``orchestrator.py``'s run-batches refusal goes through
``parse_dimensions``; ``importing/parse.py`` renders dimension keys with
``repr()``, which escapes controls.
"""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.app.commands.helpers.query import QueryLoadResult
from amussis.app.commands.review import prepare as prepare_mod
from amussis.intelligence.review.dimensions.parse import validate_requested_dimensions
from amussis.app.commands.review.preflight import review_rerun_preflight
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.output.terminal import safe_display
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import scored_dimensions_for_lang

# ESC [2J (clear screen), a colour code, BEL, a right-to-left override and an
# embedded newline: every class of character the sanitizer must neutralise.
_HOSTILE = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\nx"
_CLEAN = safe_display(_HOSTILE)


def _assert_no_control_echo(text: str) -> None:
    """The hostile spelling must reach the terminal neutralised, not raw."""
    assert "\x1b" not in text
    assert "\x07" not in text
    assert "\u202e" not in text
    # ``_CLEAN`` has a space where the name's newline was, so finding it
    # contiguously proves the name no longer splits the output line.
    assert _CLEAN in text
    assert "FAKE" in _CLEAN
    for line in text.splitlines():
        if "FAKE" in line:
            assert all(ch.isprintable() for ch in line)


# -- preflight: the --dimensions tip on a blocked rerun ------------------------

_QUEUE_CONTEXT = "amussis.app.commands.review.preflight.queue_context"
_LOAD_QUERY = "amussis.app.commands.review.preflight.load_query_result"
_TIP_PREFIX = "  Tip: target only unscored dimensions with --dimensions "


def _make_args(**overrides) -> SimpleNamespace:
    defaults = {
        "force_review_rerun": False,
        "dimensions": None,
        "run_batches": True,
        "external_start": False,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _state_with_prior_review() -> dict:
    return {"subjective_assessments": {"naming_quality": {"score": 82.0}}}


def _mock_queue_context(objective_count: int = 1) -> SimpleNamespace:
    snapshot = SimpleNamespace(
        objective_execution_count=objective_count,
        all_postflight_review_items=(),
    )
    return SimpleNamespace(snapshot=snapshot)


def _prepared_query(dimensions: list[str]) -> QueryLoadResult:
    payload = {
        "command": "review",
        "mode": "holistic",
        "dimensions": dimensions,
        "investigation_batches": [{"name": "batch"}],
    }
    return QueryLoadResult(ok=True, payload=payload)


def _run_preflight(dimensions: list[str], capsys) -> tuple[str, CommandError]:
    """Drive the rerun gate with prepared query.json dimensions."""
    with (
        patch(_LOAD_QUERY, return_value=_prepared_query(dimensions)),
        patch(_QUEUE_CONTEXT, return_value=_mock_queue_context()),
    ):
        with pytest.raises(CommandError) as excinfo:
            review_rerun_preflight(_state_with_prior_review(), _make_args())
    return capsys.readouterr().err, excinfo.value


def test_preflight_tip_sanitizes_query_json_dimension_name(capsys):
    err, exc = _run_preflight(["naming_quality", _HOSTILE], capsys)

    _assert_no_control_echo(err)
    tip_lines = [line for line in err.splitlines() if "Tip:" in line]
    assert tip_lines == [f"{_TIP_PREFIX}{_CLEAN}"]
    # Same gate condition as before the sanitizer: the rerun is still refused.
    assert exc.exit_code == 3


def test_preflight_tip_renders_canonical_name_unchanged(capsys):
    err, exc = _run_preflight(["naming_quality", "logic_clarity"], capsys)

    tip_lines = [line for line in err.splitlines() if "Tip:" in line]
    assert tip_lines == [f"{_TIP_PREFIX}logic_clarity"]
    assert exc.exit_code == 3


def test_preflight_tip_lists_every_unscored_name_without_preview_cap(capsys):
    """The tip is a copy-pasteable flag value, so no name may collapse to +K more."""
    names = [f"custom_{i:02d}" for i in range(7)]
    err, _ = _run_preflight(["naming_quality", *names], capsys)

    tip_lines = [line for line in err.splitlines() if "Tip:" in line]
    assert tip_lines == [f"{_TIP_PREFIX}{', '.join(names)}"]
    assert "+2 more" not in err


def test_preflight_tip_truncates_overlong_name(capsys):
    long_name = "z" * 100
    err, _ = _run_preflight(["naming_quality", long_name], capsys)

    rendered = safe_display(long_name)
    assert rendered.endswith("…")
    assert f"{_TIP_PREFIX}{rendered}" in err


# -- prepare: the invalid-dimension warning -----------------------------------


def _prepare_summary(data: dict) -> str:
    out = io.StringIO()
    with redirect_stdout(out):
        prepare_mod._print_prepare_summary(
            data,
            next_command="amussis review --run-batches",
            retrospective=False,
            blind_path=Path(".amussis/blind.json"),
        )
    return out.getvalue()


def test_prepare_warning_sanitizes_packet_dimension_name():
    output = _prepare_summary(
        {"invalid_dimensions": {"requested": ["naming_quality", _HOSTILE]}}
    )

    _assert_no_control_echo(output)
    # Names stay sorted (\x1b sorts before "n") and the notice keeps
    # its ``source:`` prefix; only the rendering changes.
    assert f"    requested: {_CLEAN}, naming_quality" in output
    assert "WARNING: no review rubric is defined for these dimensions" in output


def test_prepare_warning_renders_canonical_names_unchanged():
    output = _prepare_summary(
        {"invalid_dimensions": {"requested": ["type_safety", "naming_quality"]}}
    )

    assert "    requested: naming_quality, type_safety" in output


def test_prepare_warning_caps_long_source_list():
    names = [f"custom_{i:02d}" for i in range(7)]
    output = _prepare_summary({"invalid_dimensions": {"default": names}})

    assert (
        "    default: custom_00, custom_01, custom_02, custom_03, custom_04,"
        " +2 more"
    ) in output


def test_prepare_warning_truncates_overlong_name():
    long_name = "z" * 100
    output = _prepare_summary({"invalid_dimensions": {"default": [long_name]}})

    rendered = safe_display(long_name)
    assert rendered.endswith("…")
    assert f"    default: {rendered}" in output


# -- helpers: the validate_requested_dimensions refusal -----------------------


def test_refusal_sanitizes_hostile_dimension_name():
    with pytest.raises(UsageError) as excinfo:
        validate_requested_dimensions([_HOSTILE], lang_name="python")

    message = str(excinfo.value)
    _assert_no_control_echo(message)
    assert f": {_CLEAN}. Valid dimensions: " in message


def test_refusal_renders_canonical_names_unchanged():
    custom = "a" * 40
    valid = scored_dimensions_for_lang("python")
    valid_rendered = ", ".join(
        sorted({normalize_dimension_name(dim) for dim in valid})
    )

    with pytest.raises(UsageError) as excinfo:
        validate_requested_dimensions(
            ["custom_house_style", custom], lang_name="python"
        )

    # Whole-message equality: canonical names and the package-data valid set
    # render exactly as they did before the sanitizer.
    assert str(excinfo.value) == (
        f"Invalid dimensions for language 'python': {custom}, custom_house_style. "
        f"Valid dimensions: {valid_rendered}"
    )


def test_refusal_caps_long_dimension_list():
    names = [f"custom_{i:02d}" for i in range(7)]

    with pytest.raises(UsageError) as excinfo:
        validate_requested_dimensions(names, lang_name="python")

    assert (
        "Invalid dimensions for language 'python': "
        "custom_00, custom_01, custom_02, custom_03, custom_04, +2 more. "
        "Valid dimensions: "
    ) in str(excinfo.value)


def test_refusal_truncates_overlong_dimension_name():
    long_name = "z" * 100

    with pytest.raises(UsageError) as excinfo:
        validate_requested_dimensions([long_name], lang_name="python")

    rendered = safe_display(long_name)
    assert rendered.endswith("…")
    assert f": {rendered}. Valid dimensions: " in str(excinfo.value)
