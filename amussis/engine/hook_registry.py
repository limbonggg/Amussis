"""The detector->language seam: resolve one optional language hook per language.

Why this module exists
---------------------
Detectors (L1) must not import ``amussis.languages`` (L2/L3): the layer model
forbids it and an AST test enforces zero language imports under
``engine/detectors/``. A small number of detector behaviors are genuinely
language-specific, though, and the test-coverage detector is the live case:
whether a file has testable logic, how its test imports parse, and how a test
file maps back to a production file all depend on the language.

This module is the one sanctioned crossing. A detector asks
:func:`resolve_lang_hook` for the hook it needs (today the only exercised
hook kind is ``"test_coverage"``) and the resolution -- including a lazy
bootstrap import of the language module when no hook is registered yet --
happens here, in L4, where reaching L2/L3 is legal. The upward edge this
creates is pinned and budgeted in ``tools/arch/test_arch_boundaries.py``
(``RUNTIME_UPWARD_BY_TARGET``); the budget is deliberately tighter than the
number of detector modules so the crossing cannot quietly widen into a
general dependency.

What this module deliberately is not
-----------------------------------
* **Not a plugin bus.** This is a lookup, not an event system: no subscriber
    registration, no hook chaining, no ordering guarantees, no dynamic
    discovery of new hook kinds. Adding a second hook kind means adding a
    real, exercised consumer first -- speculative breadth here is unmaintained
    surface by definition, and the arch budget is what keeps that honest.
* **Not a write door.** Registration lives with the language framework
    (``amussis.languages._framework.registry.state.register_lang_hooks``), next
    to the plugin registry that owns it. This module never writes hooks; it
    only resolves them. (An earlier public write path in this module was
    removed after an audit found zero production callers: every language
    package already registered through the framework state.)

Residual simplification path
----------------------------
The seam could shrink further: the two remaining read entrypoints
(:func:`resolve_lang_hook` and :func:`get_lang_hook`) differ only in whether
callers can see *why* a hook is missing. Collapsing them means deciding
whether the test-coverage detector still needs the degraded-read distinction
(``HookResolution.degraded``) or whether every missing hook can stay silent --
a behavior question, not a refactor, deferred to a dedicated change.
"""

from __future__ import annotations

import importlib
import logging
import sys
from dataclasses import dataclass
from types import ModuleType
from typing import Literal

logger = logging.getLogger(__name__)

_framework: ModuleType | None = None
_bootstrap_epoch: int | None = None


def _framework_module() -> ModuleType:
    """Import the language framework on first hook resolution.

    Importing it at module scope made one detector import load the framework
    and every language plugin it discovers. Bootstrap bookkeeping is keyed to
    the framework registry's clear epoch rather than a listener registered from
    here, so a ``clear()`` run by any importer advances the epoch and the next
    resolution resets stale bootstrap state even if this module did not observe
    the clear directly.
    """
    global _framework, _bootstrap_epoch
    if _framework is None:
        from amussis.languages import framework

        _framework = framework
    epoch = _framework.registry_epoch()
    if _bootstrap_epoch != epoch:
        _reset_bootstrap_state()
        _bootstrap_epoch = epoch
    return _framework


HookResolutionStatus = Literal["ok", "absent", "unavailable", "no_language"]


@dataclass(frozen=True)
class HookResolution:
    """Outcome of resolving one optional language hook.

    ``hook is None`` carries two very different meanings that a detector has to
    tell apart:

    * ``absent`` — bootstrap succeeded and the language simply does not define
      this hook (the normal case: most languages implement only some optional
      hooks), so the generic fallback is the *intended* behaviour and the scan
      must stay silent about it.
    * ``unavailable`` — the language module failed to import, or its
      registration entrypoint raised, so every detector reading this hook fell
      back to that same generic path. Detector output is then wrong in a
      measurable direction and the scan has to report it.
    """

    hook: object | None
    status: HookResolutionStatus
    lang_name: str | None = None
    hook_name: str = ""
    error: str = ""

    @property
    def degraded(self) -> bool:
        """True only for the reportable failure mode, never for a missing hook."""
        return self.status == "unavailable"


_BOOTSTRAP_FAILURE_MESSAGES: dict[str, str] = {}
_BOOTSTRAP_FAILURES_LOGGED: set[str] = set()
_BOOTSTRAPPED_LANGUAGES: set[str] = set()


