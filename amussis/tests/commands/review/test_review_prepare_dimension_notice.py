"""Direct tests for the prepare summary's invalid-dimension warning.

``invalid_dimensions`` is the packet's record of dimensions it was asked for
but cannot fully render. Nothing read that field before the prepare summary
gained this warning, so a dimension handed to the reviewer without a rubric
was invisible. These tests pin the printer's contract directly: the WARNING
block renders one line per non-empty source and stays silent when the field
is empty (the post-refusal steady state — the prepare door refuses unknown
dimensions before a packet can exist).

The producer writes exactly two sources (``requested``, ``default``); a
``config`` key is ignored, because no writer emits one and accepting it would
document a wiring that does not exist.
"""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

import amussis.app.commands.review.prepare as prepare_mod


def _print(data: dict) -> str:
    out = io.StringIO()
    with redirect_stdout(out):
        prepare_mod._print_prepare_summary(
            data,
            next_command="amussis review --run-batches",
            retrospective=False,
            blind_path=Path(".amussis/blind.json"),
        )
    return out.getvalue()


def test_warning_lists_each_nonempty_invalid_dimension_source() -> None:
    data = {
        "total_files": 1,
        "investigation_batches": [{"name": "naming_quality", "why": "w"}],
        "invalid_dimensions": {
            "requested": ["custom_house_style", "naming_quality"],
            "default": ["comment_quality"],
        },
        "workflow": [],
    }

    output = _print(data)

    assert (
        "WARNING: no review rubric is defined for these dimensions;"
        " their batches will be empty, and any name the language still"
        " scores is demanded by the coverage gate:"
    ) in output
    assert "requested: custom_house_style, naming_quality" in output
    assert "default: comment_quality" in output


def test_config_source_is_ignored() -> None:
    """No producer writes a ``config`` source; a phantom key must not render."""
    data = {
        "total_files": 1,
        "investigation_batches": [],
        "invalid_dimensions": {"config": ["authorization_coherence"]},
        "workflow": [],
    }

    output = _print(data)

    assert "WARNING" not in output
    assert "authorization_coherence" not in output


def test_no_warning_block_when_invalid_dimensions_empty() -> None:
    data = {
        "total_files": 1,
        "investigation_batches": [],
        "invalid_dimensions": {"requested": [], "default": []},
        "workflow": [],
    }

    output = _print(data)

    assert "WARNING" not in output


def test_no_warning_block_when_field_missing() -> None:
    output = _print({"total_files": 1, "investigation_batches": [], "workflow": []})

    assert "WARNING" not in output


def test_notices_helper_sorts_and_dedupes_names() -> None:
    data = {
        "invalid_dimensions": {
            "requested": ["type_safety", "type_safety", "naming_quality"],
            "default": ["  ", ""],
        }
    }

    notices = prepare_mod._invalid_dimension_notices(data)

    assert notices == ["requested: naming_quality, type_safety"]


def test_agent_plan_names_the_real_run_artifact_dir(monkeypatch, tmp_path: Path) -> None:
    """The workflow hint must point where the dry run actually writes prompts.

    ``--prepare`` advertised ``.amussis/subagent_runs/<run>/prompts/`` while
    every runner writes under the ``subagent_runs_dir`` resolver
    (``.amussis/subagents/runs/<run>/prompts/``).  Moving the resolver must
    move the printed path: that is what proves the hint is derived from it
    and not a second literal.
    """
    import amussis.intelligence.review.runtime.paths as review_paths

    data = {
        "total_files": 1,
        "investigation_batches": [{"name": "naming_quality", "why": "w"}],
        "workflow": [],
    }

    monkeypatch.setattr(review_paths, "PROJECT_ROOT", tmp_path / "project")
    output = _print(data)
    assert ".amussis/subagents/runs/<run>/prompts/" in output

    pinned = tmp_path / "pinned-runs"
    monkeypatch.setattr(review_paths, "SUBAGENT_RUNS_DIR", pinned)
    output = _print(data)
    assert f"{pinned.as_posix()}/<run>/prompts/" in output
    assert "subagent_runs" not in output
