"""Per-language prefetch sessions, versioned contexts, and owned cleanup.

Kept separate from :mod:`amussis.languages._framework.base.shared_phases_prefetch`
so both modules stay within the module-size ratchet. A session owns its lazy
executor, per-key cancellation tokens, futures, input stash and cargo state;
the prefetch facade imports these helpers and exposes the public orchestration.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
from dataclasses import dataclass, field
import logging
import os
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

logger = logging.getLogger(__name__)

_PREFETCH_SESSION_ATTR = "_shared_review_prefetch_session"
_PREFETCH_LOCK = threading.RLock()
_PREFETCH_CONTEXT_VERSION = 1
_NO_PREFETCH = object()
_UNSET = object()


@dataclass(frozen=True)
class _PrefetchContext:
    version: int
    key: str
    scan_root: str
    zone_map: object
    files: tuple[str, ...]
    fingerprint: str


@dataclass
class _PrefetchSession:
    futures: dict[str, concurrent.futures.Future[Any]] = field(default_factory=dict)
    inputs: dict[str, _PrefetchContext] = field(default_factory=dict)
    contexts: dict[str, _PrefetchContext] = field(default_factory=dict)
    key_tokens: dict[str, ProcessCancelToken] = field(default_factory=dict)
    token: ProcessCancelToken | None = None
    executor: concurrent.futures.Executor | None = None
    injected_executor: concurrent.futures.Executor | None = None
    cargo_root: str | None = None
    cargo_labels: tuple[str, ...] = ()
    cargo_outcomes: dict[str, Any] = field(default_factory=dict)


def _root_key(scan_root: Path | str) -> str:
    return os.path.normcase(str(Path(scan_root).resolve()))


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
    if scan_root is not None and context.scan_root != _root_key(scan_root):
        return False
    if zone_map is not _UNSET and context.zone_map is not zone_map:
        return False
    if fingerprint is not None and context.fingerprint != fingerprint:
        return False
    if files is not None and context.files != tuple(files):
        return False
    return True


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
    discard_future: concurrent.futures.Future[Any] | None = None
    discard_token: ProcessCancelToken | None = None
    result: tuple[list[str], str] | None = None
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is None:
            return None
        entry = session.inputs.pop(detector, None)
        if entry is None:
            return None
        context = session.contexts.get(detector)
        valid = (
            entry.version == _PREFETCH_CONTEXT_VERSION
            and entry.key == detector
            and entry.scan_root == _root_key(scan_root)
            and entry.zone_map is zone_map
            and isinstance(context, _PrefetchContext)
            and context == entry
        )
        if valid:
            result = (list(entry.files), entry.fingerprint)
        else:
            discard_future, discard_token = _discard_key_locked(session, detector)
    if result is None:
        _cancel_parts(discard_future, discard_token)
    return result


def _consume_prefetch_result(
    lang: object,
    key: str,
    *,
    scan_root: Path | None = None,
    zone_map: object = _UNSET,
    files: Sequence[str] | None = None,
    fingerprint: str | None = None,
) -> object:
    expectation_given = (
        scan_root is not None
        or zone_map is not _UNSET
        or files is not None
        or fingerprint is not None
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
        context = session.contexts.get(key)
        if expectation_given and (
            not isinstance(context, _PrefetchContext)
            or not _context_matches(
                context,
                scan_root=scan_root,
                zone_map=zone_map,
                files=files,
                fingerprint=fingerprint,
            )
        ):
            discard_future, discard_token = _discard_key_locked(session, key)
        else:
            session.futures.pop(key, None)
            session.contexts.pop(key, None)
            future = candidate
    if future is None:
        _cancel_parts(discard_future, discard_token)
        return _NO_PREFETCH
    try:
        return future.result()
    except ProcessCancelError:
        raise
    except Exception:
        logger.debug(
            "prefetch %s failed, falling back to synchronous run", key,
            exc_info=True,
        )
        return _NO_PREFETCH


def _consume_cargo_prefetch_outcome(
    lang: LangRuntimeContract | None,
    phase_label: str,
    scan_root: Path | None = None,
) -> CargoPrefetchOutcome | None:
    from amussis.languages._framework.base.shared_phases_helpers import (
        _record_detector_coverage,
    )

    normalized = phase_label.strip().lower()
    if normalized not in _CARGO_LABELS or scan_root is None:
        return None
    requested_root = _root_key(scan_root)
    outcome: CargoPrefetchOutcome | None = None
    labels: tuple[str, ...] = ()
    need_future = False
    discard_future: concurrent.futures.Future[Any] | None = None
    discard_token: ProcessCancelToken | None = None
    mismatch = False
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is None:
            return None
        if (
            session.cargo_root != requested_root
            or normalized not in session.cargo_labels
        ):
            discard_future, discard_token = _discard_key_locked(
                session, "cargo_trio"
            )
            session.cargo_root = None
            session.cargo_labels = ()
            session.cargo_outcomes.clear()
            mismatch = True
        elif normalized in session.cargo_outcomes:
            outcome = session.cargo_outcomes.pop(normalized)
        else:
            labels = session.cargo_labels
            need_future = True
    if mismatch:
        _cancel_parts(discard_future, discard_token)
        return None
    if need_future:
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
    if not isinstance(outcome, CargoPrefetchOutcome):
        return None
    for record in outcome.coverage_records:
        _record_detector_coverage(lang, record)
    if outcome.error is not None:
        raise outcome.error
    return outcome


def clear_review_phase_prefetch(lang: object) -> None:
    session: _PrefetchSession | None = None
    with _PREFETCH_LOCK:
        session = _get_session(lang)
        if session is not None:
            try:
                delattr(lang, _PREFETCH_SESSION_ATTR)
            except AttributeError:
                pass
        if hasattr(lang, _FUNCTION_CACHE_ATTR):
            try:
                delattr(lang, _FUNCTION_CACHE_ATTR)
            except AttributeError:
                pass
    if session is None:
        return
    futures = list(session.futures.values())
    tokens = list(session.key_tokens.values())
    root_token = session.token
    executor = session.executor or session.injected_executor
    session.futures.clear()
    session.inputs.clear()
    session.contexts.clear()
    session.key_tokens.clear()
    session.cargo_outcomes.clear()
    session.cargo_root = None
    session.cargo_labels = ()
    for token in tokens:
        token.cancel()
    if root_token is not None:
        root_token.cancel()
    for future in futures:
        if isinstance(future, concurrent.futures.Future) and not future.done():
            future.cancel()
    if executor is not None:
        shutdown = getattr(executor, "shutdown", None)
        if callable(shutdown):
            shutdown(wait=False, cancel_futures=True)
