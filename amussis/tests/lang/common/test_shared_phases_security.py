"""Direct tests for shared security phase potential accounting."""

from __future__ import annotations

from types import SimpleNamespace

from amussis.languages._framework.base.shared_phases import phase_security
from amussis.languages._framework.base.types import LangSecurityResult


def test_security_cache_rejects_results_before_absolute_exclusions():
    from amussis.languages._framework.base.shared_phases_review import (
        _load_cached_security_result,
        _store_cached_security_result,
    )

    old = {"version": 1, "fingerprint": "same-files", "files_scanned": 2,
           "entries": [{"file": "archive/retired.py"}]}
    assert _load_cached_security_result(old, fingerprint="same-files") is None
    _store_cached_security_result(
        old, fingerprint="same-files",
        result=LangSecurityResult(entries=[], files_scanned=1),
    )
    restored = _load_cached_security_result(old, fingerprint="same-files")
    assert restored is not None and restored.files_scanned == 1 and restored.entries == []


def _lang_stub(*, files_scanned: int):
    return SimpleNamespace(
        zone_map=None,
        name="python",
        file_finder=lambda _path: ["src/app.py"],
        detect_lang_security_detailed=lambda _files, _zone: LangSecurityResult(
            entries=[],
            files_scanned=files_scanned,
        ),
        detector_coverage={},
        coverage_warnings=[],
    )


def test_phase_security_uses_max_scan_count_with_lang_security_result(tmp_path):
    issues, potentials = phase_security(
        tmp_path,
        _lang_stub(files_scanned=7),
        detect_security_issues=lambda _files, _zone, _lang, **_kwargs: ([], 2),
    )
    assert issues == []
    assert potentials == {"security": 7}


def test_phase_security_keeps_cross_lang_scan_count_when_larger(tmp_path):
    issues, potentials = phase_security(
        tmp_path,
        _lang_stub(files_scanned=3),
        detect_security_issues=lambda _files, _zone, _lang, **_kwargs: ([], 9),
    )
    assert issues == []
    assert potentials == {"security": 9}

def test_phase_security_records_reduced_coverage_for_unreadable_files(
    tmp_path, capsys
):
    """A skipped file must not be stamped as full coverage.

    With every file unreadable the phase used to log ``security: clean
    (0 files scanned)`` and write ``status="full", confidence=1.0``: a file the
    detector never opened counted as verified clean.
    """
    from amussis.engine.detectors.security.detector import detect_security_issues

    (tmp_path / "blocked.py").mkdir()  # read_text() raises IsADirectoryError
    lang = _lang_stub(files_scanned=0)
    lang.file_finder = lambda _path: ["blocked.py"]

    issues, potentials = phase_security(
        tmp_path, lang, detect_security_issues=detect_security_issues
    )

    assert issues == []
    assert potentials == {"security": 0}
    coverage = lang.detector_coverage["security"]
    assert coverage["status"] != "full"
    assert coverage["reason"] == "unreadable_files"
    # The warning channel carries one copy of the same reduced record.
    assert lang.coverage_warnings == [coverage]
    err = capsys.readouterr().err
    assert "1 unreadable file" in err
    # The all-unreadable case used to print "security: clean (0 files scanned)".
    assert "clean (" not in err

def test_phase_security_partial_skip_lowers_coverage_confidence(tmp_path, capsys):
    """One readable file plus one unreadable: reduced coverage, not full."""
    from amussis.engine.detectors.security.detector import detect_security_issues

    (tmp_path / "app.py").write_text("x = 42\n")
    (tmp_path / "blocked.py").mkdir()
    lang = _lang_stub(files_scanned=0)
    lang.file_finder = lambda _path: ["app.py", "blocked.py"]

    issues, potentials = phase_security(
        tmp_path, lang, detect_security_issues=detect_security_issues
    )

    assert issues == []
    assert potentials == {"security": 1}
    coverage = lang.detector_coverage["security"]
    assert coverage["status"] == "reduced"
    assert coverage["confidence"] == 0.5
    assert lang.coverage_warnings == [coverage]
    err = capsys.readouterr().err
    assert "1 unreadable file" in err
    assert "clean (" not in err

def test_phase_security_keeps_skip_count_when_lang_detector_scanned_more(
    tmp_path, capsys
):
    """``max()`` must not erase the skip count when the lang detector scanned more."""
    from amussis.engine.detectors.security.detector import SecurityScanCount

    lang = _lang_stub(files_scanned=5)

    issues, potentials = phase_security(
        tmp_path,
        lang,
        detect_security_issues=lambda *_a, **_k: (
            [],
            SecurityScanCount(1, skipped=1),
        ),
    )

    assert issues == []
    assert potentials == {"security": 5}
    coverage = lang.detector_coverage["security"]
    assert coverage["status"] == "reduced"
    assert lang.coverage_warnings == [coverage]
    assert "1 unreadable file" in capsys.readouterr().err

def test_phase_security_stays_full_when_every_file_was_read(tmp_path, capsys):
    """No skip: the coverage record keeps its full status."""
    from amussis.engine.detectors.security.detector import detect_security_issues

    (tmp_path / "app.py").write_text("x = 42\n")
    lang = _lang_stub(files_scanned=0)
    lang.file_finder = lambda _path: ["app.py"]

    issues, _ = phase_security(
        tmp_path, lang, detect_security_issues=detect_security_issues
    )

    assert issues == []
    coverage = lang.detector_coverage["security"]
    assert coverage["status"] == "full"
    # A full record is not a gap: it appears only in the canonical map.
    assert lang.coverage_warnings == []
    assert "unreadable" not in capsys.readouterr().err
