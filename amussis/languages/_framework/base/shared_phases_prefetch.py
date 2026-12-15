"""Prefetch machinery for shared review phases.

Background executor, per-language future/stash slots, the prewarm pass and
the post-scan clear. Cache payloads and fingerprints live in the sibling
``shared_phases_cache`` leaf module.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import copy as copy_module
import logging
from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.engine.detectors.jscpd_adapter import detect_with_jscpd_result
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.base.shared_phases_cache import (
    _FUNCTION_CACHE_ATTR,
    _boilerplate_cache,
    _detector_tool_key,
    _file_fingerprint,
    _load_cached_boilerplate_entries,
    _load_cached_security_result,
    _resolve_detector_files,
    _security_cache,
    _security_tool_key,
)

logger = logging.getLogger(__name__)

_PREFETCH_ATTR = "_shared_review_prefetch_futures"


_PREFETCH_BOILERPLATE_KEY = "boilerplate"
_PREFETCH_SECURITY_KEY = "security_lang"
_PREFETCH_CARGO_KEY = "cargo_trio"

# Cargo phase labels in scan order. The serialized task runs each
# selected cargo phase's own ``run`` back-to-back in ONE background
# thread: cargo's target-dir lock serializes concurrent builds anyway,
# so parallel launches would only queue on the lock — sequential
# execution in a single future keeps the phase slots' consumption order
# identical to the pre-prefetch scan. No language imports: the phases
# themselves carry their tool knowledge.
_CARGO_LABELS = ("cargo clippy", "cargo check", "cargo rustdoc")


@dataclass(frozen=True)
class CargoPrefetchOutcome:
    """One cargo phase's prefetched output, consumed at its slot.

    ``issues``/``potentials`` are exactly what the phase's ``run``
    returned against the proxy lang; ``coverage_records`` are the
    records that run recorded into the proxy's fresh coverage map,
    replayed onto the real lang main-thread at consumption.
    """

    label: str
    issues: Any
    potentials: Any
    coverage_records: tuple[dict[str, Any], ...]
    error: BaseException | None = None


def _make_cargo_proxy_lang(lang: object) -> object:
    """Copy ``lang`` with fresh coverage channels, isolated from the real run.

    The background task must never write the real lang's coverage maps
    from a worker thread. A shallow copy is not enough on ``LangRun``:
    its coverage attributes are properties delegating to ``.state``, and
    ``copy.copy`` shares that state object, so a setter on the copy would
    rewrite the real run's state (verified by probe). Copy the state
    object too, then install empty channels on the copy only; the
    phase's recorder writes there and consumption replays the records
    onto the real lang main-thread.
    """
    proxy = copy_module.copy(lang)
    state = getattr(proxy, "state", None)
    if state is not None and getattr(lang, "state", None) is state:
        try:
            copied_state = copy_module.copy(state)
        except Exception:  # noqa: BLE001 - partial runtimes tolerated
            copied_state = None
        if copied_state is not None:
            try:
                object.__setattr__(proxy, "state", copied_state)
            except Exception:  # noqa: BLE001 - frozen runtimes tolerated
                pass
    if isinstance(getattr(lang, "detector_coverage", None), dict):
        try:
            setattr(proxy, "detector_coverage", {})
        except Exception:  # noqa: BLE001 - SimpleNamespace-shaped runtimes
            pass
    if isinstance(getattr(lang, "coverage_warnings", None), list):
        try:
            setattr(proxy, "coverage_warnings", [])
        except Exception:  # noqa: BLE001 - partial runtimes tolerated
            pass
    return proxy


def _run_cargo_phases_serialized(
    path: Path,
    lang: object,
    phases: list[object],
) -> list[CargoPrefetchOutcome]:
    """Run each selected cargo phase sequentially; never concurrently.

    A phase that raises is captured into its outcome (and the remaining
    phases still run): one crashing tool must neither abort the trio
    nor poison the shared future into a silent all-slots sync re-run.
    """
    proxy = _make_cargo_proxy_lang(lang)
    outcomes: list[CargoPrefetchOutcome] = []
    for phase in phases:
        run = getattr(phase, "run", None)
        if not callable(run):
            continue
        label = str(getattr(phase, "label", "")).strip().lower()
        issues: Any = []
        potentials: Any = {}
        error: BaseException | None = None
        try:
            issues, potentials = run(path, proxy)
        except Exception as exc:  # noqa: BLE001 - captured per slot below
            error = exc
        coverage_map = getattr(proxy, "detector_coverage", None)
        records: tuple[dict[str, Any], ...] = ()
        if isinstance(coverage_map, dict):
            records = tuple(
                dict(record) for record in coverage_map.values()
                if isinstance(record, dict)
            )
            coverage_map.clear()
        outcomes.append(
            CargoPrefetchOutcome(
                label=label,
                issues=issues,
                potentials=potentials,
                coverage_records=records,
                error=error,
            )
        )
    return outcomes


_NO_PREFETCH = object()
_PREFETCH_INPUTS_ATTR = "_shared_review_detector_inputs"
_PREFETCH_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2)


def _submit_with_context(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> concurrent.futures.Future[Any]:
    """Submit work to the prefetch executor with the caller's ContextVars."""
    ctx = contextvars.copy_context()
    return _PREFETCH_EXECUTOR.submit(ctx.run, fn, *args, **kwargs)


