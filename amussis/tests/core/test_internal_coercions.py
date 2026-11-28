"""Tests for internal numeric coercion helpers."""

from __future__ import annotations

import pytest

from amussis.base.coercions import (
    coerce_count,
    coerce_line_number,
    coerce_line_numbers,
    coerce_mapping,
    coerce_non_negative_float,
    coerce_non_negative_int,
    coerce_number,
    coerce_optional_mapping,
    coerce_percent,
    coerce_positive_float,
    coerce_positive_int,
    coerce_sequence,
    coerce_text,
)


def test_coerce_mapping_returns_the_dict_or_empty() -> None:
    payload = {"unused": {"potential": 4}}
    assert coerce_mapping(payload) is payload
    assert coerce_mapping(None) == {}
    assert coerce_mapping([]) == {}
    assert coerce_mapping("unused") == {}
    assert coerce_mapping(3) == {}
    assert coerce_mapping(True) == {}


def test_coerce_optional_mapping_preserves_absence_but_degrades_corruption() -> None:
    payload = {"unused": {"potential": 4}}
    # A dict reads through by identity; None means "not captured" and must NOT
    # collapse to {} (which would assert "captured, and empty").
    assert coerce_optional_mapping(payload) is payload
    assert coerce_optional_mapping(None) is None
    # A corrupt value degrades to an empty mapping rather than reaching .get.
    assert coerce_optional_mapping([]) == {}
    assert coerce_optional_mapping("unused") == {}
    assert coerce_optional_mapping(3) == {}
    assert coerce_optional_mapping(False) == {}

def test_coerce_text_reads_only_real_text() -> None:
    """A persisted string field reads as "" when it is not text.

    Distinct from ``coerce_optional_str``, which stringifies: ``None`` must not
    become ``"None"`` (it would enter a lexicographic comparison and a rendered
    report as if it were a timestamp), and a number must not become ``"3"``.
    """
    assert coerce_text("2026-01-01T00:00:00+00:00") == "2026-01-01T00:00:00+00:00"
    assert coerce_text("") == ""
    assert coerce_text(None) == ""
    assert coerce_text(3) == ""
    assert coerce_text(3.5) == ""
    assert coerce_text(True) == ""
    assert coerce_text([]) == ""
    assert coerce_text({}) == ""

def test_coerce_sequence_returns_the_list_or_empty() -> None:
    payload = ["a", "b"]
    assert coerce_sequence(payload) is payload
    assert coerce_sequence(None) == []
    assert coerce_sequence(("a", "b")) == []
    assert coerce_sequence({"a": 1}) == []
    assert coerce_sequence("ab") == []


@pytest.mark.parametrize("value", [0, 1, 3.5, -2.25, 0.0])
def test_coerce_number_reads_real_numbers(value: float) -> None:
    assert coerce_number(value) == float(value)

@pytest.mark.parametrize(
    ("value", "expected"),
    [("3", 3.0), ("85", 85.0), ("-2.5", -2.5), (" 40 ", 40.0), ("1e3", 1000.0)],
)
def test_coerce_number_tolerates_a_numeric_string(value: str, expected: float) -> None:
    """A legacy/hand-edited state storing ``"85"`` is a measurement, not junk."""
    assert coerce_number(value) == expected


@pytest.mark.parametrize(
    "value",
    [None, True, False, "", "  ", "abc", [], {}, object(), b"85", (), 1j],
)
def test_coerce_number_rejects_non_numbers_and_bools(value: object) -> None:
    # ``True`` is an int subclass, but a persisted ``true`` is a corrupt field,
    # not a measurement. Bytes are not a persisted JSON number either.
    assert coerce_number(value) is None
    assert coerce_number(value, default=7.5) == 7.5


def test_coerce_number_rejects_non_finite_floats() -> None:
    """``nan`` never compares and ``inf`` is not a percentage: both read absent."""
    assert coerce_number(float("nan")) is None
    assert coerce_number(float("inf")) is None
    assert coerce_number(float("-inf")) is None
    assert coerce_number("nan") is None
    assert coerce_number("inf") is None
    assert coerce_number("-inf") is None
    assert coerce_number(float("nan"), default=7.5) == 7.5

def test_coerce_number_rejects_an_int_too_large_for_a_float() -> None:
    assert coerce_number(10**400) is None
    assert coerce_number(10**400, default=7.5) == 7.5


