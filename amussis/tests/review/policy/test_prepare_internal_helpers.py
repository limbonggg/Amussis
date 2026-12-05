"""Direct tests for holistic prepare helper internals."""

from __future__ import annotations

from amussis.intelligence.review._prepare.helpers import (
    HOLISTIC_WORKFLOW,
    append_full_sweep_batch,
)

def test_holistic_workflow_has_expected_steps():
    assert len(HOLISTIC_WORKFLOW) >= 5
    assert any("review --import" in step for step in HOLISTIC_WORKFLOW)
    assert any("explore the codebase freely" in step for step in HOLISTIC_WORKFLOW)
    assert not any("read the listed files" in step for step in HOLISTIC_WORKFLOW)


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