def _get_prefetch_futures(
    lang: object,
    *,
    create: bool,
) -> dict[str, concurrent.futures.Future[Any]]:
    """Read/write in-memory review prefetch futures attached to LangRun."""
    payload = getattr(lang, _PREFETCH_ATTR, None)
    if isinstance(payload, dict):
        bad_keys = [
            k for k, v in payload.items()
            if not isinstance(k, str) or not isinstance(v, concurrent.futures.Future)
        ]
        if bad_keys:
            for k in bad_keys:
                payload.pop(k, None)
        return payload
    if not create:
        return {}
    initialized: dict[str, concurrent.futures.Future[Any]] = {}
    setattr(lang, _PREFETCH_ATTR, initialized)
    return initialized


def _pop_prefetch_future(
    lang: object,
    key: str,
) -> concurrent.futures.Future[Any] | None:
    """Detach and return one prefetch future."""
    futures = _get_prefetch_futures(lang, create=False)
    future = futures.pop(key, None)
    if not futures:
        try:
            delattr(lang, _PREFETCH_ATTR)
        except AttributeError:
            pass
    if isinstance(future, concurrent.futures.Future):
        return future
    return None


def _stash_detector_inputs(
    lang: object,
    *,
    detector: str,
    scan_root: Path,
    zone_map: object,
    files: list[str],
    fingerprint: str,
) -> None:
    """Remember the prewarm-derived inputs for one detector's phase."""
    stash = getattr(lang, _PREFETCH_INPUTS_ATTR, None)
    if not isinstance(stash, dict):
        stash = {}
        setattr(lang, _PREFETCH_INPUTS_ATTR, stash)
    stash[detector] = (
        str(Path(scan_root).resolve()),
        zone_map,
        list(files),
        fingerprint,
    )


def _consume_detector_inputs(
    lang: object,
    *,
    detector: str,
    scan_root: Path,
    zone_map: object,
) -> tuple[list[str], str] | None:
    """Pop the prewarm-derived (files, fingerprint) when the context matches.

    The stash is only valid for the same scan root and zone-map object the
    prewarm fingerprinted; any other call shape recomputes, so a phase invoked
    without a matching prewarm behaves exactly as before.
    """
    stash = getattr(lang, _PREFETCH_INPUTS_ATTR, None)
    if not isinstance(stash, dict):
        return None
    entry = stash.pop(detector, None)
    if not stash:
        try:
            delattr(lang, _PREFETCH_INPUTS_ATTR)
        except AttributeError:
            pass
    if (
        isinstance(entry, tuple)
        and len(entry) == 4
        and entry[0] == str(Path(scan_root).resolve())
        and entry[1] is zone_map
        and isinstance(entry[2], list)
        and isinstance(entry[3], str)
    ):
        return entry[2], entry[3]
    return None


