"""Security language-result cache must not replay a degraded or stale analysis.

Regression tests for two defects in the shared review-phase cache:

1. A reduced-coverage result (e.g. bandit not installed) was cached like a
   completed analysis, so installing the tool could never take effect on the
   same inputs.
2. The cache fingerprint keyed on mtime+size, so an mtime-preserving edit
   (``rsync -a``, container image layers, ``touch -r``) replayed a stale
   result for changed bytes.
"""

from __future__ import annotations

import concurrent.futures
import os
from types import SimpleNamespace

import amussis.languages._framework.base.shared_phases_cache as cache_mod
import amussis.languages._framework.base.shared_phases_prefetch as prefetch_mod
from amussis.languages._framework.base.shared_phases_cache import (
    _file_fingerprint,
    _load_cached_security_result,
    _store_cached_security_result,
)
from amussis.languages._framework.base.shared_phases_review import phase_security
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    LangSecurityResult,
)
from amussis.languages.python._security import missing_bandit_coverage

_LANG_ENTRY = {
    "file": "src/app.py",
    "tier": 2,
    "confidence": "high",
    "summary": "subprocess shell=True",
    "name": "subprocess_shell",
}

_NO_CROSS = lambda _files, _zones, _name, **_kwargs: ([], 0)


def _lang(review_cache: dict, *, available: dict, calls: dict) -> SimpleNamespace:
    """One scan's runtime contract; fresh per scan, sharing the persisted cache."""

    def detect(_files, _zone_map) -> LangSecurityResult:
        calls["count"] += 1
        if not available["bandit"]:
            return LangSecurityResult(
                entries=[],
                files_scanned=0,
                coverage=missing_bandit_coverage(),
            )
        return LangSecurityResult(entries=[dict(_LANG_ENTRY)], files_scanned=1)

    return SimpleNamespace(
        zone_map=None,
        name="python",
        file_finder=lambda _path: ["src/app.py"],
        review_cache=review_cache,
        runtime_cache={},
        detector_coverage={},
        detect_lang_security_detailed=detect,
    )


def test_degraded_security_result_is_retried_when_tool_becomes_available(tmp_path):
    """Scan 1 degraded by a missing tool; scan 2 must rerun once the tool exists."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")

    review_cache: dict = {}
    calls = {"count": 0}
    available = {"bandit": False}

    first_lang = _lang(review_cache, available=available, calls=calls)
    first, _ = phase_security(tmp_path, first_lang, detect_security_issues=_NO_CROSS)
    assert calls["count"] == 1
    assert first == []
    assert first_lang.detector_coverage["security"]["status"] == "reduced"

    available["bandit"] = True

    second_lang = _lang(review_cache, available=available, calls=calls)
    second, _ = phase_security(tmp_path, second_lang, detect_security_issues=_NO_CROSS)

    assert calls["count"] == 2, "the detector must run again once the tool exists"
    assert len(second) == 1


def test_reduced_coverage_result_is_not_cached():
    cache: dict = {}
    degraded = LangSecurityResult(
        entries=[], files_scanned=0, coverage=missing_bandit_coverage()
    )
    _store_cached_security_result(cache, fingerprint="fp", result=degraded)
    assert "fingerprint" not in cache
    assert _load_cached_security_result(cache, fingerprint="fp") is None


def test_cached_degraded_result_is_not_replayed():
    """A persisted reduced-coverage record is a cache miss, not a result."""
    cache = {
        "version": cache_mod._DETECTOR_CACHE_VERSION,
        "fingerprint": "fp",
        "entries": [],
        "files_scanned": 0,
        "coverage": {
            "detector": "security",
            "status": "reduced",
            "confidence": 0.6,
            "tool": "bandit",
            "reason": "missing_dependency",
        },
    }
    assert _load_cached_security_result(cache, fingerprint="fp") is None


def test_cached_result_with_undecodable_coverage_is_not_replayed():
    cache = {
        "version": cache_mod._DETECTOR_CACHE_VERSION,
        "fingerprint": "fp",
        "entries": [],
        "files_scanned": 1,
        "coverage": {"status": "unknown"},
    }
    assert _load_cached_security_result(cache, fingerprint="fp") is None


def test_completed_security_result_is_replayed_while_inputs_unchanged(tmp_path):
    """A full result still caches: the fix must not disable the cache outright."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")

    review_cache: dict = {}
    calls = {"count": 0}
    available = {"bandit": True}

    first, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )
    second, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )

    assert calls["count"] == 1
    assert len(first) == len(second) == 1


def test_full_coverage_result_roundtrips_through_the_cache():
    cache: dict = {}
    result = LangSecurityResult(
        entries=[dict(_LANG_ENTRY)],
        files_scanned=3,
        coverage=DetectorCoverageStatus(detector="security", status="full"),
    )
    _store_cached_security_result(cache, fingerprint="fp", result=result)
    restored = _load_cached_security_result(cache, fingerprint="fp")
    assert restored is not None
    assert restored.files_scanned == 3 and restored.entries[0]["file"] == "src/app.py"


