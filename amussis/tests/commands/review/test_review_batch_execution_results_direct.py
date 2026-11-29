"""Direct regression tests for review batch result coverage."""

from __future__ import annotations

import json
from pathlib import Path

from amussis.app.commands.review.batch.execution_results import (
    merge_and_write_results,
)


def test_selected_dimension_run_requires_only_selected_assessment_coverage(tmp_path: Path) -> None:
    selected = ["cross_module_architecture"]
    scored = ["naming_quality", *selected, "type_safety"]
    output = tmp_path / "holistic_issues_merged.json"

    def write_text(path: Path, contents: str) -> None:
        path.write_text(contents, encoding="utf-8")

    merged_path, missing = merge_and_write_results(
        merge_batch_results_fn=lambda _results: {
            "assessments": {"cross_module_architecture": 83},
            "issues": [],
        },
        build_import_provenance_fn=lambda **_kwargs: {"source": "test"},
        batch_results=[{"assessments": {"cross_module_architecture": 83}}],
        batches=[{"name": "cross_module_architecture"}],
        successful_indexes=[0],
        packet={"dimensions": selected},
        packet_dimensions=selected,
        scored_dimensions=scored,
        scan_path=".",
        runner="codex",
        prompt_packet_path=tmp_path / "packet.json",
        stamp="test-run",
        run_dir=tmp_path,
        safe_write_text_fn=write_text,
        colorize_fn=lambda text, _tone=None: text,
    )

    assert merged_path == output
    assert missing == []
    coverage = json.loads(output.read_text(encoding="utf-8"))["assessment_coverage"]
    assert coverage["scored_dimensions"] == scored
    assert coverage["selected_dimensions"] == selected
    assert coverage["imported_dimensions"] == selected
    assert coverage["missing_dimensions"] == []


def test_selected_dimension_run_still_rejects_missing_selected_assessment(tmp_path: Path) -> None:
    output = tmp_path / "holistic_issues_merged.json"

    def write_text(path: Path, contents: str) -> None:
        path.write_text(contents, encoding="utf-8")

    _, missing = merge_and_write_results(
        merge_batch_results_fn=lambda _results: {"assessments": {}, "issues": []},
        build_import_provenance_fn=lambda **_kwargs: {},
        batch_results=[{"assessments": {}}],
        batches=[{"name": "cross_module_architecture"}],
        successful_indexes=[0],
        packet={"dimensions": ["cross_module_architecture"]},
        packet_dimensions=["cross_module_architecture"],
        scored_dimensions=["naming_quality", "cross_module_architecture"],
        scan_path=".",
        runner="codex",
        prompt_packet_path=tmp_path / "packet.json",
        stamp="test-run",
        run_dir=tmp_path,
        safe_write_text_fn=write_text,
        colorize_fn=lambda text, _tone=None: text,
    )

    assert missing == ["cross_module_architecture"]
    coverage = json.loads(output.read_text(encoding="utf-8"))["assessment_coverage"]
    assert coverage["missing_dimensions"] == ["cross_module_architecture"]

def test_unscored_selected_dimension_is_warned_and_not_demanded(
    tmp_path: Path, capsys
) -> None:
    """A selected dimension the language no longer scores is not demanded.

    The warning must state the other half of the truth: the grading is not
    silently ignored -- an assessment merged under the name is refused by the
    import validator, so the operator's salvage is re-running with
    ``--only-batches`` excluding the stale batch.

    Packet metadata can outlive the language data that produced it (an override
    edited or removed mid-run). The gate may only demand dimensions the current
    language data scores; a stale dimension lands in
    ``unscored_selected_dimensions`` and is dropped from
    ``missing_selected_dimensions``, while a *scored* dimension that is missing
    still lands in ``missing_selected_dimensions`` (the guarantee is intact).
    """
    output = tmp_path / "holistic_issues_merged.json"

    def write_text(path: Path, contents: str) -> None:
        path.write_text(contents, encoding="utf-8")

    # Batch declared two dimensions; the payload assesses neither.
    # ``naming_quality`` is still scored -> demanded in missing_selected.
    # ``comment_quality`` is not a dimension this language scores -> dropped.
    _, missing = merge_and_write_results(
        merge_batch_results_fn=lambda _results: {"assessments": {}, "issues": []},
        build_import_provenance_fn=lambda **_kwargs: {},
        batch_results=[{"assessments": {}}],
        batches=[{"name": "slice-1"}],
        successful_indexes=[0],
        packet={"dimensions": ["naming_quality", "comment_quality"]},
        packet_dimensions=["naming_quality", "comment_quality"],
        scored_dimensions=["naming_quality", "logic_clarity"],
        scan_path=".",
        runner="codex",
        prompt_packet_path=tmp_path / "packet.json",
        stamp="test-run",
        run_dir=tmp_path,
        safe_write_text_fn=write_text,
        colorize_fn=lambda text, _tone=None: text,
    )

    coverage = json.loads(output.read_text(encoding="utf-8"))["assessment_coverage"]
    # Scored-but-missing is demanded; unscored selected dim is not.
    assert missing == ["naming_quality"]
    assert coverage["missing_selected_dimensions"] == ["naming_quality"]
    assert coverage["unscored_selected_dimensions"] == ["comment_quality"]
    # Selected scope is preserved verbatim for provenance.
    assert coverage["selected_dimensions"] == ["naming_quality", "comment_quality"]

    warning = capsys.readouterr().out
    assert "does not score, so the coverage gate does not demand them" in warning
    assert "comment_quality" in warning
    assert "import validator refuse" in warning
    assert "--only-batches" in warning


