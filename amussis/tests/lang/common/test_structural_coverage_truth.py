"""The two ``structural`` coverage records must not speak for each other.

``shared_phases_structural`` records a complexity signal it could not measure;
``generic_support.structural`` records a god-class extraction that did not run.
Both publish the registered detector id ``structural`` -- the File health
scoring key -- so ``_merge_detector_coverage`` concatenates their
summary/impact/reason into one record. Each record used to claim the other's
finding class was "unaffected", so a single scan could publish "god-class
findings are missing" and "god-class findings are unaffected" in the same
explanation. The two sites also deduped ``coverage_warnings`` by different
keys, so one scan could persist two warnings while ``detector_coverage`` held
one record.

The double loss is forced the way the phase meets it in production: a grammar
that cannot be initialised, for both the complexity computes and class
extraction. Nothing here patches the recorders themselves -- the real
``_record_grammar_unavailable`` and ``_extract_ts_classes`` handlers run, and
the phase factory is the shipped one.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.languages._framework.treesitter.analysis.complexity_shared as complexity_shared_mod
import amussis.languages._framework.treesitter.analysis.extractors as ts_extractors
from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.base.exception_sets import GrammarUnavailable
from amussis.engine._scoring.state_coverage import (
    apply_scan_coverage_to_dimension_scores,
)
from amussis.languages._framework.base.shared_phases_structural import (
    _record_grammar_unavailable,
)
from amussis.languages._framework.generic_support.structural import (
    _extract_ts_classes,
    _make_structural_phase,
)
from amussis.languages._framework.treesitter import JS_SPEC

# Spec literals, not values recomputed from the recorders: each record must
# publish its own reason, and the two must differ so a merged record names both
# losses. ``structural`` stays the detector id because it is the registered
# scoring key -- identity here comes from the reason, not the aggregation key.
COMPLEXITY_REASON = "grammar_unavailable_complexity_signals"
GOD_CLASS_REASON = "grammar_unavailable_god_class_extraction"
STRUCTURAL_DETECTOR = "structural"


def _lang(files: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        name="javascript",
        detector_coverage={},
        coverage_warnings=[],
        large_threshold=500,
        complexity_threshold=15,
        complexity_map={},
        zone_map=None,
        file_finder=lambda _path: list(files),
    )


def _long_js(tmp_path: Path) -> list[str]:
    """One file over ``min_loc`` so the complexity computes actually run."""
    lines = ["function f(a, b, c, d, e, g, h, i) {"]
    lines.extend(f"  value{depth} = a + b + c + d + e + g + h + i;" for depth in range(60))
    lines.append("}")
    path = tmp_path / "deep.js"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [str(path)]


def _raise_missing_grammar(_grammar: str) -> None:
    raise RuntimeError("no wheel for javascript")


def _raise_god_class_unavailable(*_args, **_kwargs) -> None:
    raise GrammarUnavailable("javascript", RuntimeError("no wheel for javascript"))


def _force_missing_grammar(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make both structural losses happen for the same scan and grammar."""
    monkeypatch.setattr(
        "amussis.languages._framework.treesitter.is_available", lambda: True
    )
    monkeypatch.setattr(complexity_shared_mod, "_get_parser", _raise_missing_grammar)
    monkeypatch.setattr(
        ts_extractors, "ts_extract_classes", _raise_god_class_unavailable
    )


