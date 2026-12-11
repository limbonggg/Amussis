"""A missing tree-sitter pack must record reduced coverage, not read as clean.

When the extras are absent the tree-sitter phases are never registered, so no
phase runs to record the loss -- the grammar-unavailable path only fires under
an installed pack. The scanner printed ``Not available: ...`` while the
persisted ``scan_coverage`` stayed ``full``/1.0 with zero reduced detectors
(measured firsthand on a rust fixture): detectors that never ran, scored as
evidence of clean code. These pins cover the recording twin of the capability
report: synthesized at scan seeding from the same declared surface, keyed by
the registered detector ids the phase factories use, with a reason distinct
from ``grammar_unavailable`` and remediation naming the extras to install.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from amussis.app.commands.scan.coverage import (
    persist_scan_coverage,
    seed_runtime_coverage_warnings,
)
from amussis.base.optional_deps import TREESITTER_EXTRAS_HINT
from amussis.engine._state.schema import empty_state
from amussis.languages._framework.base import phase_registry
from amussis.languages._framework.generic_support.capabilities import (
    TREESITTER_EXTRAS_FALLBACK_REASON,
    TREESITTER_EXTRAS_UNAVAILABLE_REASON,
    treesitter_extras_coverage_records,
)
from amussis.languages._framework.registry.discovery import load_all
from amussis.languages._framework.registry.resolution import get_lang
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages._framework.treesitter import is_available

load_all()

requires_no_extras = pytest.mark.skipif(
    is_available(), reason="tree-sitter-language-pack is installed, nothing degrades"
)


@pytest.fixture
def extras_absent(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(phase_registry, "_TREESITTER_EXTRAS", (False, None))


def _fake_cfg(name: str, labels: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        phases=[SimpleNamespace(label=label) for label in labels],
        integration_depth="full",
    )


def test_absent_extras_record_every_declared_loss(extras_absent) -> None:
    records = treesitter_extras_coverage_records(_fake_cfg("rust", []))
    by_detector = {record.detector: record for record in records}

    assert set(by_detector) == {"smells", "responsibility_cohesion", "signature"}
    for detector in ("smells", "responsibility_cohesion"):
        record = by_detector[detector]
        assert record.status == "reduced"
        assert record.confidence == 0.0
        assert record.reason == TREESITTER_EXTRAS_UNAVAILABLE_REASON
        assert TREESITTER_EXTRAS_HINT in record.remediation
    fallback = by_detector["signature"]
    assert fallback.status == "reduced"
    assert fallback.confidence == 0.5
    assert fallback.reason == TREESITTER_EXTRAS_FALLBACK_REASON
    assert TREESITTER_EXTRAS_HINT in fallback.remediation


def test_present_phase_suppresses_only_its_own_record(extras_absent) -> None:
    records = treesitter_extras_coverage_records(_fake_cfg("rust", ["AST smells"]))
    assert {record.detector for record in records} == {
        "responsibility_cohesion",
        "signature",
    }


def test_installed_extras_record_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phase_registry, "_TREESITTER_EXTRAS", (True, None))
    assert treesitter_extras_coverage_records(_fake_cfg("rust", [])) == []


def test_broken_install_remediation_says_reinstall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        phase_registry,
        "_TREESITTER_EXTRAS",
        (False, "OSError: libtree-sitter.so missing"),
    )
    records = treesitter_extras_coverage_records(_fake_cfg("rust", []))
    assert records
    for record in records:
        assert "Reinstall" in record.remediation
        assert "libtree-sitter.so missing" in record.remediation


@requires_no_extras
@pytest.mark.parametrize(
    ("lang_name", "expected"),
    [
        ("rust", {"smells", "responsibility_cohesion", "signature"}),
        ("typescript", {"responsibility_cohesion"}),
        ("javascript", {"smells", "responsibility_cohesion", "unused", "structural"}),
        ("python", set()),
    ],
)
def test_seeded_scan_coverage_is_reduced_when_extras_absent(
    lang_name: str, expected: set[str]
) -> None:
    """End to end through the scan seeder and the persisted projection."""
    lang = make_lang_run(get_lang(lang_name))
    seed_runtime_coverage_warnings(lang)

    state = empty_state()
    persist_scan_coverage(state, lang)
    coverage = state["scan_coverage"][lang_name]

    # This pin covers the tree-sitter degradation surface only. Orthogonal
    # optional deps (e.g. bandit for python security) record their own reduced
    # entries in extras-less environments -- correct behavior, not this pin's
    # subject -- so the comparison filters to treesitter reasons rather than
    # assuming anything about the host extras matrix.
    ts_reduced = {
        detector
        for detector, payload in coverage["detectors"].items()
        if payload["status"] == "reduced"
        and payload["reason"].startswith("treesitter_extras_")
    }
    assert ts_reduced == expected
    if expected:
        assert coverage["status"] == "reduced"
        assert coverage["confidence"] < 1.0
        assert coverage["warnings"]
        for detector in ts_reduced:
            payload = coverage["detectors"][detector]
            assert TREESITTER_EXTRAS_HINT in payload["remediation"]
