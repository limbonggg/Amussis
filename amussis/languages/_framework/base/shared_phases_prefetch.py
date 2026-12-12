"""Prefetch machinery for shared review phases.

Background executor, per-language future/stash slots, the prewarm pass and
the post-scan clear. Cache payloads and fingerprints live in the sibling
``shared_phases_cache`` leaf module.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.engine.detectors.jscpd_adapter import detect_with_jscpd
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


def prewarm_review_phase_detectors(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    """Start expensive shared review detectors in background for overlap."""
    futures = _get_prefetch_futures(lang, create=True)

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
                detect_with_jscpd,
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
