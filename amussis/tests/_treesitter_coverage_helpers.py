"""Assertion helpers shared by Tree-sitter coverage tests."""

from __future__ import annotations


def assert_reduced_coverage_record(
    lang: object,
    detector: str,
    *,
    reason: str,
    language: str,
) -> None:
    record = lang.detector_coverage[detector]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == reason
    assert language in record["summary"]
