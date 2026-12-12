"""Cargo-trio background prefetch: serialized launch, slot consumption.

The three cargo phases (clippy/check/rustdoc) launch at scan start as
ONE background task that runs each phase's own ``run`` sequentially
against a proxy lang — cargo's target-dir lock serializes concurrent
builds anyway, so parallel launches would only queue on the lock.
Phase slots in ``_run_phases`` then consume the prefetched
``(issues, potentials)`` instead of re-running their tool, and the
coverage records recorded against the proxy replay onto the real lang.

Integration pin: real rust tool phases through real ``_run_phases``
execute each cargo subprocess exactly once per scan.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import amussis.engine.detectors.dupes as dupes_mod
import amussis.languages._framework.base.shared_phases_prefetch as prefetch_mod
import amussis.languages._framework.base.shared_phases_review as review_mod
from amussis.engine.detectors.base import FunctionInfo
from amussis.engine.scan import _run_phases
from amussis.languages._framework.base.types import DetectorPhase
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult


class _GatedExecutor:
    """Executor whose submitted work blocks until the test opens the gate."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.submitted: list = []

    def submit(self, fn, *args, **kwargs):
        future: concurrent.futures.Future = concurrent.futures.Future()
        self.submitted.append(fn)

        def _run() -> None:
            self.gate.wait(timeout=10)
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as exc:  # noqa: BLE001 - test double
                future.set_exception(exc)

        threading.Thread(target=_run, daemon=True).start()
        return future


def _phase(label: str, run) -> DetectorPhase:
    return DetectorPhase(label=label, run=run)


def _cargo_phases(calls: list[str]) -> list[DetectorPhase]:
    def make(label: str):
        def run(path, lang):
            calls.append(label)
            return [], {label: 0}

        return _phase(label, run)

    return [make("cargo clippy"), make("cargo check"), make("cargo rustdoc")]


def _lang(**extra) -> SimpleNamespace:
    return SimpleNamespace(
        name="rust",
        zone_map=None,
        review_cache={},
        file_finder=lambda _path: ["src/lib.rs"],
        detector_coverage={},
        coverage_warnings=[],
        phase_failures=[],
        **extra,
    )


def test_prewarm_launches_serialized_cargo_task_once(
    monkeypatch, tmp_path: Path
) -> None:
    executor = _GatedExecutor()
    monkeypatch.setattr(prefetch_mod, "_PREFETCH_EXECUTOR", executor)
    calls: list[str] = []
    lang = _lang()

    prefetch_mod.prewarm_review_phase_detectors(
        tmp_path, lang, _cargo_phases(calls)
    )
    assert len(executor.submitted) == 1  # one future, not one per cargo phase

    executor.gate.set()
    future = prefetch_mod._pop_prefetch_future(lang, prefetch_mod._PREFETCH_CARGO_KEY)
    assert future is not None
    outcomes = future.result(timeout=10)
    assert [outcome.label for outcome in outcomes] == [
        "cargo clippy",
        "cargo check",
        "cargo rustdoc",
    ]
    assert calls == ["cargo clippy", "cargo check", "cargo rustdoc"]


def test_prewarm_skips_cargo_when_no_cargo_phase_present(
    monkeypatch, tmp_path: Path
) -> None:
    executor = _GatedExecutor()
    monkeypatch.setattr(prefetch_mod, "_PREFETCH_EXECUTOR", executor)
    lang = _lang()

    prefetch_mod.prewarm_review_phase_detectors(
        tmp_path,
        lang,
        [_phase("Duplicates", lambda path, lang: ([], {}))],
    )
    assert prefetch_mod._get_prefetch_futures(lang, create=False) == {}


def test_cargo_task_never_overlaps_phase_execution(
    monkeypatch, tmp_path: Path
) -> None:
    state = {"active": 0, "peak": 0}
    lock = threading.Lock()

    def make(label: str):
        def run(path, lang):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.05)
            with lock:
                state["active"] -= 1
            return [], {label: 0}

        return _phase(label, run)

    phases = [make("cargo clippy"), make("cargo check"), make("cargo rustdoc")]
    lang = _lang()
    prefetch_mod.prewarm_review_phase_detectors(tmp_path, lang, phases)
    future = prefetch_mod._pop_prefetch_future(lang, prefetch_mod._PREFETCH_CARGO_KEY)
    assert future is not None
    future.result(timeout=10)
    assert state["peak"] == 1


def test_consume_returns_none_without_prefetch(tmp_path: Path) -> None:
    lang = _lang()
    assert prefetch_mod._consume_cargo_prefetch_outcome(lang, "cargo clippy") is None


