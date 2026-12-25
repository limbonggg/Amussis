"""Direct coverage tests for base.config.schema helpers."""

from __future__ import annotations

import logging

import amussis.base.config.schema as config_schema


def test_default_config_returns_deep_copied_mutables() -> None:
    cfg_a = config_schema.default_config()
    cfg_b = config_schema.default_config()
    cfg_a["exclude"].append("tmp/")
    cfg_a["ignore_metadata"]["k"] = {"note": "n"}
    cfg_a["languages"]["python"] = {"enabled": True}
    assert cfg_b["exclude"] == []
    assert cfg_b["ignore_metadata"] == {}
    assert cfg_b["languages"] == {}


def test_coerce_target_score_clamps_and_uses_fallback() -> None:
    assert config_schema.coerce_target_score(-5) == 0.0
    assert config_schema.coerce_target_score(120) == 100.0
    assert config_schema.coerce_target_score("99.5") == 99.5
    assert config_schema.coerce_target_score("bad", fallback=97.0) == 97.0
    assert config_schema.coerce_target_score(10 ** 500) == 100.0


def test_target_strict_score_from_config_handles_missing_values() -> None:
    assert config_schema.target_strict_score_from_config(None) == 85.0
    assert config_schema.target_strict_score_from_config({"target_strict_score": "96"}) == 96.0
    assert config_schema.target_strict_score_from_config({"target_strict_score": None}) == 85.0


def test_private_coerce_target_strict_score_reports_validity() -> None:
    assert config_schema._coerce_target_strict_score("42") == (42, True)
    assert config_schema._coerce_target_strict_score("bad") == (0, False)
    assert config_schema._coerce_target_strict_score(150) == (150, False)


def test_typed_fallback_warns_once_per_key_and_value(caplog) -> None:
    config_schema._reset_typed_fallback_warnings_for_tests()
    caplog.set_level(logging.WARNING, logger="amussis.base.config.schema")
    view = config_schema.ConfigView.from_mapping({"review_max_age_days": "many"})

    assert view.review_max_age_days == 30
    assert view.review_max_age_days == 30
    assert view.review_max_age_days == 30
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "review_max_age_days" in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "many" in caplog.text


def test_unknown_config_key_warns_once(caplog) -> None:
    config_schema._reset_typed_fallback_warnings_for_tests()
    caplog.set_level(logging.WARNING, logger="amussis.base.config.schema")

    config_schema.ConfigView.from_mapping({"review_max_age_day": 7})
    config_schema.ConfigView.from_mapping({"review_max_age_day": 8})

    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "review_max_age_day" in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "unknown config key" in caplog.text.lower()


def test_effective_reports_coerced_and_invalid_values(caplog) -> None:
    config_schema._reset_typed_fallback_warnings_for_tests()
    caplog.set_level(logging.WARNING, logger="amussis.base.config.schema")
    view = config_schema.ConfigView.from_mapping(
        {"review_max_age_days": "banana", "commit_pr": "42"}
    )

    assert view.effective("review_max_age_days") == (30, False, False)
    assert view.effective("commit_pr") == (42, True, False)
    assert "banana" in caplog.text


def test_effective_target_strict_score_matches_consumer_coercion() -> None:
    for stored, expected, usable, clamped in [
        (92.5, 92.5, True, False),
        ("90", 90.0, True, False),
        (85.5, 85.5, True, False),
        ("85.5", 85.5, True, False),
        (150, 100.0, False, True),
        (-5, 0.0, False, True),
        (float("inf"), 85.0, False, False),
        ("inf", 100.0, False, True),
        ("banana", 85.0, False, False),
    ]:
        view = config_schema.ConfigView.from_mapping({"target_strict_score": stored})
        effective = view.effective("target_strict_score")
        assert effective == (expected, usable, clamped)
        assert effective[0] == config_schema.coerce_target_score(stored)
        assert view.target_strict_score == effective[0]
        assert isinstance(view.target_strict_score, float)


def test_typed_wrong_type_warns_and_uses_schema_default(caplog) -> None:
    config_schema._reset_typed_fallback_warnings_for_tests()
    caplog.set_level(logging.WARNING, logger="amussis.base.config.schema")
    view = config_schema.ConfigView.from_mapping({"review_max_age_days": True})

    assert view.review_max_age_days == 30
    assert any(
        record.levelno == logging.WARNING and "review_max_age_days" in record.getMessage()
        for record in caplog.records
    )


def test_coerce_target_strict_score_invalid_logs_debug(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="amussis.base.config.schema")

    assert config_schema._coerce_target_strict_score("bad") == (0, False)
    assert "bad" in caplog.text


def test_coerce_target_score_invalid_string_logs_debug(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="amussis.base.config.schema")

    assert config_schema.coerce_target_score("bad", fallback=97.0) == 97.0
    assert "bad" in caplog.text


def test_coerce_target_score_absent_sentinels_do_not_log(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="amussis.base.config.schema")

    assert config_schema.coerce_target_score(None) == 85.0
    assert config_schema.coerce_target_score("  ") == 85.0
    assert config_schema._coerce_target_strict_score(None) == (0, False)
    assert caplog.records == []


def test_coerce_target_score_invalid_type_logs_debug(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="amussis.base.config.schema")

    assert config_schema.coerce_target_score({"bad": 1}, fallback=88.0) == 88.0
    assert "bad" in caplog.text
