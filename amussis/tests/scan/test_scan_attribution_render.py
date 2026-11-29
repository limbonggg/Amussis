"""Pins for the post-scan score-attribution render.

The scan summary must explain *why* the objective score moved, in words, and
it must never dress a scope departure up as progress. Two levels of pin:

- merge-level: real ``merge_scan`` engine output rendered through the real
  ``show_score_delta``, asserting exact stdout lines.
- CLI-level: real ``main()`` invocations scanning real files twice, proving
  the wiring from command line to terminal.

Every assertion reads stdout content, never internal calls.
"""

from __future__ import annotations

import sys
from pathlib import Path

import amussis.app.commands.scan.reporting.summary as summary_mod
import amussis.engine._state.merge as merge_mod
from amussis.engine._state.filtering import make_issue
from amussis.state import MergeScanOptions, empty_state

SCAN_ONE_POTENTIALS = {"unused": 20, "cycles": 20, "dupes": 10}
SCAN_TWO_POTENTIALS = {"unused": 20, "cycles": 12, "dupes": 10}

ATTEST = (
    "I understand this is not the intended workflow and I am intentionally "
    "skipping queue completion"
)


def _issue(detector: str, file: str, name: str) -> dict:
    return make_issue(
        detector,
        file,
        name,
        tier=3,
        confidence="medium",
        summary="synthetic finding",
    )


def _scan_one() -> list[dict]:
    return (
        [_issue("unused", "a.py", f"n{index}") for index in range(2)]
        + [_issue("unused", "b.py", f"n{index}") for index in range(2)]
        + [_issue("cycles", "billing/x.py", f"n{index}") for index in range(3)]
    )


def _scan_two() -> list[dict]:
    # a.py's two findings were edited away, one new finding appeared in dup.py,
    # and billing/ left the scan scope.
    return [_issue("unused", "b.py", f"n{index}") for index in range(2)] + [
        _issue("dupes", "dup.py", "n0")
    ]


def _merge(state: dict, issues: list[dict], **overrides) -> dict:
    options = {
        "lang": "python",
        "potentials": dict(SCAN_ONE_POTENTIALS),
    }
    options.update(overrides)
    return merge_mod.merge_scan(state, issues, MergeScanOptions(**options))


def _two_scan_fixture() -> dict:
    state = empty_state()
    _merge(state, _scan_one())
    _merge(
        state,
        _scan_two(),
        potentials=dict(SCAN_TWO_POTENTIALS),
        exclude=("billing/",),
        attested_excludes=("billing/",),
    )
    return state


def _exclusion_only_fixture() -> dict:
    state = empty_state()
    _merge(state, _scan_one())
    # Scan two reports exactly the same findings minus the excluded tree: the
    # only change is that billing/ left the scan scope.
    still_scanned = [
        issue for issue in _scan_one() if not issue["file"].startswith("billing/")
    ]
    _merge(
        state,
        still_scanned,
        potentials=dict(SCAN_TWO_POTENTIALS),
        exclude=("billing/",),
        attested_excludes=("billing/",),
    )
    return state


def _no_change_fixture() -> dict:
    state = empty_state()
    _merge(state, _scan_one())
    _merge(state, _scan_one())
    return state

def _first_scan_fixture() -> dict:
    state = empty_state()
    _merge(state, _scan_one())
    return state


def _render(state: dict, capsys) -> str:
    """Run the real score-summary render and return its stdout."""
    previous = (
        state["scan_history"][-2]
        if len(state.get("scan_history", [])) >= 2
        else {}
    )
    summary_mod.show_score_delta(
        state,
        previous.get("overall_score"),
        previous.get("objective_score"),
        previous.get("strict_score"),
        previous.get("verified_strict_score"),
    )
    return capsys.readouterr().out


def _attribution_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("    ")]


# ---------------------------------------------------------------------------
# Merge-level pins: exact movements in words
# ---------------------------------------------------------------------------


def test_two_scan_fixture_renders_exactly_the_three_movements(capsys):
    out = _render(_two_scan_fixture(), capsys)

    assert "  Why objective moved:" in out
    # Two findings edited away: the score rises, and the unattested vanishing
    # is named honestly — never called a fix.
    assert (
        "    unused +3 — 2 fewer failing finding(s) (2 vanished without verification)"
        in out
    )
    # One finding appeared: the score falls.
    assert "    dupes -1 — 1 more failing finding(s)" in out
    # The excluded directory raised the score through scope departure, and the
    # line says so — it is not progress.
    assert (
        "    cycles +4 — 3 finding(s) left scan scope (excluded); denominator 20 -> 12"
        in out
    )
    # Scope is the largest share of the rise (4 of 7 points): the distinct
    # scope-shrink line fires.
    assert (
        "⚠ the score rose mostly because scan scope shrank, "
        "not because findings were fixed" in out
    )


def test_two_scan_fixture_order_is_net_movement_then_movers(capsys):
    out = _render(_two_scan_fixture(), capsys)
    header_at = out.index("Why objective moved")
    cycles_at = out.index("cycles +4")
    unused_at = out.index("unused +3")
    dupes_at = out.index("dupes -1")
    # Movers are ranked by absolute effect: cycles (4), unused (3), dupes (1).
    assert header_at < cycles_at < unused_at < dupes_at


