"""Detector catalog model types and ordering constants."""

from __future__ import annotations

from dataclasses import dataclass

DISPLAY_ORDER = [
    "logs",
    "unused",
    "exports",
    "deprecated",
    "structural",
    "props",
    "single_use",
    "coupling",
    "cycles",
    "orphaned",
    "uncalled_functions",
    "unused_enums",
    "facade",
    "patterns",
    "naming",
    "smells",
    "react",
    "nextjs",
    "next_lint",
    "dupes",
    "stale_exclude",
    "dict_keys",
    "flat_dirs",
    "satd",
    "signature",
    "clippy_warning",
    "clippy_pedantic",
    "cargo_error",
    "cppcheck_issue",
    "rustdoc_warning",
    "rust_import_hygiene",
    "rust_feature_hygiene",
    "rust_doctest",
    "rust_api_convention",
    "rust_error_boundary",
    "rust_future_proofing",
    "rust_thread_safety",
    "rust_async_locking",
    "rust_drop_safety",
    "rust_unsafe_api",
    "global_mutable_config",
    "private_imports",
    "layer_violation",
    "test_coverage",
    "security",
    "concerns",
    "review",
    "subjective_review",
]


@dataclass(frozen=True)
class DetectorMeta:
    name: str
    display: str
    dimension: str
    action_type: str
    guidance: str
    fixers: tuple[str, ...] = ()
    tool: str = ""
    structural: bool = False
    needs_judgment: bool = False
    auto_queue: bool = False
    standalone_threshold: str | None = None
    tier: int = 2
    marks_dims_stale: bool = False
    subjective_dimensions: tuple[str, ...] = ()
    fixer_detail_matches: tuple[tuple[str, str, str], ...] = ()
    # Scoring-shape facts the policy table (L4) derives from this meta via
    # the registration callback, so registrants (L2) never import it.
    file_based: bool = False
    use_loc_weight: bool = False


__all__ = ["DISPLAY_ORDER", "DetectorMeta"]