def _double_loss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Run the shipped phase with both structural losses for the same grammar."""
    _force_missing_grammar(monkeypatch)
    lang = _lang(_long_js(tmp_path))
    _make_structural_phase(JS_SPEC).run(tmp_path, lang)
    return lang


def test_double_loss_keeps_both_records_and_claims_nothing_unaffected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lang = _double_loss(tmp_path, monkeypatch)

    # The detector id is the scoring/aggregation key; distinct identity must not
    # move it, or File health stops matching the record.
    assert set(lang.detector_coverage) == {STRUCTURAL_DETECTOR}
    merged = lang.detector_coverage[STRUCTURAL_DETECTOR]
    assert merged["status"] == "reduced"
    assert merged["confidence"] == 0.0

    impact = merged["impact"].lower()
    assert "unaffected" not in impact, merged["impact"]
    assert "god-class" in impact, merged["impact"]
    assert "complexity" in impact, merged["impact"]

    # Neither record overwrote the other: both identities and both losses are
    # published in the merged record.
    assert COMPLEXITY_REASON in merged["reason"], merged["reason"]
    assert GOD_CLASS_REASON in merged["reason"], merged["reason"]
    assert "complexity signals did not run" in merged["summary"], merged["summary"]
    assert "god-class extraction did not run" in merged["summary"], merged["summary"]


@pytest.mark.parametrize(
    ("loss", "reason", "summary_token", "forbidden"),
    [
        (
            "complexity",
            COMPLEXITY_REASON,
            "complexity signals did not run",
            ("god-class", "large-file", "flat-directory", "unaffected"),
        ),
        (
            "god_class",
            GOD_CLASS_REASON,
            "god-class extraction did not run",
            ("complexity", "large-file", "flat-directory", "unaffected"),
        ),
    ],
    ids=["complexity", "god_class"],
)
def test_a_single_loss_record_names_only_its_own_loss(
    loss: str,
    reason: str,
    summary_token: str,
    forbidden: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each recorder alone: its own loss named, no claim about a sibling class."""
    lang = _lang([])

    if loss == "complexity":
        _record_grammar_unavailable(
            lang, GrammarUnavailable("javascript", RuntimeError("no wheel"))
        )
    else:
        monkeypatch.setattr(
            ts_extractors, "ts_extract_classes", _raise_god_class_unavailable
        )
        assert _extract_ts_classes(Path("."), JS_SPEC, lambda _path: [], lang) == []

    record = lang.detector_coverage[STRUCTURAL_DETECTOR]
    assert record["reason"] == reason
    assert summary_token in record["summary"], record["summary"]

    # A record may state only what IT lost. Naming any other finding class --
    # to call it unaffected, still working, or anything else -- is the defect
    # shape the merged double-loss record exposed.
    impact = record["impact"].lower()
    for token in forbidden:
        assert token not in impact, (token, record["impact"])

    # One identity, one record on each channel.
    assert len(lang.detector_coverage) == 1
    assert len(lang.coverage_warnings) == 1, lang.coverage_warnings
    assert lang.coverage_warnings[0] == record


def test_both_channels_report_the_same_record_count_after_a_double_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lang = _double_loss(tmp_path, monkeypatch)

    reduced = {
        detector: payload
        for detector, payload in lang.detector_coverage.items()
        if str(payload.get("status", "full")) == "reduced"
    }
    assert len(reduced) == 1
    assert len(lang.coverage_warnings) == len(reduced), lang.coverage_warnings

    warning = lang.coverage_warnings[0]
    assert COMPLEXITY_REASON in warning["reason"], warning["reason"]
    assert GOD_CLASS_REASON in warning["reason"], warning["reason"]

    # The persisted block is what two readers consume: ``detectors`` feeds the
    # post-scan report, while the runtime ``coverage_warnings`` list (persisted
    # here under ``warnings``) is the preflight channel. They must agree on both
    # the count and the record.
    state: dict = {}
    persist_scan_coverage(state, lang)
    persisted = state["scan_coverage"]["javascript"]
    assert len(persisted["detectors"]) == 1
    assert len(persisted["warnings"]) == len(persisted["detectors"]) == 1
    assert persisted["detectors"][STRUCTURAL_DETECTOR] == persisted["warnings"][0]
    assert persisted["warnings"][0]["reason"] == warning["reason"]


def test_file_health_annotation_carries_both_losses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scoring reader sees one reduced detector row naming both losses."""
    lang = _double_loss(tmp_path, monkeypatch)
    state: dict = {"lang": "javascript"}
    persist_scan_coverage(state, lang)

    # ``File health`` registers the ``structural`` detector id, so this row is
    # where the two losses become visible to the score explanation. A second
    # detector id would leave only the complexity summary on the row.
    dimensions = {"File health": {"detectors": {STRUCTURAL_DETECTOR: {}}}}
    apply_scan_coverage_to_dimension_scores(state, dimension_scores=dimensions)

    annotated = dimensions["File health"]["detectors"][STRUCTURAL_DETECTOR]
    assert annotated["coverage_status"] == "reduced"
    assert annotated["coverage_confidence"] == 0.0
    summary = annotated["coverage_summary"]
    assert "complexity signals did not run" in summary, summary
    assert "god-class extraction did not run" in summary, summary
    assert state["score_confidence"]["confidence"] == 0.0
    assert [entry["detector"] for entry in state["score_confidence"]["detectors"]] == [
        STRUCTURAL_DETECTOR
    ]
