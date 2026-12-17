"""Schema v5: per-language scan metadata, sibling consolidation, cache v2.

Pins for the single-file state layout:

* the v4->v5 ladder folds the scalar scan fields into
  ``scan_metadata[lang]`` (idempotent; records untouched);
* a v5 document loads writable, a newer-than-v5 document loads read-only
  (forward-incompatible refusal);
* ``state-*.json`` siblings consolidate into ``state.json`` on load under
  the state lock: union by id (first wins in the merged view; a differing
  collision blocks rotation of its source and is named on stderr, while
  deep-equal records rotate normally), per-lang maps absorbed, history
  unioned/sorted/capped, clean originals rotated to ``.bak``, scores
  recomputed rather than merged;
* the detector cache is one ``cache.json`` with lang-keyed payloads and
  per-lang fingerprints (saving one language never rewrites another's
  unchanged subtree).
"""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from amussis.base.exception_sets import ForwardIncompatibleWriteRefused
from amussis.engine._state import detector_cache as detector_cache_mod
from amussis.engine._state import state_consolidation as consolidation_mod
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
    mutate_state_and_plan,
    save_detector_cache,
    save_state,
)
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    empty_state,
    ensure_state_defaults,
    migrate_state_version,
)
from amussis.engine.plan_state import load_plan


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

        assert doc["version"] == 7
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

        assert doc["version"] == 7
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

    def test_current_version_is_seven(self) -> None:
        assert CURRENT_VERSION == 7
        assert empty_state()["version"] == 7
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
        before = state_path.read_bytes()
        with pytest.raises(ForwardIncompatibleWriteRefused):
            save_state(loaded, state_path)
        with pytest.raises(ForwardIncompatibleWriteRefused):
            mutate_state(lambda s: None, state_path)
        calls: list[tuple[object, object]] = []
        with pytest.raises(ForwardIncompatibleWriteRefused):
            mutate_state_and_plan(lambda state, plan: calls.append((state, plan)), state_path)
        assert calls == []
        assert state_path.read_bytes() == before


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
        # Differing collision: first (target) record kept in the merged
        # view, but the python sibling is NOT rotated — its differing
        # records (work item + per-lang entries) survive on disk and the
        # colliding ids are named on stderr. Nothing is silently dropped.
        assert items["review::shared"]["summary"] == "target wins"
        assert "state-python.json" in err
        assert "review::shared" in err
        assert "potentials:python" in err
        assert err.count("scan_metadata:python") == 1
        # Per-lang maps: target wins per key, siblings fill the rest.
        # Legacy ints arrive wrapped as incomplete v6 records on load.
        assert loaded["potentials"]["python"]["det_a"]["value"] == 10
        assert loaded["potentials"]["python"]["det_a"]["complete"] is False
        assert loaded["potentials"]["typescript"]["det_b"]["value"] == 5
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
        # The clean typescript sibling rotated to .bak after the
        # consolidated write succeeded; the blocked python sibling stays.
        assert not (state_dir / "state-typescript.json").exists()
        ts_bak = state_dir / "state-typescript.json.bak"
        assert ts_bak.read_bytes() == originals[state_dir / "state-typescript.json"]
        assert (state_dir / "state-python.json").exists()
        assert not (state_dir / "state-python.json.bak").exists()
        on_disk = json.loads(target.read_text(encoding="utf-8"))
        assert set(on_disk["work_items"]) == set(items)

        # A second load re-flags the still-blocked python sibling (nothing
        # was consumed); the rotated typescript sibling is gone for good.
        load_state(target)
        err2 = capsys.readouterr().err
        assert "state-python.json" in err2
        assert "review::shared" in err2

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
        # Held-lock consolidation: the clean typescript sibling rotates
        # with the transaction; the differing-collision python sibling
        # is blocked and stays on disk.
        assert (target.parent / "state-python.json").exists()
        assert not (target.parent / "state-python.json.bak").exists()
        assert not (target.parent / "state-typescript.json").exists()
        assert (target.parent / "state-typescript.json.bak").exists()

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