def test_corrupt_security_entries_with_matching_fingerprint_recompute(tmp_path):
    """Dict-shaped corruption under a valid fingerprint recomputes and heals."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")

    review_cache: dict = {}
    calls = {"count": 0}
    available = {"bandit": True}

    first, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )
    assert len(first) == 1

    payload = review_cache["detectors"]["security"]["python"]
    # Keep the version and fingerprint intact while breaking the consumed shape.
    payload["entries"] = [{}]

    second, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )

    assert calls["count"] == 2, "corrupt cached entries must recompute, not crash"
    assert len(second) == 1
    assert payload["entries"][0]["file"] == "src/app.py"

    third, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )
    assert calls["count"] == 2, "the healed cache must replay again"
    assert len(third) == 1


def test_cached_security_result_rejects_corrupt_entry_shapes():
    """Matching version+fingerprint with a broken entry shape is a cache miss."""
    valid = dict(_LANG_ENTRY)
    without_summary = {k: v for k, v in valid.items() if k != "summary"}
    corrupt_payloads = [
        {"entries": [{}], "files_scanned": 1},
        {"entries": [{**valid, "tier": True}], "files_scanned": 1},
        {"entries": [{**valid, "confidence": 3}], "files_scanned": 1},
        {"entries": [{**valid, "name": 3}], "files_scanned": 1},
        {"entries": [{**valid, "detail": "x"}], "files_scanned": 1},
        {"entries": [without_summary], "files_scanned": 1},
        {"entries": ["nope"], "files_scanned": 1},
        {"entries": [dict(valid)], "files_scanned": True},
        {"entries": [dict(valid)], "files_scanned": -1},
    ]
    for corrupt in corrupt_payloads:
        cache = {
            "version": cache_mod._DETECTOR_CACHE_VERSION,
            "fingerprint": "fp",
            "coverage": None,
            **corrupt,
        }
        assert _load_cached_security_result(cache, fingerprint="fp") is None

    cache = {
        "version": cache_mod._DETECTOR_CACHE_VERSION,
        "fingerprint": "fp",
        "coverage": None,
        "entries": [dict(valid)],
        "files_scanned": 1,
    }
    assert _load_cached_security_result(cache, fingerprint="fp") is not None


def test_fingerprint_tracks_content_not_timestamps(tmp_path):
    """Same size, same mtime, different bytes: the fingerprint must differ."""
    src = tmp_path / "src"
    src.mkdir()
    target = src / "app.py"
    target.write_text("x" * 100)
    preserved_mtime = target.stat().st_mtime_ns
    baseline = _file_fingerprint(scan_root=tmp_path, files=["src/app.py"])

    target.write_text("y" * 100)
    os.utime(target, ns=(preserved_mtime, preserved_mtime))

    assert _file_fingerprint(scan_root=tmp_path, files=["src/app.py"]) != baseline


def test_fingerprint_ignores_timestamp_only_changes(tmp_path):
    """Touching a file without editing it stays a cache hit."""
    src = tmp_path / "src"
    src.mkdir()
    target = src / "app.py"
    target.write_text("print('hi')\n")
    baseline = _file_fingerprint(scan_root=tmp_path, files=["src/app.py"])

    os.utime(target, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))

    assert _file_fingerprint(scan_root=tmp_path, files=["src/app.py"]) == baseline


def test_fingerprint_handles_missing_file(tmp_path):
    fingerprint = _file_fingerprint(scan_root=tmp_path, files=["src/nope.py"])
    assert isinstance(fingerprint, str) and fingerprint


def test_fingerprint_tracks_zone_when_included(tmp_path):
    """A zone change must invalidate a zone-sensitive cache entry."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")
    zone_map = {"src/app.py": SimpleNamespace(value="production")}
    baseline = _file_fingerprint(
        scan_root=tmp_path,
        files=["src/app.py"],
        zone_map=zone_map,
        include_zone=True,
    )

    zone_map["src/app.py"] = SimpleNamespace(value="test")

    assert (
        _file_fingerprint(
            scan_root=tmp_path,
            files=["src/app.py"],
            zone_map=zone_map,
            include_zone=True,
        )
        != baseline
    )


def test_security_result_is_recomputed_after_mtime_preserving_edit(tmp_path):
    """An edit hidden behind a preserved mtime must invalidate the cache."""
    src = tmp_path / "src"
    src.mkdir()
    target = src / "app.py"
    target.write_text("x" * 128)
    preserved_mtime = target.stat().st_mtime_ns

    review_cache: dict = {}
    calls = {"count": 0}
    available = {"bandit": True}
    first, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )
    assert calls["count"] == 1 and len(first) == 1

    target.write_text("y" * 128)
    os.utime(target, ns=(preserved_mtime, preserved_mtime))

    second, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )
    assert calls["count"] == 2, "same-size edit with preserved mtime was not detected"
    assert len(second) == 1


