"""Unchanged security rescans must not re-run the cross-language detector.

``phase_security`` used to run the generic detector unconditionally and only
consult the fingerprint cache for the language-specific result, so an
unchanged rescan re-read and re-masked every file.  The cache is now consulted
before the generic run; a fingerprint hit skips it exactly like the
language-specific detector, while a miss (including any content change) still
runs both.
"""

from __future__ import annotations

from types import SimpleNamespace

import amussis.languages._framework.base.shared_phases_review as review_mod
from amussis.engine.detectors.security.detector import SecurityScanCount
from amussis.languages._framework.base.types import LangSecurityResult

_CROSS_ENTRY = {
    "file": "src/cross.py",
    "tier": 2,
    "confidence": "high",
    "summary": "cross-language issue",
    "name": "cross",
}
_LANG_ENTRY = {
    "file": "src/lang.py",
    "tier": 2,
    "confidence": "medium",
    "summary": "language issue",
    "name": "lang",
}


def _lang(review_cache, *, lang_calls: list[int]) -> SimpleNamespace:
    def detect_lang_security(_files, _zone_map) -> LangSecurityResult:
        lang_calls.append(1)
        return LangSecurityResult(entries=[dict(_LANG_ENTRY)], files_scanned=1)

    return SimpleNamespace(
        zone_map=None,
        name="python",
        file_finder=lambda _path: ["src/app.py"],
        review_cache=review_cache,
        runtime_cache={},
        detector_coverage={},
        detect_lang_security_detailed=detect_lang_security,
    )


def _patch_output(monkeypatch) -> None:
    monkeypatch.setattr(
        review_mod, "filter_entries", lambda _zones, entries, _detector: entries
    )
    monkeypatch.setattr(
        review_mod,
        "_entries_to_issues",
        lambda detector, entries, **_kwargs: [
            {"detector": detector, "file": entry["file"]} for entry in entries
        ],
    )
    monkeypatch.setattr(review_mod, "_log_phase_summary", lambda *_args, **_kwargs: None)


def _project(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n")
    return tmp_path


def test_unchanged_rescan_skips_generic_security_detector(monkeypatch, tmp_path):
    _patch_output(monkeypatch)
    root = _project(tmp_path)
    review_cache: dict = {}
    generic_calls: list[int] = []
    lang_calls: list[int] = []

    def generic(files, zones, name, **kwargs):
        generic_calls.append(1)
        return [dict(_CROSS_ENTRY)], SecurityScanCount(1)

    first, first_potentials = review_mod.phase_security(
        root,
        _lang(review_cache, lang_calls=lang_calls),
        detect_security_issues=generic,
    )
    second, second_potentials = review_mod.phase_security(
        root,
        _lang(review_cache, lang_calls=lang_calls),
        detect_security_issues=generic,
    )

    assert len(generic_calls) == 1, "unchanged rescan must not re-run the generic detector"
    assert len(lang_calls) == 1
    assert second == first
    assert [issue["file"] for issue in second] == ["src/cross.py", "src/lang.py"]
    assert second_potentials == first_potentials == {"security": 1}


def test_changed_content_reruns_both_security_detectors(monkeypatch, tmp_path):
    _patch_output(monkeypatch)
    root = _project(tmp_path)
    review_cache: dict = {}
    generic_calls: list[int] = []
    lang_calls: list[int] = []

    def generic(files, zones, name, **kwargs):
        generic_calls.append(1)
        return [dict(_CROSS_ENTRY)], SecurityScanCount(1)

    review_mod.phase_security(
        root,
        _lang(review_cache, lang_calls=lang_calls),
        detect_security_issues=generic,
    )
    (root / "src" / "app.py").write_text("print('changed')\n")
    review_mod.phase_security(
        root,
        _lang(review_cache, lang_calls=lang_calls),
        detect_security_issues=generic,
    )

    assert len(generic_calls) == 2
    assert len(lang_calls) == 2


def test_cached_generic_result_preserves_unreadable_file_coverage(
    monkeypatch, tmp_path
):
    _patch_output(monkeypatch)
    root = _project(tmp_path)
    review_cache: dict = {}
    generic_calls: list[int] = []
    lang_calls: list[int] = []

    def generic(files, zones, name, **kwargs):
        generic_calls.append(1)
        return [dict(_CROSS_ENTRY)], SecurityScanCount(1, skipped=1)

    first_lang = _lang(review_cache, lang_calls=lang_calls)
    review_mod.phase_security(root, first_lang, detect_security_issues=generic)
    second_lang = _lang(review_cache, lang_calls=lang_calls)
    review_mod.phase_security(root, second_lang, detect_security_issues=generic)

    assert len(generic_calls) == 1
    assert first_lang.detector_coverage["security"]["status"] == "reduced"
    assert second_lang.detector_coverage["security"]["status"] == "reduced", (
        "the cached hit must replay the unreadable-file coverage, not report full"
    )


def test_cache_hit_returns_the_fresh_run_payload(monkeypatch, tmp_path):
    _patch_output(monkeypatch)
    root = _project(tmp_path)
    review_cache: dict = {}
    generic_calls: list[int] = []
    lang_calls: list[int] = []

    def generic(files, zones, name, **kwargs):
        generic_calls.append(1)
        return [dict(_CROSS_ENTRY)], SecurityScanCount(2, skipped=1)

    review_mod.phase_security(
        root,
        _lang(review_cache, lang_calls=lang_calls),
        detect_security_issues=generic,
    )
    second, second_potentials = review_mod.phase_security(
        root,
        _lang(review_cache, lang_calls=lang_calls),
        detect_security_issues=generic,
    )
    fresh_lang = _lang(None, lang_calls=lang_calls)
    fresh_lang.review_cache = None
    fresh, fresh_potentials = review_mod.phase_security(
        root, fresh_lang, detect_security_issues=generic
    )

    assert len(generic_calls) == 2, "only the uncached fresh run may call the detector"
    assert second == fresh
    assert second_potentials == fresh_potentials == {"security": 2}
