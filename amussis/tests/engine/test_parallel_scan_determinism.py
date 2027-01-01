"""Parallel-scan determinism and concurrency safety tests.

Verifies that:
- ``AMUSSIS_SCAN_WORKERS=4`` produces deterministic full issue payloads/order,
  potentials, detector coverage, and warnings compared to
  ``AMUSSIS_SCAN_WORKERS=1``, and actually executes parallel phases through a
  multi-worker pool while the ``workers=1`` control stays single-threaded.
- Slow-enabled scans keep deterministic output with external tools stubbed.
- ``_run_phases`` runs parallel-safe phases concurrently and merges their
  issues in phase-index order even when completion order is reversed.
- ``phase_security`` serializes concurrent ``_COVERAGE_LOCK`` merges and keeps
  both summaries, the lowest confidence, reduced status, and one warning.
- Concurrent prefetch pop/consume preserves key/value/payload pairing and
  cleans up threads without deadlock.
- ``FileTextCache`` isolates per-thread ``last_error_kind`` via
  ``threading.local()`` and resolves paths outside ``_lock``.
- ``RuntimeContext.gitignore_cache`` is serialized under
  ``gitignore_cache_lock`` so concurrent workers do not race or spawn
  duplicate git subprocesses.
- ``process_runner`` and ``attestation`` hardening edge cases hold.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import subprocess
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import amussis.engine.contracts.issues as issues_contract
import amussis.engine.scan as scan_mod
import amussis.languages._framework.base.shared_phases_helpers as coverage_helpers_mod
import amussis.languages._framework.base.shared_phases_prefetch as prefetch_mod
import amussis.languages._framework.base.shared_phases_review as review_mod
from amussis.base.attestation import validate_substantive_attestation
from amussis.base.discovery.source import (
    _ignored_relpaths_for_root,
    file_cache_scope,
)
from amussis.base.process_result import _close_stream
from amussis.base.process_runner import (
    _DRAIN_GRACE_SECONDS,
    run_bounded,
)
from amussis.base.runtime_state import (
    FileTextCache,
    make_runtime_context,
    runtime_scope,
)
from amussis.engine.detectors.jscpd_adapter import JscpdResult
from amussis.engine.scan import PlanScanOptions, generate_issues
from amussis.languages import get_lang
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.shared_phases_prefetch import (
    _consume_detector_inputs,
    _get_prefetch_futures,
    _pop_prefetch_future,
    _stash_detector_inputs,
    clear_review_phase_prefetch,
)
from amussis.languages._framework.base.shared_phases_review import phase_security
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorPhase,
    LangSecurityResult,
)


_FIXED_ISSUE_TIMESTAMP = "2026-01-01T00:00:00+00:00"


def _json_snapshot(value: object) -> object:
    """Round-trip a value through JSON so snapshots are plain and serializable."""
    return json.loads(json.dumps(value, sort_keys=True, ensure_ascii=False))


class _ThreadGate:
    """Synchronous two-worker gate used to widen the concurrency window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._arrived = 0
        self._release = threading.Event()

    def wait_for_peer(self, tid: int, main_thread_id: int) -> None:
        if tid == main_thread_id:
            return
        wait_for_peer = False
        with self._lock:
            if self._arrived < 2:
                self._arrived += 1
                wait_for_peer = True
                if self._arrived == 2:
                    self._release.set()
        if wait_for_peer:
            self._release.wait(timeout=5)


class _TrackedThreadPoolExecutor(concurrent.futures.ThreadPoolExecutor):
    instances: list["_TrackedThreadPoolExecutor"] = []

    def __init__(self, max_workers=None, *args, **kwargs):
        super().__init__(max_workers=max_workers, *args, **kwargs)
        self.requested_max_workers = max_workers
        self.effective_max_workers = getattr(self, "_max_workers", max_workers)
        self.submissions: list[tuple[object, tuple[object, ...]]] = []
        _TrackedThreadPoolExecutor.instances.append(self)

    def submit(self, fn, /, *args, **kwargs):
        self.submissions.append((fn, args))
        return super().submit(fn, *args, **kwargs)


def _phase_argument(
    args: tuple[object, ...], kwargs: dict[str, object]
) -> object:
    phase = kwargs.get("phase")
    if phase is not None:
        return phase
    for candidate in args:
        if hasattr(candidate, "label") and hasattr(candidate, "run"):
            return candidate
    return None


