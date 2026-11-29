"""Schema-drift findings must not depend on set iteration order.

Both leaks here were invisible to a same-process double call: one process has
one hash seed, so both calls iterate the set identically. The suggestion bug is
asserted on the *answer* (the nearest key), which is stable under any seed once
the choice is ranked, so no subprocess or seed pinning is needed.
"""

from __future__ import annotations

from amussis.languages.python.detectors.dict_keys.schema import (
    _build_schema_drift_issues,
    _closest_consensus_key,
)


def test_closest_consensus_key_picks_the_nearest_not_the_first_qualifying() -> None:
    """``nums`` and ``name`` both qualify for ``nam`` (distance 2 and 1).

    Returning the first qualifying key made the suggestion depend on hash order:
    PYTHONHASHSEED 1/2 answered ``nums``, 3/4 answered ``name``. The nearest key
    is ``name``, and that is the only defensible answer under any seed.
    """
    assert _closest_consensus_key("nam", {"name", "nums", "note"}) == "name"


def test_closest_consensus_key_breaks_distance_ties_by_name() -> None:
    """Equally distant candidates must resolve to one stable winner."""
    assert _closest_consensus_key("cat", {"bat", "car"}) == "bat"


def test_closest_consensus_key_still_accepts_a_singular_plural_pair() -> None:
    """The plural rule admits pairs farther apart than the distance cutoff."""
    assert _closest_consensus_key("entry", {"entries"}) == "entries"


def test_closest_consensus_key_abstains_when_nothing_is_close() -> None:
    assert _closest_consensus_key("totally_unrelated", {"name", "size"}) is None


def _cluster() -> list[dict]:
    """Four similar literals; the last carries two outlier keys on one line.

    Four members, not three: consensus needs ``count >= 0.3 * len(cluster)``, so
    at three members a key appearing once still clears the 0.9 threshold and is
    not an outlier at all.
    """
    clean = {"alpha", "beta", "gamma"}
    return [
        {"file": "a.py", "line": 1, "keys": set(clean)},
        {"file": "b.py", "line": 2, "keys": set(clean)},
        {"file": "c.py", "line": 3, "keys": set(clean)},
        {"file": "d.py", "line": 4, "keys": clean | {"zeta", "eta"}},
    ]


def test_schema_drift_emits_outlier_keys_in_a_stable_order() -> None:
    """Two outliers on the same file:line came out in hash order.

    That churned the persisted ``work_items`` key order between runs even though
    the finding set was identical.
    """
    issues = _build_schema_drift_issues([_cluster()])
    outliers = [issue["key"] for issue in issues if issue["file"] == "d.py"]

    assert outliers == ["eta", "zeta"]
