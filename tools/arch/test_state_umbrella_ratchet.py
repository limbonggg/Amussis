"""Ratchet for the root ``state*.py`` shim surface.

The umbrella freezes at its pinned export set exactly: adding a name
fails, and removing one fails until ``state_umbrella_baseline.json`` is
updated in the same change — the pin always equals the declared surface.
New runtime imports of the frozen umbrella fail too, and a migrated pair
fails until re-pinned — new code uses the canonical doors.
Per-importer-layer root-edge budgets already live in
``test_arch_boundaries.py`` (``MAX_ROOT_EDGES``) and cover all five shims;
this module pins the name-level surface those edges can reach.

Runs in the required check through ``pyproject.toml`` ``testpaths``.
"""

from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import state_umbrella_lint  # noqa: E402


def test_state_umbrella_surface_is_pinned() -> None:
    """The frozen umbrella holds its pinned size and stays beside its ratchet."""
    baseline = state_umbrella_lint.load_baseline()
    surface = baseline.get("surface") or {}
    assert state_umbrella_lint.BASELINE.is_file(), (
        f"{state_umbrella_lint.BASELINE} is missing: --check would compare "
        "against an empty baseline and report every current export as new"
    )
    assert state_umbrella_lint.BASELINE.parent == TOOLS
    assert len(surface.get(state_umbrella_lint.UMBRELLA, [])) == 25, (
        "the pinned umbrella size changed — shrinking it means updating the "
        "baseline in the same change; growing it is not allowed"
    )
    assert set(surface) == set(state_umbrella_lint.SHIM_FILES), (
        f"baseline surface keys drifted from the shim set: {sorted(surface)}"
    )
    assert state_umbrella_lint.main(["--check"]) == 0


def test_state_score_snapshot_has_no_stealth_exception(tmp_path) -> None:
    """The snapshot shim binds its engine helpers privately, not as surface.

    ``scan_metrics_available`` / ``incomplete_only_detector_scopes`` /
    ``only_incomplete_potentials`` are used inside the facade only, bound
    under private names, so no stealth exception is pinned for the module
    and the declared ``__all__`` surface is unchanged.
    """
    import state_umbrella_lint as lint

    assert "amussis.state_score_snapshot" not in lint.STEALTH_EXCEPTIONS
    assert lint.shim_consistency_failures() == []
    baseline = lint.load_baseline()
    surface = (baseline.get("surface") or {}).get("amussis.state_score_snapshot")
    assert lint.collect_surface()["amussis.state_score_snapshot"] == surface

    # The bound name (asname or imported name) is the surface: a public name
    # bound privately is implementation detail, while a private name bound
    # publicly is flagged unless declared in __all__.
    probe = tmp_path / "state_score_snapshot.py"
    probe.write_text(
        "from amussis.engine.contracts.state_reads import (\n"
        "    scan_metrics_available as _scan_metrics_available,\n"
        ")\n"
        "__all__ = ['score_snapshot']\n",
        encoding="utf-8",
    )
    declared, imported = lint.parse_shim(probe)
    assert declared == ["score_snapshot"]
    assert imported == ["_scan_metrics_available"]


def test_state_umbrella_ratchet_flags_growth(tmp_path, monkeypatch) -> None:
    """Self-probe: a new umbrella export or importer must be reported.

    Uses synthetic sources rather than the live tree, so the probe still
    fails if the verdict logic is neutered after every real pair migrates.
    """
    import state_umbrella_lint as lint

    for filename in lint.SHIM_FILES.values():
        (tmp_path / filename).write_text("# probe shim\n", encoding="utf-8")
    probe = tmp_path / "probe.py"
    probe.write_text(
        "from amussis.state import score_snapshot\n"
        "from amussis import state as state_mod\n"
        "value = state_mod.mutate_state\n",
        encoding="utf-8",
    )
    tree = lint._parse_file(probe)
    assert tree is not None
    pairs = lint._umbrella_pairs(tree, "amussis.app.probe", False)
    assert "amussis.app.probe -> amussis.state.score_snapshot" in pairs
    assert "amussis.app.probe -> amussis.state.mutate_state" in pairs
    assert not any(
        "clean_probe" in pair for pair in pairs
    ), "probe collector hallucinated a pair"

    clean = tmp_path / "clean.py"
    clean.write_text(
        "from amussis.state_io import load_state\nvalue = load_state\n",
        encoding="utf-8",
    )
    clean_tree = lint._parse_file(clean)
    assert clean_tree is not None
    assert lint._umbrella_pairs(clean_tree, "amussis.app.clean_probe", False) == set()

    surface = {
        lint.UMBRELLA: ["score_snapshot"],
        "amussis.state_io": ["load_state"],
        "amussis.state_ops": [],
        "amussis.state_scoring": [],
        "amussis.state_score_snapshot": ["score_snapshot"],
    }
    baseline = {"surface": surface, "pairs": []}
    grown_surface = {**surface, lint.UMBRELLA: ["score_snapshot", "brand_new_export"]}
    failures = lint.verdict(grown_surface, set(), baseline, root=tmp_path)
    assert any(
        "gained exports" in failure and "brand_new_export" in failure
        for failure in failures
    ), f"growth verdict silent on a new export: {failures}"

    new_pairs = {"amussis.app.probe -> amussis.state.score_snapshot"}
    failures = lint.verdict(surface, new_pairs, baseline, root=tmp_path)
    assert any("new imports of the frozen umbrella" in f for f in failures), (
        f"growth verdict silent on a new umbrella importer: {failures}"
    )

    shrunk = {
        **surface,
        lint.UMBRELLA: [],
    }
    failures = lint.verdict(shrunk, set(), baseline, root=tmp_path)
    assert any(
        "lost exports without a pin update" in failure
        and "score_snapshot" in failure
        for failure in failures
    ), f"removal without a pin update must fail: {failures}"

    lost_pairs_baseline = {
        "surface": surface,
        "pairs": ["amussis.app.probe -> amussis.state.score_snapshot"],
    }
    failures = lint.verdict(surface, set(), lost_pairs_baseline, root=tmp_path)
    assert any(
        "umbrella pairs vanished without a pin update" in failure
        for failure in failures
    ), f"a migrated pair without a pin update must fail: {failures}"

    assert lint.verdict(surface, set(), baseline, root=tmp_path) == [], (
        "an unchanged surface and pair set must pass"
    )