def _record_phase_call(
    phase_calls: list[dict[str, object]],
    phase_calls_lock: threading.Lock,
    tid: int,
    phase: object,
) -> None:
    with phase_calls_lock:
        phase_calls.append(
            {
                "thread_id": tid,
                "thread_name": threading.current_thread().name,
                "label": getattr(phase, "label", None),
            }
        )


def _make_python_security_stub() -> Callable[..., LangSecurityResult]:
    security_status = DetectorCoverageStatus(
        detector="security",
        status="reduced",
        confidence=0.7,
        summary="Deterministic reduced security coverage for parallel scan test.",
        reason="missing_dependency",
    )

    def stub_python_security(
        _files: list[str], _zone_map: object
    ) -> LangSecurityResult:
        return LangSecurityResult(
            entries=[],
            files_scanned=2,
            coverage=security_status,
        )

    return stub_python_security


def _make_jscpd_stub() -> Callable[[Path], JscpdResult]:
    jscpd_result = JscpdResult(
        entries=[
            {
                "id": "parallel-determinism-stub",
                "distinct_files": 2,
                "window_size": 5,
                "locations": [
                    {"file": "pkg/alpha.py", "line": 3},
                    {"file": "pkg/beta.py", "line": 3},
                ],
                "sample": [
                    "def compute_score(items: list[int]) -> int:",
                    "    total = 0",
                ],
            }
        ]
    )

    def stub_jscpd(_path: Path) -> JscpdResult:
        return jscpd_result

    return stub_jscpd


def _collect_phase_executors(
    tracked_execute: object,
) -> list[tuple[int, int]]:
    phase_executors: list[tuple[int, int]] = []
    for executor in _TrackedThreadPoolExecutor.instances:
        phase_submissions = [
            (fn, submit_args)
            for fn, submit_args in executor.submissions
            if fn is tracked_execute
            or any(arg is tracked_execute for arg in submit_args)
        ]
        if not phase_submissions:
            continue
        max_workers = executor.effective_max_workers or executor.requested_max_workers
        phase_executors.append((int(max_workers or 0), len(phase_submissions)))
    return phase_executors


def _execute_observed_scan(
    root: Path,
    workers: str,
    *,
    include_slow: bool,
    profile: str,
    tracked_execute: object,
    spy_clear: object,
    stub_python_security: object,
    stub_jscpd: object,
) -> tuple[list[Any], dict[str, Any]]:
    rt = make_runtime_context()
    rt.project_root = root
    rt.respect_gitignore = False
    with (
        mock.patch.dict(os.environ, {"AMUSSIS_SCAN_WORKERS": workers}, clear=False),
        mock.patch.object(
            issues_contract, "utc_now", lambda: _FIXED_ISSUE_TIMESTAMP
        ),
        mock.patch(
            "amussis.languages.python.detect_python_security",
            stub_python_security,
        ),
        mock.patch.object(review_mod, "detect_with_jscpd_result", stub_jscpd),
        mock.patch.object(prefetch_mod, "detect_with_jscpd_result", stub_jscpd),
        mock.patch.object(scan_mod, "clear_review_phase_prefetch", spy_clear),
        mock.patch.object(
            scan_mod, "_execute_phase_isolated", tracked_execute
        ),
        mock.patch(
            "concurrent.futures.ThreadPoolExecutor",
            _TrackedThreadPoolExecutor,
        ),
        runtime_scope(rt),
        file_cache_scope(runtime=rt),
    ):
        lang_cfg = get_lang("python")
        issues, potentials = generate_issues(
            root,
            lang=lang_cfg,
            options=PlanScanOptions(
                include_slow=include_slow,
                profile=profile,
            ),
        )
    return issues, potentials


def _observed_scan_result(
    lang_run: object,
    issues: list[Any],
    potentials: dict[str, Any],
    phase_calls: list[dict[str, object]],
    phase_executors: list[tuple[int, int]],
    main_thread_id: int,
) -> SimpleNamespace:
    return SimpleNamespace(
        issues=list(issues),
        issues_json=json.dumps(issues, sort_keys=True, ensure_ascii=False),
        potentials=dict(potentials),
        detector_coverage=_json_snapshot(
            getattr(lang_run, "detector_coverage", {})
        ),
        coverage_warnings=_json_snapshot(
            getattr(lang_run, "coverage_warnings", [])
        ),
        phase_executors=phase_executors,
        phase_thread_ids={int(call["thread_id"]) for call in phase_calls},
        phase_call_count=len(phase_calls),
        main_thread_id=main_thread_id,
    )


