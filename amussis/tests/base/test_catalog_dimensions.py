"""Every detector must name a dimension the scoring and display layers know.

A detector's ``dimension`` decides where its issues appear, which tier they are
grouped under, and what the narrative calls them. The valid set is derived from
the two registries that consume the field, never restated here, so a renamed or
removed dimension fails loudly instead of silently inventing a new one.

``unused_enums`` declared ``"unused"`` -- its own name -- for as long as the
entry existed. It happens to be scoring-excluded, so no score was affected; the
typo survived precisely because nothing measured it.
"""

from __future__ import annotations

import pytest

from amussis.base.registry import DETECTORS
from amussis.engine._scoring.policy.core import DIMENSIONS
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.languages._framework.registry.discovery import load_all


@pytest.fixture(scope="module", autouse=True)
def _registry_loaded():
    # Language plugins re-register detectors and may change their metadata, so
    # check the merged registry, not just the base catalog.
    load_all()


def known_dimensions() -> set[str]:
    return {dim.name for dim in DIMENSIONS} | set(DISPLAY_NAMES.values())


def test_every_detector_names_a_known_dimension():
    known = known_dimensions()
    unknown = {
        name: meta.dimension
        for name, meta in DETECTORS.items()
        if meta.dimension not in known
    }
    assert unknown == {}, (
        "detector(s) name a dimension no scoring/display layer knows: "
        f"{unknown}; known dimensions: {sorted(known)}"
    )


def test_known_dimensions_is_not_empty():
    # Guards the assertion above from passing vacuously if both sources move.
    known = known_dimensions()
    assert {"Code quality", "Security", "File health", "Duplication", "Test health"} <= known
