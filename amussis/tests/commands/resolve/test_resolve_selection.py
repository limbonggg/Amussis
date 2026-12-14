"""Tests for resolve selection validation helpers.

The note-length quota this file used to pin (``validate_note_length`` /
``_MIN_NOTE_LENGTH``) was character-count theater: ``"x" * 50`` passed
and a truthful short note failed. Resolve now requires presence only --
a non-empty note and a non-empty attestation -- so these tests pin that
contract instead.
"""

from __future__ import annotations

import argparse

import pytest

from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.app.commands.resolve.selection import _validate_resolve_inputs
from amussis.base.enums import Status
from amussis.base.exception_sets import UsageError


def test_validate_attestation_requires_non_empty_text():
    assert validate_attestation(None) is False
    assert validate_attestation("") is False
    assert validate_attestation("   ") is False


def test_validate_attestation_accepts_any_statement():
    # No magic phrases and no minimum length: the operator's own words.
    assert validate_attestation("short") is True
    assert validate_attestation("Removed the unused import in foo.py.") is True


def test_validate_resolve_inputs_refuses_fixed_without_attestation():
    args = argparse.Namespace(status=Status.FIXED)
    with pytest.raises(UsageError):
        _validate_resolve_inputs(args, None)
    with pytest.raises(UsageError):
        _validate_resolve_inputs(args, "   ")


def test_validate_resolve_inputs_accepts_fixed_with_attestation():
    args = argparse.Namespace(status=Status.FIXED)
    assert _validate_resolve_inputs(args, "fixed it") is None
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