def _run_scan_with_workers(
    root: Path,
    workers: str,
    *,
    include_slow: bool,
    profile: str,
) -> SimpleNamespace:
    """Run one real scan while observing pool use, threads, and runtime coverage."""
    phase_calls: list[dict[str, object]] = []
    phase_calls_lock = threading.Lock()
    main_thread_id = threading.get_ident()
    gate = _ThreadGate()
    original_execute = scan_mod._execute_phase_isolated

    def tracked_execute(*args: object, **kwargs: object):
        phase = _phase_argument(args, kwargs)
        tid = threading.get_ident()
        gate.wait_for_peer(tid, main_thread_id)
        _record_phase_call(phase_calls, phase_calls_lock, tid, phase)
        return original_execute(*args, **kwargs)

    _TrackedThreadPoolExecutor.instances.clear()
    captured_langs: list[object] = []
    real_clear = scan_mod.clear_review_phase_prefetch

    def spy_clear(lang: object) -> None:
        captured_langs.append(lang)
        real_clear(lang)

    issues, potentials = _execute_observed_scan(
        root,
        workers,
        include_slow=include_slow,
        profile=profile,
        tracked_execute=tracked_execute,
        spy_clear=spy_clear,
        stub_python_security=_make_python_security_stub(),
        stub_jscpd=_make_jscpd_stub(),
    )

    if len(captured_langs) != 1:
        raise AssertionError(
            "expected one captured LangRun from cleanup, "
            f"got {len(captured_langs)}"
        )
    return _observed_scan_result(
        captured_langs[0],
        issues,
        potentials,
        phase_calls,
        _collect_phase_executors(tracked_execute),
        main_thread_id,
    )


def _create_sample_python_project(root: Path) -> None:
    """Create a small multi-file Python project that exercises several phases."""
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "alpha.py").write_text(
        '''"""Alpha module."""

def compute_score(items: list[int]) -> int:
    total = 0
    for idx, value in enumerate(items):
        if value > 10:
            total += value * 2
        elif value > 0:
            total += value
        else:
            total -= idx
    return total


def helper_unused(x: int) -> int:
    return x + 1
''',
        encoding="utf-8",
    )
    (root / "pkg" / "beta.py").write_text(
        '''"""Beta module with duplicate logic."""

def compute_score_copy(items: list[int]) -> int:
    total = 0
    for idx, value in enumerate(items):
        if value > 10:
            total += value * 2
        elif value > 0:
            total += value
        else:
            total -= idx
    return total


def format_label(name: str, count: int) -> str:
    return f"{name}:{count}"
''',
        encoding="utf-8",
    )
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "test_alpha.py").write_text(
        '''from pkg.alpha import compute_score

def test_compute() -> None:
    assert compute_score([1, 20]) == 41
''',
        encoding="utf-8",
    )


def _record_initial_security_coverage(lang: Any) -> None:
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector="security",
            status="reduced",
            confidence=0.9,
            summary="Initial partial coverage.",
            reason="unreadable_files",
        ),
    )


def _security_thread_payloads() -> dict[str, DetectorCoverageStatus]:
    return {
        "thread-a": DetectorCoverageStatus(
            detector="security",
            status="reduced",
            confidence=0.6,
            summary="Primary partial coverage.",
            reason="missing_dependency",
        ),
        "thread-b": DetectorCoverageStatus(
            detector="security",
            status="reduced",
            confidence=0.35,
            summary="Secondary partial coverage.",
            reason="missing_dependency",
        ),
    }


def _security_phase_harness(
    lang: Any,
) -> tuple[
    threading.local,
    dict[str, DetectorCoverageStatus],
    Callable[..., tuple[list, int]],
]:
    thread_payload = threading.local()
    payloads = _security_thread_payloads()

    def detect_lang_security(_files, _zone_map) -> LangSecurityResult:
        return LangSecurityResult(
            entries=[],
            files_scanned=1,
            coverage=thread_payload.coverage,
        )

    lang.detect_lang_security_detailed = detect_lang_security

    entry_barrier = threading.Barrier(2, timeout=5)

    def detect_security_issues(
        _files, _zone_map, _name, **_kwargs
    ) -> tuple[list, int]:
        entry_barrier.wait(timeout=5)
        return [], 0

    return thread_payload, payloads, detect_security_issues


