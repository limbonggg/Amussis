"""The detector cache lives beside the state file, not inside it.

``review_cache["detectors"]`` used to carry every slow-detector payload —
per-function metadata, near pairs, boilerplate samples, language security
entries — inside the state document. That made every command parse megabytes
it never reads and every mutation rewrite them (and doubled them on disk
through ``.bak``). The payloads now live in ``cache-<lang>.json`` next to the
state file; the document keeps only the small review-import metadata.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.scan.workflow_reporting as reporting_mod
import amussis.engine._state.detector_cache as detector_cache_mod
import amussis.engine._state.persistence as persistence_mod
from amussis.app.commands.scan.workflow_reporting import (
    _persist_detector_cache,
    _scan_review_cache,
)
from amussis.engine._state.persistence import (
    detector_cache_path,
    load_detector_cache,
    save_detector_cache,
)
from amussis.engine._state.schema import empty_state

_DETECTORS = {
    "dupes": {
        "python": {
            "version": 4,
            "fingerprint": "abc123",
            "functions": {"a.py:f:1:2": {"body_hash": "x", "loc": 2}},
            "near_pairs": [{"a": "a.py:f:1:2", "b": "a.py:g:1:2", "similarity": 0.9}],
        }
    },
    "boilerplate": {
        "python": {
            "version": 4,
            "fingerprint": "def456",
            "entries": [{"file": "a.py", "snippet": "print('x')"}],
        }
    },
    "security": {
        "python": {
            "version": 4,
            "fingerprint": "ghi789",
            "entries": [],
            "files_scanned": 3,
            "coverage": None,
        }
    },
}


def _legacy_state() -> dict:
    state = empty_state()
    state["review_cache"] = {
        "files": {"a.py": {"reviewed_at": "2026-01-01T00:00:00Z"}},
        "detectors": _DETECTORS,
    }
    return state


class TestArtifactPath:
    def test_every_state_stem_pairs_with_the_single_cache_file(
        self, tmp_path: Path
    ) -> None:
        for name in ("state.json", "state-python.json", "pinned.json"):
            assert detector_cache_path(tmp_path / name) == tmp_path / "cache.json"


class TestArtifactRoundTrip:
    def test_payloads_round_trip_with_a_fingerprint(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state-python.json"

        fingerprint = save_detector_cache(state_path, _DETECTORS)

        assert fingerprint
        envelope = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
        assert envelope["version"] == 2
        # On disk the envelope is language-first {lang: {detector: payload}}.
        assert envelope["detectors"] == {
            "python": {det: slots["python"] for det, slots in _DETECTORS.items()}
        }
        assert envelope["fingerprints"] == {"python": fingerprint}
        assert load_detector_cache(state_path) == (_DETECTORS, fingerprint)

    def test_unchanged_payload_is_not_rewritten(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        state_path = tmp_path / "state-python.json"
        writes: list[Path] = []
        real = detector_cache_mod.safe_write_text

        def counting(path, content, **kwargs):
            writes.append(Path(path))
            return real(path, content, **kwargs)

        monkeypatch.setattr(detector_cache_mod, "safe_write_text", counting)

        fingerprint = save_detector_cache(state_path, _DETECTORS)
        assert writes == [tmp_path / "cache.json"]

        again = save_detector_cache(
            state_path, _DETECTORS, previous_fingerprint=fingerprint
        )

        assert again == fingerprint
        assert len(writes) == 1

    def test_corrupted_stored_subtree_is_rewritten_with_matching_fingerprint(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state-python.json"
        fingerprint = save_detector_cache(state_path, _DETECTORS)
        cache_path = tmp_path / "cache.json"
        document = json.loads(cache_path.read_text(encoding="utf-8"))
        document["detectors"]["python"]["dupes"] = {"version": 4, "corrupt": True}
        cache_path.write_text(json.dumps(document), encoding="utf-8")

        healed = save_detector_cache(
            state_path, _DETECTORS, previous_fingerprint=fingerprint
        )

        assert healed == fingerprint
        assert load_detector_cache(state_path) == (_DETECTORS, fingerprint)

    def test_a_changed_payload_is_rewritten(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state-python.json"
        first = save_detector_cache(state_path, _DETECTORS)
        changed = {**_DETECTORS, "dupes": {"python": {"version": 4, "fingerprint": "new"}}}

        second = save_detector_cache(
            state_path, changed, previous_fingerprint=first
        )

        assert second != first
        assert load_detector_cache(state_path) == (changed, second)

    def test_untargeted_save_rewrites_corrupted_stored_subtree(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state.json"
        fingerprint = save_detector_cache(state_path, _DETECTORS)
        cache_path = tmp_path / "cache.json"
        document = json.loads(cache_path.read_text(encoding="utf-8"))
        document["detectors"]["python"]["dupes"] = {"version": 4, "corrupt": True}
        cache_path.write_text(json.dumps(document), encoding="utf-8")
        corrupt_fingerprint = load_detector_cache(state_path)[1]

        healed = save_detector_cache(
            state_path, _DETECTORS, previous_fingerprint=corrupt_fingerprint
        )

        assert healed == fingerprint
        assert load_detector_cache(state_path) == (_DETECTORS, fingerprint)

    @pytest.mark.parametrize(
        "content",
        [
            "not json at all",
            '{"version": 999, "detectors": {}}',
            '{"version": 1, "fingerprint": "old", "detectors": {}}',
            "[]",
        ],
    )
    def test_unusable_artifact_reads_as_empty(
        self, tmp_path: Path, content: str
    ) -> None:
        state_path = tmp_path / "state-python.json"
        (tmp_path / "cache.json").write_text(content, encoding="utf-8")

        assert load_detector_cache(state_path) == ({}, "")


class TestScanRuntimeCache:
    def test_legacy_detectors_move_out_of_the_document(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state-python.json"
        state = _legacy_state()

        review_cache, fingerprint = _scan_review_cache(state, state_path)

        assert review_cache == {"detectors": _DETECTORS}
        assert fingerprint == ""
        assert "detectors" not in state["review_cache"]
        assert state["review_cache"]["files"] == {
            "a.py": {"reviewed_at": "2026-01-01T00:00:00Z"}
        }

    def test_legacy_payloads_seed_only_missing_artifact_slots(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state-python.json"
        existing = {"dupes": {"python": {"version": 4, "fingerprint": "artifact"}}}
        save_detector_cache(state_path, existing)
        state = {
            "review_cache": {
                "detectors": {
                    "dupes": {"typescript": {"version": 4, "fingerprint": "legacy"}},
                    "security": {"python": {"version": 4}},
                }
            }
        }

        review_cache, fingerprint = _scan_review_cache(state, state_path)

        assert fingerprint
        detectors = review_cache["detectors"]
        assert detectors["dupes"] == {
            "python": {"version": 4, "fingerprint": "artifact"},
            "typescript": {"version": 4, "fingerprint": "legacy"},
        }
        assert detectors["security"] == {"python": {"version": 4}}

    def test_without_a_state_path_the_legacy_store_is_left_alone(self) -> None:
        state = _legacy_state()

        review_cache, fingerprint = _scan_review_cache(state, None)

        assert review_cache is state["review_cache"]
        assert review_cache["detectors"] == _DETECTORS
        assert fingerprint == ""

    def test_state_write_after_migration_carries_no_detector_payloads(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state-python.json"
        state = _legacy_state()
        _scan_review_cache(state, state_path)

        persistence_mod.save_state(state, state_path)

        document = (tmp_path / "state-python.json").read_text(encoding="utf-8")
        payload = json.loads(document)
        assert set(payload["review_cache"]) == {"files"}
        # No detector payload (nor its fingerprint) rode along into the state.
        assert "abc123" not in document
        assert "print('x')" not in document


class TestMergeDoorPersistsTheCache:
    def test_merge_persists_the_runtime_cache(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state-python.json"
        runtime = SimpleNamespace(
            state_path=state_path,
            lang=SimpleNamespace(review_cache={"detectors": _DETECTORS}),
            detector_cache_fingerprint="",
        )

        _persist_detector_cache(runtime)

        assert runtime.detector_cache_fingerprint
        assert load_detector_cache(state_path) == (
            _DETECTORS,
            runtime.detector_cache_fingerprint,
        )

    def test_cache_write_failure_does_not_fail_the_scan(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        runtime = SimpleNamespace(
            state_path=tmp_path / "state-python.json",
            lang=SimpleNamespace(review_cache={"detectors": _DETECTORS}),
            detector_cache_fingerprint="",
        )

        def failing(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(reporting_mod, "save_detector_cache", failing)

        _persist_detector_cache(runtime)

        assert runtime.detector_cache_fingerprint == ""

    def test_persist_writes_only_the_runtime_language_subtree(
        self, tmp_path: Path
    ) -> None:
        """A stale other-language slot must not revert a concurrent save.

        The python scan loads the whole envelope at start; meanwhile a
        typescript scan saves a fresher typescript subtree. Persisting
        the python scan's runtime cache writes only python's subtree, so
        the fresher typescript content survives.
        """
        state_path = tmp_path / "state.json"
        save_detector_cache(
            state_path, {"dupes": {"python": {"fingerprint": "py-old"}}}, lang="python"
        )
        save_detector_cache(
            state_path,
            {"dupes": {"typescript": {"fingerprint": "ts-old"}}},
            lang="typescript",
        )
        loaded, fingerprint = load_detector_cache(state_path)
        loaded["dupes"]["python"] = {"fingerprint": "py-new"}
        runtime = SimpleNamespace(
            state_path=state_path,
            lang=SimpleNamespace(
                name="python", review_cache={"detectors": loaded}
            ),
            detector_cache_fingerprint=fingerprint,
        )
        ts_fresh = {"dupes": {"typescript": {"fingerprint": "ts-fresh"}}}
        save_detector_cache(state_path, ts_fresh, lang="typescript")

        _persist_detector_cache(runtime)

        assert load_detector_cache(state_path, lang="typescript")[0] == ts_fresh
        assert load_detector_cache(state_path, lang="python")[0] == {
            "dupes": {"python": {"fingerprint": "py-new"}}
        }

    def test_targeted_save_ignores_other_language_slots(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state.json"
        save_detector_cache(
            state_path,
            {"dupes": {"typescript": {"fingerprint": "ts-fresh"}}},
            lang="typescript",
        )

        save_detector_cache(
            state_path,
            {
                "dupes": {
                    "python": {"fingerprint": "py-new"},
                    "typescript": {"fingerprint": "ts-stale"},
                }
            },
            lang="python",
        )

        assert load_detector_cache(state_path, lang="typescript")[0] == {
            "dupes": {"typescript": {"fingerprint": "ts-fresh"}}
        }
        assert load_detector_cache(state_path, lang="python")[0] == {
            "dupes": {"python": {"fingerprint": "py-new"}}
        }


class TestArtifactWriteDiscipline:
    def test_write_is_atomic_and_not_fsynced(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        state_path = tmp_path / "state-python.json"
        captured: dict = {}
        real = detector_cache_mod.safe_write_text

        def capture(path, content, **kwargs):
            captured.update(kwargs)
            return real(path, content, **kwargs)

        monkeypatch.setattr(detector_cache_mod, "safe_write_text", capture)

        save_detector_cache(state_path, _DETECTORS)

        assert captured.get("durable") is not True
        assert not list(tmp_path.glob("*.bak"))
        assert not list(tmp_path.glob("*.tmp"))

    def test_failed_write_keeps_the_previous_artifact(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        import amussis.base.discovery.file_paths as file_paths

        state_path = tmp_path / "state-python.json"
        first = save_detector_cache(state_path, _DETECTORS)

        def fail(*_args, **_kwargs):
            raise OSError("synthetic rename failure")

        monkeypatch.setattr(file_paths.os, "replace", fail)

        with pytest.raises(OSError):
            save_detector_cache(
                state_path,
                {"dupes": {"python": {"version": 4, "fingerprint": "changed"}}},
                previous_fingerprint=first,
            )

        assert not list(tmp_path.glob("*.tmp"))
        assert load_detector_cache(state_path) == (_DETECTORS, first)