def _consume_prefetch_result(
    lang: object,
    key: str,
) -> object:
    """Return the completed prefetch result, swallowing async failures.

    ``_NO_PREFETCH`` means the phase must run the detector itself. A future that
    resolved to ``None`` is returned as ``None`` — the detector *did* run and
    its "nothing measured" answer is authoritative, so re-running it would
    double an expensive external invocation for no new information.
    """
    future = _pop_prefetch_future(lang, key)
    if future is None:
        return _NO_PREFETCH
    try:
        return future.result()
    except Exception:
        logger.debug("prefetch %s failed, falling back to synchronous run", key, exc_info=True)
        return _NO_PREFETCH


def _has_phase(
    phases: list[object],
    *,
    labels: set[str],
    run_names: set[str],
) -> bool:
    for phase in phases:
        label = str(getattr(phase, "label", "")).strip().lower()
        run = getattr(phase, "run", None)
        run_name = str(getattr(run, "__name__", "")).strip().lower()
        run_func = getattr(run, "func", None)
        run_func_name = str(getattr(run_func, "__name__", "")).strip().lower()
        if label in labels or run_name in run_names or run_func_name in run_names:
            return True
    return False


def _cargo_phases_in(phases: list[object]) -> list[object]:
    """Selected phases whose label is a cargo tool phase, in scan order."""
    return [
        phase
        for phase in phases
        if str(getattr(phase, "label", "")).strip().lower() in _CARGO_LABELS
    ]


