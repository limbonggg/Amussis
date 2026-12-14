"""State/scoring facade-rule pins for the facade ratchet.

Separated from ``test_arch_boundaries.py`` because these pins guard the
``state`` and ``scoring`` rules of ``facade_lint.py``: the rule shape (private
package, public facades, no exemptions) and a self-probe that the rules still
bite.  The bypass *counts* live in ``facade_baseline.json`` and are pinned by
``MAX_BASELINE_PAIRS`` in ``test_arch_boundaries.py``; this module owns the
rule-contract half.

Runs in the required check through ``pyproject.toml`` ``testpaths``.
"""

from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import facade_lint  # noqa: E402


def test_state_scoring_rule_contract_is_pinned() -> None:
    """The state/scoring facade split is policy, not a config tweak.

    ``_state`` and ``_scoring`` are private by name; their public entry points
    are the root ``state*.py`` compatibility facades plus, for engine-internal
    consumers, the engine-local ``amussis.engine.state_api`` door — added so
    L4 modules stop paying the root-edge budget for intra-engine access.
    ``amussis.engine.potential_api`` is the corresponding narrow scoring-write
    port, without a path back through state merge modules.
    Pinning the rule shape keeps a future edit from silently dropping a facade
    or sanctioning a private target as exempt.
    """
    by_name = {str(rule["name"]): rule for rule in facade_lint.RULES}

    assert by_name["state"]["private"] == "amussis.engine._state"
    assert set(by_name["state"]["facades"]) == {
        "amussis.state",
        "amussis.state_ops",
        "amussis.state_io",
        "amussis.state_scoring",
        "amussis.state_score_snapshot",
        "amussis.engine.state_api",
    }
    assert not by_name["state"].get("exempt")

    assert by_name["scoring"]["private"] == "amussis.engine._scoring"
    assert set(by_name["scoring"]["facades"]) == {
        "amussis.state_scoring",
        "amussis.engine.state_api",
        "amussis.engine.potential_api",
    }
    assert not by_name["scoring"].get("exempt")


def test_state_scoring_rules_flag_private_package_imports(tmp_path, monkeypatch) -> None:
    """Self-probe: the new rules must bite an outsider and spare the facades.

    Uses synthetic importers rather than the live tree, so the probe still
    fails if the rule is neutered even after every real bypass is migrated.
    """
    private_probe = tmp_path / "app_private.py"
    private_probe.write_text(
        "from amussis.engine._state.schema import work_items_of\n"
        "from amussis.engine._scoring.results.core import compute_health_breakdown\n",
        encoding="utf-8",
    )
    facade_probe = tmp_path / "app_facade.py"
    facade_probe.write_text(
        "from amussis.state_io import work_items_of\n"
        "from amussis.state_scoring import compute_health_breakdown\n",
        encoding="utf-8",
    )
    facade_importer = tmp_path / "facade_importer.py"
    facade_importer.write_text(
        "from amussis.engine._state.schema import work_items_of\n",
        encoding="utf-8",
    )
    modules = {
        private_probe: "amussis.app.probe",
        facade_probe: "amussis.app.facade_probe",
        facade_importer: "amussis.state_io",
    }
    monkeypatch.setattr(
        facade_lint,
        "iter_source_files",
        lambda root=None: [private_probe, facade_probe, facade_importer],
    )
    monkeypatch.setattr(facade_lint, "module_name", lambda path: modules[path])

    metrics = facade_lint.collect_metrics()
    state_pairs = metrics["state"]["pairs"]
    scoring_pairs = metrics["scoring"]["pairs"]

    assert "amussis.app.probe -> amussis.engine._state.schema" in state_pairs
    assert "amussis.app.probe -> amussis.engine._state.schema.work_items_of" in state_pairs
    assert "amussis.app.probe -> amussis.engine._scoring.results.core" in scoring_pairs
    assert (
        "amussis.app.probe -> amussis.engine._scoring.results.core.compute_health_breakdown"
        in scoring_pairs
    )
    assert metrics["state"]["files"] == {str(private_probe)}
    assert metrics["scoring"]["files"] == {str(private_probe)}
    assert not any(site.startswith("amussis.app.facade_probe") for site in state_pairs)
    assert not any(site.startswith("amussis.app.facade_probe") for site in scoring_pairs)
    assert not any(site.startswith("amussis.state_io ->") for site in state_pairs)
