"""Prefetch orchestration for shared review phases.

Session storage, versioned root/fingerprint/zone contexts, owned executor
cleanup and cancellation primitives live in ``shared_phases_prefetch_session``;
cargo execution lives in ``shared_phases_prefetch_cargo``. This facade keeps
the public prewarm/consume/clear surface and the prewarm selection logic.
"""

from __future__ import annotations

import concurrent.futures
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.engine.detectors.jscpd_adapter import detect_with_jscpd_result
from amussis.languages._framework.base.shared_phases_cache import (
    _boilerplate_cache,
    _boilerplate_fingerprint,
    _load_cached_boilerplate_entries,
    _load_cached_security_result,
    _resolve_detector_files,
    _security_cache,
    _security_fingerprint,
)
from amussis.languages._framework.base.shared_phases_prefetch_cargo import (
    CargoPrefetchOutcome,
    _CARGO_LABELS,
    _run_cargo_phases_serialized,
)
from amussis.languages._framework.base.shared_phases_prefetch_session import (
    _NO_PREFETCH,
    _PREFETCH_CONTEXT_VERSION,
    _PrefetchContext,
    _PrefetchSession,
    _consume_cargo_prefetch_outcome,
    _consume_detector_inputs,
    _consume_prefetch_result,
    _get_prefetch_futures,
    _has_prefetch_key,
    _pop_prefetch_future,
    _stash_cargo_context,
    _stash_detector_inputs,
    _submit_prefetch,
    clear_review_phase_prefetch,
)
from amussis.languages._framework.base.types import LangRuntimeContract

# Kept as the absent-stash marker constant consumed by structural tests.
_PREFETCH_INPUTS_ATTR = "_shared_review_detector_inputs"
# Optional injected executor for deterministic tests; production sessions own
# lazy executors and shut them down in clear_review_phase_prefetch.
_PREFETCH_EXECUTOR: concurrent.futures.Executor | None = None

_PREFETCH_BOILERPLATE_KEY = "boilerplate"
_PREFETCH_SECURITY_KEY = "security_lang"
_PREFETCH_CARGO_KEY = "cargo_trio"


def _submit_with_context(
    lang: object,
    key: str,
    fn: Callable[..., Any],
    /,
    *args: Any,
    **kwargs: Any,
) -> concurrent.futures.Future[Any]:
    """Submit work with the caller's ContextVars and a per-key cancel token."""
    return _submit_prefetch(
        lang,
        key,
        fn,
        *args,
        executor_override=_PREFETCH_EXECUTOR,
        **kwargs,
    )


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


def _prewarm_cargo_phases(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    cargo_phases = _cargo_phases_in(phases)
    if not cargo_phases or _has_prefetch_key(lang, _PREFETCH_CARGO_KEY):
        return
    labels = tuple(
        str(getattr(phase, "label", "")).strip().lower() for phase in cargo_phases
    )
    _stash_cargo_context(lang, scan_root=path, labels=labels)
    _submit_with_context(
        lang,
        _PREFETCH_CARGO_KEY,
        _run_cargo_phases_serialized,
        path,
        lang,
        cargo_phases,
    )


def _prewarm_boilerplate_detector(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    if not _has_phase(
        phases,
        labels={"boilerplate duplication"},
        run_names={"phase_boilerplate_duplication"},
    ) or _has_prefetch_key(lang, _PREFETCH_BOILERPLATE_KEY):
        return
    boilerplate_cache = _boilerplate_cache(
        getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
    )
    detector_files = _resolve_detector_files(path, lang)
    fingerprint = _boilerplate_fingerprint(
        scan_root=path, lang=lang, files=detector_files
    )
    cached_entries = (
        _load_cached_boilerplate_entries(boilerplate_cache, fingerprint=fingerprint)
        if isinstance(boilerplate_cache, dict)
        else None
    )
    _stash_detector_inputs(
        lang,
        detector=_PREFETCH_BOILERPLATE_KEY,
        scan_root=path,
        zone_map=None,
        files=detector_files,
        fingerprint=fingerprint,
    )
    if cached_entries is None:
        _submit_with_context(
            lang,
            _PREFETCH_BOILERPLATE_KEY,
            detect_with_jscpd_result,
            path,
        )


def _prewarm_security_detector(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    if not _has_phase(
        phases,
        labels={"security"},
        run_names={"phase_security"},
    ) or _has_prefetch_key(lang, _PREFETCH_SECURITY_KEY):
        return
    file_finder = getattr(lang, "file_finder", None)
    files = file_finder(path) if file_finder else []
    zone_map = getattr(lang, "zone_map", None)
    security_cache = _security_cache(
        getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
    )
    fingerprint = _security_fingerprint(
        scan_root=path, lang=lang, files=files, zone_map=zone_map
    )
    cached_result = (
        _load_cached_security_result(security_cache, fingerprint=fingerprint)
        if isinstance(security_cache, dict)
        else None
    )
    _stash_detector_inputs(
        lang,
        detector=_PREFETCH_SECURITY_KEY,
        scan_root=path,
        zone_map=zone_map,
        files=files,
        fingerprint=fingerprint,
    )
    if cached_result is None:
        _submit_with_context(
            lang,
            _PREFETCH_SECURITY_KEY,
            lang.detect_lang_security_detailed,
            files,
            zone_map,
        )


def prewarm_review_phase_detectors(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    """Start expensive shared review detectors in background for overlap."""
    _prewarm_cargo_phases(path, lang, phases)
    _prewarm_boilerplate_detector(path, lang, phases)
    _prewarm_security_detector(path, lang, phases)
