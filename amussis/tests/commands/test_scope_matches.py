"""Tests for scope_matches() hash suffix matching (#163)."""

from __future__ import annotations

from amussis.engine._work_queue.helpers import scope_matches


def _item(*, id: str, detector: str = "smells", file: str = "a.py") -> dict:
    return {
        "id": id,
        "detector": detector,
        "file": file,
        "summary": "test issue",
        "detail": {},
        "kind": "",
    }


class TestHashSuffixMatching:
    def test_hash_suffix_matches(self):
        item = _item(id="smells::a.py::1497da0b")
        assert scope_matches(item, "1497da0b") is True

    def test_hash_suffix_no_match(self):
        item = _item(id="smells::a.py::1497da0b")
        assert scope_matches(item, "deadbeef") is False

    def test_hash_suffix_case_insensitive(self):
        item = _item(id="smells::a.py::1497da0b")
        assert scope_matches(item, "1497DA0B") is True

    def test_short_hex_not_treated_as_hash(self):
        """7-char hex falls through to other matching (not hash suffix)."""
        item = _item(id="smells::a.py::1497da0")
        # 7-char hex is too short for hash matching
        assert scope_matches(item, "1497da0") is False

    def test_detector_name_still_works(self):
        item = _item(id="smells::a.py::abcdef01", detector="smells")
        assert scope_matches(item, "smells") is True


class TestNullPersistedFields:
    """A persisted ``null`` in a string field must filter, not crash.

    ``ensure_state_defaults`` only ``setdefault``s ``file``/``summary``, so a
    hand-edited or legacy ``null`` survives load. ``dict.get(k, "")`` returns
    that ``None`` (it only defaults on an ABSENT key), and ``--scope`` then
    called ``.startswith``/``.lower`` on it. Every branch is exercised here
    because each reads a different field.
    """

    def _null_item(self, *, kind: str = "subjective_dimension") -> dict:
        return {
            "id": "smells::a.py::x",
            "detector": None,
            "file": None,
            "summary": None,
            "detail": {"dimension_name": None},
            "kind": kind,
        }

    def test_path_prefix_scope_does_not_crash(self):
        assert scope_matches(self._null_item(kind=""), "src") is False

    def test_wildcard_scope_does_not_crash(self):
        assert scope_matches(self._null_item(kind=""), "*.py") is False

    def test_subjective_dimension_scope_does_not_crash(self):
        # 'zzz' appears in no field, so the dimension/summary lower() calls run.
        assert scope_matches(self._null_item(), "zzz") is False

    def test_exact_detector_scope_does_not_crash(self):
        # Reaches the final branch, which compares detector and file exactly.
        assert scope_matches(self._null_item(kind=""), "zzz") is False
