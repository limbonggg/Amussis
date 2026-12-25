"""``DimensionScore`` must declare every key the scorer actually persists.

A ``TypedDict`` with ``total=False`` accepts any key a caller writes, so the
declaration is the *only* record of the shape — and nothing forces it to match
what the code writes.  It drifted exactly that way: the carry wrote a
``status`` token next to ``carried_forward`` and the schema declared only the
boolean, so the machine-readable half of the disclosure was invisible to anyone
reading the schema, and a later "remove the undeclared key" cleanup would have
had the schema's blessing.

These tests compare the declaration against payloads produced by the real
scoring path rather than against a hand-written expectation, so the two cannot
drift apart again without a failure.
"""

from __future__ import annotations

from typing import get_type_hints

import pytest

from amussis.engine._scoring.state_integration import _update_objective_health
from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.state_types import DimensionScore
from amussis.engine.contracts.state_types_issues import ScoreConfidenceDetector

_PRIOR_FILE_HEALTH = {
    "score": 40.0,
    "strict": 40.0,
    "verified_strict_score": 40.0,
    "checks": 400,
    "failing": 240,
    "tier": 1,
    "detectors": {"structural": {"potential": 400}},
}

def _declared_keys() -> set[str]:
    return set(get_type_hints(DimensionScore))

def _measured_and_carried_payloads() -> dict[str, dict]:
    """Return one payload of each kind, produced by the real scoring path."""
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {"File health": dict(_PRIOR_FILE_HEALTH)}

    _update_objective_health(state, {})

    dims = state["dimension_scores"]
    carried = dims["File health"]
    measured = next(name for name in dims if name != "File health")
    return {"carried": carried, "measured": dims[measured]}

def test_every_persisted_dimension_key_is_declared():
    """No scorer-written key may be absent from the schema.

    ``total=False`` means an undeclared key is not an error at the write site,
    which is precisely why this has to be asserted rather than type-checked.
    """
    declared = _declared_keys()
    for kind, payload in _measured_and_carried_payloads().items():
        undeclared = sorted(set(payload) - declared)
        assert not undeclared, (
            f"{kind} payload writes keys the schema does not declare: {undeclared}. "
            f"Declared keys: {sorted(declared)}"
        )

def test_the_carried_status_token_is_declared_as_a_string():
    """The token is the machine-readable half of the disclosure.

    A renderer that branches on ``status`` needs the schema to name it; without
    this the only documented signal was the boolean, and the token looked like
    an accidental extra key.
    """
    hints = get_type_hints(DimensionScore)

    assert "status" in hints, "DimensionScore does not declare the carried status token"
    assert hints["status"] is str
    assert "carried_forward" in hints
    assert hints["carried_forward"] is bool

def test_the_two_disclosure_signals_are_written_together_or_not_at_all():
    """A carried dimension carries both; a measured one carries neither.

    Declaring the keys is only half the contract — a payload with one signal and
    not the other would leave a reader with no way to tell which to trust.
    """
    payloads = _measured_and_carried_payloads()

    carried = payloads["carried"]
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"

    measured = payloads["measured"]
    assert "carried_forward" not in measured
    assert "status" not in measured

@pytest.mark.parametrize(
    "score_key",
    ["score", "strict", "verified_strict_score", "checks", "tier", "detectors"],
)
def test_the_declaration_still_covers_the_fields_readers_index(score_key):
    """Guard the rest of the shape while touching it.

    ``next``/``status`` subscript several of these directly (``ds["score"]``
    raises ``KeyError`` rather than degrading), so dropping one from the
    declaration would hide the fact that it is load-bearing.
    """
    assert score_key in _declared_keys()


def test_score_confidence_weight_metadata_is_optional_and_declared():
    hints = get_type_hints(ScoreConfidenceDetector)
    metadata = {"weight", "weight_share"}

    assert metadata <= set(hints)
    assert metadata <= ScoreConfidenceDetector.__optional_keys__
    assert not metadata & ScoreConfidenceDetector.__required_keys__
