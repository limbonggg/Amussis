"""S7 — review-cache detector payloads must be per-language.

A pinned ``--state <file>`` is one state file for every language the caller
selects, so ``review_cache["detectors"][detector]`` is shared across languages.
The payload stored there used to be one flat dict: one language's scan read
another's baseline (the wrong "changed functions" map) and then overwrote it,
so alternating languages always missed. Payloads are now keyed by language
name, which keeps a single pinned state file valid while making each
language's slot independent.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.languages._framework.base.shared_phases_review as review_mod
from amussis.engine.detectors import dupes as dupes_mod
from amussis.engine.detectors.base import FunctionInfo


def _fn(name: str, file: str, body: str, line: int = 1) -> FunctionInfo:
    lines = body.strip().splitlines()
    normalized = "\n".join(text.strip() for text in lines)
    return FunctionInfo(
        name=name,
        file=file,
        line=line,
        end_line=line + len(lines),
        loc=len(lines),
        body=body,
        normalized=normalized,
        body_hash=hashlib.md5(normalized.encode(), usedforsecurity=False).hexdigest(),
    )


_NEAR_A = "\n".join(f"    value_{i} = compute({i})" for i in range(20))
_NEAR_B = "\n".join(
    f"    value_{i} = compute({i})" if i != 19 else "    value_19 = compute(other)"
    for i in range(20)
)


def _lang(name: str, review_cache: dict, *, function_sets: list[list[FunctionInfo]]) -> object:
    """A lang stub whose extract_functions cycles through ``function_sets``."""
    calls = {"index": 0}

    def _extract(_path: Path):
        idx = min(calls["index"], len(function_sets) - 1)
        calls["index"] += 1
        return function_sets[idx]

    return SimpleNamespace(
        name=name,
        extract_functions=_extract,
        zone_map=None,
        review_cache=review_cache,
    )


class TestDetectorCacheLanguageSalt:
    def test_detector_cache_payload_is_keyed_by_language(self) -> None:
        cache: dict = {}
        python_payload = review_mod._dupes_cache(cache, "python")
        typescript_payload = review_mod._dupes_cache(cache, "typescript")

        assert python_payload is not None and typescript_payload is not None
        assert python_payload is not typescript_payload
        assert set(cache["detectors"]["dupes"]) == {"python", "typescript"}

    def test_none_language_still_gets_a_slot(self) -> None:
        cache: dict = {}
        payload = review_mod._boilerplate_cache(cache, "python")
        assert payload is not None
        assert set(cache["detectors"]["boilerplate"]) == {"python"}

    def test_missing_review_cache_returns_none(self) -> None:
        assert review_mod._security_cache(None, "python") is None

    def test_legacy_flat_payload_is_purged_not_replayed(self) -> None:
        """A pre-salt flat payload cannot be attributed to a language."""
        legacy = {
            "version": review_mod._DETECTOR_CACHE_VERSION,
            "fingerprint": "stale",
            "entries": [{"file": "old.py"}],
            "files_scanned": 1,
        }
        cache: dict = {"detectors": {"boilerplate": legacy}}
        payload = review_mod._boilerplate_cache(cache, "python")
        assert payload == {}
        # Legacy keys are gone; the slot map holds only the new lang payload.
        assert cache["detectors"]["boilerplate"] == {"python": {}}

    @pytest.mark.parametrize("detector", ["dupes", "boilerplate", "security"])
    def test_legacy_dict_valued_keys_do_not_linger_as_slots(self, detector: str) -> None:
        """Legacy payload keys that are themselves mappings must be dropped too.

        ``functions`` and ``coverage`` are dicts, so a purge that only deletes
        non-mapping values leaves them behind as inert fake language slots.
        """
        legacy = {
            "version": review_mod._DETECTOR_CACHE_VERSION,
            "threshold": 0.9,
            "fingerprint": "stale",
            "entries": [{"file": "old.py"}],
            "files_scanned": 1,
            "functions": {"old.py:f:1:2": {"body_hash": "x", "loc": 2}},
            "near_pairs": [{"a": "old.py:f:1:2", "b": "old.py:g:1:2", "similarity": 0.9}],
            "coverage": {"status": "full"},
        }
        cache: dict = {"detectors": {detector: legacy}}
        helper = getattr(review_mod, f"_{detector}_cache")

        payload = helper(cache, "python")

        assert payload == {}
        assert cache["detectors"][detector] == {"python": {}}


class TestAlternatingLanguagesUnderOnePinnedState:
    """Two languages sharing one state file must not evict each other."""

    def _shared_review_cache(self) -> dict:
        return {}

    def test_phase_dupes_keeps_each_languages_slot(self, monkeypatch) -> None:
        py_fns = [_fn("helper", "src/a.py", _NEAR_A), _fn("helper2", "src/b.py", _NEAR_B)]
        ts_fns = [
            _fn("alpha", "web/a.ts", _NEAR_A),
            _fn("beta", "web/b.ts", _NEAR_B),
        ]
        review_cache = self._shared_review_cache()

        matcher_calls = {"count": 0}
        real_matcher = dupes_mod.difflib.SequenceMatcher

        class _CountingMatcher(real_matcher):
            def __init__(self, *args, **kwargs):
                matcher_calls["count"] += 1
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(dupes_mod.difflib, "SequenceMatcher", _CountingMatcher)
        monkeypatch.setattr(review_mod, "make_dupe_issues", lambda entries, _log: [])

        review_mod.phase_dupes(Path("."), _lang("python", review_cache, function_sets=[py_fns]))
        cold = matcher_calls["count"]
        assert cold > 0

        # Same language again: incremental hit.
        review_mod.phase_dupes(Path("."), _lang("python", review_cache, function_sets=[py_fns]))
        assert matcher_calls["count"] == cold

        # Another language sharing the state file: full pass, but no eviction.
        matcher_calls["count"] = 0
        review_mod.phase_dupes(
            Path("."), _lang("typescript", review_cache, function_sets=[ts_fns])
        )
        assert matcher_calls["count"] > 0

        slots = review_cache["detectors"]["dupes"]
        assert set(slots) == {"python", "typescript"}
        py_pairs = slots["python"].get("near_pairs")
        assert isinstance(py_pairs, list) and py_pairs, "python payload was evicted"

        # Python's third run still hits its own slot.
        matcher_calls["count"] = 0
        review_mod.phase_dupes(Path("."), _lang("python", review_cache, function_sets=[py_fns]))
        assert matcher_calls["count"] == 0

    def test_second_language_does_not_read_first_language_baseline(self, monkeypatch) -> None:
        """B must compare against its own empty baseline, not A's function map.

        Language B extracts functions whose identities collide with A's (same
        file/name/line/loc and same normalized body) plus one new function.
        Before salting, B loaded A's cached near-pair verbatim and skipped the
        matcher; with per-language slots B starts from an empty payload.
        """
        # Identical bodies at identical identities: B's extractor re-reports A's
        # two functions verbatim, which is what makes the old unsalted slot
        # replay A's stored pair into B's result.
        shared_fns = [_fn("helper", "src/a.py", _NEAR_A), _fn("helper2", "src/b.py", _NEAR_B)]
        b_extra = [_fn("gamma", "web/c.ts", "\n".join(f"const q{i} = z{i}" for i in range(20)))]
        review_cache = self._shared_review_cache()

        matcher_calls = {"count": 0}
        real_matcher = dupes_mod.difflib.SequenceMatcher

        class _CountingMatcher(real_matcher):
            def __init__(self, *args, **kwargs):
                matcher_calls["count"] += 1
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(dupes_mod.difflib, "SequenceMatcher", _CountingMatcher)
        monkeypatch.setattr(review_mod, "make_dupe_issues", lambda entries, _log: [])

        review_mod.phase_dupes(
            Path("."), _lang("python", review_cache, function_sets=[shared_fns])
        )
        assert review_cache["detectors"]["dupes"]["python"].get("near_pairs")

        matcher_calls["count"] = 0
        b_functions = [*shared_fns, *b_extra]
        review_mod.phase_dupes(
            Path("."), _lang("typescript", review_cache, function_sets=[b_functions])
        )

        # Three pairs among three >=15 LOC functions, all within the length
        # bound: a cold pass constructs the matcher once per pair. Replaying A's
        # pair would have skipped at least one construction.
        assert matcher_calls["count"] == 3
        slots = review_cache["detectors"]["dupes"]
        assert set(slots) == {"python", "typescript"}
        assert slots["python"].get("near_pairs")  # A's slot untouched by B


@pytest.mark.parametrize(
    ("helper_name", "detector"),
    [("_dupes_cache", "dupes"), ("_boilerplate_cache", "boilerplate"), ("_security_cache", "security")],
)
def test_all_detector_caches_are_language_salted(helper_name: str, detector: str) -> None:
    helper = getattr(review_mod, helper_name)
    cache: dict = {}
    first = helper(cache, "python")
    second = helper(cache, "rust")
    assert first is not None and second is not None
    assert first is not second
    assert set(cache["detectors"][detector]) == {"python", "rust"}
