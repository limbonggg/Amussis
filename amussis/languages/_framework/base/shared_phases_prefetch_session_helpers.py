"""Private helpers for prefetch session state and consume paths.

Split from :mod:`amussis.languages._framework.base.shared_phases_prefetch_session`
so both modules stay within the module-size ratchet; the session module
re-exports these names to keep a single import surface.
"""

import concurrent.futures
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from amussis.base.process_cancel import ProcessCancelToken
from amussis.languages._framework.base.shared_phases_prefetch_cargo import (
    CargoPrefetchOutcome,
)
from amussis.languages._framework.base.types import LangRuntimeContract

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


def _context_location_matches(
    context: _PrefetchContext,
    *,
    scan_root: Path | None,
    zone_map: object,
) -> bool:
    if scan_root is not None and context.scan_root != _root_key(scan_root):
        return False
    return zone_map is _UNSET or context.zone_map is zone_map


def _context_inputs_match(
    context: _PrefetchContext,
    *,
    files: Sequence[str] | None,
    fingerprint: str | None,
) -> bool:
    if fingerprint is not None and context.fingerprint != fingerprint:
        return False
    return files is None or context.files == tuple(files)


def _detector_entry_matches(
    entry: _PrefetchContext,
    *,
    detector: str,
    scan_root: Path,
    zone_map: object,
    context: object,
) -> bool:
    return (
        entry.version == _PREFETCH_CONTEXT_VERSION
        and entry.key == detector
        and entry.scan_root == _root_key(scan_root)
        and entry.zone_map is zone_map
        and isinstance(context, _PrefetchContext)
        and context == entry
    )


def _has_prefetch_expectation(
    *,
    scan_root: Path | None,
    zone_map: object,
    files: Sequence[str] | None,
    fingerprint: str | None,
) -> bool:
    return (
        scan_root is not None
        or zone_map is not _UNSET
        or files is not None
        or fingerprint is not None
    )


def _cargo_context_mismatch(
    session: _PrefetchSession, *, requested_root: str, normalized: str
) -> bool:
    return (
        session.cargo_root != requested_root
        or normalized not in session.cargo_labels
    )


def _deliver_cargo_outcome(
    lang: LangRuntimeContract | None,
    outcome: CargoPrefetchOutcome | None,
) -> CargoPrefetchOutcome | None:
    if not isinstance(outcome, CargoPrefetchOutcome):
        return None
    from amussis.languages._framework.base.shared_phases_helpers import (
        _record_detector_coverage,
    )

    for record in outcome.coverage_records:
        _record_detector_coverage(lang, record)
    if outcome.error is not None:
        raise outcome.error
    return outcome


def _drop_lang_attr(lang: object, attr: str) -> None:
    if hasattr(lang, attr):
        delattr(lang, attr)


def _drain_prefetch_session(
    session: _PrefetchSession,
) -> tuple[
    list[concurrent.futures.Future[Any]],
    list[ProcessCancelToken],
    ProcessCancelToken | None,
    concurrent.futures.Executor | None,
]:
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
    return futures, tokens, root_token, executor


def _cancel_prefetch_work(
    futures: list[concurrent.futures.Future[Any]],
    tokens: list[ProcessCancelToken],
    root_token: ProcessCancelToken | None,
) -> None:
    for token in tokens:
        token.cancel()
    if root_token is not None:
        root_token.cancel()
    for future in futures:
        if isinstance(future, concurrent.futures.Future) and not future.done():
            future.cancel()


def _shutdown_prefetch_executor(
    executor: concurrent.futures.Executor | None,
) -> None:
    if executor is None:
        return
    shutdown = getattr(executor, "shutdown", None)
    if callable(shutdown):
        shutdown(wait=False, cancel_futures=True)
