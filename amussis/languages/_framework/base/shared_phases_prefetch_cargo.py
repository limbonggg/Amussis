"""Cargo-trio prefetch execution helpers.

The three cargo phases (clippy/check/rustdoc) run sequentially in ONE
background task against a proxy language. Cargo's target-dir lock serializes
concurrent builds anyway, so parallel launches would only queue on the lock;
sequential execution keeps phase-slot consumption order identical to the
pre-prefetch scan. No language imports: phases carry their own tool knowledge.
"""

from __future__ import annotations

import copy as copy_module
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.output.fallbacks import log_best_effort_failure

__all__ = [
    "CargoPrefetchOutcome",
    "_CARGO_LABELS",
    "_make_cargo_proxy_lang",
    "_run_cargo_phases_serialized",
]

logger = logging.getLogger(__name__)

# Cargo phase labels in scan order.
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


def _copy_proxy_state(proxy: object, lang: object) -> None:
    state = getattr(proxy, "state", None)
    if state is None or getattr(lang, "state", None) is not state:
        return
    # Best-effort: partial runtimes are tolerated.
    try:
        copied_state = copy_module.copy(state)
    except Exception as exc:
        log_best_effort_failure(logger, "copy cargo proxy runtime state", exc)
        return
    if copied_state is not None:
        # Best-effort: frozen runtimes are tolerated.
        try:
            object.__setattr__(proxy, "state", copied_state)
        except Exception as exc:
            log_best_effort_failure(logger, "install cargo proxy runtime state", exc)
            return


def _reset_proxy_detector_coverage(proxy: object, lang: object) -> None:
    if not isinstance(getattr(lang, "detector_coverage", None), dict):
        return
    # Best-effort: SimpleNamespace-shaped runtimes are tolerated.
    try:
        setattr(proxy, "detector_coverage", {})
    except Exception as exc:
        log_best_effort_failure(logger, "reset cargo proxy detector coverage", exc)
        return


def _reset_proxy_coverage_warnings(proxy: object, lang: object) -> None:
    if not isinstance(getattr(lang, "coverage_warnings", None), list):
        return
    # Best-effort: partial runtimes are tolerated.
    try:
        setattr(proxy, "coverage_warnings", [])
    except Exception as exc:
        log_best_effort_failure(logger, "reset cargo proxy coverage warnings", exc)
        return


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
    _copy_proxy_state(proxy, lang)
    _reset_proxy_detector_coverage(proxy, lang)
    _reset_proxy_coverage_warnings(proxy, lang)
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
