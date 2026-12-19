"""Regression tests for ContextVar propagation in prefetch executor."""

from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

from amussis.base.discovery.source import get_exclusions, set_exclusions
from amussis.base.runtime_state import runtime_scope
from amussis.languages._framework.base.types import LangSecurityResult
from amussis.languages._framework.base import shared_phases_prefetch_session as session_mod
from amussis.languages._framework.base.shared_phases_prefetch import (
    _NO_PREFETCH,
    _PREFETCH_SECURITY_KEY,
    _consume_cargo_prefetch_outcome,
    _consume_detector_inputs,
    _consume_prefetch_result,
    _get_prefetch_futures,
    _stash_detector_inputs,
    _submit_with_context,
    clear_review_phase_prefetch,
    prewarm_review_phase_detectors,
)
from amussis.languages._framework.base.shared_phases_review import phase_security


def test_submit_with_context_preserves_runtime_exclusions() -> None:
    lang = SimpleNamespace(name="python")
    try:
        with runtime_scope():
            set_exclusions(["tmp", "backend/tmp", ".refs"])

            def _read_exclusions() -> tuple[str, ...]:
                return get_exclusions()

            future = _submit_with_context(lang, "test", _read_exclusions)
            assert future.result(timeout=5) == ("tmp", "backend/tmp", ".refs")
    finally:
        clear_review_phase_prefetch(lang)


def test_submit_with_context_isolates_between_scopes() -> None:
    lang = SimpleNamespace(name="python")
    try:
        with runtime_scope():
            set_exclusions(["scope_a"])

            def _snapshot() -> tuple[str, ...]:
                return get_exclusions()

            first = _submit_with_context(lang, "scope_a", _snapshot).result(timeout=5)

        with runtime_scope():
            set_exclusions(["scope_b"])
            second = _submit_with_context(lang, "scope_b", _snapshot).result(timeout=5)

        assert first == ("scope_a",)
        assert second == ("scope_b",)
    finally:
        clear_review_phase_prefetch(lang)


class _ImmediateExecutor:
    def submit(self, fn, *args, **kwargs):
        future: Future = Future()
        future.set_result(fn(*args, **kwargs))
        return future


def test_prewarm_root_binding_discards_other_root_prefetch(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "amussis.languages._framework.base.shared_phases_prefetch._PREFETCH_EXECUTOR",
        _ImmediateExecutor(),
    )
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    calls: list[tuple[str, ...]] = []

    def _files(path: Path) -> list[str]:
        return ["src/a.py"] if Path(path).resolve() == root_a.resolve() else ["src/b.py"]

    def _lang_detector(files, zone_map):
        calls.append(tuple(files))
        return LangSecurityResult(entries=[], files_scanned=len(files))

    def _generic_detector(files, zone_map, lang_name, *, scan_root=None):
        return [], len(files)

    lang = SimpleNamespace(
        zone_map=None,
        name="python",
        file_finder=_files,
        review_cache={},
        detect_lang_security_detailed=_lang_detector,
    )
    phase = SimpleNamespace(label="security", run=lambda path, lang: ([], {}))
    try:
        prewarm_review_phase_detectors(root_a, lang, [phase])
        assert calls == [("src/a.py",)]
        phase_security(root_b, lang, detect_security_issues=_generic_detector)
        assert calls == [("src/a.py",), ("src/b.py",)]
    finally:
        clear_review_phase_prefetch(lang)


def test_cargo_prefetch_rejects_other_scan_root(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "amussis.languages._framework.base.shared_phases_prefetch._PREFETCH_EXECUTOR",
        _ImmediateExecutor(),
    )
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    seen_roots: list[Path] = []

    def _run(path: Path, _lang: object) -> tuple[list[object], dict[str, int]]:
        seen_roots.append(Path(path))
        return [], {}

    phase = SimpleNamespace(label="cargo clippy", run=_run)
    lang = SimpleNamespace(name="rust")
    try:
        prewarm_review_phase_detectors(root_a, lang, [phase])
        assert seen_roots == [root_a]
        assert _consume_cargo_prefetch_outcome(
            lang, "cargo clippy", scan_root=root_b
        ) is None
        assert _consume_cargo_prefetch_outcome(
            lang, "cargo clippy", scan_root=root_b
        ) is None
        assert seen_roots == [root_a]
    finally:
        clear_review_phase_prefetch(lang)


def test_prefetch_fingerprint_and_zone_mismatch_are_rejected() -> None:
    lang = SimpleNamespace(name="python")
    root = Path("/tmp/prefetch-root")
    try:
        _stash_detector_inputs(
            lang,
            detector=_PREFETCH_SECURITY_KEY,
            scan_root=root,
            zone_map=None,
            files=["src/a.py"],
            fingerprint="fp_a",
        )
        future: Future = Future()
        future.set_result("prefetched")
        _get_prefetch_futures(lang, create=True)[_PREFETCH_SECURITY_KEY] = future
        result = _consume_prefetch_result(
            lang,
            _PREFETCH_SECURITY_KEY,
            scan_root=root,
            zone_map=None,
            files=["src/a.py"],
            fingerprint="fp_changed",
        )
        assert result is _NO_PREFETCH
        assert _consume_prefetch_result(
            lang, _PREFETCH_SECURITY_KEY
        ) is _NO_PREFETCH
        assert _consume_detector_inputs(
            lang, detector=_PREFETCH_SECURITY_KEY, scan_root=root, zone_map=None
        ) is None
    finally:
        clear_review_phase_prefetch(lang)


def test_prefetch_context_zone_mismatch_discards_stash() -> None:
    lang = SimpleNamespace(name="python")
    root = Path("/tmp/prefetch-root")
    zone = object()
    try:
        _stash_detector_inputs(
            lang,
            detector=_PREFETCH_SECURITY_KEY,
            scan_root=root,
            zone_map=zone,
            files=["src/a.py"],
            fingerprint="fp_a",
        )
        assert _consume_detector_inputs(
            lang, detector=_PREFETCH_SECURITY_KEY, scan_root=root, zone_map=object()
        ) is None
    finally:
        clear_review_phase_prefetch(lang)


def test_clear_cancels_tokens_and_shuts_down_owned_executor(monkeypatch) -> None:
    class _FakeExecutor:
        def __init__(self) -> None:
            self.shutdown_calls: list[tuple[bool, bool]] = []

        def submit(self, fn, *args, **kwargs):
            return Future()

        def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
            self.shutdown_calls.append((wait, cancel_futures))

    fake_executor = _FakeExecutor()
    monkeypatch.setattr(session_mod, "_make_prefetch_executor", lambda _lang: fake_executor)
    lang = SimpleNamespace(name="python")
    future = _submit_with_context(lang, "test", lambda: 1)
    clear_review_phase_prefetch(lang)
    assert fake_executor.shutdown_calls == [(False, True)]
    assert future.cancelled()
    assert _get_prefetch_futures(lang, create=False) == {}