def test_tool_version_change_invalidates_security_cache(tmp_path, monkeypatch):
    """Same inputs, different tool version: cache miss, detector re-runs."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")

    review_cache: dict = {}
    calls = {"count": 0}
    available = {"bandit": True}

    versions = iter(["bandit:1.7.0", "bandit:1.9.4"])
    monkeypatch.setattr(
        cache_mod,
        "_probe_tool_identity",
        lambda _tool, *_a, **kw: next(versions),
        raising=True,
    )

    first, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )
    assert calls["count"] == 1 and len(first) == 1

    second, _ = phase_security(
        tmp_path,
        _lang(review_cache, available=available, calls=calls),
        detect_security_issues=_NO_CROSS,
    )
    assert calls["count"] == 2, "tool upgrade did not invalidate the cache"
    assert len(second) == 1


class _ImmediateExecutor:
    def submit(self, fn, *args, **kwargs):
        future: concurrent.futures.Future = concurrent.futures.Future()
        future.set_result(fn(*args, **kwargs))
        return future


def test_bandit_skip_tests_change_invalidates_security_cache(tmp_path, monkeypatch):
    """Changing bandit_skip_tests must re-run, then replay the new result."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")

    operator = tmp_path / "operator.json"
    operator.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator))

    review_cache: dict = {}
    calls = {"count": 0}
    available = {"bandit": True}

    def _scan() -> None:
        phase_security(
            tmp_path,
            _lang(review_cache, available=available, calls=calls),
            detect_security_issues=_NO_CROSS,
        )

    _scan()
    _scan()
    assert calls["count"] == 1, "unchanged config must replay the cache"

    operator.write_text('{"bandit_skip_tests": ["B101"]}', encoding="utf-8")
    _scan()
    assert calls["count"] == 2, "changed bandit_skip_tests must invalidate the cache"

    _scan()
    assert calls["count"] == 2, "new config must replay while unchanged"


def test_prefetch_security_fingerprint_tracks_bandit_skip_tests(tmp_path, monkeypatch):
    """Prewarm must use the same config-sensitive fingerprint as the phase."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")

    operator = tmp_path / "operator.json"
    operator.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator))
    monkeypatch.setattr(prefetch_mod, "_PREFETCH_EXECUTOR", _ImmediateExecutor())

    review_cache: dict = {}
    calls = {"count": 0}
    available = {"bandit": True}
    lang = _lang(review_cache, available=available, calls=calls)
    phases = [SimpleNamespace(label="Security", run=phase_security)]

    def _scan() -> None:
        prefetch_mod.prewarm_review_phase_detectors(tmp_path, lang, phases)
        phase_security(tmp_path, lang, detect_security_issues=_NO_CROSS)
        prefetch_mod.clear_review_phase_prefetch(lang)

    _scan()
    _scan()
    assert calls["count"] == 1, "unchanged config must replay the cache"

    operator.write_text('{"bandit_skip_tests": ["B101"]}', encoding="utf-8")
    _scan()
    assert calls["count"] == 2, "prefetch must rerun on config change"

    _scan()
    assert calls["count"] == 2, "new config must replay while unchanged"


def test_detector_tool_key_is_memoized_per_scan(monkeypatch):
    """The version probe runs once per scan invocation, not per call."""
    probed = {"count": 0}
    original = cache_mod._probe_tool_identity

    def _counting(tool, *args, **kwargs):
        probed["count"] += 1
        return original(tool, *args, **kwargs)

    monkeypatch.setattr(cache_mod, "_probe_tool_identity", _counting, raising=True)
    lang = _lang({}, available={"bandit": True}, calls={"count": 0})

    first = cache_mod._security_tool_key(lang)
    second = cache_mod._security_tool_key(lang)
    assert first == second
    assert probed["count"] == 1


def test_fingerprint_distinguishes_distinct_unreadable_files(tmp_path):
    """Two unreadable inputs must not collapse into one cache entry.

    Directories stand in for unreadable files (IsADirectoryError); the path is
    hashed before the failure marker, so different paths produce different
    fingerprints.
    """
    (tmp_path / "a_dir").mkdir()
    (tmp_path / "b_dir").mkdir()

    fp_a = _file_fingerprint(scan_root=tmp_path, files=["a_dir"])
    fp_b = _file_fingerprint(scan_root=tmp_path, files=["b_dir"])
    assert fp_a != fp_b

    (tmp_path / "empty.py").write_text("")
    fp_empty = _file_fingerprint(scan_root=tmp_path, files=["empty.py"])
    assert fp_a != fp_empty, "unreadable must not collide with an empty file"


def test_fingerprint_streams_large_files(tmp_path):
    """A multi-MB file hashes via the chunked buffer and still detects edits."""
    payload = (b"0123456789abcdef" * 64 * 1024) * 4
    target = tmp_path / "big.py"
    target.write_bytes(payload)
    baseline = _file_fingerprint(scan_root=tmp_path, files=["big.py"])
    assert _file_fingerprint(scan_root=tmp_path, files=["big.py"]) == baseline

    target.write_bytes(payload[:-1] + b"Z")
    assert _file_fingerprint(scan_root=tmp_path, files=["big.py"]) != baseline
