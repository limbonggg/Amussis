"""Neutral registry of tree-sitter facts both sides of the layer split need.

``generic_support.capabilities`` (which must *report* what a language would
lose) and ``languages._framework.treesitter`` (which *knows* the specs and
whether its optional dependency imported) both need this. If either imports the
other, the two form a cross-layer cycle -- which is exactly how this module came
to exist: it lives here so the dependencies are ``capabilities -> base`` and
``treesitter -> base``, never between them.

Two facts live here, both pushed by the tree-sitter package:

* spec name -> phase labels (:func:`register_spec_phases`);
* whether the tree-sitter extras imported, and why not when they are broken
    (:func:`set_treesitter_extras_state`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

from amussis.base.output.fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

# Mirrors the tree-sitter package's own init-error set: a broken optional
# dependency must degrade capability reporting, while programmer bugs in a
# callback still surface instead of being swallowed.
_TREESITTER_INIT_ERRORS = (ImportError, OSError, ValueError, RuntimeError)

_SPEC_PHASES: dict[str, tuple[str, ...]] = {}


def register_spec_phases(name: str, phases: Iterable[str]) -> None:
    """Publish a spec's phase labels. Called by the tree-sitter registry."""
    key = str(name or "").strip().lower()
    if key:
        _SPEC_PHASES[key] = tuple(phases)

_PUBLISH: Callable[[], None] | None = None


def set_phase_publisher(publish: Callable[[], None]) -> None:
    """Register the callback that fills this registry on a miss."""
    global _PUBLISH
    _PUBLISH = publish


def registered_spec_phase_labels(spec_name: str) -> tuple[str, ...] | None:
    """Phase labels for a spec name, or None when nothing registered it.

    On a miss, the publisher is asked to fill the registry first. This matters on
    a host without the optional tree-sitter extras: nothing imports the
    tree-sitter package there, the registry stays empty, and the "Not available"
    report would go silent -- exactly backwards from when it is most needed.
    """
    key = str(spec_name or "").strip().lower()
    if not key:
        return None
    labels = _SPEC_PHASES.get(key)
    if labels is None and _PUBLISH is not None:
        try:
            _PUBLISH()
        except _TREESITTER_INIT_ERRORS as exc:  # pragma: no cover - a broken publisher must not
            log_best_effort_failure(
                logger, "publish tree-sitter spec phase labels", exc
            )
        labels = _SPEC_PHASES.get(key)
    return labels


_TREESITTER_EXTRAS: tuple[bool, str | None] | None = None


def set_treesitter_extras_state(usable: bool, detail: str | None = None) -> None:
    """Record whether the tree-sitter extras imported, and why not when broken."""
    global _TREESITTER_EXTRAS
    _TREESITTER_EXTRAS = (bool(usable), detail)


_PROBE_TREESITTER: Callable[[], None] | None = None


def set_treesitter_probe(probe: Callable[[], None]) -> None:
    """Register the import probe that records the extras state on a miss."""
    global _PROBE_TREESITTER
    _PROBE_TREESITTER = probe


def treesitter_extras_state() -> tuple[bool, str | None] | None:
    """Return ``(usable, detail)`` for the tree-sitter extras, or ``None``.

    ``None`` means the tree-sitter package has not been imported yet, so no real
    import has been attempted. Callers must not substitute ``find_spec`` for
    that answer: a module can be findable and still fail to import, and the two
    disagreeing is the defect this fact exists to remove.
    """
    state = _TREESITTER_EXTRAS
    if state is None and _PROBE_TREESITTER is not None:
        try:
            _PROBE_TREESITTER()
        except _TREESITTER_INIT_ERRORS as exc:  # pragma: no cover - a broken probe must not break reporting
            log_best_effort_failure(logger, "probe tree-sitter extras state", exc)
        state = _TREESITTER_EXTRAS
    return state


__all__ = [
    "register_spec_phases",
    "registered_spec_phase_labels",
    "set_phase_publisher",
    "set_treesitter_extras_state",
    "set_treesitter_probe",
    "treesitter_extras_state",
]