def _reset_bootstrap_state() -> None:
    """Forget every bootstrap attempt; run again after a registry clear."""
    _BOOTSTRAP_FAILURES_LOGGED.clear()
    _BOOTSTRAP_FAILURE_MESSAGES.clear()
    _BOOTSTRAPPED_LANGUAGES.clear()


def _bootstrap_language_module(module: object) -> None:
    """Run optional language-module bootstrap hook(s)."""
    register_hooks_fn = getattr(module, "register_hooks", None)
    if register_hooks_fn is not None:
        if not callable(register_hooks_fn):
            raise TypeError("Language module register_hooks entrypoint must be callable")
        register_hooks_fn()
        return
    register_fn = getattr(module, "register", None)
    if register_fn is None:
        return
    if not callable(register_fn):
        raise TypeError("Language module register entrypoint must be callable")
    register_fn()


def _bootstrap_language_hooks(lang_name: str) -> str | None:
    """Import a language module and run its registration entrypoint.

    Returns the failure message when bootstrap failed, or ``None`` on success.
    Shared by :func:`get_lang_hook` and :func:`resolve_lang_hook` so both paths
    import, bootstrap and log through the same code.

    The failure is remembered per language and logged **once**. Callers resolve
    hooks once per file (``_has_testable_logic``), so an unlogged failure means
    one WARNING per file -- measured 100 identical lines for 5 languages x 20
    files. The aggregated ``Coverage reduced (test_coverage)`` record carries the
    detail; this line only needs to say it happened once.

    Bootstrap itself also runs once per language per registry epoch: a language
    that defines the module entrypoint but not the requested hook would
    otherwise re-run ``register_hooks()``/``register()`` on every resolve miss
    (once per file). Success and failure both mark the language; a registry
    ``clear()`` advances the clear epoch so the next resolution re-arms it.
    """
    if lang_name in _BOOTSTRAPPED_LANGUAGES:
        # A failed attempt replays its original message so callers still see
        # ``unavailable``, never a false ``absent``.
        return _BOOTSTRAP_FAILURE_MESSAGES.get(lang_name)
    module_name = f"amussis.languages.{lang_name}"
    try:
        module = sys.modules.get(module_name) or importlib.import_module(module_name)
        _bootstrap_language_module(module)
    except (ImportError, ValueError, TypeError, RuntimeError, OSError) as exc:
        _BOOTSTRAPPED_LANGUAGES.add(lang_name)
        message = str(exc) or type(exc).__name__
        _BOOTSTRAP_FAILURE_MESSAGES[lang_name] = message
        if lang_name not in _BOOTSTRAP_FAILURES_LOGGED:
            _BOOTSTRAP_FAILURES_LOGGED.add(lang_name)
            logger.warning("Unable to bootstrap language hooks for %s: %s", lang_name, message)
        return message
    _BOOTSTRAPPED_LANGUAGES.add(lang_name)
    return None


def resolve_lang_hook(
    lang_name: str | None,
    hook_name: str,
) -> HookResolution:
    """Resolve a language hook, reporting *why* it is missing when it is.

    ``get_lang_hook`` collapses "this language has no such hook" and "this
    language failed to load" into the same ``None``. Detectors that silently
    substitute a generic heuristic for a missing hook need the distinction:
    only the second case means their output is wrong.
    """
    if not lang_name:
        return HookResolution(None, "no_language", lang_name, hook_name)

    framework = _framework_module()
    hook = framework.get_hook(lang_name, hook_name)
    if hook is not None:
        return HookResolution(hook, "ok", lang_name, hook_name)

    error = _bootstrap_language_hooks(lang_name)
    if error is not None:
        return HookResolution(None, "unavailable", lang_name, hook_name, error=error)

    hook = framework.get_hook(lang_name, hook_name)
    if hook is None:
        return HookResolution(None, "absent", lang_name, hook_name)
    return HookResolution(hook, "ok", lang_name, hook_name)


def get_lang_hook(
    lang_name: str | None,
    hook_name: str,
) -> object | None:
    """Get a previously-registered language hook module, lazy-loading if needed.

    Returns ``None`` both when the language has no such hook and when it failed
    to load. Callers that must report the difference use
    :func:`resolve_lang_hook`.
    """
    return resolve_lang_hook(lang_name, hook_name).hook


__all__ = [
    "HookResolution",
    "HookResolutionStatus",
    "get_lang_hook",
    "resolve_lang_hook",
]