def test_unverified_vanishings_are_never_called_fixed(capsys):
    out = _render(_two_scan_fixture(), capsys)
    for line in out.splitlines():
        if "fixed" in line:
            # The only legal use of the word is the scope line's negation.
            assert "not because findings were fixed" in line


def test_exclusion_only_fixture_renders_scope_shrink_not_progress(capsys):
    out = _render(_exclusion_only_fixture(), capsys)

    assert "  Why objective moved:" in out
    assert "left scan scope" in out
    # Every upward point is scope: the strong form of the line fires.
    assert (
        "⚠ the score rose because scan scope shrank, "
        "not because findings were fixed" in out
    )
    assert "mostly" not in out
    # Nothing outside the caution's own negation reads as work done: no mover
    # line carries "fixed", "resolved", or progress vocabulary.
    for line in _attribution_lines(out):
        if "not because findings were fixed" in line:
            continue
        assert "fixed" not in line
        assert "resolved" not in line


def test_no_change_fixture_renders_no_attribution_block(capsys):
    out = _render(_no_change_fixture(), capsys)

    assert "Why objective moved" not in out
    assert "scan scope shrank" not in out


def test_first_scan_renders_no_attribution_block(capsys):
    out = _render(_first_scan_fixture(), capsys)

    assert "Why objective moved" not in out


def test_score_line_itself_is_unchanged(capsys):
    """The quartet keeps its exact shape; the block is additive."""
    state = _two_scan_fixture()
    out = _render(state, capsys)
    expected = (
        f"  Scores: overall {state['overall_score']:.1f}/100"
    )
    # The quartet still leads with overall and still carries the objective delta.
    assert expected in out
    assert "objective 95.0/100 (+4.8)" in out


def test_malformed_attribution_payload_never_crashes(capsys):
    state = _no_change_fixture()
    entry = state["scan_history"][-1]
    entry["score_attribution"] = {
        "net_delta": "not-a-number",
        "top_movers": [{"detector": None, "effect": "x"}, "junk", 3],
    }
    out = _render(state, capsys)
    assert "Why objective moved" not in out

    entry["score_attribution"] = {
        "net_delta": 1.2,
        "top_movers": [{"detector": "cycles", "effect": "junk"}],
    }
    out = _render(state, capsys)
    # Net moved but no valid mover: the fallback line renders, nothing crashes.
    assert "Why objective moved" in out


# ---------------------------------------------------------------------------
# CLI-level pins: real scans of real files through the real entrypoint
# ---------------------------------------------------------------------------

_CYCLE_A = "import cb\n\n\ndef alpha():\n    return cb.beta()\n"
_CYCLE_B = "import ca\n\n\ndef beta():\n    return ca.alpha()\n"
_NEUTRAL = "def used():\n    return 1\n\n\nprint(used())\n"


def _write_cycle_project(root: Path) -> Path:
    project = root / "proj"
    (project / "billing").mkdir(parents=True)
    (project / "billing" / "ca.py").write_text(_CYCLE_A)
    (project / "billing" / "cb.py").write_text(_CYCLE_B)
    (project / "core.py").write_text(_NEUTRAL)
    return project


def _run_scan(monkeypatch, argv: list[str]) -> None:
    from amussis.cli import main

    monkeypatch.setattr(sys, "argv", argv)
    main()


def test_cli_exclusion_scan_renders_scope_shrink_line(monkeypatch, capsys, tmp_path):
    """Scan a project, then rescan with a tree excluded: the summary must say
    the score rose because scope shrank — not because anything was fixed."""
    monkeypatch.chdir(tmp_path)
    project = _write_cycle_project(tmp_path)
    capsys.readouterr()

    base_argv = [
        "amussis",
        "--lang",
        "python",
        "scan",
        "--path",
        str(project),
        "--state",
        "scanstate.json",
        "--no-badge",
    ]
    _run_scan(monkeypatch, base_argv)
    first = capsys.readouterr().out
    assert "Why objective moved" not in first

    rescan_argv = [
        "amussis",
        "--lang",
        "python",
        "--exclude",
        "billing",
        "scan",
        "--path",
        str(project),
        "--state",
        "scanstate.json",
        "--no-badge",
        "--force-rescan",
        "--attest",
        ATTEST,
    ]
    _run_scan(monkeypatch, rescan_argv)
    out = capsys.readouterr().out

    assert "Why objective moved" in out
    assert "scan scope shrank" in out
    assert "not because findings were fixed" in out
    assert "left scan scope" in out
    # The mover is the excluded cycle — the only movement — so the strong
    # form of the scope line fires.
    assert "⚠ the score rose because scan scope shrank" in out
    for line in out.splitlines():
        if "fixed" in line:
            assert "not because findings were fixed" in line


def test_cli_no_change_scan_renders_no_attribution_block(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.chdir(tmp_path)
    project = _write_cycle_project(tmp_path)
    capsys.readouterr()

    base_argv = [
        "amussis",
        "--lang",
        "python",
        "scan",
        "--path",
        str(project),
        "--state",
        "scanstate.json",
        "--no-badge",
    ]
    _run_scan(monkeypatch, base_argv)
    capsys.readouterr()

    rescan_argv = base_argv + ["--force-rescan", "--attest", ATTEST]
    _run_scan(monkeypatch, rescan_argv)
    out = capsys.readouterr().out

    assert "Why objective moved" not in out
    assert "scan scope shrank" not in out
