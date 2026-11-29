"""Phase-scoped tracking of language-hook degradation during coverage analysis.

The test-coverage detector reaches for optional language hooks
(``has_testable_logic``, ``has_inline_tests``, ``resolve_import_spec``, ...)
through :mod:`amussis.engine.hook_registry`. Two different failures make those
lookups come back empty, and only one of them is worth reporting:

* the language has no such hook — the generic fallback is the intended
  behaviour and must stay silent;
* the language module failed to load, or the hook raised while handling one
  file — the detector then substitutes a generic heuristic for a language-aware
  one. That substitution is not neutral: a missing ``has_testable_logic`` makes
  every production file look testable, which inflates the untested count and
  lowers the score with no visible cause.

This module collects the second class of event for the duration of one phase so
the phase can report it once, per detector, through the existing
``scan_coverage`` channel instead of emitting one warning per file. Recording is
a no-op outside a tracked phase, so the heuristics stay usable from tests and
one-off call sites without a tracker.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

# Per hook, how many failing files the report names before summarizing the rest.
MAX_REPORTED_FILES = 5


@dataclass
class HookDegradationTracker:
    """Accumulated hook failures for one detector phase."""

    #: lang name -> first bootstrap error message seen.
    load_failures: dict[str, str] = field(default_factory=dict)
    #: lang name -> number of hook lookups that failed to load.
    load_failure_counts: dict[str, int] = field(default_factory=dict)
    #: hook name -> first failing files (capped at ``MAX_REPORTED_FILES``).
    execution_failures: dict[str, list[str]] = field(default_factory=dict)
    #: hook name -> total number of files whose hook call raised.
    execution_failure_counts: dict[str, int] = field(default_factory=dict)

    def note_load_failure(self, lang_name: str | None, error: str) -> None:
        """Record that a hook could not be resolved because its module failed."""
        key = str(lang_name or "").strip() or "<unknown>"
        self.load_failure_counts[key] = self.load_failure_counts.get(key, 0) + 1
        self.load_failures.setdefault(key, str(error or "").strip())

    def note_execution_failure(self, hook_name: str, filepath: str | None = None) -> None:
        """Record that a resolved hook raised while processing ``filepath``.

        ``filepath`` is optional: some hooks run once over a whole batch, so the
        failure is counted without naming a file.
        """
        key = str(hook_name or "").strip() or "<unknown>"
        self.execution_failure_counts[key] = (
            self.execution_failure_counts.get(key, 0) + 1
        )
        if not filepath:
            self.execution_failures.setdefault(key, [])
            return
        files = self.execution_failures.setdefault(key, [])
        if len(files) < MAX_REPORTED_FILES and filepath not in files:
            files.append(filepath)

    @property
    def degraded(self) -> bool:
        """True when at least one hook load or hook call failed."""
        return bool(self.load_failure_counts or self.execution_failure_counts)


_ACTIVE_TRACKER: ContextVar[HookDegradationTracker | None] = ContextVar(
    "test_coverage_hook_degradation",
    default=None,
)


@contextmanager
def hook_degradation_tracker() -> Iterator[HookDegradationTracker]:
    """Collect hook failures for the enclosed detector phase.

    Nested use is supported (each scope collects independently); the tracker is
    context-local, so concurrent scans in other threads or tasks do not mix.
    """
    tracker = HookDegradationTracker()
    token = _ACTIVE_TRACKER.set(tracker)
    try:
        yield tracker
    finally:
        _ACTIVE_TRACKER.reset(token)


def note_hook_load_failure(lang_name: str | None, error: str) -> None:
    """Report a hook that could not be loaded. No-op outside a tracked phase."""
    tracker = _ACTIVE_TRACKER.get()
    if tracker is not None:
        tracker.note_load_failure(lang_name, error)


def note_hook_execution_failure(hook_name: str, filepath: str | None = None) -> None:
    """Report a hook call that raised. No-op outside a tracked phase."""
    tracker = _ACTIVE_TRACKER.get()
    if tracker is not None:
        tracker.note_execution_failure(hook_name, filepath)


__all__ = [
    "MAX_REPORTED_FILES",
    "HookDegradationTracker",
    "hook_degradation_tracker",
    "note_hook_execution_failure",
    "note_hook_load_failure",
]
