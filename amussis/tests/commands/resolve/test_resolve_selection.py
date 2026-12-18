"""Tests for resolve selection validation helpers.

Attestation validation rejects empty strings, very short strings (< 10 chars),
and obvious unedited placeholders (``...``, ``<reason>``, ``<why>``, ``TBD``,
repeated single characters) without requiring brittle magic phrases.
"""

from __future__ import annotations

import argparse

import pytest

from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.app.commands.resolve.selection import _validate_resolve_inputs
from amussis.base.enums import Status
from amussis.base.exception_sets import UsageError


def test_validate_attestation_rejects_empty_short_and_placeholders():
    assert validate_attestation(None) is False
    assert validate_attestation("") is False
    assert validate_attestation("   ") is False
    assert validate_attestation("short") is False
    assert validate_attestation("...") is False
    assert validate_attestation("<reason>") is False
    assert validate_attestation("<why>") is False
    assert validate_attestation("TBD") is False
    assert validate_attestation("x" * 50) is False
    for placeholder in (
        "TBD TBD TBD",
        "TBD, TBD, TBD",
        "reason reason",
        "placeholder placeholder",
        "todo todo todo",
        "N/A N/A N/A",
        "TBD reason",
        "<reason> <why>",
        "fixed fixed fixed",
    ):
        assert validate_attestation(placeholder) is False, placeholder


def test_validate_attestation_accepts_substantive_statements():
    # No magic phrases required; substantive statements and legacy phrasing pass.
    assert validate_attestation("Removed the unused import in foo.py.") is True
    assert validate_attestation("I have actually reviewed this and I am not gaming the score.") is True


def test_validate_resolve_inputs_refuses_fixed_without_attestation():
    args = argparse.Namespace(status=Status.FIXED)
    with pytest.raises(UsageError):
        _validate_resolve_inputs(args, None)
    with pytest.raises(UsageError):
        _validate_resolve_inputs(args, "   ")


def test_validate_resolve_inputs_accepts_fixed_with_attestation():
    args = argparse.Namespace(status=Status.FIXED)
    assert _validate_resolve_inputs(args, "Fixed the unused import in foo.py.") is None
    with pytest.raises(UsageError):
        _validate_resolve_inputs(args, None)


def test_validate_resolve_inputs_open_needs_no_attestation():
    args = argparse.Namespace(status=Status.OPEN)
    assert _validate_resolve_inputs(args, None) is None
    assert _validate_resolve_inputs(args, "   ") is None
    with pytest.raises(UsageError):
        _validate_resolve_inputs(
            argparse.Namespace(status=Status.FIXED), None
        )
