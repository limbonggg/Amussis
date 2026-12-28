"""Per-language prefetch sessions, versioned contexts, and owned cleanup.

Kept separate from :mod:`amussis.languages._framework.base.shared_phases_prefetch`
so both modules stay within the module-size ratchet. A session owns its lazy
executor, per-key cancellation tokens, futures, input stash and cargo state;
the prefetch facade imports these helpers and exposes the public orchestration.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import logging
import subprocess
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from amussis.base.process_cancel import (
    ProcessCancelError,
    ProcessCancelToken,
    current_process_cancel_token,
    process_cancel_scope,
)
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.base.shared_phases_cache import _FUNCTION_CACHE_ATTR
from amussis.languages._framework.base.shared_phases_prefetch_cargo import (
    CargoPrefetchOutcome,
    _CARGO_LABELS,
)
from amussis.languages._framework.base.shared_phases_prefetch_session_helpers import (
    _NO_PREFETCH,
    _PREFETCH_CONTEXT_VERSION,
    _UNSET,
    _PrefetchContext,
    _PrefetchSession,
    _cancel_prefetch_work,
    _cargo_context_mismatch,
    _context_inputs_match,
    _context_location_matches,
    _deliver_cargo_outcome,
    _detector_entry_matches,
    _drain_prefetch_session,
    _drop_lang_attr,
    _has_prefetch_expectation,
    _root_key,
    _shutdown_prefetch_executor,
)

logger = logging.getLogger(__name__)

_PREFETCH_SESSION_ATTR = "_shared_review_prefetch_session"
_PREFETCH_LOCK = threading.RLock()
_PREFETCH_FALLBACK_EXCEPTIONS: tuple[type[Exception], ...] = (
    OSError,
    RuntimeError,
    ValueError,
    subprocess.SubprocessError,
    concurrent.futures.CancelledError,
)


def _get_session(lang: object) -> _PrefetchSession | None:
    session = getattr(lang, _PREFETCH_SESSION_ATTR, None)
    return session if isinstance(session, _PrefetchSession) else None


def _require_session(lang: object) -> _PrefetchSession:
    session = _get_session(lang)
    if session is None:
        session = _PrefetchSession()
        setattr(lang, _PREFETCH_SESSION_ATTR, session)
    return session


def _make_prefetch_executor(lang: object) -> concurrent.futures.ThreadPoolExecutor:
    lang_name = str(getattr(lang, "name", "") or "scan")
    return concurrent.futures.ThreadPoolExecutor(
        max_workers=2, thread_name_prefix=f"amussis-prefetch-{lang_name}"
    )


def _select_executor(
    lang: object,
    session: _PrefetchSession,
    executor_override: concurrent.futures.Executor | None,
) -> concurrent.futures.Executor:
    if executor_override is not None:
        session.injected_executor = executor_override
        return executor_override
    if session.executor is None:
        session.executor = _make_prefetch_executor(lang)
    return session.executor


def _session_token(session: _PrefetchSession) -> ProcessCancelToken:
    if session.token is None:
        session.token = ProcessCancelToken(
            parent=current_process_cancel_token(), name="prefetch"
        )
    return session.token


def _submit_prefetch(
    lang: object,
    key: str,
    fn: Callable[..., Any],
    /,
    *args: Any,
    executor_override: concurrent.futures.Executor | None = None,
    **kwargs: Any,
) -> concurrent.futures.Future[Any]:
    ctx = contextvars.copy_context()
    with _PREFETCH_LOCK:
        session = _require_session(lang)
        key_token = ProcessCancelToken(
            parent=_session_token(session), name=f"prefetch:{key}"
        )
        executor = _select_executor(lang, session, executor_override)

        def _invoke() -> Any:
            with process_cancel_scope(key_token):
                return fn(*args, **kwargs)

        try:
            future = executor.submit(ctx.run, _invoke)
        except BaseException:
            key_token.cancel()
            raise
        session.key_tokens[key] = key_token
        session.futures[key] = future
        if isinstance(future, concurrent.futures.Future):

            def _close_token(_f: concurrent.futures.Future[Any], *, token=key_token) -> None:
                token.close()

            future.add_done_callback(_close_token)
    return future


def _get_prefetch_futures(
    lang: object,
    *,
    create: bool,
) -> dict[str, concurrent.futures.Future[Any]]:
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is None:
            if not create:
                return {}
            session = _require_session(lang)
        return session.futures


def _has_prefetch_key(lang: object, key: str) -> bool:
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        return session is not None and key in session.futures


def _pop_prefetch_future(
    lang: object,
    key: str,
) -> concurrent.futures.Future[Any] | None:
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is None:
            return None
        future = session.futures.pop(key, None)
    return future if isinstance(future, concurrent.futures.Future) else None


def _stash_detector_inputs(
    lang: object,
    *,
    detector: str,
    scan_root: Path,
    zone_map: object,
    files: list[str],
    fingerprint: str,
) -> None:
    context = _PrefetchContext(
        version=_PREFETCH_CONTEXT_VERSION,
        key=detector,
        scan_root=_root_key(scan_root),
        zone_map=zone_map,
        files=tuple(files),
        fingerprint=str(fingerprint),
    )
    with _PREFETCH_LOCK:
        session = _require_session(lang)
        session.inputs[detector] = context
        session.contexts[detector] = context


def _stash_cargo_context(
    lang: object, *, scan_root: Path, labels: tuple[str, ...]
) -> None:
    context = _PrefetchContext(
        version=_PREFETCH_CONTEXT_VERSION,
        key="cargo_trio",
        scan_root=_root_key(scan_root),
        zone_map=None,
        files=labels,
        fingerprint=_cargo_fingerprint(labels),
    )
    with _PREFETCH_LOCK:
        session = _require_session(lang)
        session.contexts["cargo_trio"] = context
        session.cargo_root = context.scan_root
        session.cargo_labels = labels


def _cargo_fingerprint(labels: tuple[str, ...]) -> str:
    return "cargo:" + "|".join(labels)


def _context_matches(
    context: _PrefetchContext,
    *,
    scan_root: Path | None,
    zone_map: object,
    files: Sequence[str] | None,
    fingerprint: str | None,
) -> bool:
    if context.version != _PREFETCH_CONTEXT_VERSION:
        return False
    if not _context_location_matches(
        context, scan_root=scan_root, zone_map=zone_map
    ):
        return False
    return _context_inputs_match(
        context, files=files, fingerprint=fingerprint
    )


def _discard_key_locked(
    session: _PrefetchSession, key: str
) -> tuple[concurrent.futures.Future[Any] | None, ProcessCancelToken | None]:
    session.inputs.pop(key, None)
    session.contexts.pop(key, None)
    future = session.futures.pop(key, None)
    token = session.key_tokens.pop(key, None)
    return future, token


def _cancel_parts(
    future: concurrent.futures.Future[Any] | None,
    token: ProcessCancelToken | None,
) -> None:
    if isinstance(future, concurrent.futures.Future):
        future.cancel()
    if token is not None:
        token.cancel()


def _consume_detector_inputs(
    lang: object,
    *,
    detector: str,
    scan_root: Path,
    zone_map: object,
) -> tuple[list[str], str] | None:
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is None:
            return None
        entry = session.inputs.pop(detector, None)
        if entry is None:
            return None
        if _detector_entry_matches(
            entry,
            detector=detector,
            scan_root=scan_root,
            zone_map=zone_map,
            context=session.contexts.get(detector),
        ):
            return list(entry.files), entry.fingerprint
        discard_future, discard_token = _discard_key_locked(session, detector)
    _cancel_parts(discard_future, discard_token)
    return None


def _prefetch_context_matches(
    context: object,
    *,
    scan_root: Path | None,
    zone_map: object,
    files: Sequence[str] | None,
    fingerprint: str | None,
) -> bool:
    return isinstance(context, _PrefetchContext) and _context_matches(
        context,
        scan_root=scan_root,
        zone_map=zone_map,
        files=files,
        fingerprint=fingerprint,
    )


def _resolve_prefetch_future(
    future: concurrent.futures.Future[Any], key: str
) -> object:
    """Return the prefetched value, falling back on expected detector failures.

    Prefetch only overlaps work, so runtime failures from a prefetched
    detector (I/O, parsing/validation, subprocess, or a discarded future's
    cancellation) degrade to ``_NO_PREFETCH`` and the phase runs itself.
    Programmer errors are not swallowed, and active-scan cancellation
    (``ProcessCancelError``) still aborts.
    """
    try:
        return future.result()
    except ProcessCancelError:
        raise
    except _PREFETCH_FALLBACK_EXCEPTIONS:
        logger.debug(
            "prefetch %s failed, falling back to synchronous run", key,
            exc_info=True,
        )
        return _NO_PREFETCH


def _consume_prefetch_result(
    lang: object,
    key: str,
    *,
    scan_root: Path | None = None,
    zone_map: object = _UNSET,
    files: Sequence[str] | None = None,
    fingerprint: str | None = None,
) -> object:
    expectation_given = _has_prefetch_expectation(
        scan_root=scan_root,
        zone_map=zone_map,
        files=files,
        fingerprint=fingerprint,
    )
    discard_future: concurrent.futures.Future[Any] | None = None
    discard_token: ProcessCancelToken | None = None
    future: concurrent.futures.Future[Any] | None = None
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is None:
            return _NO_PREFETCH
        candidate = session.futures.get(key)
        if not isinstance(candidate, concurrent.futures.Future):
            return _NO_PREFETCH
        if expectation_given and not _prefetch_context_matches(
            session.contexts.get(key),
            scan_root=scan_root,
            zone_map=zone_map,
            files=files,
            fingerprint=fingerprint,
        ):
            discard_future, discard_token = _discard_key_locked(session, key)
        else:
            session.futures.pop(key, None)
            session.contexts.pop(key, None)
            future = candidate
    if future is None:
        _cancel_parts(discard_future, discard_token)
        return _NO_PREFETCH
    return _resolve_prefetch_future(future, key)


def _reset_cargo_state_locked(
    session: _PrefetchSession,
) -> tuple[concurrent.futures.Future[Any] | None, ProcessCancelToken | None]:
    discard = _discard_key_locked(session, "cargo_trio")
    session.cargo_root = None
    session.cargo_labels = ()
    session.cargo_outcomes.clear()
    return discard


def _consume_cargo_future_outcome(
    lang: LangRuntimeContract | None,
    session: _PrefetchSession,
    *,
    normalized: str,
    scan_root: Path,
    labels: tuple[str, ...],
) -> CargoPrefetchOutcome | None:
    prefetched = _consume_prefetch_result(
        lang,
        "cargo_trio",
        scan_root=scan_root,
        files=labels,
        fingerprint=_cargo_fingerprint(labels),
    )
    if prefetched is _NO_PREFETCH:
        return None
    outcomes = prefetched if isinstance(prefetched, list) else []
    with _PREFETCH_LOCK:
        current = _get_session(lang)
        if current is not session:
            return None
        for outcome_item in outcomes:
            if isinstance(outcome_item, CargoPrefetchOutcome):
                session.cargo_outcomes[outcome_item.label] = outcome_item
        outcome = session.cargo_outcomes.pop(normalized, None)
    return outcome if isinstance(outcome, CargoPrefetchOutcome) else None


def _consume_cargo_prefetch_outcome(
    lang: LangRuntimeContract | None,
    phase_label: str,
    scan_root: Path | None = None,
) -> CargoPrefetchOutcome | None:
    normalized = phase_label.strip().lower()
    if normalized not in _CARGO_LABELS or scan_root is None:
        return None
    requested_root = _root_key(scan_root)
    outcome: CargoPrefetchOutcome | None = None
    labels: tuple[str, ...] = ()
    need_future = False
    discard: tuple[
        concurrent.futures.Future[Any] | None, ProcessCancelToken | None
    ] | None = None
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is None:
            return None
        if _cargo_context_mismatch(
            session, requested_root=requested_root, normalized=normalized
        ):
            discard = _reset_cargo_state_locked(session)
        elif normalized in session.cargo_outcomes:
            outcome = session.cargo_outcomes.pop(normalized)
        else:
            labels = session.cargo_labels
            need_future = True
    if discard is not None:
        _cancel_parts(*discard)
        return None
    if need_future:
        outcome = _consume_cargo_future_outcome(
            lang,
            session,
            normalized=normalized,
            scan_root=scan_root,
            labels=labels,
        )
    return _deliver_cargo_outcome(lang, outcome)


def _detach_prefetch_session(lang: object) -> _PrefetchSession | None:
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is not None:
            _drop_lang_attr(lang, _PREFETCH_SESSION_ATTR)
        _drop_lang_attr(lang, _FUNCTION_CACHE_ATTR)
    return session


def clear_review_phase_prefetch(lang: object) -> None:
    session = _detach_prefetch_session(lang)
    if session is None:
        return
    futures, tokens, root_token, executor = _drain_prefetch_session(session)
    _cancel_prefetch_work(futures, tokens, root_token)
    _shutdown_prefetch_executor(executor)
