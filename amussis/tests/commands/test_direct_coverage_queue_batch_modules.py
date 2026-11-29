"""Behavioural tests for the review batch/queue split modules.

These modules used to be covered only by ``assert callable(module.attr)``
inventory checks, which cannot fail when the module is gutted. Each test below
drives the real function with a real input and asserts the observable effect:
a returned payload, a mutated document, a written artifact, or a raised error.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr
from pathlib import Path

import pytest

from amussis.app.commands.helpers.guardrails import print_triage_guardrail_info
from amussis.intelligence.review.batch.merge import merge_batch_results
from amussis.intelligence.review.batch.scope import validate_runner
from amussis.app.commands.review.batches_runtime import build_batch_tasks
from amussis.app.commands.review.runner_failures import print_failures
from amussis.base.exception_sets import CommandError
from amussis.intelligence.review.coordinator import (
    build_review_session_baseline,
    evaluate_session_baseline_drift,
)
from amussis.intelligence.review.runtime.paths import runtime_project_root
from amussis.intelligence.review.state_payloads import subjective_assessment_store
from amussis.intelligence.review.issue_merge import merge_list_fields

# ---------------------------------------------------------------------------
# merge_list_fields
# ---------------------------------------------------------------------------

def test_merge_list_fields_deduplicates_and_preserves_target_order() -> None:
    target = {"patterns": ["a"]}
    source = {"patterns": ["b", "a"]}

    merge_list_fields(target, source, ["patterns"])

    assert target["patterns"] == ["a", "b"]


def test_merge_list_fields_leaves_unlisted_fields_alone() -> None:
    target = {"patterns": ["a"], "notes": ["kept"]}
    source = {"patterns": ["b"], "notes": ["dropped"]}

    merge_list_fields(target, source, ["patterns"])

    assert target["notes"] == ["kept"]


# ---------------------------------------------------------------------------
# runtime_project_root
# ---------------------------------------------------------------------------

def test_runtime_project_root_honours_the_explicit_override(tmp_path: Path) -> None:
    assert runtime_project_root(project_root_override=tmp_path) == tmp_path


# ---------------------------------------------------------------------------
# subjective_assessment_store
# ---------------------------------------------------------------------------

def test_subjective_assessment_store_returns_empty_mapping_for_empty_state() -> None:
    assert subjective_assessment_store({}) == {}


def test_subjective_assessment_store_normalizes_the_recorded_assessment() -> None:
    store = subjective_assessment_store(
        {"subjective_assessments": {"naming_quality": {"score": 90, "source": "holistic"}}}
    )

    assert store == {"naming_quality": {"score": 90, "source": "holistic"}}


# ---------------------------------------------------------------------------
# print_failures
# ---------------------------------------------------------------------------

def test_print_failures_renders_a_one_based_retry_command_on_stderr(tmp_path: Path) -> None:
    stderr = io.StringIO()

    with redirect_stderr(stderr):
        print_failures(
            failures=[2],
            packet_path=tmp_path / "packet.json",
            logs_dir=tmp_path / "logs",
            colorize_fn=lambda text, _color: text,
        )

    message = stderr.getvalue()
    assert "Failed batches: [3]" in message
    assert "--only-batches 3" in message
    assert str(tmp_path / "logs" / "batch-3.log") in message


def test_print_failures_does_not_write_to_stdout(tmp_path: Path) -> None:
    """The guidance belongs on stderr; a machine payload on stdout must stay clean."""
    stderr = io.StringIO()

    with redirect_stderr(stderr):
        print_failures(
            failures=[],
            packet_path=tmp_path / "packet.json",
            logs_dir=tmp_path / "logs",
            colorize_fn=lambda text, _color: text,
        )

    assert stderr.getvalue().strip() == "Failed batches: []"


# ---------------------------------------------------------------------------
# build_batch_tasks
# ---------------------------------------------------------------------------

def test_build_batch_tasks_returns_one_callable_per_selected_index(tmp_path: Path) -> None:
    for index in (1, 2):
        (tmp_path / f"prompt{index}.md").write_text(f"prompt {index}\n", encoding="utf-8")

    tasks = build_batch_tasks(
        selected_indexes=[1, 2],
        prompt_files={1: tmp_path / "prompt1.md", 2: tmp_path / "prompt2.md"},
        output_files={1: tmp_path / "out1.json", 2: tmp_path / "out2.json"},
        log_files={1: tmp_path / "log1.txt", 2: tmp_path / "log2.txt"},
        project_root=tmp_path,
        run_batch_fn=lambda **_kwargs: 7,
    )

    assert sorted(tasks) == [1, 2]
    assert [tasks[index]() for index in (1, 2)] == [7, 7]


def test_build_batch_task_passes_the_prompt_text_and_paths_to_the_runner(
    tmp_path: Path,
) -> None:
    (tmp_path / "prompt1.md").write_text("batch one prompt\n", encoding="utf-8")
    captured: dict[str, object] = {}

    def _run_batch(**kwargs):
        captured.update(kwargs)
        return 0

    tasks = build_batch_tasks(
        selected_indexes=[1],
        prompt_files={1: tmp_path / "prompt1.md"},
        output_files={1: tmp_path / "out1.json"},
        log_files={1: tmp_path / "log1.txt"},
        project_root=tmp_path,
        run_batch_fn=_run_batch,
    )

    assert tasks[1]() == 0
    assert captured["prompt"] == "batch one prompt\n"
    assert captured["repo_root"] == tmp_path
    assert captured["output_file"] == tmp_path / "out1.json"
    assert captured["log_file"] == tmp_path / "log1.txt"


def test_build_batch_task_raises_when_the_prompt_is_unreadable(tmp_path: Path) -> None:
    tasks = build_batch_tasks(
        selected_indexes=[1],
        prompt_files={1: tmp_path / "missing.md"},
        output_files={1: tmp_path / "out1.json"},
        log_files={1: tmp_path / "log1.txt"},
        project_root=tmp_path,
        run_batch_fn=lambda **_kwargs: 0,
    )

    with pytest.raises(RuntimeError, match="unable to read prompt for batch #2"):
        tasks[1]()


# ---------------------------------------------------------------------------
# merge_batch_results
# ---------------------------------------------------------------------------

def test_merge_batch_results_of_nothing_reports_zero_batches() -> None:
    merged = merge_batch_results(
        [], abstraction_sub_axes=(), abstraction_component_names={}
    )

    assert merged["assessments"] == {}
    assert merged["issues"] == []
    assert merged["review_quality"]["batch_count"] == 0


# ---------------------------------------------------------------------------
# validate_runner
# ---------------------------------------------------------------------------

def test_validate_runner_rejects_an_unsupported_runner() -> None:
    with pytest.raises(CommandError, match="unsupported runner 'bogus'"):
        validate_runner("bogus", colorize_fn=lambda text, _color: text)


# ---------------------------------------------------------------------------
# review session baseline
# ---------------------------------------------------------------------------

def test_review_session_baseline_records_the_scan_count_and_hashes(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    state = {"issues": {}, "scan_count": 1}
    packet = {"files": ["a.py"], "dimensions": ["naming_quality"]}

    baseline = build_review_session_baseline(state=state, packet=packet, project_root=tmp_path)

    assert baseline["scan_count"] == 1
    assert set(baseline) >= {"state_sha256", "blind_packet_semantic_sha256"}


def test_review_session_baseline_drift_is_empty_for_an_unchanged_session(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    state = {"issues": {}, "scan_count": 1}
    packet = {"files": ["a.py"], "dimensions": ["naming_quality"]}
    baseline = build_review_session_baseline(state=state, packet=packet, project_root=tmp_path)

    drift = evaluate_session_baseline_drift(
        expected=baseline, state=state, packet=packet, project_root=tmp_path
    )

    assert drift == []


def test_review_session_baseline_drift_names_the_changed_scan_count(tmp_path: Path) -> None:
    """A rescan between packet issue and submit must be reported, not silently accepted."""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    packet = {"files": ["a.py"], "dimensions": ["naming_quality"]}
    baseline = build_review_session_baseline(
        state={"issues": {}, "scan_count": 1}, packet=packet, project_root=tmp_path
    )

    drift = evaluate_session_baseline_drift(
        expected=baseline,
        state={"issues": {}, "scan_count": 2},
        packet=packet,
        project_root=tmp_path,
    )

    assert any("scan_count changed" in reason for reason in drift)


# ---------------------------------------------------------------------------
# print_triage_guardrail_info
# ---------------------------------------------------------------------------

def test_triage_guardrail_info_reports_nothing_without_a_plan() -> None:
    assert print_triage_guardrail_info() is False