def test_coerce_positive_int() -> None:
    assert coerce_positive_int("7", default=3) == 7
    assert coerce_positive_int(-1, default=3) == 3
    assert coerce_positive_int(None, default=3) == 3
    assert coerce_positive_int("bad", default=3) == 3


def test_coerce_positive_float() -> None:
    assert coerce_positive_float("2.5", default=1.0) == 2.5
    assert coerce_positive_float(0.05, default=1.0) == 1.0
    assert coerce_positive_float({}, default=1.0) == 1.0


def test_coerce_non_negative_float() -> None:
    assert coerce_non_negative_float("0.0", default=1.0) == 0.0
    assert coerce_non_negative_float(-0.1, default=1.0) == 1.0
    assert coerce_non_negative_float("bad", default=1.0) == 1.0


def test_coerce_non_negative_int() -> None:
    assert coerce_non_negative_int("0", default=2) == 0
    assert coerce_non_negative_int(5.9, default=2) == 5
    assert coerce_non_negative_int(-1, default=2) == 2
    assert coerce_non_negative_int([], default=2) == 2


def test_coerce_percent_requires_the_documented_domain() -> None:
    """A health score is documented as 0-100, so 500 is corrupt, not perfect.

    ``coerce_number`` alone would accept it and every consumer would then
    print or average a number the contract forbids.
    """
    assert coerce_percent(0.0) == 0.0
    assert coerce_percent(100.0) == 100.0
    assert coerce_percent(40.5) == 40.5
    assert coerce_percent("85") == 85.0

    assert coerce_percent(500) is None
    assert coerce_percent(-5) is None
    assert coerce_percent(100.0001) is None
    assert coerce_percent("x") is None
    assert coerce_percent(None) is None
    assert coerce_percent(True) is None
    assert coerce_percent(float("nan")) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, 0),
        (7, 7),
        (7.9, 7),
        ("7", 7),
        ("3.9", 3),
        ("0", 0),
        # A count past 2**53 must survive exactly. Routing it through
        # ``coerce_number``'s float path would return 9007199254740992.
        (2**53 + 1, 2**53 + 1),
        (10**40, 10**40),
    ],
)
def test_coerce_count_reads_a_measurement(value: object, expected: int) -> None:
    assert coerce_count(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        -3,
        -0.5,
        "",
        "  ",
        "abc",
        "nan",
        "inf",
        float("nan"),
        float("inf"),
        float("-inf"),
        {},
        [],
        object(),
    ],
)
def test_coerce_count_reports_an_unreadable_count_as_unknown(value: object) -> None:
    """``None``, never ``0``: a count nobody can read is not a clean count.

    ``True``/``False`` are int subclasses, but a persisted boolean is a corrupt
    field, not a count — and a negative count is impossible, so it is unknown
    too rather than an impossible number on screen.
    """
    assert coerce_count(value) is None


def test_coerce_line_number_accepts_only_positive_ints() -> None:
    assert coerce_line_number(1) == 1
    assert coerce_line_number(42) == 42
    assert coerce_line_number(2**53 + 1) == 2**53 + 1
    for value in (0, -3, True, False, "5", 5.0, None, [5], {"line": 5}, object()):
        assert coerce_line_number(value) is None


def test_coerce_line_numbers_reads_a_scalar_as_one_line() -> None:
    assert coerce_line_numbers(5) == [5]
    for value in (True, False, 0, -1, 1.0, "5", None, {"bad": 1}, (5,), object()):
        assert coerce_line_numbers(value) == []


def test_coerce_line_numbers_filters_mixed_lists() -> None:
    payload = [1, True, 0, -3, "4", 2.5, None, 5, {}, [7], 9]
    assert coerce_line_numbers(payload) == [1, 5, 9]
    assert coerce_line_numbers([]) == []


def test_coerce_line_numbers_preserves_input_order() -> None:
    """Coordinates keep their stored order; a ``sorted`` implementation would fail."""
    assert coerce_line_numbers([9, 2, 7]) == [9, 2, 7]
    assert coerce_line_numbers([7, True, 2, 9]) == [7, 2, 9]


def test_coerce_line_numbers_never_mutates_the_input_list() -> None:
    payload = [3, "x", True, 7]
    snapshot = list(payload)

    result = coerce_line_numbers(payload)

    assert result == [3, 7]
    assert payload == snapshot
    assert result is not payload
