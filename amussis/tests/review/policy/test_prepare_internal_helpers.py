"""Direct tests for holistic prepare helper internals."""

from __future__ import annotations

from amussis.intelligence.review._prepare.helpers import (
    HOLISTIC_WORKFLOW,
    append_full_sweep_batch,
)

def test_holistic_workflow_has_expected_steps():
    assert len(HOLISTIC_WORKFLOW) >= 5
    assert any("review --import" in step for step in HOLISTIC_WORKFLOW)
    assert any("explore its scope" in step for step in HOLISTIC_WORKFLOW)
    assert any("evaluate EVERY dimension" in step for step in HOLISTIC_WORKFLOW)

    assert not any("read the listed files" in step for step in HOLISTIC_WORKFLOW)


def test_holistic_workflow_post_import_step_teaches_triage_before_execute():
    post_import = HOLISTIC_WORKFLOW[-1]
    assert "AFTER importing" in post_import
    assert "workflow" in post_import
    assert "amussis plan triage" in post_import
    assert "amussis plan triage --stage-prompt strategize" in post_import
    assert "amussis next" in post_import
    assert not any("fix each issue in code" in step for step in HOLISTIC_WORKFLOW)
    assert not any(
        "show review --status open` to see the work queue, then fix" in step
        for step in HOLISTIC_WORKFLOW
    )


def test_append_full_sweep_batch_creates_batch_without_file_list():
    batches: list[dict] = []
    append_full_sweep_batch(
        batches=batches,
        dims=["logic_clarity"],
    )
    assert len(batches) == 1
    assert batches[0]["dimensions"] == ["logic_clarity"]
    assert "files_to_read" not in batches[0]


def test_append_full_sweep_batch_noop_without_dimensions():
    batches: list[dict] = []
    append_full_sweep_batch(
        batches=batches,
        dims=[],
    )
    assert batches == []
