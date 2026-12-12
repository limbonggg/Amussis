"""Detector policy sets used by zone classification."""

from __future__ import annotations

SKIP_ALL_DETECTORS = frozenset(
    {
        "unused",
        "logs",
        "exports",
        "deprecated",
        "structural",
        "boilerplate_duplication",
        "props",
        "smells",
        "react",
        "dupes",
        "single_use",
        "orphaned",
        "coupling",
        "facade",
        "naming",
        "patterns",
        "cycles",
        "flat_dirs",
        "satd",
        "dict_keys",
        "test_coverage",
        "security",
    }
)

TEST_SKIP_DETECTORS = {
    "boilerplate_duplication",
    "dupes",
    "single_use",
    "orphaned",
    "coupling",
    "facade",
    "dict_keys",
    "test_coverage",
    "security",
    "private_imports",
}

CONFIG_SKIP_DETECTORS = {
    "boilerplate_duplication",
    "smells",
    "structural",
    "dupes",
    "naming",
    "single_use",
    "orphaned",
    "coupling",
    "facade",
    "dict_keys",
    "test_coverage",
    "security",
}

SCRIPT_SKIP_DETECTORS = {"coupling", "single_use", "orphaned", "facade"}
