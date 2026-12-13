"""Schema v5: per-language scan metadata, sibling consolidation, cache v2.

Pins for the single-file state layout:

* the v4->v5 ladder folds the scalar scan fields into
  ``scan_metadata[lang]`` (idempotent; records untouched);
* a v5 document loads writable, a newer-than-v5 document loads read-only
  (forward-incompatible refusal);
* ``state-*.json`` siblings consolidate into ``state.json`` on load under
  the state lock: union by id (first wins on collision, reported), per-lang
  maps absorbed, history unioned/sorted/capped, originals rotated to
  ``.bak``, scores recomputed rather than merged;
* the detector cache is one ``cache.json`` with lang-keyed payloads and
  per-lang fingerprints (saving one language never rewrites another's
  unchanged subtree).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from amussis.base.exception_sets import ForwardIncompatibleWriteRefused
from amussis.engine._state import detector_cache as detector_cache_mod
from amussis.engine._state.merge_history import (
    _record_scan_metadata,
    refresh_scan_history_scores,
)
from amussis.engine.contracts.state_reads import lang_scan_metadata
from amussis.engine._state.schema import validate_state_invariants
from amussis.engine._state.persistence import (
    detector_cache_path,
    load_detector_cache,
    load_state,
    mutate_state,
    save_detector_cache,
    save_state,
)
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    empty_state,
    ensure_state_defaults,
    migrate_state_version,
)


def _issue(fid: str, *, lang: str | None = None, summary: str = "s") -> dict[str, Any]:
    now = "2025-01-01T00:00:00+00:00"
    item: dict[str, Any] = {
        "id": fid,
        "detector": "det",
        "file": "a.py",
        "tier": 3,
        "confidence": "medium",
        "summary": summary,
        "detail": {},
        "status": "open",
        "note": None,
        "first_seen": now,
        "last_seen": now,
        "resolved_at": None,
        "reopen_count": 0,
    }
    if lang:
        item["lang"] = lang
    return item


def _v4_doc(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "version": 4,
        "created": "2025-01-01T00:00:00+00:00",
        "last_scan": "2026-01-05T00:00:00+00:00",
        "scan_count": 7,
        "scan_path": "src",
        "stats": {},
        "work_items": {},
        "scan_metadata": {
            "source": "scan",
            "last_deferred_scan": "2026-01-06T00:00:00+00:00",
            "deferred_scans_since_boundary": 2,
        },
    }
    doc.update(overrides)
    return doc


def _entry(state: dict[str, Any], lang: str) -> dict[str, Any]:
    return state["scan_metadata"][lang]


class TestV4ToV5Ladder:
    def test_scalars_fold_under_resolved_lang_and_records_untouched(self) -> None:
        item = _issue("unused::a.py::x", lang="python")
        doc = _v4_doc(
            work_items={item["id"]: item},
            scan_history=[{"timestamp": "2026-01-05T00:00:00+00:00", "lang": "python"}],
        )

        migrate_state_version(doc)

        assert doc["version"] == 5
        assert "last_scan" not in doc
        assert "scan_count" not in doc
        assert "scan_path" not in doc
        assert _entry(doc, "python") == {
            "scan_path": "src",
            "last_scan": "2026-01-05T00:00:00+00:00",
            "scan_count": 7,
            "deferred_scans_since_boundary": 2,
            "last_deferred_scan": "2026-01-06T00:00:00+00:00",
        }
        # Reserved project-level keys stay; deferred counters leave the top level.
        assert doc["scan_metadata"]["source"] == "scan"
        assert "deferred_scans_since_boundary" not in doc["scan_metadata"]
        assert doc["work_items"][item["id"]]["id"] == item["id"]

    def test_migration_is_idempotent(self) -> None:
        from amussis.engine._state.id_migration import fold_v4_scan_scalars

        doc = _v4_doc(
            scan_history=[{"timestamp": "2026-01-05T00:00:00+00:00", "lang": "python"}]
        )
        migrate_state_version(doc)
        once = copy.deepcopy(doc)

        # Re-running the ladder step and the fold on a v5 doc is a no-op.
        migrate_state_version(doc)
        fold_v4_scan_scalars(doc)

        assert doc == once

    def test_empty_v4_doc_gets_no_entry(self) -> None:
        doc = _v4_doc(last_scan=None, scan_count=0, scan_path=None)
        doc["scan_metadata"] = {"source": "empty"}

        migrate_state_version(doc)

        assert doc["version"] == 5
        assert "last_scan" not in doc and "scan_count" not in doc
        assert doc["scan_metadata"] == {"source": "empty"}

    def test_defaults_fold_scalars_without_the_ladder(self) -> None:
        doc = _v4_doc(
            lang_capabilities={"typescript": {"status": "ok"}},
            scan_metadata={"source": "scan"},
        )

        ensure_state_defaults(doc)

        assert "scan_count" not in doc
        assert _entry(doc, "typescript")["scan_count"] == 7
        assert _entry(doc, "typescript")["scan_path"] == "src"

    def test_current_version_is_five(self) -> None:
        assert CURRENT_VERSION == 5
        assert empty_state()["version"] == 5
        assert "last_scan" not in empty_state()
        assert "scan_count" not in empty_state()


class TestForwardIncompatible:
    def test_v5_document_loads_writable(self, tmp_path: Path) -> None:
        from amussis.engine.contracts.state_reads import lang_scan_metadata

        state_path = tmp_path / "state.json"
        doc = _v4_doc(version=5)
        del doc["last_scan"], doc["scan_count"], doc["scan_path"]
        doc["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": None,
                "last_scan": "2026-01-05T00:00:00+00:00",
                "scan_count": 4,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
        }
        doc["scan_history"] = [
            {"timestamp": "2026-01-05T00:00:00+00:00", "lang": "python"}
        ]
        state_path.write_text(json.dumps(doc), encoding="utf-8")

        loaded = load_state(state_path)

        assert not loaded.get("_forward_incompatible")
        assert lang_scan_metadata(loaded, "python")["scan_count"] == 4
        save_state(loaded, state_path)  # must not refuse

    def test_newer_document_loads_read_only_and_writes_refuse(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state.json"
        doc = _v4_doc(version=CURRENT_VERSION + 1)
        state_path.write_text(json.dumps(doc), encoding="utf-8")

        loaded = load_state(state_path)

        assert loaded.get("_forward_incompatible") is True
        with pytest.raises(ForwardIncompatibleWriteRefused):
            save_state(loaded, state_path)
        with pytest.raises(ForwardIncompatibleWriteRefused):
            mutate_state(lambda s: None, state_path)


class TestRecordScanMetadata:
    def test_boundary_and_deferred_write_per_lang_entries(self) -> None:
        state = empty_state()

        _record_scan_metadata(
            state, "2026-01-01T00:00:00+00:00",
            lang="python", include_slow=True, scan_path=".",
        )
        _record_scan_metadata(
            state, "2026-01-02T00:00:00+00:00",
            lang="python", include_slow=True, scan_path="src", deferred=True,
        )
        _record_scan_metadata(
            state, "2026-01-03T00:00:00+00:00",
            lang="typescript", include_slow=False, scan_path="web",
        )

        python = _entry(state, "python")
        assert python["last_scan"] == "2026-01-01T00:00:00+00:00"
        assert python["last_deferred_scan"] == "2026-01-02T00:00:00+00:00"
        assert python["scan_count"] == 2
        assert python["deferred_scans_since_boundary"] == 1
        assert _entry(state, "typescript")["scan_count"] == 1
        assert _entry(state, "typescript")["last_scan"] == "2026-01-03T00:00:00+00:00"
        assert "last_scan" not in state and "scan_count" not in state


def _history_rows(prefix: str, count: int, lang: str) -> list[dict[str, Any]]:
    return [
        {"timestamp": f"2026-02-{index + 1:02d}T00:00:00+00:00", "lang": lang,
         "marker": f"{prefix}-{index}"}
        for index in range(count)
    ]


def _write(path: Path, doc: dict[str, Any]) -> bytes:
    raw = (json.dumps(doc) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


class TestSiblingConsolidation:
    def _seed(self, tmp_path: Path) -> tuple[Path, dict[Path, bytes]]:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        py_item = _issue("unused::a.py::x", lang="python")
        ts_item = _issue("unused::b.ts::y", lang="typescript", summary="ts")
        shared_target = _issue("review::shared", summary="target wins")
        shared_py = _issue("review::shared", summary="sibling copy")
        shared_row = {"timestamp": "2026-02-20T00:00:00+00:00", "lang": "python",
                      "marker": "dup-row"}
        target_doc: dict[str, Any] = {
            "version": 5,
            "created": "2025-01-01T00:00:00+00:00",
            "stats": {},
            "strict_score": 999.0,
            "work_items": {
                py_item["id"]: py_item,
                shared_target["id"]: shared_target,
            },
            "potentials": {"python": {"det_a": 10}},
            "scan_completeness": {"python": "full"},
            "scan_metadata": {
                "source": "scan",
                "python": {
                    "scan_path": ".",
                    "last_scan": "2026-01-05T00:00:00+00:00",
                    "scan_count": 3,
                    "deferred_scans_since_boundary": 0,
                    "last_deferred_scan": None,
                },
            },
            "scan_history": [shared_row] + _history_rows("t", 9, "python"),
        }
        python_doc = _v4_doc(
            strict_score=42.0,
            work_items={
                _issue("unused::c.py::z", lang="python")["id"]: _issue(
                    "unused::c.py::z", lang="python"),
                shared_py["id"]: shared_py,
            },
            potentials={"python": {"det_a": 99}, "typescript": {"det_b": 5}},
            codebase_metrics={"python": {"total_files": 5}},
            scan_completeness={"python": "fast", "typescript": "full"},
            lang_capabilities={"python": {"status": "ok"}},
            scan_history=[shared_row] + _history_rows("p", 9, "python"),
        )
        typescript_doc = _v4_doc(
            work_items={ts_item["id"]: ts_item},
            codebase_metrics={"typescript": {"total_files": 2}},
            scan_history=_history_rows("s", 5, "typescript"),
        )
        originals = {
            target: _write(target, target_doc),
            state_dir / "state-python.json": _write(
                state_dir / "state-python.json", python_doc),
            state_dir / "state-typescript.json": _write(
                state_dir / "state-typescript.json", typescript_doc),
        }
        return target, originals

    def test_load_consolidates_siblings(self, tmp_path: Path, capsys) -> None:
        target, originals = self._seed(tmp_path)
        state_dir = target.parent

        loaded = load_state(target)
        err = capsys.readouterr().err

        items = loaded["work_items"]
        assert set(items) == {
            "unused::a.py::x", "unused::c.py::z", "unused::b.ts::y", "review::shared",
        }
        # Collision: first (target) record kept, count reported, nothing silent.
        assert items["review::shared"]["summary"] == "target wins"
        assert err.count("Consolidated") == 1
        assert "1 collision" in err
        # Per-lang maps: target wins per key, siblings fill the rest.
        assert loaded["potentials"] == {"python": {"det_a": 10}, "typescript": {"det_b": 5}}
        assert loaded["codebase_metrics"] == {
            "python": {"total_files": 5}, "typescript": {"total_files": 2}}
        assert loaded["scan_completeness"] == {"python": "full", "typescript": "full"}
        assert set(loaded["lang_capabilities"]) == {"python"}
        # Scan metadata: target python entry first; typescript absorbed from the
        # v4 sibling's scalars under its file language.
        assert _entry(loaded, "python")["scan_count"] == 3
        assert _entry(loaded, "typescript")["scan_count"] == 7
        assert "last_scan" not in loaded and "scan_count" not in loaded
        # History: unioned, de-duplicated, sorted, capped at 20.
        history = loaded["scan_history"]
        assert len(history) == 20
        stamps = [row["timestamp"] for row in history]
        assert stamps == sorted(stamps)
        assert sum(row.get("marker") == "dup-row" for row in history) == 1
        # Scores are never merged from a sibling; stats recompute whole-doc
        # over the union at the consolidating save.
        assert loaded.get("strict_score") != 42.0
        assert loaded["stats"]["total"] == 4
        # Originals rotated to .bak after the consolidated write succeeded.
        for sibling in ("state-python.json", "state-typescript.json"):
            assert not (state_dir / sibling).exists()
            bak = state_dir / sibling.replace(".json", ".json.bak")
            assert bak.read_bytes() == originals[state_dir / sibling]
        on_disk = json.loads(target.read_text(encoding="utf-8"))
        assert set(on_disk["work_items"]) == set(items)

        # A second load finds no siblings: no churn, no collision report.
        load_state(target)
        assert "collision" not in capsys.readouterr().err.lower()

    def test_consolidation_inside_a_mutation_persists_and_rotates(
        self, tmp_path: Path
    ) -> None:
        target, _ = self._seed(tmp_path)

        def bump(state: dict[str, Any]) -> None:
            state["tool_version"] = "consolidation-test"

        mutate_state(bump, target)

        on_disk = json.loads(target.read_text(encoding="utf-8"))
        assert "unused::b.ts::y" in on_disk["work_items"]
        assert on_disk["tool_version"] == "consolidation-test"
        assert not (target.parent / "state-python.json").exists()
        assert (target.parent / "state-python.json.bak").exists()

    def test_explicit_per_lang_load_does_not_consolidate(
        self, tmp_path: Path, capsys
    ) -> None:
        target, _ = self._seed(tmp_path)
        sibling = target.parent / "state-python.json"

        loaded = load_state(sibling)

        assert set(loaded["work_items"]) == {"unused::c.py::z", "review::shared"}
        assert sibling.exists()
        assert (target.parent / "state-typescript.json").exists()
        assert "collision" not in capsys.readouterr().err.lower()

    def test_consolidation_without_existing_single_doc(
        self, tmp_path: Path
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        only = _v4_doc(work_items={"unused::a.py::x": _issue("unused::a.py::x", lang="python")})
        _write(state_dir / "state-python.json", only)

        loaded = load_state(state_dir / "state.json")

        assert set(loaded["work_items"]) == {"unused::a.py::x"}
        assert _entry(loaded, "python")["scan_count"] == 7
        assert (state_dir / "state-python.json.bak").exists()
        assert (state_dir / "state.json").exists()


class TestDetectorCacheV2:
    def test_every_state_stem_pairs_with_single_cache_json(
        self, tmp_path: Path
    ) -> None:
        for name in ("state.json", "state-python.json", "pinned.json"):
            assert detector_cache_path(tmp_path / name) == tmp_path / "cache.json"

    def test_lang_keyed_payload_and_per_lang_fingerprints(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state.json"
        py = {"dupes": {"python": {"fingerprint": "py1"}}}
        ts = {"dupes": {"typescript": {"fingerprint": "ts1"}}}

        fp_py = save_detector_cache(state_path, py, lang="python")
        fp_ts = save_detector_cache(state_path, ts, lang="typescript")

        envelope = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
        assert envelope["version"] == 2
        # Stored language-first: {lang: {detector: payload}}.
        assert envelope["detectors"] == {
            "python": {"dupes": {"fingerprint": "py1"}},
            "typescript": {"dupes": {"fingerprint": "ts1"}},
        }
        assert envelope["fingerprints"] == {"python": fp_py, "typescript": fp_ts}
        assert load_detector_cache(state_path, lang="python") == (py, fp_py)
        assert load_detector_cache(state_path, lang="typescript") == (ts, fp_ts)
        assert load_detector_cache(state_path, lang="rust") == ({}, "")

    def test_unchanged_lang_subtree_skips_write(self, tmp_path: Path, monkeypatch) -> None:
        state_path = tmp_path / "state.json"
        py = {"dupes": {"python": {"fingerprint": "py1"}}}
        ts = {"dupes": {"typescript": {"fingerprint": "ts1"}}}
        fp_py = save_detector_cache(state_path, py, lang="python")
        save_detector_cache(state_path, ts, lang="typescript")

        writes: list[Path] = []
        real = detector_cache_mod.safe_write_text

        def counting(path, content, **kwargs):
            writes.append(Path(path))
            return real(path, content, **kwargs)

        monkeypatch.setattr(detector_cache_mod, "safe_write_text", counting)
        again = save_detector_cache(
            state_path, py, lang="python", previous_fingerprint=fp_py)
        assert again == fp_py
        assert writes == []

        changed = {"dupes": {"python": {"fingerprint": "py2"}}}
        new_fp = save_detector_cache(
            state_path, changed, lang="python", previous_fingerprint=fp_py)
        assert new_fp != fp_py
        assert writes == [tmp_path / "cache.json"]
        # The other language's subtree survived the rewrite untouched.
        assert load_detector_cache(state_path, lang="typescript") == (
            ts, envelope_fp_ts(tmp_path))

    def test_old_per_lang_cache_files_are_orphaned_silently(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "cache-python.json").write_text(
            '{"version": 1, "fingerprint": "old", "detectors": {}}',
            encoding="utf-8",
        )
        state_path = tmp_path / "state-python.json"

        save_detector_cache(state_path, {"dupes": {"python": {}}}, lang="python")

        assert (tmp_path / "cache-python.json").exists()  # never deleted
        assert (tmp_path / "cache.json").exists()
        assert load_detector_cache(state_path, lang="python") == (
            {"dupes": {"python": {}}},
            envelope_fingerprints(tmp_path)["python"],
        )


class TestCacheProductionShape:
    """The real scan path: ``state.json`` + no lang argument anywhere."""

    def test_default_path_no_lang_saves_per_lang_and_merges_on_load(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state_path = tmp_path / "state.json"
        py = {"dupes": {"python": {"a.py": 1}}}
        ts = {"dupes": {"typescript": {"b.ts": 2}}}

        fp_py = save_detector_cache(state_path, py)
        envelope = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
        assert set(envelope["detectors"]) == {"python"}  # never a "" key

        # A typescript save carrying the stale pre-python fingerprint must
        # write its own subtree without dropping python's.
        save_detector_cache(state_path, ts, previous_fingerprint=fp_py)
        merged, _fp = load_detector_cache(state_path)
        assert merged == {"dupes": {"python": {"a.py": 1}, "typescript": {"b.ts": 2}}}

        # Lang-filtered load transposes just that subtree back.
        only_py, _ = load_detector_cache(state_path, lang="python")
        assert only_py == py

        # Unchanged python payload with the current fingerprint: no rewrite.
        writes: list[Path] = []
        real = detector_cache_mod.safe_write_text

        def counting(path, content, **kwargs):
            writes.append(Path(path))
            return real(path, content, **kwargs)

        monkeypatch.setattr(detector_cache_mod, "safe_write_text", counting)
        _merged, current_fp = load_detector_cache(state_path)
        again = save_detector_cache(state_path, py, previous_fingerprint=current_fp)
        assert again == current_fp
        assert writes == []


class TestLangKeyCasing:
    def test_writer_and_reader_normalize_language_keys(self) -> None:
        state = empty_state()
        _record_scan_metadata(
            state, now="2026-01-01T00:00:00+00:00", lang=" Python ",
            include_slow=True, scan_path=None, deferred=False,
        )
        assert set(state["scan_metadata"]) >= {"python"}
        assert lang_scan_metadata(state, "PYTHON")["scan_count"] == 1
        assert lang_scan_metadata(state, None) == {}


class TestPerLangValidation:
    def test_negative_entry_count_is_refused_by_the_validator(self) -> None:
        state = empty_state()
        state["scan_metadata"]["python"] = {  # type: ignore[typeddict-item]
            "scan_path": None,
            "last_scan": None,
            "scan_count": -1,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        }
        with pytest.raises(ValueError):
            validate_state_invariants(state)

    def test_save_coerces_negative_entry_count_like_other_counts(
        self, tmp_path: Path
    ) -> None:
        # The door normalizes before validating (the non-finite guard
        # contract): a mutator's negative count lands as 0, not a crash.
        state = empty_state()
        state["scan_metadata"]["python"] = {  # type: ignore[typeddict-item]
            "scan_path": None,
            "last_scan": None,
            "scan_count": -1,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        }
        path = tmp_path / "state.json"
        save_state(state, path)
        assert _entry(load_state(path), "python")["scan_count"] == 0


class TestRefreshScoping:
    def test_other_languages_timestamp_does_not_refresh_row(self) -> None:
        state = empty_state()
        state["scan_history"] = [
            {"timestamp": "2026-01-01T00:00:00+00:00", "lang": "typescript",
             "objective_score": 42.0}
        ]
        state["scan_metadata"]["python"] = {  # type: ignore[typeddict-item]
            "scan_path": None,
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_count": 1,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        }
        refresh_scan_history_scores(state)
        assert state["scan_history"][0]["objective_score"] == 42.0


class TestInvalidSiblingSkipped:
    def test_unreadable_sibling_left_in_place_others_merge(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        bad = state_dir / "state-ruby.json"
        bad.write_text("{ not json at all", encoding="utf-8")
        future = state_dir / "state-typescript.json"
        future.write_text(
            json.dumps({"version": 99, "work_items": {}}), encoding="utf-8"
        )
        good = state_dir / "state-python.json"
        good_doc = _v4_doc(
            work_items={"unused::a.py::x": _issue("unused::a.py::x", lang="python")}
        )
        good.write_text(json.dumps(good_doc), encoding="utf-8")
        (state_dir / "state.json").write_text(
            json.dumps(_v4_doc()), encoding="utf-8"
        )

        loaded = load_state(state_dir / "state.json")

        assert "unused::a.py::x" in loaded["work_items"]
        assert bad.exists() and not (state_dir / "state-ruby.json.bak").exists()
        assert future.exists() and not (
            state_dir / "state-typescript.json.bak"
        ).exists()
        assert not good.exists()  # merged source rotated away


class TestUnknownBucketAbsorbsOnBoundary:
    def test_boundary_merge_zeroes_unknown_deferred_but_not_other_langs(
        self, tmp_path: Path
    ) -> None:
        from amussis.engine._plan.operations.workflow_resolution import (
            lifecycle_scan_count,
        )
        from amussis.engine._state.merge import MergeScanOptions, merge_scan

        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        doc: dict[str, Any] = {
            "version": 4,
            "created": "2025-01-01T00:00:00+00:00",
            "last_scan": "2026-01-05T00:00:00+00:00",
            "scan_count": 3,
            "scan_path": "src",
            "scan_metadata": {
                "source": "scan",
                "deferred_scans_since_boundary": 1,
                "measure_only_scans_since_baseline": 1,
            },
            "work_items": {},
            "stats": {},
        }
        path = state_dir / "state.json"
        path.write_text(json.dumps(doc), encoding="utf-8")

        state = load_state(path)
        unknown = _entry(state, "unknown")
        assert unknown["scan_count"] == 3
        assert unknown["deferred_scans_since_boundary"] == 1

        # A live rust ledger mid-cycle: a python boundary must not reset it.
        state["scan_metadata"]["rust"] = {  # type: ignore[typeddict-item]
            "scan_path": None,
            "last_scan": "2026-01-04T00:00:00+00:00",
            "scan_count": 2,
            "deferred_scans_since_boundary": 2,
            "last_deferred_scan": "2026-01-06T00:00:00+00:00",
        }

        merge_scan(state, [], MergeScanOptions(lang="python"))

        # The orphaned unknown bucket's pre-migration deferred history is
        # pre-boundary once any boundary merge passes; rust's live pending
        # defers (counted since rust's own last boundary) stay untouched.
        assert _entry(state, "unknown")["deferred_scans_since_boundary"] == 0
        assert _entry(state, "rust")["deferred_scans_since_boundary"] == 2
        # raw = 3 unknown + 2 rust + 1 python = 6; folded = 6 - 2 rust.
        assert lifecycle_scan_count(state) == 4


class TestDocLevelKeyClasses:
    """Audit keys union, user keys fill-missing, per-scan analytics drop."""

    def test_legacy_sibling_audit_and_user_keys_survive_consolidation(
        self, tmp_path: Path
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target_doc = _v4_doc(
            subjective_assessments={"naming": {"score": 80, "source": "target"}},
            attestation_log=[{"action": "target-attest"}],
            assessment_import_audit=[{"import_id": "target-import"}],
            runner_usage={"batch1": {"runner": "target-runner"}},
            reminder_history={"low": 3},
        )
        sibling_doc = _v4_doc(
            subjective_assessments={
                "naming": {"score": 10, "source": "sibling"},
                "contracts": {"score": 70, "source": "sibling"},
            },
            attestation_log=[{"action": "sibling-attest"}],
            assessment_import_audit=[{"import_id": "sibling-import"}],
            runner_usage={
                "batch1": {"runner": "sibling-runner"},
                "batch2": {"runner": "sibling-runner-2"},
            },
            dimension_coverage={"python": {"detectors": {}}},
            dimension_scores={"naming": {"score": 1}},
            lang_capabilities={"python": {"status": "ok"}},
            concern_dismissals={"c1": {"by": "sibling"}},
            dimension_contexts={"contracts": {"insight": "sibling-ctx"}},
            scan_coverage={"python": {"files": 4}},
            reminder_history={"low": 5, "stale": 9},
        )
        (state_dir / "state.json").write_text(
            json.dumps(target_doc), encoding="utf-8"
        )
        (state_dir / "state-python.json").write_text(
            json.dumps(sibling_doc), encoding="utf-8"
        )

        loaded = load_state(state_dir / "state.json")

        # Audit/history class: appended after the target's, in order.
        assert loaded["attestation_log"] == [
            {"action": "target-attest"}, {"action": "sibling-attest"}]
        assert loaded["assessment_import_audit"] == [
            {"import_id": "target-import"}, {"import_id": "sibling-import"}]
        assert loaded["runner_usage"]["batch1"] == {"runner": "target-runner"}
        assert loaded["runner_usage"]["batch2"] == {"runner": "sibling-runner-2"}
        # User-owned class: target-first per key, sibling fills the rest.
        assert loaded["subjective_assessments"]["naming"]["source"] == "target"
        assert loaded["subjective_assessments"]["contracts"]["score"] == 70
        # Per-scan analytics class: sibling copies dropped, never adopted.
        assert not loaded.get("dimension_coverage")
        assert loaded.get("dimension_scores", {}).get("naming") != {"score": 1}
        # lang_capabilities is lang-keyed (disjoint by construction): the
        # sibling's per-language row fills in like potentials/metrics.
        assert loaded["lang_capabilities"] == {"python": {"status": "ok"}}
        # Reviewer/user stores fill missing keys; scan_coverage is per-lang.
        assert loaded["concern_dismissals"] == {"c1": {"by": "sibling"}}
        assert loaded["dimension_contexts"] == {"contracts": {"insight": "sibling-ctx"}}
        assert loaded["scan_coverage"] == {"python": {"files": 4}}
        # Reminder counters take the max per key (never the stale value).
        assert loaded["reminder_history"] == {"low": 5, "stale": 9}

    def test_audit_append_is_idempotent_under_remerge(self) -> None:
        from amussis.engine._state.state_consolidation import (
            merge_sibling_documents,
        )

        target: dict[str, Any] = {
            "work_items": {},
            "scan_metadata": {"source": "scan"},
            "attestation_log": [{"action": "a1"}],
            "assessment_import_audit": [{"import_id": "i1"}],
        }
        source = (
            Path("state-python.json"),
            {
                "work_items": {},
                "attestation_log": [{"action": "a1"}, {"action": "a2"}],
                "assessment_import_audit": [{"import_id": "i2"}],
            },
        )
        merge_sibling_documents(target, [source])
        merge_sibling_documents(target, [source])
        assert target["attestation_log"] == [{"action": "a1"}, {"action": "a2"}]
        assert target["assessment_import_audit"] == [
            {"import_id": "i1"}, {"import_id": "i2"}]


class TestScoreCarry:
    """Persisted scores fill-missing bridge the pre-scan window."""

    def test_sole_sibling_scores_survive_load(self, tmp_path: Path) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        sibling = _v4_doc(
            work_items={"unused::a.py::x": _issue("unused::a.py::x", lang="python")},
            potentials={"python": {"unused": 20}},
            dimension_scores={
                "Naming quality": {
                    "score": 90, "strict": 90, "verified_strict_score": 90,
                    "checks": 1, "detectors": {},
                }
            },
            overall_score=90, objective_score=90,
            strict_score=85, verified_strict_score=85,
            config={"needs_rescan": True},
            scan_history=[
                {"timestamp": "2026-01-05T00:00:00+00:00", "lang": "python"}
            ],
        )
        (state_dir / "state-python.json").write_text(
            json.dumps(sibling), encoding="utf-8"
        )

        loaded = load_state(state_dir / "state.json")

        assert loaded["overall_score"] != 0
        assert "Naming quality" in loaded["dimension_scores"]
        assert loaded["config"]["needs_rescan"] is True
        assert not (state_dir / "state-python.json").exists()
        assert (state_dir / "state-python.json.bak").exists()

    def test_merge_fills_only_missing_scores(self) -> None:
        from amussis.engine._state.state_consolidation import (
            merge_sibling_documents,
        )

        source_doc = {
            "work_items": {},
            "overall_score": 90, "objective_score": 90,
            "strict_score": 85, "verified_strict_score": 85,
            "dimension_scores": {"Naming quality": {"score": 90}},
            "config": {"needs_rescan": True},
        }
        target: dict[str, Any] = {
            "work_items": {},
            "overall_score": 0, "strict_score": 0,
            "dimension_scores": {},
        }
        merge_sibling_documents(target, [(Path("state-python.json"), source_doc)])
        assert target["overall_score"] == 90
        assert target["strict_score"] == 85
        assert target["dimension_scores"] == {"Naming quality": {"score": 90}}
        assert target["config"]["needs_rescan"] is True
        assert "needs_rescan" not in target

        owned: dict[str, Any] = {
            "work_items": {},
            "overall_score": 55, "strict_score": 50,
            "dimension_scores": {"Naming quality": {"score": 55}},
            "config": {"needs_rescan": True},
        }
        merge_sibling_documents(owned, [(Path("state-python.json"), source_doc)])
        assert owned["overall_score"] == 55
        assert owned["strict_score"] == 50
        assert owned["dimension_scores"]["Naming quality"]["score"] == 55

        nan_source = dict(source_doc, strict_score=float("nan"))
        nan_target: dict[str, Any] = {"work_items": {}, "strict_score": 0}
        merge_sibling_documents(
            nan_target, [(Path("state-python.json"), nan_source)]
        )
        assert not nan_target["strict_score"]


def envelope_fp_ts(tmp_path: Path) -> str:
    return envelope_fingerprints(tmp_path)["typescript"]


def envelope_fingerprints(tmp_path: Path) -> dict[str, str]:
    envelope = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    return envelope["fingerprints"]