def test_non_cargo_slot_never_blocks_on_trio_future(
    monkeypatch, tmp_path: Path
) -> None:
    """The first (non-cargo) scan slot must not stall on the cargo future."""
    executor = _GatedExecutor()
    monkeypatch.setattr(prefetch_mod, "_PREFETCH_EXECUTOR", executor)
    calls: list[str] = []
    lang = _lang()
    prefetch_mod.prewarm_review_phase_detectors(
        tmp_path, lang, _cargo_phases(calls)
    )

    started = time.perf_counter()
    outcome = prefetch_mod._consume_cargo_prefetch_outcome(
        lang, "Structural analysis"
    )
    elapsed = time.perf_counter() - started

    assert outcome is None
    assert elapsed < 1.0  # gate still closed; a block would wait ~10s


def test_one_phase_failure_does_not_abort_or_double_run_trio(
    monkeypatch, tmp_path: Path
) -> None:
    """A raising cargo phase neither aborts the others nor re-runs them."""
    calls: list[str] = []

    def ok(label: str):
        def run(path, lang):
            calls.append(label)
            return [], {label: 0}

        return _phase(label, run)

    def boom(path, lang):
        calls.append("cargo check")
        raise RuntimeError("cargo check exploded")
    phases = [ok("cargo clippy"), _phase("cargo check", boom), ok("cargo rustdoc")]
    lang = _lang()
    prefetch_mod.prewarm_review_phase_detectors(tmp_path, lang, phases)
    issues, potentials = _run_phases(tmp_path, lang, phases)  # type: ignore[arg-type]

    assert calls == ["cargo clippy", "cargo check", "cargo rustdoc"]
    assert potentials == {"cargo clippy": 0, "cargo rustdoc": 0}
    assert issues == []
    failures = lang.phase_failures
    assert any(
        entry.get("detector") == "cargo check" for entry in failures
    )


def test_run_phases_consumes_prefetch_exactly_once(
    monkeypatch, tmp_path: Path
) -> None:
    """Real ``_run_phases``: each cargo phase's run executes once total."""
    calls: list[str] = []

    def make(label: str, detector: str):
        def run(path, lang):
            calls.append(label)
            return [], {detector: 0}

        return _phase(label, run)

    phases = [
        make("cargo clippy", "clippy_warning"),
        make("cargo check", "cargo_error"),
        make("cargo rustdoc", "rustdoc_warning"),
        _phase("Other", lambda path, lang: calls.append("other") or ([], {})),
    ]
    lang = _lang()
    prefetch_mod.prewarm_review_phase_detectors(tmp_path, lang, phases)
    issues, potentials = _run_phases(tmp_path, lang, phases)  # type: ignore[arg-type]

    assert calls.count("cargo clippy") == 1
    assert calls.count("cargo check") == 1
    assert calls.count("cargo rustdoc") == 1
    assert calls.count("other") == 1
    assert potentials == {
        "clippy_warning": 0,
        "cargo_error": 0,
        "rustdoc_warning": 0,
    }
    assert issues == []


def test_real_rust_tool_phases_run_exactly_once_through_run_phases(
    monkeypatch, tmp_path: Path
) -> None:
    """Integration: real rust clippy/check/rustdoc phases, fake cargo runs.

    Each of the three cargo subprocesses must execute exactly once —
    in the background task — and the phase slots must consume those
    outcomes (issues/potentials identical to a synchronous run).
    """
    from amussis.languages.rust import phases as rust_phases

    subprocess_calls: list[str] = []

    def fake_run_cargo_result(command, path, parser):
        subprocess_calls.append(command)
        return ToolRunResult(entries=[], status="ok", returncode=0)

    def fake_rustdoc(path):
        subprocess_calls.append("rustdoc")
        return ToolRunResult(entries=[], status="ok", returncode=0)

    monkeypatch.setattr(rust_phases, "run_cargo_result", fake_run_cargo_result)
    monkeypatch.setattr(rust_phases, "run_rustdoc_result", fake_rustdoc)

    phases = [
        rust_phases.tool_phase_clippy(),
        rust_phases.tool_phase_check(),
        rust_phases.tool_phase_rustdoc(),
    ]
    lang = _lang()
    prefetch_mod.prewarm_review_phase_detectors(tmp_path, lang, phases)
    issues, potentials = _run_phases(tmp_path, lang, phases)  # type: ignore[arg-type]

    assert len(subprocess_calls) == 3
    assert subprocess_calls.count("rustdoc") == 1
    assert sum("clippy" in cmd for cmd in subprocess_calls) == 1
    assert sum("cargo check" in cmd for cmd in subprocess_calls) == 1
    assert issues == []
    assert potentials == {
        "clippy_warning": 0,
        "cargo_error": 0,
        "rustdoc_warning": 0,
    }


