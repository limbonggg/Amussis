"""Shared minimal dependency wiring for holistic review payload tests."""

from __future__ import annotations

import logging
from typing import Any

from amussis.intelligence.review.prepare_holistic_batches import (
    HolisticBatchAssemblyDependencies,
)


def minimal_batch_assembly_deps(**overrides: Any) -> HolisticBatchAssemblyDependencies:
    """Return no-op batch assembly dependencies for payload-shape tests."""
    kwargs: dict[str, Any] = {
        "build_investigation_batches_fn": lambda *_args, **_kwargs: [],
        "batch_concerns_fn": lambda *_args, **_kwargs: None,
        "filter_batches_to_dimensions_fn": lambda batches, _dims, **_kwargs: batches,
        "append_full_sweep_batch_fn": lambda **_kwargs: None,
        "log_best_effort_failure_fn": lambda *_args, **_kwargs: None,
        "logger": logging.getLogger("test-holistic-deps"),
    }
    kwargs.update(overrides)
    return HolisticBatchAssemblyDependencies(**kwargs)
