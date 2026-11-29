"""Registry accessors for optional language hook modules consumed by detectors."""

from __future__ import annotations

import importlib
import logging
import sys
from dataclasses import dataclass
from typing import Literal

from amussis.languages._framework.registry import state as registry_state

logger = logging.getLogger(__name__)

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


def register_lang_hooks(
    lang_name: str,
    *,
    test_coverage: object | None = None,
) -> None:
    """Register optional detector hook modules for a language."""
    registry_state.register_lang_hooks(
        lang_name,
        test_coverage=test_coverage,
    )


#: Languages whose bootstrap has already been reported, so a per-file caller
#: cannot turn one broken plugin into one WARNING per file.
_BOOTSTRAP_FAILURES_LOGGED: set[str] = set()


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
    """
    module_name = f"amussis.languages.{lang_name}"
    try:
        module = sys.modules.get(module_name) or importlib.import_module(module_name)
        _bootstrap_language_module(module)
    except (ImportError, ValueError, TypeError, RuntimeError, OSError) as exc:
        message = str(exc) or type(exc).__name__
        if lang_name not in _BOOTSTRAP_FAILURES_LOGGED:
            _BOOTSTRAP_FAILURES_LOGGED.add(lang_name)
            logger.warning("Unable to bootstrap language hooks for %s: %s", lang_name, message)
        return message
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

    hook = registry_state.get_hook(lang_name, hook_name)
    if hook is not None:
        return HookResolution(hook, "ok", lang_name, hook_name)

    # Lazy bootstrap: import the language module and run its registration.
    error = _bootstrap_language_hooks(lang_name)
    if error is not None:
        return HookResolution(None, "unavailable", lang_name, hook_name, error=error)

    hook = registry_state.get_hook(lang_name, hook_name)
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


def clear_lang_hooks() -> None:
    """Clear registered language hooks."""
    registry_state.clear_hooks()
    # The failure cache is process-lifetime state; a test that forces a broken
    # language would otherwise silence the WARNING for every later test.
    _BOOTSTRAP_FAILURES_LOGGED.clear()


def clear_lang_hooks_for_tests() -> None:
    """Compatibility wrapper for older test helpers."""
    clear_lang_hooks()


__all__ = [
    "HookResolution",
    "HookResolutionStatus",
    "clear_lang_hooks",
    "clear_lang_hooks_for_tests",
    "get_lang_hook",
    "register_lang_hooks",
    "resolve_lang_hook",
]
