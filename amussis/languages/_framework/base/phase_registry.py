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

from collections.abc import Callable, Iterable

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
        except Exception:  # pragma: no cover - a broken publisher must not
            pass
        labels = _SPEC_PHASES.get(key)
    return labels


_TREESITTER_EXTRAS: tuple[bool, str | None] | None = None


def set_treesitter_extras_state(usable: bool, detail: str | None = None) -> None:
    """Record whether the tree-sitter extras imported, and why not when broken."""
    global _TREESITTER_EXTRAS
    _TREESITTER_EXTRAS = (bool(usable), detail)


def treesitter_extras_state() -> tuple[bool, str | None] | None:
    """Return ``(usable, detail)`` for the tree-sitter extras, or ``None``.

    ``None`` means the tree-sitter package has not been imported yet, so no real
    import has been attempted. Callers must not substitute ``find_spec`` for
    that answer: a module can be findable and still fail to import, and the two
    disagreeing is the defect this fact exists to remove.
    """
    return _TREESITTER_EXTRAS


__all__ = [
    "register_spec_phases",
    "registered_spec_phase_labels",
    "set_phase_publisher",
    "set_treesitter_extras_state",
    "treesitter_extras_state",
]