def _make_coverage_lock_spies(
    state: dict[str, int], state_lock: threading.Lock
) -> tuple[Callable[..., object], Callable[..., object]]:
    real_merge = coverage_helpers_mod._merge_detector_coverage
    real_publish = coverage_helpers_mod._publish_coverage_warning

    def slow_merge(existing, incoming):
        with state_lock:
            state["merge_calls"] += 1
            state["active_merge"] += 1
            state["max_merge"] = max(state["max_merge"], state["active_merge"])
        try:
            # Widen the check-then-act window: without _COVERAGE_LOCK
            # both workers overlap here and lose one summary/confidence.
            time.sleep(0.1)
            return real_merge(existing, incoming)
        finally:
            with state_lock:
                state["active_merge"] -= 1

    def slow_publish(warnings, detector, record):
        with state_lock:
            state["publish_calls"] += 1
            state["active_publish"] += 1
            state["max_publish"] = max(
                state["max_publish"], state["active_publish"]
            )
        try:
            time.sleep(0.02)
            return real_publish(warnings, detector, record)
        finally:
            with state_lock:
                state["active_publish"] -= 1

    return slow_merge, slow_publish


def _run_security_phase_workers(
    scan_root: Path,
    lang: Any,
    *,
    thread_payload: threading.local,
    payloads: dict[str, DetectorCoverageStatus],
    detect_security_issues: Callable[..., tuple[list, int]],
    slow_merge: Callable[..., object],
    slow_publish: Callable[..., object],
) -> SimpleNamespace:
    errors: list[BaseException] = []
    results: dict[str, tuple[list, dict[str, int]]] = {}
    results_lock = threading.Lock()

    def worker(name: str) -> None:
        try:
            thread_payload.coverage = payloads[name]
            issues, potentials = phase_security(
                scan_root,
                lang,  # type: ignore[arg-type]
                detect_security_issues=detect_security_issues,
            )
            with results_lock:
                results[name] = (issues, potentials)
        except BaseException as exc:  # noqa: BLE001
            with results_lock:
                errors.append(exc)

    with (
        mock.patch.object(
            coverage_helpers_mod, "_merge_detector_coverage", slow_merge
        ),
        mock.patch.object(
            coverage_helpers_mod, "_publish_coverage_warning", slow_publish
        ),
    ):
        threads = [
            threading.Thread(target=worker, args=(name,)) for name in payloads
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
    return SimpleNamespace(threads=threads, errors=errors, results=results)


def _seed_prefetch_futures(
    lang: Any,
    keys: list[str],
    scan_root: Path,
    zone_map: object,
) -> None:
    futures = _get_prefetch_futures(lang, create=True)
    for key in keys:
        fut: concurrent.futures.Future[str] = concurrent.futures.Future()
        fut.set_result(key)
        futures[key] = fut
        _stash_detector_inputs(
            lang,
            detector=key,
            scan_root=scan_root,
            zone_map=zone_map,
            files=[f"{key}.py"],
            fingerprint=f"fp_{key}",
        )


def _pop_and_consume_prefetch(
    lang: Any,
    key: str,
    scan_root: Path,
    zone_map: object,
    missing: object,
) -> tuple[object, object]:
    future = _pop_prefetch_future(lang, key)
    future_value = future.result() if future is not None else missing
    consumed = _consume_detector_inputs(
        lang,
        detector=key,
        scan_root=scan_root,
        zone_map=zone_map,
    )
    return future_value, consumed


def _run_prefetch_race(
    lang: Any,
    keys: list[str],
    scan_root: Path,
    zone_map: object,
    missing: object,
) -> SimpleNamespace:
    barrier = threading.Barrier(len(keys) + 1, timeout=5)
    first_pair_observed = threading.Event()
    clear_saw_pair: list[bool] = []
    observed: dict[str, tuple[object, object]] = {}
    popped_keys: set[str] = set()
    consumed_keys: set[str] = set()
    errors: list[BaseException] = []
    res_lock = threading.Lock()

    def worker(k: str) -> None:
        try:
            barrier.wait(timeout=5)
            future_value, consumed = _pop_and_consume_prefetch(
                lang, k, scan_root, zone_map, missing
            )
            with res_lock:
                observed[k] = (future_value, consumed)
                if future_value is not missing:
                    popped_keys.add(k)
                if consumed is not None:
                    consumed_keys.add(k)
            if future_value is not missing and consumed is not None:
                first_pair_observed.set()
        except BaseException as exc:  # noqa: BLE001
            with res_lock:
                errors.append(exc)

    def clearer() -> None:
        try:
            barrier.wait(timeout=5)
            saw_pair = first_pair_observed.wait(timeout=5)
            with res_lock:
                clear_saw_pair.append(saw_pair)
            clear_review_phase_prefetch(lang)
        except BaseException as exc:  # noqa: BLE001
            with res_lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(k,)) for k in keys]
    threads.append(threading.Thread(target=clearer))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    return SimpleNamespace(
        threads=threads,
        errors=errors,
        observed=observed,
        popped_keys=popped_keys,
        consumed_keys=consumed_keys,
        clear_saw_pair=clear_saw_pair,
    )