def test_raw_spelled_packet_dimension_answered_canonically_is_not_missing(
    tmp_path: Path, capsys
) -> None:
    """A pre-rename packet spelling answered in canonical form covers its demand.

    The stale gate accepts a packet holding ``House-Style`` when the language
    scores ``house_style`` (same normalised name), and the import validator
    stores the canonical key. The presence check must therefore compare
    canonically too -- a raw compare would report the dimension missing and,
    downstream, refuse a complete import.
    """
    output = tmp_path / "holistic_issues_merged.json"

    def write_text(path: Path, contents: str) -> None:
        path.write_text(contents, encoding="utf-8")

    _, missing = merge_and_write_results(
        merge_batch_results_fn=lambda _results: {
            "assessments": {"house_style": 82.0},
            "issues": [],
        },
        build_import_provenance_fn=lambda **_kwargs: {},
        batch_results=[{"assessments": {"house_style": 82.0}}],
        batches=[{"name": "slice-1"}],
        successful_indexes=[0],
        packet={"dimensions": ["House-Style"]},
        packet_dimensions=["House-Style"],
        scored_dimensions=["naming_quality", "house_style"],
        scan_path=".",
        runner="codex",
        prompt_packet_path=tmp_path / "packet.json",
        stamp="test-run",
        run_dir=tmp_path,
        safe_write_text_fn=write_text,
        colorize_fn=lambda text, _tone=None: text,
    )

    coverage = json.loads(output.read_text(encoding="utf-8"))["assessment_coverage"]
    assert missing == []
    assert coverage["missing_selected_dimensions"] == []
    assert coverage["unscored_selected_dimensions"] == []
    # ``missing_dimensions`` is the global gap scoped to the selected packet,
    # and the packet selects only house_style, so nothing in scope is missing.
    assert coverage["missing_dimensions"] == []
    assert "does not score" not in capsys.readouterr().out


def test_unresolved_scored_set_keeps_the_selected_demand(tmp_path: Path, capsys) -> None:
    """An unresolved language (empty scored set) must not gut the demand.

    ``scored_dimensions_for_lang`` yields ``[]`` only for a blank/non-str
    language name; a corrupt payload now raises instead of degrading. The
    merge still receives an empty scored set defensively (callers pass the
    accessor's result through), and intersecting with it would make the
    coverage gate vacuously satisfied and print a false "does not score"
    warning, so the merge keeps the pre-filter demand whenever the scored set
    is unknown.
    """
    output = tmp_path / "holistic_issues_merged.json"

    def write_text(path: Path, contents: str) -> None:
        path.write_text(contents, encoding="utf-8")

    _, missing = merge_and_write_results(
        merge_batch_results_fn=lambda _results: {"assessments": {}, "issues": []},
        build_import_provenance_fn=lambda **_kwargs: {},
        batch_results=[{"assessments": {}}],
        batches=[{"name": "slice-1"}],
        successful_indexes=[0],
        packet={"dimensions": ["naming_quality"]},
        packet_dimensions=["naming_quality"],
        scored_dimensions=[],
        scan_path=".",
        runner="codex",
        prompt_packet_path=tmp_path / "packet.json",
        stamp="test-run",
        run_dir=tmp_path,
        safe_write_text_fn=write_text,
        colorize_fn=lambda text, _tone=None: text,
    )

    coverage = json.loads(output.read_text(encoding="utf-8"))["assessment_coverage"]
    assert missing == ["naming_quality"]
    assert coverage["missing_selected_dimensions"] == ["naming_quality"]
    assert coverage["unscored_selected_dimensions"] == []
    assert "does not score" not in capsys.readouterr().out