def prewarm_review_phase_detectors(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    """Start expensive shared review detectors in background for overlap."""
    futures = _get_prefetch_futures(lang, create=True)

    # Cargo trio: one serialized background task running each selected
    # cargo phase's own ``run`` against a proxy lang, consumed at the
    # cargo phase slots in scan order. Launched only when a cargo phase
    # is in the selected phase list, so non-rust scans never pay for it.
    cargo_phases = _cargo_phases_in(phases)
    if cargo_phases and _PREFETCH_CARGO_KEY not in futures:
        futures[_PREFETCH_CARGO_KEY] = _submit_with_context(
            _run_cargo_phases_serialized,
            path,
            lang,
            cargo_phases,
        )

    if _has_phase(
        phases,
        labels={"boilerplate duplication"},
        run_names={"phase_boilerplate_duplication"},
    ):
        boilerplate_cache = _boilerplate_cache(
            getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
        )
        detector_files = _resolve_detector_files(path, lang)
        fingerprint = _file_fingerprint(
            scan_root=path,
            files=detector_files,
            salt=f"boilerplate:{getattr(lang, 'name', '')}:{_detector_tool_key(lang, ('jscpd',), path)}",
        )
        cached_entries = (
            _load_cached_boilerplate_entries(boilerplate_cache, fingerprint=fingerprint)
            if isinstance(boilerplate_cache, dict)
            else None
        )
        if cached_entries is None and _PREFETCH_BOILERPLATE_KEY not in futures:
            futures[_PREFETCH_BOILERPLATE_KEY] = _submit_with_context(
                detect_with_jscpd_result,
                path,
            )
        _stash_detector_inputs(
            lang,
            detector=_PREFETCH_BOILERPLATE_KEY,
            scan_root=path,
            zone_map=None,
            files=detector_files,
            fingerprint=fingerprint,
        )

    if _has_phase(
        phases,
        labels={"security"},
        run_names={"phase_security"},
    ):
        file_finder = getattr(lang, "file_finder", None)
        files = file_finder(path) if file_finder else []
        zone_map = getattr(lang, "zone_map", None)
        security_cache = _security_cache(
            getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
        )
        fingerprint = _file_fingerprint(
            scan_root=path,
            files=files,
            zone_map=zone_map,
            include_zone=True,
            salt=f"security:{getattr(lang, 'name', '')}:{_security_tool_key(lang, path)}",
        )
        cached_result = (
            _load_cached_security_result(security_cache, fingerprint=fingerprint)
            if isinstance(security_cache, dict)
            else None
        )
        if cached_result is None and _PREFETCH_SECURITY_KEY not in futures:
            futures[_PREFETCH_SECURITY_KEY] = _submit_with_context(
                lang.detect_lang_security_detailed,
                files,
                zone_map,
            )
        _stash_detector_inputs(
            lang,
            detector=_PREFETCH_SECURITY_KEY,
            scan_root=path,
            zone_map=zone_map,
            files=files,
            fingerprint=fingerprint,
        )


_CARGO_OUTCOME_STASH_ATTR = "_shared_cargo_prefetch_outcomes"


def _consume_cargo_prefetch_outcome(
    lang: LangRuntimeContract,
    phase_label: str,
) -> CargoPrefetchOutcome | None:
    """Return the prefetched outcome for one cargo phase slot, or None.

    Keyed by the phase's normalized label — the same key the background
    task recorded. Blocks on the serialized trio future at the first
    cargo slot (later slots read the stash), replays the phase's
    coverage records onto the real lang main-thread, and returns the
    stored ``(issues, potentials)`` payload for the slot to use instead
    of running its tool again. ``None`` (no future, failed future, or
    no outcome for this label) means the slot runs its phase normally —
    exactly the pre-prefetch behavior, never a double-run.

    Non-cargo labels return ``None`` immediately, before any stash or
    future access: the first scan slot must never stall on the trio.
    A phase whose background run raised carries its exception in the
    outcome; the slot re-raises it here so ``_run_phases`` records the
    phase failure exactly as a synchronous crash would.
    """
    from amussis.languages._framework.base.shared_phases_helpers import (
        _record_detector_coverage,
    )

    normalized = phase_label.strip().lower()
    if normalized not in _CARGO_LABELS:
        return None
    stash = getattr(lang, _CARGO_OUTCOME_STASH_ATTR, None)
    if not isinstance(stash, dict):
        stash = {}
        setattr(lang, _CARGO_OUTCOME_STASH_ATTR, stash)
    def _deliver(outcome: CargoPrefetchOutcome) -> CargoPrefetchOutcome:
        for record in outcome.coverage_records:
            _record_detector_coverage(lang, record)
        if outcome.error is not None:
            raise outcome.error
        return outcome

    if normalized in stash:
        outcome = stash.pop(normalized)
        if not isinstance(outcome, CargoPrefetchOutcome):
            return None
        return _deliver(outcome)

    prefetched = _consume_prefetch_result(lang, _PREFETCH_CARGO_KEY)
    if prefetched is _NO_PREFETCH:
        return None

    outcomes = prefetched if isinstance(prefetched, list) else []
    for outcome in outcomes:
        if isinstance(outcome, CargoPrefetchOutcome):
            stash[outcome.label] = outcome
    outcome = stash.pop(normalized, None)
    if not isinstance(outcome, CargoPrefetchOutcome):
        return None
    return _deliver(outcome)


def clear_review_phase_prefetch(lang: object) -> None:
    """Drop in-memory prefetch futures and function caches after scan run."""
    futures = _get_prefetch_futures(lang, create=False)
    for future in futures.values():
        if isinstance(future, concurrent.futures.Future) and not future.done():
            future.cancel()
    if hasattr(lang, _PREFETCH_ATTR):
        try:
            delattr(lang, _PREFETCH_ATTR)
        except AttributeError:
            pass
    if hasattr(lang, _FUNCTION_CACHE_ATTR):
        try:
            delattr(lang, _FUNCTION_CACHE_ATTR)
        except AttributeError:
            pass
    try:
        delattr(lang, _PREFETCH_INPUTS_ATTR)
    except AttributeError:
        pass
    try:
        delattr(lang, _CARGO_OUTCOME_STASH_ATTR)
    except AttributeError:
        pass