class TestParallelScanDeterminism(unittest.TestCase):
    def _assert_parallel_matches_sequential(
        self, seq: SimpleNamespace, par: SimpleNamespace
    ) -> None:
        self.assertEqual(
            par.issues_json,
            seq.issues_json,
            "full serialized issues (all fields and order) must match",
        )
        self.assertEqual(par.issues, seq.issues)
        self.assertEqual(par.potentials, seq.potentials)
        self.assertEqual(par.detector_coverage, seq.detector_coverage)
        self.assertEqual(
            sorted(
                json.dumps(entry, sort_keys=True, ensure_ascii=False)
                for entry in par.coverage_warnings
            ),
            sorted(
                json.dumps(entry, sort_keys=True, ensure_ascii=False)
                for entry in seq.coverage_warnings
            ),
        )
        self.assertTrue(seq.detector_coverage, "coverage comparison must be non-vacuous")
        self.assertIn("security", seq.detector_coverage)
        self.assertEqual(
            seq.detector_coverage["security"]["status"], "reduced"
        )
        self.assertEqual(
            seq.detector_coverage["security"]["confidence"], 0.7
        )
        self.assertTrue(
            seq.coverage_warnings,
            "stubbed reduced security coverage must publish a warning",
        )
        self.assertTrue(
            any(
                warning.get("detector") == "security"
                for warning in seq.coverage_warnings
            ),
            "reduced security coverage must appear in warnings",
        )
        self.assertGreaterEqual(seq.phase_call_count, 2)

        # workers=1 is the no-pool control: every phase runs on the caller thread.
        self.assertEqual(seq.phase_executors, [])
        self.assertEqual(seq.phase_thread_ids, {seq.main_thread_id})

        # workers=4 must actually submit work to a multi-worker phase pool and
        # execute at least two phases on distinct worker threads.
        self.assertTrue(par.phase_executors, "workers=4 must create a phase pool")
        self.assertTrue(
            all(max_workers > 1 for max_workers, _ in par.phase_executors),
            f"phase executor max_workers must exceed 1: {par.phase_executors}",
        )
        self.assertGreaterEqual(
            sum(submitted for _, submitted in par.phase_executors),
            2,
            "workers=4 must submit multiple phases to the pool",
        )
        worker_threads = par.phase_thread_ids - {par.main_thread_id}
        self.assertGreaterEqual(
            len(worker_threads),
            2,
            f"workers=4 must run phases on multiple threads: {par.phase_thread_ids}",
        )

    def test_parallel_workers_4_matches_sequential_workers_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            _create_sample_python_project(root)

            seq = _run_scan_with_workers(
                root, "1", include_slow=False, profile="objective"
            )
            par = _run_scan_with_workers(
                root, "4", include_slow=False, profile="objective"
            )

            self._assert_parallel_matches_sequential(seq, par)

    def test_parallel_workers_4_matches_sequential_with_slow_phases(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            _create_sample_python_project(root)

            seq = _run_scan_with_workers(
                root, "1", include_slow=True, profile="full"
            )
            par = _run_scan_with_workers(
                root, "4", include_slow=True, profile="full"
            )

            self._assert_parallel_matches_sequential(seq, par)
            self.assertTrue(
                any(
                    issue.get("detector") == "boilerplate_duplication"
                    for issue in seq.issues
                ),
                "slow-enabled full profile must include the stubbed jscpd phase",
            )

    def test_run_phases_runs_concurrently_and_merges_in_phase_order(self) -> None:
        barrier = threading.Barrier(2, timeout=5)
        second_future_done = threading.Event()
        completion_order: list[str] = []
        calls: list[str] = []
        workers: list[threading.Thread] = []
        record_lock = threading.Lock()

        def record_completion(label: str) -> None:
            with record_lock:
                completion_order.append(label)

        def first_run(_path: Path, _lang: object):
            with record_lock:
                calls.append("first")
                workers.append(threading.current_thread())
            barrier.wait(timeout=5)
            if not second_future_done.wait(timeout=5):
                raise AssertionError("second phase future did not finish first")
            record_completion("first")
            return [
                issues_contract.make_issue(
                    "phase_one",
                    "sample.py",
                    "first",
                    tier=3,
                    confidence="medium",
                    summary="phase one",
                )
            ], {"phase_one": 1}

        def second_run(_path: Path, _lang: object):
            with record_lock:
                calls.append("second")
                workers.append(threading.current_thread())
            barrier.wait(timeout=5)
            record_completion("second")
            return [
                issues_contract.make_issue(
                    "phase_two",
                    "sample.py",
                    "second",
                    tier=3,
                    confidence="medium",
                    summary="phase two",
                )
            ], {"phase_two": 2}

        class _FutureDoneObserver(concurrent.futures.ThreadPoolExecutor):
            def submit(self, fn, /, *args, **kwargs):
                future = super().submit(fn, *args, **kwargs)
                phase = kwargs.get("phase")
                if phase is None:
                    for candidate in args:
                        if getattr(candidate, "label", None) == "second":
                            phase = candidate
                            break
                if getattr(phase, "label", None) == "second":
                    future.add_done_callback(lambda _f: second_future_done.set())
                return future

        phases = [
            DetectorPhase("first", first_run, parallel_safe=True),
            DetectorPhase("second", second_run, parallel_safe=True),
        ]
        lang = SimpleNamespace(
            name="python",
            zone_map=None,
            detector_coverage={},
            coverage_warnings=[],
            phase_failures=[],
            runtime_cache={},
            review_cache={},
        )
        with (
            mock.patch.dict(
                os.environ, {"AMUSSIS_SCAN_WORKERS": "4"}, clear=False
            ),
            mock.patch(
                "concurrent.futures.ThreadPoolExecutor",
                _FutureDoneObserver,
            ),
        ):
            issues, potentials = scan_mod._run_phases(Path("."), lang, phases)

        self.assertCountEqual(calls, ["first", "second"])
        self.assertEqual(completion_order, ["second", "first"])
        self.assertEqual(
            [issue["detector"] for issue in issues],
            ["phase_one", "phase_two"],
        )
        self.assertEqual(potentials, {"phase_one": 1, "phase_two": 2})
        self.assertEqual(list(potentials), ["phase_one", "phase_two"])
        self.assertEqual(scan_mod.phase_failures(lang), [])
        self.assertEqual(lang.phase_failures, [])
        self.assertEqual(len(workers), 2)
        self.assertEqual(len({id(worker) for worker in workers}), 2)
        for worker in workers:
            self.assertFalse(
                worker.is_alive(), "phase worker thread leaked after pool exit"
            )

    def test_file_text_cache_thread_local_last_error_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            good_file = root / "good.py"
            good_file.write_text("x = 1\n", encoding="utf-8")
            missing_file = root / "missing.py"

            cache = FileTextCache()
            barrier = threading.Barrier(2)
            outcomes: dict[str, str | None] = {}
            errors: list[BaseException] = []

            def worker_missing() -> None:
                try:
                    res = cache.read_result(str(missing_file))
                    assert res.error_kind == "FileNotFoundError"
                    barrier.wait(timeout=5)
                    # Even after worker_good overwrites its own thread-local slot,
                    # this thread still sees its own FileNotFoundError.
                    barrier.wait(timeout=5)
                    outcomes["missing"] = cache.last_error_kind(str(missing_file))
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            def worker_good() -> None:
                try:
                    barrier.wait(timeout=5)
                    res = cache.read_result(str(good_file))
                    assert res.error_kind is None
                    barrier.wait(timeout=5)
                    outcomes["good"] = cache.last_error_kind(str(good_file))
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            t1 = threading.Thread(target=worker_missing)
            t2 = threading.Thread(target=worker_good)
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)

            self.assertEqual(errors, [])
            self.assertEqual(outcomes.get("missing"), "FileNotFoundError")
            self.assertIsNone(outcomes.get("good"))

    def test_gitignore_cache_lock_deduplicates_concurrent_subprocesses(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            rt = make_runtime_context()
            rt.cache_enabled = True
            call_count = 0
            barrier = threading.Barrier(4)
            results: list[frozenset[str] | None] = []
            results_lock = threading.Lock()

            def slow_git(_root: Path) -> frozenset[str]:
                nonlocal call_count
                call_count += 1
                time.sleep(0.05)
                return frozenset({"ignored.log"})

            def worker() -> None:
                barrier.wait(timeout=5)
                res = _ignored_relpaths_for_root(
                    root, runtime=rt, respect_gitignore=True
                )
                with results_lock:
                    results.append(res)

            with mock.patch(
                "amussis.base.discovery.source._git_ignored_relpaths",
                side_effect=slow_git,
            ):
                threads = [threading.Thread(target=worker) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=5)

            self.assertEqual(call_count, 1)
            self.assertEqual(len(results), 4)
            for res in results:
                self.assertEqual(res, frozenset({"ignored.log"}))

    def _assert_security_merge_results(
        self,
        lang: Any,
        state: dict[str, int],
        results: dict[str, tuple[list, dict[str, int]]],
        payloads: dict[str, DetectorCoverageStatus],
    ) -> None:
        self.assertEqual(set(results), set(payloads))
        for result_issues, result_potentials in results.values():
            self.assertEqual(result_issues, [])
            self.assertEqual(result_potentials, {"security": 1})
        self.assertEqual(state["merge_calls"], 2)
        self.assertEqual(state["publish_calls"], 2)
        self.assertEqual(
            state["max_merge"],
            1,
            "coverage recorder merge sections overlapped outside _COVERAGE_LOCK",
        )
        self.assertEqual(
            state["max_publish"],
            1,
            "coverage warning publication overlapped outside _COVERAGE_LOCK",
        )
        expected_summaries = (
            "Initial partial coverage.",
            "Primary partial coverage.",
            "Secondary partial coverage.",
        )
        coverage = lang.detector_coverage["security"]
        self.assertEqual(coverage["status"], "reduced")
        self.assertEqual(coverage["confidence"], 0.35)
        for summary in expected_summaries:
            self.assertIn(summary, coverage["summary"])
        self.assertEqual(len(lang.coverage_warnings), 1)
        warning = lang.coverage_warnings[0]
        self.assertEqual(warning, coverage)
        self.assertEqual(warning["detector"], "security")
        self.assertEqual(warning["status"], "reduced")
        self.assertEqual(warning["confidence"], 0.35)
        for summary in expected_summaries:
            self.assertIn(summary, warning["summary"])

    def test_phase_security_coverage_lock_serializes_concurrent_merges(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            scan_root = Path(tmpdir).resolve()
            lang = SimpleNamespace(
                name="python",
                zone_map=None,
                detector_coverage={},
                coverage_warnings=[],
                runtime_cache={},
                file_finder=lambda _p: [],
            )
            _record_initial_security_coverage(lang)
            thread_payload, payloads, detect_security_issues = (
                _security_phase_harness(lang)
            )
            state_lock = threading.Lock()
            state = {
                "active_merge": 0,
                "max_merge": 0,
                "merge_calls": 0,
                "active_publish": 0,
                "max_publish": 0,
                "publish_calls": 0,
            }
            slow_merge, slow_publish = _make_coverage_lock_spies(
                state, state_lock
            )
            outcome = _run_security_phase_workers(
                scan_root,
                lang,
                thread_payload=thread_payload,
                payloads=payloads,
                detect_security_issues=detect_security_issues,
                slow_merge=slow_merge,
                slow_publish=slow_publish,
            )

            for thread in outcome.threads:
                self.assertFalse(
                    thread.is_alive(),
                    f"{thread.name} did not exit (deadlock/leaked thread)",
                )
            self.assertEqual(outcome.errors, [])
            self._assert_security_merge_results(
                lang, state, outcome.results, payloads
            )

    def test_process_runner_hardening(self) -> None:
        class _ReentrantStream:
            def close(self) -> None:
                raise RuntimeError("reentrant call inside BufferedReader")

        # Must swallow RuntimeError without raising.
        _close_stream(_ReentrantStream())

        with self.assertRaises(TypeError):
            run_bounded(["echo", "hi"], max_output_bytes=True)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            run_bounded(["echo", "hi"], max_input_bytes=False)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            run_bounded(["echo", "hi"], timeout=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            run_bounded(["echo", "hi"], timeout=math.nan)
        with self.assertRaises(ValueError):
            run_bounded(["echo", "hi"], timeout=math.inf)

        wait_timeouts: list[float | None] = []

        class _StuckProc:
            pid = 999999
            returncode = None
            stdout = None
            stderr = None
            stdin = None

            def wait(self, timeout: float | None = None) -> int:
                wait_timeouts.append(timeout)
                raise subprocess.TimeoutExpired(["stuck"], timeout or 0)

        with (
            mock.patch("subprocess.Popen", return_value=_StuckProc()),
            mock.patch("amussis.base.process_runner.terminate_process_tree"),
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                run_bounded(["stuck"], timeout=0.1, capture_output=False)

        self.assertEqual(wait_timeouts, [0.1, _DRAIN_GRACE_SECONDS])

    def test_attestation_hardening(self) -> None:
        self.assertIsNone(validate_substantive_attestation("a        b"))
        self.assertIsNone(validate_substantive_attestation("[placeholder text]"))
        self.assertIsNone(validate_substantive_attestation("<reason for skipping>"))
        valid = "[JIRA-1234] Verified auth middleware [sec-approved]"
        self.assertEqual(validate_substantive_attestation(valid), valid)

    def _collect_prefetch_pairs(
        self,
        iteration: int,
        keys: list[str],
        missing: object,
        observed: dict[str, tuple[object, object]],
    ) -> tuple[list[str], set[str]]:
        full_pairs: list[str] = []
        cleared_keys: set[str] = set()
        for key in keys:
            future_value, consumed = observed[key]
            if future_value is not missing:
                self.assertEqual(
                    future_value,
                    key,
                    f"iteration {iteration}: future key {key!r} resolved "
                    f"to {future_value!r}",
                )
            if consumed is not None:
                self.assertEqual(
                    consumed,
                    ([f"{key}.py"], f"fp_{key}"),
                    f"iteration {iteration}: consumed payload for {key!r} "
                    f"was {consumed!r}",
                )
            if future_value is not missing and consumed is not None:
                full_pairs.append(key)
            elif future_value is missing and consumed is None:
                cleared_keys.add(key)
        return full_pairs, cleared_keys

    def test_concurrent_prefetch_pop_and_consume_inputs_is_thread_safe(self) -> None:
        missing = object()
        with tempfile.TemporaryDirectory() as tmpdir:
            scan_root = Path(tmpdir).resolve()
            zone_map = object()

            for iteration in range(40):
                lang = SimpleNamespace()
                keys = [f"det_{i}" for i in range(6)]
                _seed_prefetch_futures(lang, keys, scan_root, zone_map)
                outcome = _run_prefetch_race(
                    lang, keys, scan_root, zone_map, missing
                )

                for thread in outcome.threads:
                    self.assertFalse(
                        thread.is_alive(),
                        f"iteration {iteration}: {thread.name} leaked or deadlocked",
                    )
                self.assertEqual(outcome.errors, [])
                self.assertEqual(outcome.clear_saw_pair, [True])
                self.assertEqual(set(outcome.observed), set(keys))

                full_pairs, cleared_keys = self._collect_prefetch_pairs(
                    iteration, keys, missing, outcome.observed
                )
                self.assertTrue(
                    full_pairs,
                    f"iteration {iteration}: no pop+consume full pair was observed",
                )
                self.assertEqual(
                    outcome.popped_keys | outcome.consumed_keys | cleared_keys,
                    set(keys),
                    f"iteration {iteration}: unaccounted prefetch keys",
                )
                self.assertEqual(
                    cleared_keys,
                    set(keys) - (outcome.popped_keys | outcome.consumed_keys),
                )
                self.assertEqual(_get_prefetch_futures(lang, create=False), {})
                for key in keys:
                    self.assertIsNone(
                        _consume_detector_inputs(
                            lang,
                            detector=key,
                            scan_root=scan_root,
                            zone_map=zone_map,
                        ),
                        f"iteration {iteration}: stash payload for {key!r} "
                        "survived cleanup",
                    )

    def test_coverage_warnings_order_is_deterministic(self) -> None:
        lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
        detectors = ["zeta", "alpha", "mu", "beta", "omega"]
        barrier = threading.Barrier(len(detectors))
        errors: list[BaseException] = []

        def worker(det: str) -> None:
            try:
                barrier.wait(timeout=5)
                _record_detector_coverage(
                    lang,
                    DetectorCoverageStatus(
                        detector=det,
                        status="reduced",
                        confidence=0.5,
                        summary=f"Partial {det}",
                        reason="missing_dependency",
                    ),
                )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(d,)) for d in detectors]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(errors, [])
        self.assertEqual(
            [w["detector"] for w in lang.coverage_warnings],
            sorted(detectors),
        )


if __name__ == "__main__":
    unittest.main()
