"""Rust detector package."""

from __future__ import annotations

_LAZY = {
    "build_dep_graph": "amussis.languages.rust.detectors.deps",
    "detect_async_locking": "amussis.languages.rust.detectors.safety",
    "detect_doctest_hygiene": "amussis.languages.rust.detectors.cargo_policy",
    "detect_drop_safety": "amussis.languages.rust.detectors.safety",
    "detect_error_boundaries": "amussis.languages.rust.detectors.api",
    "detect_feature_hygiene": "amussis.languages.rust.detectors.cargo_policy",
    "detect_future_proofing": "amussis.languages.rust.detectors.api",
    "detect_import_hygiene": "amussis.languages.rust.detectors.api",
    "detect_public_api_conventions": "amussis.languages.rust.detectors.api",
    "detect_smells": "amussis.languages.rust.detectors.smells",
    "detect_thread_safety_contracts": "amussis.languages.rust.detectors.api",
    "detect_unsafe_api_usage": "amussis.languages.rust.detectors.safety",
}


def __getattr__(name: str):
    module_name = _LAZY.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


__all__ = [
    "build_dep_graph",
    "detect_async_locking",
    "detect_doctest_hygiene",
    "detect_drop_safety",
    "detect_error_boundaries",
    "detect_feature_hygiene",
    "detect_future_proofing",
    "detect_import_hygiene",
    "detect_public_api_conventions",
    "detect_thread_safety_contracts",
    "detect_unsafe_api_usage",
    "detect_smells",
]