class TestChangedSiblingIsLeftForNextLoad:
    """A writer that ignored the lock between merge and rotation.

    The sibling bytes at rotation time differ from the bytes that were
    merged, so the rotation must leave the file in place — rotating it
    would move the unmerged update into ``.bak`` and lose it.
    """

    def _seed_clean_sibling(self, tmp_path: Path) -> tuple[Path, Path, bytes]:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        _write(target, _v4_doc())
        _write(
            sibling,
            _v4_doc(
                work_items={"unused::a.py::x": _issue("unused::a.py::x", lang="python")}
            ),
        )
        concurrent_doc = _v4_doc(
            work_items={"unused::b.py::y": _issue("unused::b.py::y", lang="python")}
        )
        concurrent_raw = (json.dumps(concurrent_doc) + "\n").encode("utf-8")
        return target, sibling, concurrent_raw

    def test_update_written_after_the_merge_read_is_not_rotated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from amussis.engine._state import state_consolidation as cons_mod

        target, sibling, concurrent_raw = self._seed_clean_sibling(tmp_path)
        real_merge = cons_mod.merge_sibling_documents

        def racing_merge(state: dict[str, Any], sources: Any) -> Any:
            outcome = real_merge(state, sources)
            sibling.write_bytes(concurrent_raw)
            return outcome

        monkeypatch.setattr(cons_mod, "merge_sibling_documents", racing_merge)

        loaded = load_state(target)

        # The original sibling merged; the racing update was not merged
        # yet, but it is still at the sibling path (not rotated away).
        assert "unused::a.py::x" in loaded["work_items"]
        assert "unused::b.py::y" not in loaded["work_items"]
        assert sibling.read_bytes() == concurrent_raw
        assert not (target.parent / "state-python.json.bak").exists()

        monkeypatch.undo()
        reloaded = load_state(target)
        assert "unused::b.py::y" in reloaded["work_items"]
        assert not sibling.exists()
        assert (target.parent / "state-python.json.bak").read_bytes() == concurrent_raw

    def test_update_written_during_a_mutation_is_not_rotated_on_drain(
        self, tmp_path: Path
    ) -> None:
        target, sibling, concurrent_raw = self._seed_clean_sibling(tmp_path)

        def bump(state: dict[str, Any]) -> None:
            # A writer ignoring the lock updates the sibling while the
            # transaction that merged it is still running.
            sibling.write_bytes(concurrent_raw)
            state["tool_version"] = "changed-sibling-test"

        mutate_state(bump, target)

        assert sibling.read_bytes() == concurrent_raw
        assert not (target.parent / "state-python.json.bak").exists()

    def test_plain_load_rotates_sibling_before_state_lock_release(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A plain (unlocked) load consolidates through a mutate door;
        # the sibling rotation must happen inside that door's state
        # lock, after the merged write — not after the lock comes off,
        # where a lock-respecting writer could still replace the
        # sibling between merge and rotation.
        from amussis.engine._state import state_consolidation as cons_mod

        target, sibling, _concurrent_raw = self._seed_clean_sibling(tmp_path)
        real_rotate = cons_mod._rotate_source
        lock_held_at_rotation: list[bool] = []

        def recording_rotate(*args: Any, **kwargs: Any) -> bool:
            lock_held_at_rotation.append(cons_mod._state_lock_held(target))
            return bool(real_rotate(*args, **kwargs))

        monkeypatch.setattr(cons_mod, "_rotate_source", recording_rotate)

        loaded = load_state(target)

        assert "unused::a.py::x" in loaded["work_items"]
        assert lock_held_at_rotation == [True]
        assert not sibling.exists()
        assert (target.parent / "state-python.json.bak").exists()

    def test_failed_consolidating_door_drops_queued_rotation_for_retry(
        self, tmp_path: Path
    ) -> None:
        # The consolidating door merges (queueing the rotation) and
        # then fails before its write/drain. The queued rotation must
        # be dropped with the abandoned transaction — a stranded queue
        # entry would suppress re-queueing on the retry load and the
        # sibling would never rotate.
        from amussis.engine._state import state_consolidation as cons_mod

        target, sibling, _concurrent_raw = self._seed_clean_sibling(tmp_path)
        sibling_bytes = sibling.read_bytes()

        def failing_door(fn: Any, path: Path) -> None:
            fn(json.loads(target.read_text(encoding="utf-8")))
            raise RuntimeError("door failed after merge")

        def unused_load(path: Path) -> dict[str, Any]:
            raise AssertionError("plain load must not run after a failed door")

        result = cons_mod.consolidate_on_load(
            target,
            load_plain=unused_load,
            mutate=failing_door,
        )

        assert result is None
        assert cons_mod.pending_rotation_mark() == 0
        assert sibling.read_bytes() == sibling_bytes
        assert not (target.parent / "state-python.json.bak").exists()

        loaded = load_state(target)
        assert "unused::a.py::x" in loaded["work_items"]
        assert not sibling.exists()
        assert (target.parent / "state-python.json.bak").exists()

    def test_raising_mutator_drops_queued_rotation_for_retry(
        self, tmp_path: Path
    ) -> None:
        # Held-lock load queues the rotation, then the caller's
        # mutator raises before the door's drain. The stranded queue
        # entry must be dropped at lock exit so the retry load can
        # re-queue and rotate instead of skipping the path forever.
        from amussis.engine._state import state_consolidation as cons_mod

        target, sibling, _concurrent_raw = self._seed_clean_sibling(tmp_path)

        def bump_then_raise(state: dict[str, Any]) -> None:
            raise RuntimeError("mutator failed")

        with pytest.raises(RuntimeError, match="mutator failed"):
            mutate_state(bump_then_raise, target)

        assert cons_mod.pending_rotation_mark() == 0
        assert sibling.exists()
        assert not (target.parent / "state-python.json.bak").exists()

        loaded = load_state(target)
        assert "unused::a.py::x" in loaded["work_items"]
        assert not sibling.exists()
        assert (target.parent / "state-python.json.bak").exists()

    def test_raising_paired_mutator_drops_queued_rotation_for_retry(
        self, tmp_path: Path
    ) -> None:
        from amussis.engine._state import state_consolidation as cons_mod

        target, sibling, _concurrent_raw = self._seed_clean_sibling(tmp_path)

        def fail(state: dict[str, Any], plan: dict[str, Any]) -> None:
            raise RuntimeError("paired mutator failed")

        with pytest.raises(RuntimeError, match="paired mutator failed"):
            mutate_state_and_plan(fail, target)

        assert cons_mod.pending_rotation_mark() == 0
        assert sibling.exists()
        assert not (target.parent / "state-python.json.bak").exists()

        loaded = load_state(target)
        assert "unused::a.py::x" in loaded["work_items"]
        assert (target.parent / "state-python.json.bak").exists()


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

    def test_oversized_sibling_skipped_and_left_in_place(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ) -> None:
        """Past the read cap, a sibling is skipped (never merged) and
        left on disk, warned by name — never parsed from a prefix."""
        assert consolidation_mod._SIBLING_MAX_BYTES == 64 * 1024 * 1024
        monkeypatch.setattr(consolidation_mod, "_SIBLING_MAX_BYTES", 32)
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        sibling = state_dir / "state-rust.json"
        payload = json.dumps(
            {"work_items": {"unused::a.py::x": {}}, "pad": "y" * 64}
        )
        sibling.write_text(payload, encoding="utf-8")

        with caplog.at_level(logging.WARNING, logger=consolidation_mod.__name__):
            document, digest = consolidation_mod._read_source(sibling)

        assert document is None
        assert digest == ""
        assert sibling.read_text(encoding="utf-8") == payload
        assert "state-rust.json" in caplog.text

    def test_oversized_sibling_not_rotated_on_recheck(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ) -> None:
        """Rotation recheck past the cap leaves the file in place:
        oversized bytes are not digest-equal rotation candidates."""
        monkeypatch.setattr(consolidation_mod, "_SIBLING_MAX_BYTES", 32)
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        sibling = state_dir / "state-rust.json"
        payload = json.dumps({"pad": "y" * 64})
        sibling.write_text(payload, encoding="utf-8")
        expected = consolidation_mod._source_digest(b"small original")

        with caplog.at_level(logging.WARNING, logger=consolidation_mod.__name__):
            rotated = consolidation_mod._rotate_source(sibling, expected)

        assert rotated is False
        assert sibling.read_text(encoding="utf-8") == payload
        assert [p.name for p in state_dir.iterdir()] == ["state-rust.json"]
        assert "state-rust.json" in caplog.text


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
        from amussis.engine._state.sibling_merge import (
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
        from amussis.engine._state.sibling_merge import (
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


class TestDifferingCollisionBlocksRotation:
    """A differing collision must not silently discard a disposition.

    The sibling carrying the loser record stays on disk (never rotated),
    the colliding ids are named on stderr, and non-colliding material
    still consolidates. Identical records are not collisions at all.
    """

    def _seed_collision(self, tmp_path: Path) -> tuple[Path, Path]:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        issue_id = "unused::src/a.py::x"
        target_rec = _issue(issue_id, lang="python", summary="older open")
        sibling_rec = _issue(issue_id, lang="python", summary="newer wontfix")
        sibling_rec["status"] = "wontfix"
        sibling_rec["note"] = "accepted risk, see ticket"
        sibling_rec["last_seen"] = "2026-02-01T00:00:00+00:00"
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        _write(target, _v4_doc(work_items={issue_id: target_rec}))
        _write(
            sibling,
            _v4_doc(
                work_items={
                    issue_id: sibling_rec,
                    "unused::src/b.py::y": _issue(
                        "unused::src/b.py::y", lang="python"
                    ),
                }
            ),
        )
        return target, sibling

    def test_raising_mutator_restores_blocked_reporting_for_retry(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # A transaction that reports a blocked sibling and then raises must
        # not carry the reported mark into the next transaction: the
        # contract is that the next load re-flags collisions still on disk,
        # and an abandoned transaction changed nothing on disk.
        target, _sibling = self._seed_collision(tmp_path)

        def fail(state: dict[str, Any]) -> None:
            raise RuntimeError("mutator failed")

        with pytest.raises(RuntimeError, match="mutator failed"):
            mutate_state(fail, target)
        first_err = capsys.readouterr().err
        assert "state-python.json" in first_err

        # Retry inside a held lock: the blocked sibling is still on disk
        # and unconsumed, so the warning must fire again — not stay
        # suppressed by the mark the abandoned transaction left behind.
        mutate_state(lambda state: None, target)
        retry_err = capsys.readouterr().err
        assert "state-python.json" in retry_err

    def test_status_varying_collision_preserves_sibling(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        target, sibling = self._seed_collision(tmp_path)

        loaded = load_state(target)
        err = capsys.readouterr().err

        # Non-colliding material consolidates; the target record wins in
        # the merged view, but the sibling disposition survives on disk.
        assert "unused::src/b.py::y" in loaded["work_items"]
        assert loaded["work_items"]["unused::src/a.py::x"]["status"] == "open"
        assert sibling.exists()
        assert not (tmp_path / ".amussis" / "state-python.json.bak").exists()
        on_disk_sibling = json.loads(sibling.read_text(encoding="utf-8"))
        loser = on_disk_sibling["work_items"]["unused::src/a.py::x"]
        assert loser["status"] == "wontfix"
        assert loser["note"] == "accepted risk, see ticket"
        # Exactly where the collision is, named for the operator.
        assert "state-python.json" in err
        assert "unused::src/a.py::x" in err

        # Nothing was consumed: the next load re-flags the same collision.
        load_state(target)
        err2 = capsys.readouterr().err
        assert "unused::src/a.py::x" in err2
        assert sibling.exists()

    def test_per_lang_differing_collision_blocks_rotation(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        _write(target, _v4_doc(potentials={"python": {"det": 1}}))
        _write(
            sibling,
            _v4_doc(
                potentials={
                    "python": {"det": 2},
                    "typescript": {"det": 3},
                }
            ),
        )

        loaded = load_state(target)
        err = capsys.readouterr().err

        assert loaded["potentials"]["python"]["det"]["value"] == 1
        assert loaded["potentials"]["typescript"]["det"]["value"] == 3
        assert sibling.exists()
        assert "state-python.json" in err
        assert "potentials" in err
        assert "python" in err

    def test_scan_metadata_differing_collision_blocks_rotation(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        target_doc = _v4_doc(
            scan_metadata={
                "source": "scan",
                "python": {
                    "scan_path": ".",
                    "last_scan": "2026-01-05T00:00:00+00:00",
                    "scan_count": 3,
                    "deferred_scans_since_boundary": 0,
                    "last_deferred_scan": None,
                },
            }
        )
        _write(target, target_doc)
        # v4 sibling scalars fold to a python entry with scan_count 7.
        _write(sibling, _v4_doc())

        loaded = load_state(target)
        err = capsys.readouterr().err

        assert _entry(loaded, "python")["scan_count"] == 3
        assert sibling.exists()
        assert "scan_metadata" in err
        assert "python" in err

    def test_key_order_different_records_are_not_collision(self) -> None:
        from amussis.engine._state.sibling_merge import merge_sibling_documents

        record = {"id": "unused::a.py::x", "status": "open", "note": None}
        reordered = dict(reversed(list(record.items())))
        target: dict[str, Any] = {
            "work_items": {"unused::a.py::x": record},
            "scan_metadata": {"source": "scan"},
        }
        outcome = merge_sibling_documents(
            target,
            [(Path("state-python.json"), {"work_items": {"unused::a.py::x": reordered}})],
        )
        assert outcome.differing == 0
        assert outcome.blocked == {}

    @pytest.mark.parametrize(
        "key",
        [
            "subjective_assessments",
            "subjective_integrity",
            "runner_usage",
            "concern_dismissals",
            "dimension_contexts",
            "dimension_scores",
        ],
    )
    def test_user_map_collision_blocks_rotation(self, key: str) -> None:
        from amussis.engine._state.sibling_merge import merge_sibling_documents

        target: dict[str, Any] = {
            "work_items": {},
            key: {"shared": {"value": "target"}},
        }
        source = (
            Path("state-python.json"),
            {
                "work_items": {},
                key: {
                    "shared": {"value": "source"},
                    "sibling_only": {"value": "source"},
                },
            },
        )

        outcome = merge_sibling_documents(target, [source])

        assert outcome.differing == 1
        assert outcome.blocked == {Path("state-python.json"): (f"{key}:shared",)}
        assert target[key]["shared"] == {"value": "target"}
        assert target[key]["sibling_only"] == {"value": "source"}

    def test_user_map_deep_equal_and_reminder_max_are_not_collisions(self) -> None:
        from amussis.engine._state.sibling_merge import merge_sibling_documents

        target: dict[str, Any] = {
            "work_items": {},
            "subjective_assessments": {"naming": {"score": 80}},
            "reminder_history": {"low": 3, "stale": 9},
        }
        source = (
            Path("state-python.json"),
            {
                "work_items": {},
                "subjective_assessments": {"naming": {"score": 80}},
                "reminder_history": {"low": 5, "stale": 2},
            },
        )

        outcome = merge_sibling_documents(target, [source])

        assert outcome.differing == 0
        assert outcome.blocked == {}
        assert target["subjective_assessments"] == {"naming": {"score": 80}}
        assert target["reminder_history"] == {"low": 5, "stale": 9}

    def test_non_int_reminder_history_conflict_blocks_rotation(self) -> None:
        from amussis.engine._state.sibling_merge import merge_sibling_documents

        target: dict[str, Any] = {
            "work_items": {},
            "reminder_history": {"low": "3"},
        }
        source = (
            Path("state-python.json"),
            {"work_items": {}, "reminder_history": {"low": "5"}},
        )

        outcome = merge_sibling_documents(target, [source])

        assert outcome.differing == 1
        assert outcome.blocked == {
            Path("state-python.json"): ("reminder_history:low",)
        }

    def test_user_map_collision_keeps_sibling_on_disk_and_names_it(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        _write(
            target,
            _v4_doc(
                subjective_assessments={"naming": {"score": 80, "source": "target"}}
            ),
        )
        _write(
            sibling,
            _v4_doc(
                subjective_assessments={
                    "naming": {"score": 10, "source": "sibling"},
                    "contracts": {"score": 70, "source": "sibling"},
                }
            ),
        )

        loaded = load_state(target)
        err = capsys.readouterr().err

        assert loaded["subjective_assessments"]["naming"]["source"] == "target"
        assert loaded["subjective_assessments"]["contracts"]["score"] == 70
        assert sibling.exists()
        assert not (state_dir / "state-python.json.bak").exists()
        assert "state-python.json" in err
        assert "subjective_assessments:naming" in err

    def test_identical_records_rotate_without_collision(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        record = _issue("unused::src/a.py::x", lang="python")
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        _write(
            target,
            _v4_doc(
                work_items={"unused::src/a.py::x": copy.deepcopy(record)},
                potentials={"python": {"det": 1}},
            ),
        )
        _write(
            sibling,
            _v4_doc(
                work_items={"unused::src/a.py::x": copy.deepcopy(record)},
                potentials={"python": {"det": 1}},
            ),
        )

        loaded = load_state(target)
        err = capsys.readouterr().err

        assert "unused::src/a.py::x" in loaded["work_items"]
        assert "collision" not in err.lower()
        assert not sibling.exists()
        assert (state_dir / "state-python.json.bak").exists()


class TestV3SiblingPlanRewrite:
    """V3 sibling ids re-key on absorption; live plan refs must follow.

    The paired-plan rewrite gate must not key off the target document's
    on-disk version: mainstream upgrades have the target absent or at
    v4/v5 while the v3 records live in ``state-<lang>.json``.
    """

    _OLD_X = "unused::src/a.py::x:12"
    _OLD_Y = "unused::src/b.py::y:3"
    _NEW_X = "unused::src/a.py::x"
    _NEW_Y = "unused::src/b.py::y"

    def _plan_doc(self) -> dict[str, Any]:
        skipped_entry = {
            "issue_id": self._OLD_Y,
            "kind": "permanent",
            "reason": None,
            "note": "keep this triage note",
            "attestation": "because",
            "created_at": "2025-01-01T00:00:00+00:00",
            "skipped_at_scan": 1,
        }
        return {
            "version": 8,
            "created": "2025-01-01T00:00:00+00:00",
            "updated": "2025-01-01T00:00:00+00:00",
            "queue_order": [self._OLD_X],
            "skipped": {self._OLD_Y: skipped_entry},
            "clusters": {
                "epic/demo": {
                    "name": "epic/demo",
                    "description": None,
                    "issue_ids": [self._OLD_X],
                    "created_at": "2025-01-01T00:00:00+00:00",
                    "updated_at": "2025-01-01T00:00:00+00:00",
                    "action_steps": [
                        {
                            "title": "fix",
                            "detail": "",
                            "issue_refs": [self._OLD_X],
                            "effort": "s",
                            "done": False,
                        }
                    ],
                }
            },
        }

    def _seed(
        self, tmp_path: Path, *, target_version: int | None, sibling_version: int = 3
    ) -> Path:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        sibling = state_dir / "state-python.json"
        _write(
            sibling,
            _v4_doc(
                version=sibling_version,
                work_items={
                    self._OLD_X: _issue(self._OLD_X, lang="python"),
                    self._OLD_Y: _issue(self._OLD_Y, lang="python"),
                },
            ),
        )
        if target_version is not None:
            _write(
                state_dir / "state.json",
                _v4_doc(
                    version=target_version,
                    work_items={
                        "review::shared": _issue("review::shared"),
                    },
                    plan=self._plan_doc(),
                ),
            )
        else:
            _write(state_dir / "plan.json", self._plan_doc())
        return state_dir / "state.json"

    def _assert_plan_rewritten(self, state_dir: Path) -> None:
        plan = load_plan(state_dir / "plan.json")
        assert plan["queue_order"] == [self._NEW_X]
        assert list(plan["skipped"]) == [self._NEW_Y]
        entry = plan["skipped"][self._NEW_Y]
        assert entry["issue_id"] == self._NEW_Y
        assert entry["note"] == "keep this triage note"
        cluster = plan["clusters"]["epic/demo"]
        assert cluster["issue_ids"] == [self._NEW_X]
        assert cluster["action_steps"][0]["issue_refs"] == [self._NEW_X]

    def test_target_absent_plan_refs_follow_rekey(self, tmp_path: Path) -> None:
        target = self._seed(tmp_path, target_version=None)

        loaded = load_state(target)

        assert self._NEW_X in loaded["work_items"]
        assert self._NEW_Y in loaded["work_items"]
        self._assert_plan_rewritten(target.parent)

    def test_target_v5_plan_refs_follow_rekey(self, tmp_path: Path) -> None:
        target = self._seed(tmp_path, target_version=5)

        loaded = load_state(target)

        assert self._NEW_X in loaded["work_items"]
        assert self._NEW_Y in loaded["work_items"]
        self._assert_plan_rewritten(target.parent)

    def test_held_paired_transaction_rewrites_plan_refs(
        self, tmp_path: Path
    ) -> None:
        target = self._seed(tmp_path, target_version=5)
        plan_path = target.parent / "plan.json"

        captured: dict[str, Any] = {}

        def _noop(state: dict[str, Any], plan: dict[str, Any]) -> None:
            captured["state"] = state

        mutate_state_and_plan(_noop, target, plan_path=plan_path)

        assert self._NEW_X in captured["state"]["work_items"]
        self._assert_plan_rewritten(target.parent)

    def test_plain_load_rotates_v3_sibling_before_state_lock_release(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The paired state+plan door (chosen for a re-keying v3
        # sibling) must drain the rotation under its locks, after
        # both writes — a plain load must not rotate after unlock.
        from amussis.engine._state import state_consolidation as cons_mod

        target = self._seed(tmp_path, target_version=5)
        real_rotate = cons_mod._rotate_source
        lock_held_at_rotation: list[bool] = []

        def recording_rotate(*args: Any, **kwargs: Any) -> bool:
            lock_held_at_rotation.append(cons_mod._state_lock_held(target))
            return bool(real_rotate(*args, **kwargs))

        monkeypatch.setattr(cons_mod, "_rotate_source", recording_rotate)

        loaded = load_state(target)

        assert self._NEW_X in loaded["work_items"]
        assert lock_held_at_rotation == [True]
        self._assert_plan_rewritten(target.parent)
        assert (target.parent / "state-python.json.bak").exists()

    def test_v2_sibling_plan_refs_follow_rekey(self, tmp_path: Path) -> None:
        # Declared v2 siblings re-key through the same ladder step
        # (migrate_state_keys, then v3->v4): the plan gate must cover
        # every pre-v4 sibling that actually re-keys ids, not only v3.
        target = self._seed(
            tmp_path, target_version=5, sibling_version=2
        )

        loaded = load_state(target)

        assert self._NEW_X in loaded["work_items"]
        self._assert_plan_rewritten(target.parent)

    def test_plan_timestamp_difference_does_not_block_sibling_rotation(
        self, tmp_path: Path
    ) -> None:
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        target_plan = self._plan_doc()
        sibling_plan = self._plan_doc()
        sibling_plan["updated"] = "2030-01-01T00:00:00+00:00"
        _write(
            target,
            _v4_doc(version=5, work_items={}, plan=target_plan),
        )
        _write(
            sibling,
            _v4_doc(version=5, work_items={}, plan=sibling_plan),
        )

        loaded = load_state(target)

        assert loaded["plan"]["queue_order"] == target_plan["queue_order"]
        assert not sibling.exists()
        assert (state_dir / "state-python.json.bak").exists()

    def test_plan_only_write_recomputes_stats_after_sibling_consolidation(
        self, tmp_path: Path
    ) -> None:
        from amussis.engine._plan.persistence import save_plan as _save_plan
        from amussis.engine.plan_state import empty_plan

        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        _write(
            target,
            _v4_doc(version=5, work_items={}, stats={"total": 0}),
        )
        _write(
            sibling,
            _v4_doc(
                version=5,
                work_items={"review::sibling::1": _issue("review::sibling::1")},
                stats={"total": 1},
            ),
        )

        _save_plan(empty_plan(), target)

        loaded = load_state(target)
        assert loaded["stats"]["total"] == 1

    def test_plan_only_write_checks_siblings_before_consolidating_load(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from amussis.engine import state_api
        from amussis.engine._plan.persistence import save_plan as _save_plan
        from amussis.engine.plan_state import empty_plan

        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        sibling = state_dir / "state-python.json"
        _write(
            target,
            _v4_doc(version=5, work_items={}, stats={"total": 0}),
        )
        _write(
            sibling,
            _v4_doc(
                version=5,
                work_items={"review::sibling::1": _issue("review::sibling::1")},
                stats={"total": 1},
            ),
        )
        real_load = state_api.load_state

        def load_then_rotate(path: Path) -> Any:
            loaded = real_load(path)
            sibling.unlink(missing_ok=True)
            return loaded

        monkeypatch.setattr(state_api, "load_state", load_then_rotate)

        _save_plan(empty_plan(), target)

        loaded = load_state(target)
        assert loaded["stats"]["total"] == 1

    def test_held_mutate_state_byte_identical_still_rewrites_plan(
        self, tmp_path: Path
    ) -> None:
        # Crash-retry shape: the canonical target already holds the
        # re-keyed records (byte-identical after merge) while a v3
        # sibling and a stale plan are back on disk. A no-op held
        # mutate_state must still rewrite plan refs BEFORE the sibling
        # rotates away — afterwards the v3 map is unrecoverable.
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        target = state_dir / "state.json"
        _write(
            target,
            _v4_doc(
                version=5,
                work_items={
                    self._NEW_X: _issue(self._NEW_X, lang="python"),
                    self._NEW_Y: _issue(self._NEW_Y, lang="python"),
                },
            ),
        )
        # Canonicalize through one merge pass so the on-disk bytes are
        # the fixed point a re-merge reproduces (empty per-lang maps
        # materialized) — otherwise the merge itself changes the bytes
        # and the write-skip branch under test never runs.
        from amussis.engine._state.sibling_merge import merge_sibling_documents

        canonical_doc = load_state(target)
        merge_sibling_documents(canonical_doc, [])
        save_state(canonical_doc, target)
        canonical_bytes = target.read_bytes()
        from amussis.engine._plan.persistence import save_plan as _save_plan

        _save_plan(self._plan_doc(), state_dir / "plan.json")
        _write(
            state_dir / "state-python.json",
            _v4_doc(
                version=3,
                work_items={
                    self._OLD_X: _issue(self._OLD_X, lang="python"),
                    self._OLD_Y: _issue(self._OLD_Y, lang="python"),
                },
            ),
        )

        mutate_state(lambda s: None, target)

        assert load_state(target)["plan"]["queue_order"] == [self._NEW_X]
        self._assert_plan_rewritten(state_dir)
        assert not (state_dir / "state-python.json").exists()
        assert (state_dir / "state-python.json.bak").exists()


def envelope_fp_ts(tmp_path: Path) -> str:
    return envelope_fingerprints(tmp_path)["typescript"]


def envelope_fingerprints(tmp_path: Path) -> dict[str, str]:
    envelope = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    return envelope["fingerprints"]
