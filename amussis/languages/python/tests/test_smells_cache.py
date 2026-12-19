"""Python smell phase cache: reuse, invalidation, and degraded-coverage safety."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.languages._framework.base.shared_phases_cache as cache_mod
import amussis.languages.python.phases_quality as quality_mod
from amussis.base.discovery.source import set_exclusions
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages.python.detectors import smells as smells_mod

_ENTRY = {
    "id": "eval_exec",
    "label": "eval()/exec() usage",
    "severity": "high",
    "matches": [{"file": "a.py", "line": 1, "content": "eval(x)"}],
}


class _ZoneMap:
    def __init__(self, zone: str) -> None:
        self.zone = zone

    def get(self, _filepath: str):
        return SimpleNamespace(value=self.zone)

    def non_production_count(self) -> int:
        return 0 if self.zone == "production" else 1


def _ruff_run(*, reduced: bool = False):
    if reduced:
        coverage = DetectorCoverageStatus(
            detector="smells",
            status="reduced",
            reason="missing_tool",
        )
        return SimpleNamespace(
            coverage=lambda: coverage,
            report=SimpleNamespace(diagnostics=None),
            entries=None,
        )
    return SimpleNamespace(
        coverage=lambda: None,
        report=SimpleNamespace(diagnostics=[]),
        entries=[],
    )


def _lang(review_cache, *, zone_map=None):
    return SimpleNamespace(
        name="python",
        review_cache=review_cache,
        zone_map=zone_map,
        detector_coverage={},
        coverage_warnings=[],
        runtime_cache={},
    )


def _write_source(tmp_path: Path, name: str = "a.py", text: str = "eval(x)\n") -> Path:
    target = tmp_path / name
    target.write_text(text, encoding="utf-8")
    return target


@pytest.fixture(autouse=True)
def _stable_tool_hash(monkeypatch):
    monkeypatch.setattr(cache_mod, "compute_tool_hash", lambda: "tool-v1")


def _count_smells(monkeypatch, calls: list[int]):
    def fake_detect(_path: Path):
        calls[0] += 1
        return [dict(_ENTRY)], 1

    monkeypatch.setattr(smells_mod, "detect_smells", fake_detect)


def _ruff_ok(monkeypatch):
    monkeypatch.setattr(quality_mod, "detect_with_ruff_smells_result", lambda _path: _ruff_run())


def test_unchanged_tree_reuses_cached_smell_entries(tmp_path, monkeypatch):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    first_issues, first_potentials = quality_mod.phase_smells(
        tmp_path, _lang(review_cache)
    )
    second_issues, second_potentials = quality_mod.phase_smells(
        tmp_path, _lang(review_cache)
    )

    assert calls == [1]
    assert len(first_issues) == len(second_issues) == 1
    assert first_potentials == second_potentials == {"smells": 1}
    payload = review_cache["detectors"]["smells"]["python"]
    assert payload["version"] == cache_mod._DETECTOR_CACHE_VERSION
    assert payload["total_files"] == 1
    assert payload["entries"][0]["id"] == "eval_exec"


def test_one_byte_edit_invalidates_smell_cache(tmp_path, monkeypatch):
    target = _write_source(tmp_path, text="eval(x)\n")
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    quality_mod.phase_smells(tmp_path, _lang(review_cache))
    target.write_text("eval(y)\n", encoding="utf-8")
    quality_mod.phase_smells(tmp_path, _lang(review_cache))

    assert calls == [2]


def test_zone_change_invalidates_smell_cache(tmp_path, monkeypatch):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    quality_mod.phase_smells(
        tmp_path, _lang(review_cache, zone_map=_ZoneMap("production"))
    )
    quality_mod.phase_smells(tmp_path, _lang(review_cache, zone_map=_ZoneMap("test")))

    assert calls == [2]


def test_tool_version_change_invalidates_smell_cache(tmp_path, monkeypatch):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    quality_mod.phase_smells(tmp_path, _lang(review_cache))
    monkeypatch.setattr(cache_mod, "compute_tool_hash", lambda: "tool-v2")
    quality_mod.phase_smells(tmp_path, _lang(review_cache))

    assert calls == [2]


def test_config_exclusion_change_invalidates_smell_cache(tmp_path, monkeypatch):
    _write_source(tmp_path, "a.py")
    _write_source(tmp_path, "b.py")
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    try:
        quality_mod.phase_smells(tmp_path, _lang(review_cache))
        set_exclusions(["b.py"])
        quality_mod.phase_smells(tmp_path, _lang(review_cache))
    finally:
        set_exclusions([])

    assert calls == [2]


def test_reduced_ruff_coverage_is_recorded_on_smell_cache_hit(tmp_path, monkeypatch):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    quality_mod.phase_smells(tmp_path, _lang(review_cache))
    monkeypatch.setattr(
        quality_mod,
        "detect_with_ruff_smells_result",
        lambda _path: _ruff_run(reduced=True),
    )
    lang = _lang(review_cache)
    issues, _ = quality_mod.phase_smells(tmp_path, lang)

    assert calls == [1]
    assert len(issues) == 1
    assert lang.detector_coverage["smells"]["status"] == "reduced"


def test_stale_version_4_payload_with_matching_fingerprint_recomputes(
    tmp_path, monkeypatch
):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    quality_mod.phase_smells(tmp_path, _lang(review_cache))
    payload = review_cache["detectors"]["smells"]["python"]
    fingerprint = payload["fingerprint"]
    assert fingerprint
    payload["version"] = 4
    payload["entries"] = [
        {
            "id": "stale_unrelated",
            "label": "stale cached smell",
            "severity": "high",
            "matches": [{"file": "a.py", "line": 1, "content": "stale"}],
        }
    ]

    issues, _ = quality_mod.phase_smells(tmp_path, _lang(review_cache))

    assert calls == [2]
    stored = review_cache["detectors"]["smells"]["python"]
    assert stored["fingerprint"] == fingerprint
    assert stored["version"] == 5
    assert stored["version"] == cache_mod._DETECTOR_CACHE_VERSION
    assert [entry["id"] for entry in stored["entries"]] == ["eval_exec"]
    assert len(issues) == 1
    assert issues[0]["detail"]["smell_id"] == "eval_exec"


@pytest.mark.parametrize(
    "payload",
    [
        {"version": 999, "fingerprint": "x", "entries": [], "total_files": 1},
        {
            "version": cache_mod._DETECTOR_CACHE_VERSION,
            "fingerprint": "x",
            "entries": "bad",
            "total_files": 1,
        },
        {
            "version": cache_mod._DETECTOR_CACHE_VERSION,
            "fingerprint": "x",
            "entries": [],
            "total_files": True,
        },
        {
            "version": cache_mod._DETECTOR_CACHE_VERSION,
            "fingerprint": "x",
            "entries": [1],
            "total_files": 1,
        },
    ],
)
def test_corrupt_smell_cache_recomputes(tmp_path, monkeypatch, payload):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {"detectors": {"smells": {"python": payload}}}

    quality_mod.phase_smells(tmp_path, _lang(review_cache))

    assert calls == [1]
    stored = review_cache["detectors"]["smells"]["python"]
    assert stored["version"] == cache_mod._DETECTOR_CACHE_VERSION
    assert stored["entries"][0]["id"] == "eval_exec"


@pytest.mark.parametrize(
    "corrupt_entries",
    [
        [{"id": "eval_exec"}],
        [{}],
    ],
)
def test_corrupt_dict_entries_with_matching_fingerprint_recompute(
    tmp_path, monkeypatch, corrupt_entries
):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    quality_mod.phase_smells(tmp_path, _lang(review_cache))
    payload = review_cache["detectors"]["smells"]["python"]
    # Keep the version and fingerprint intact while breaking the consumed shape.
    payload["entries"] = corrupt_entries

    issues, _ = quality_mod.phase_smells(tmp_path, _lang(review_cache))

    assert calls == [2]
    assert len(issues) == 1
    assert payload["entries"][0]["matches"][0]["file"] == "a.py"


def test_subdirectory_scan_fingerprints_project_relative_files(
    tmp_path, monkeypatch, set_project_root
):
    src = tmp_path / "src"
    (src / "src").mkdir(parents=True)
    (src / "a.py").write_text("eval(x)\n", encoding="utf-8")
    (src / "src" / "a.py").write_text("eval(y)\n", encoding="utf-8")
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    quality_mod.phase_smells(src, _lang(review_cache))
    (src / "a.py").write_text("eval(z)\n", encoding="utf-8")
    quality_mod.phase_smells(src, _lang(review_cache))

    assert calls == [2]


@pytest.mark.parametrize("import_line", ["from target import *\n", "from target import*\n"])
def test_excluded_star_import_target_invalidates_smell_cache(
    tmp_path, monkeypatch, set_project_root, import_line
):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text(import_line, encoding="utf-8")
    target = src / "target.py"
    target.write_text("VALUE = 1\n", encoding="utf-8")
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)
    review_cache: dict = {}

    try:
        set_exclusions(["src/target.py"])
        quality_mod.phase_smells(src, _lang(review_cache))
        target.write_text("VALUE = 2\n", encoding="utf-8")
        quality_mod.phase_smells(src, _lang(review_cache))
    finally:
        set_exclusions([])

    assert calls == [2]


def test_missing_review_cache_disables_smell_cache(tmp_path, monkeypatch):
    _write_source(tmp_path)
    calls = [0]
    _count_smells(monkeypatch, calls)
    _ruff_ok(monkeypatch)

    quality_mod.phase_smells(tmp_path, _lang(None))
    quality_mod.phase_smells(tmp_path, _lang(None))

    assert calls == [2]


def test_smells_cache_is_language_salted():
    cache: dict = {}
    python = cache_mod._smells_cache(cache, "python")
    rust = cache_mod._smells_cache(cache, "rust")
    assert python is not None and rust is not None
    assert python is not rust
    assert set(cache["detectors"]["smells"]) == {"python", "rust"}