def test_coverage_records_replay_onto_real_lang(
    monkeypatch, tmp_path: Path
) -> None:
    """Proxy-recorded reduced coverage lands on the real lang at consume."""

    def failing_run(path, lang):
        review_mod._record_detector_coverage(
            lang,
            {
                "detector": "clippy_warning",
                "status": "reduced",
                "confidence": 0.0,
                "summary": "cargo clippy tooling unavailable (tool_failed)",
                "reason": "tool_failed",
            },
        )
        return [], {}

    phases = [_phase("cargo clippy", failing_run)]
    lang = _lang()
    prefetch_mod.prewarm_review_phase_detectors(tmp_path, lang, phases)
    _run_phases(tmp_path, lang, phases)  # type: ignore[arg-type]

    assert lang.detector_coverage["clippy_warning"]["status"] == "reduced"
    assert lang.detector_coverage["clippy_warning"]["reason"] == "tool_failed"


def test_proxy_isolates_real_langrun_state(tmp_path: Path) -> None:
    """Regression: LangRun delegates coverage to ``.state``; a shallow copy
    shares it, so the proxy must copy the state object too — otherwise the
    background task writes the real run's maps and the per-phase clear
    wipes main-thread records.
    """
    from amussis.languages.framework import get_lang, make_lang_run

    lang = make_lang_run(get_lang("rust"))
    pre_existing = {
        "detector": "structural",
        "status": "full",
        "confidence": 1.0,
        "summary": "recorded main-thread before prefetch",
        "impact": "",
        "remediation": "",
        "tool": "",
        "reason": "",
    }
    lang.detector_coverage["structural"] = pre_existing  # type: ignore[assignment]
    original_identity = id(lang.detector_coverage)
    original_warnings_identity = id(lang.coverage_warnings)

    def failing_run(path, proxy):
        review_mod._record_detector_coverage(
            proxy,
            {
                "detector": "clippy_warning",
                "status": "reduced",
                "confidence": 0.0,
                "summary": "cargo clippy tooling unavailable (tool_failed)",
                "reason": "tool_failed",
            },
        )
        return [], {}

    phases = [_phase("cargo clippy", failing_run)]
    prefetch_mod.prewarm_review_phase_detectors(tmp_path, lang, phases)

    # Background run finished against the proxy; the real lang must be
    # untouched until consumption replay.
    assert id(lang.detector_coverage) == original_identity
    assert id(lang.coverage_warnings) == original_warnings_identity
    assert lang.detector_coverage == {"structural": pre_existing}
    assert "clippy_warning" not in lang.detector_coverage

    _run_phases(tmp_path, lang, phases)  # type: ignore[arg-type]

    assert lang.detector_coverage["structural"] == pre_existing
    assert lang.detector_coverage["clippy_warning"]["status"] == "reduced"


def _make_fn(name: str, lines: list[str]) -> FunctionInfo:
    normalized = "\n".join(line.strip() for line in lines)
    return FunctionInfo(
        name=name,
        file=f"{name}.py",
        line=1,
        end_line=len(lines) + 1,
        loc=len(lines),
        body="\n".join(lines),
        normalized=normalized,
        body_hash=hashlib.sha256(normalized.encode()).hexdigest(),
    )


def test_truncated_dupes_surfaces_reduced_coverage(monkeypatch) -> None:
    monkeypatch.setattr(dupes_mod, "_DUPES_CACHE_MAX_NEAR_PAIRS", 1)
    functions = []
    for index in range(2):
        base = [f"pair{index}_stmt_{k} = compute({k})" for k in range(20)]
        functions.append(_make_fn(f"p{index}a", base))
        mutated = base[:]
        mutated[-1] = f"pair{index}_other = compute({index})"
        functions.append(_make_fn(f"p{index}b", mutated))

    lang = SimpleNamespace(
        name="python",
        zone_map=None,
        review_cache={},
        extract_functions=lambda _path: functions,
        detector_coverage={},
        coverage_warnings=[],
    )
    issues, _potentials = review_mod.phase_dupes(Path("."), lang)
    assert issues  # one surfaced cluster pair still reported
    coverage = lang.detector_coverage["dupes"]
    assert coverage["status"] == "reduced"
    assert coverage["reason"] == "near_pair_truncation"
    assert "1" in coverage["summary"]


def test_dupes_phase_records_no_coverage_when_nothing_truncated() -> None:
    base = [f"stmt_{k} = compute({k})" for k in range(20)]
    functions = [_make_fn("a", base), _make_fn("b", base[:19] + ["other = compute(0)"])]
    lang = SimpleNamespace(
        name="python",
        zone_map=None,
        review_cache={},
        extract_functions=lambda _path: functions,
        detector_coverage={},
        coverage_warnings=[],
    )
    review_mod.phase_dupes(Path("."), lang)
    assert "dupes" not in lang.detector_coverage
