"""Direct coverage for the frozen ConfigView config facade."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import FrozenInstanceError

import pytest

from amussis.base.config import ConfigView
from amussis.base.config.schema import CONFIG_SCHEMA, default_config


def test_config_view_is_a_mapping_with_schema_defaults() -> None:
    view = ConfigView.from_mapping(None)

    assert isinstance(view, Mapping)
    assert not isinstance(view, dict)
    assert view["review_max_age_days"] == 30
    assert view.get("review_max_age_days") == 30
    assert view.get("missing-key", 7) == 7
    assert "review_max_age_days" in view
    assert set(view) == set(CONFIG_SCHEMA)
    assert len(view) == len(CONFIG_SCHEMA)
    assert view.as_mapping() == default_config()


def test_from_mapping_overlays_known_keys_verbatim_and_drops_unknown() -> None:
    view = ConfigView.from_mapping(
        {
            "review_max_age_days": 7,
            "target_strict_score": "96",
            "unknown": "dropped",
        }
    )

    assert view["review_max_age_days"] == 7
    assert view.get("target_strict_score") == "96"
    assert "unknown" not in view
    assert view.review_max_age_days == 7


def test_from_mapping_deep_copies_provided_values() -> None:
    roots = ["tests/**"]
    view = ConfigView.from_mapping({"test_roots": roots})

    roots.append("other/**")

    assert view["test_roots"] == ["tests/**"]
    assert view.test_roots == ["tests/**"]


def test_as_mapping_returns_an_independent_mapping() -> None:
    view = ConfigView.from_mapping({"review_max_age_days": 7})
    snapshot = view.as_mapping()

    snapshot["review_max_age_days"] = 1

    assert view.review_max_age_days == 7


def test_typed_accessors_fall_back_to_schema_defaults_on_wrong_types() -> None:
    view = ConfigView.from_mapping(
        {
            "review_max_age_days": True,
            "test_roots": [1],
            "languages": [],
        }
    )

    assert view.review_max_age_days == 30
    assert view.test_roots == []
    assert view.languages == {}



def test_int_accessors_coerce_numeric_strings() -> None:
    view = ConfigView.from_mapping(
        {
            "large_files_threshold": "1200",
            "review_max_age_days": " 45 ",
            "props_threshold": "+14",
        }
    )

    assert view.large_files_threshold == 1200
    assert view.props_threshold == 14
    assert view.review_max_age_days == 45


def test_int_accessors_degrade_non_coercible_strings_to_defaults() -> None:
    view = ConfigView.from_mapping(
        {"large_files_threshold": "many", "props_threshold": "1.5"}
    )

    assert view.large_files_threshold == 0
    assert view.props_threshold == 0


@pytest.mark.parametrize("key", list(CONFIG_SCHEMA))
def test_every_schema_key_has_a_typed_accessor(key: str) -> None:
    view = ConfigView.from_mapping(None)

    assert getattr(view, key) == CONFIG_SCHEMA[key].default


def test_config_view_is_frozen() -> None:
    view = ConfigView.from_mapping({})

    with pytest.raises(FrozenInstanceError):
        view._values = {}


def test_egress_copies_do_not_leak_mutations():
    """Mutating a container read from the view must not change the view."""
    view = ConfigView.from_mapping({"exclude": ["build/"]})

    view.exclude.append("mutated/")
    assert view.exclude == ["build/"]

    view["exclude"].append("also-mutated/")
    assert view["exclude"] == ["build/"]

    view.as_mapping()["exclude"].append("mapping-mutated/")
    assert view.as_mapping()["exclude"] == ["build/"]
