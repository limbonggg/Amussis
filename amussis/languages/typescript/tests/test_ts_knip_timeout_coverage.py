"""A knip timeout must not read as a clean exports measurement.

``_run_knip`` catches ``TimeoutExpired`` and returns an empty entry list
(``knip_adapter.py``), so the public ``record_phase_failure`` recorder
(``amussis.languages.framework``) never fires: the scan completes, exits 0, and
reports zero dead exports for a tree it never read. Measured on a fixture whose
knip never exits, before this fix, a *default* scan produced Code quality 99.4 with
``state["scan_coverage"]`` claiming ``{"status": "full", "warnings": []}`` —
false assurance the coverage channel is built to prevent.

The sibling file ``test_ts_exports_phase_slow.py`` pins the other half of the
same contract: the phase must be skippable by ``--skip-slow``/``--profile ci``.

Mechanism: ``detect_dead_exports`` returns a ``DeadExportsResult`` tuple
subclass carrying the ``KnipRunStatus``; ``phase_exports`` records it as
reduced detector coverage via the existing coverage channel
(``persist_scan_coverage`` → ``state["scan_coverage"]`` → post-scan integrity
report). A plain 2-tuple (as older tests patch in) has no ``.status`` and
records nothing, so the patch shape existing tests use keeps passing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.languages.framework import make_lang_run
from amussis.languages.typescript import TypeScriptConfig
from amussis.languages.typescript.detectors.exports import DeadExportsResult
from amussis.languages.typescript.detectors.knip_adapter import KnipRunStatus

def _timeout_status() -> KnipRunStatus:
    return KnipRunStatus("timeout", "knip timed out after 120s")

@pytest.mark.parametrize(
    "state",
    ["missing_tool", "missing_npx", "timeout", "error", "empty_output", "parse_error"],
)
def test_every_non_running_knip_state_reports_reduced_exports_coverage(state):
    """Six states mean the tree was never read; each must surface as reduced coverage.

    ``detector`` must be the registered id ``"exports"``, not the phase label,
    or ``apply_scan_coverage_to_dimension_scores`` cannot reach Code quality.
    (When exports contributes 0 findings the *dimension row* stays unannotated
    and the reduction surfaces at scan level via ``score_confidence`` — that is
    the designed channel, pinned by the persisted-coverage test below.)
    """
    coverage = KnipRunStatus(state, "detail text").coverage()
    assert coverage is not None, state
    assert coverage.detector == "exports"
    assert coverage.status == "reduced"
    assert coverage.reason  # the integrity report groups on this
    assert coverage.tool == "knip"
    assert coverage.impact  # states the consequence, not just the fact

@pytest.mark.parametrize("state", ["ok", "scan_path_missing"])
def test_states_that_are_not_coverage_gaps_return_none(state):
    """A clean run and a missing scan path must not be reported as reduced coverage.

    ``ok`` with zero entries is a measured clean tree. ``scan_path_missing`` is
    not a knip failure — there was no tree to read — so it is the same carve-out
    ``ImportLinterRunStatus.coverage()`` gives ``no_config``.
    """
    assert KnipRunStatus(state, "detail").coverage() is None

def test_dead_exports_result_survives_the_two_tuple_contract():
    """Carrying the status must not break the unpack every caller already uses.

    This is why the return is a tuple subclass rather than a dataclass or a
    third positional: a patched plain 2-tuple has no ``.status`` and reads as
    "no coverage to record", so existing tests keep passing untouched.
    """
    entries = [{"file": "src/a.ts", "name": "dead", "line": 3, "kind": "function"}]
    result = DeadExportsResult(entries, 4, _timeout_status())
    got_entries, got_total = result
    assert got_entries == entries
    assert got_total == 4
    assert result == (entries, 4)  # equality by value, so `== ([...], 4)` holds
    assert result.status.state == "timeout"
    assert getattr((entries, 4), "status", None) is None

def test_phase_exports_records_a_timeout_as_reduced_coverage(monkeypatch):
    """The phase must publish the gap, not just swallow the empty entry list."""
    from amussis.languages.typescript import phases_basic

    def fake_detect(_path):
        return DeadExportsResult([], 0, _timeout_status())

    monkeypatch.setattr(phases_basic.exports_detector_mod, "detect_dead_exports", fake_detect)
    lang = make_lang_run(TypeScriptConfig())
    issues, potentials = phases_basic.phase_exports(Path("."), lang)

    assert issues == []
    assert potentials == {"exports": 0}
    recorded = lang.detector_coverage.get("exports")
    assert isinstance(recorded, dict), lang.detector_coverage
    assert recorded["status"] == "reduced"
    assert recorded["reason"] == "timeout"
    assert any(
        w.get("detector") == "exports" and w.get("reason") == "timeout"
        for w in lang.coverage_warnings
    ), lang.coverage_warnings

def test_phase_exports_records_nothing_for_a_clean_run(monkeypatch):
    """Zero entries from a run that succeeded is full coverage, not a gap."""
    from amussis.languages.typescript import phases_basic

    def fake_detect(_path):
        return DeadExportsResult([], 0, KnipRunStatus("ok"))

    monkeypatch.setattr(phases_basic.exports_detector_mod, "detect_dead_exports", fake_detect)
    lang = make_lang_run(TypeScriptConfig())
    phases_basic.phase_exports(Path("."), lang)

    assert "exports" not in lang.detector_coverage
    assert lang.coverage_warnings == []

def test_phase_exports_records_nothing_when_a_test_patches_a_plain_tuple(monkeypatch):
    """The compatibility path is itself a contract, so it is pinned here.

    Existing tests substitute ``lambda _path: ([...], 4)`` for the detector.
    That return has no status, so the phase must not invent a coverage gap from
    it — otherwise those tests would start failing on a phantom reduction.
    """
    from amussis.languages.typescript import phases_basic

    monkeypatch.setattr(
        phases_basic.exports_detector_mod,
        "detect_dead_exports",
        lambda _path: ([{"file": "src/a.ts", "name": "dead", "line": 3, "kind": "function"}], 4),
    )
    lang = make_lang_run(TypeScriptConfig())
    issues, potentials = phases_basic.phase_exports(Path("."), lang)

    assert len(issues) == 1
    assert potentials == {"exports": 4}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

def test_phase_exports_dedupes_identical_coverage_warnings(monkeypatch):
    """Two scans of the same gap in one run must not stack duplicate warnings."""
    from amussis.languages.typescript import phases_basic

    def fake_detect(_path):
        return DeadExportsResult([], 0, _timeout_status())

    monkeypatch.setattr(phases_basic.exports_detector_mod, "detect_dead_exports", fake_detect)
    lang = make_lang_run(TypeScriptConfig())
    phases_basic.phase_exports(Path("."), lang)
    phases_basic.phase_exports(Path("."), lang)

    matching = [
        w for w in lang.coverage_warnings
        if w.get("detector") == "exports" and w.get("reason") == "timeout"
    ]
    assert len(matching) == 1, lang.coverage_warnings

def test_timeout_gap_reaches_persisted_scan_coverage(monkeypatch):
    """The record must land in the channel the scan persists and scores from.

    ``lang.detector_coverage`` is an intermediate; the reader's surfaces are
    ``state["scan_coverage"][lang.name]`` and ``state["score_confidence"]``,
    populated by ``persist_scan_coverage`` during the scan workflow. This pins
    that the exports record actually reaches that surface — mirrored on the
    import-linter precedent (``test_missing_tool_gap_reaches_persisted_scan_coverage``).
    """
    from amussis.app.commands.scan.coverage import persist_scan_coverage
    from amussis.languages.typescript import phases_basic

    def fake_detect(_path):
        return DeadExportsResult([], 0, _timeout_status())

    monkeypatch.setattr(phases_basic.exports_detector_mod, "detect_dead_exports", fake_detect)
    lang = make_lang_run(TypeScriptConfig())
    phases_basic.phase_exports(Path("."), lang)

    state: dict = {}
    persist_scan_coverage(state, lang)

    entry = state["scan_coverage"]["typescript"]
    assert entry["status"] == "reduced"
    assert entry["detectors"]["exports"]["reason"] == "timeout"
    assert entry["detectors"]["exports"]["tool"] == "knip"
    assert entry["warnings"][0]["detector"] == "exports"
    assert entry["warnings"][0]["status"] == "reduced"
