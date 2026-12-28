"""Cooperative process cancellation context for bounded child execution.

A :class:`ProcessCancelToken` is a thread-safe one-way signal. Cancelling it
marks the token cancelled and invokes registered callbacks once, outside the
token lock. Child tokens inherit cancellation from their parent, so a scan
scope can cancel every in-flight prefetch and phase subprocess, while a
per-key child token can cancel one prefetched tool without aborting siblings.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)

__all__ = [
    "ProcessCancelError",
    "ProcessCancelToken",
    "current_process_cancel_token",
    "process_cancel_scope",
]


class ProcessCancelError(RuntimeError):
    """Raised when a bounded child run observes cancellation."""


def _noop() -> None:
    return None


class ProcessCancelToken:
    """Thread-safe cancellation signal with callback fan-out and parent linking."""

    def __init__(
        self,
        *,
        parent: ProcessCancelToken | None = None,
        name: str = "process",
    ) -> None:
        self._name = name
        self._lock = threading.RLock()
        self._cancelled = False
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._next_callback_id = 0
        self._parent_unregister: Callable[[], None] | None = None
        if parent is not None:
            if parent.is_cancelled:
                self._cancelled = True
                self._parent_unregister = None
            else:
                def _parent_cancel() -> None:
                    self.cancel()

                self._parent_unregister = parent.register(_parent_cancel)

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def register(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register *callback*; invoke immediately if already cancelled."""
        with self._lock:
            if self._cancelled:
                callback_id = -1
            else:
                callback_id = self._next_callback_id
                self._next_callback_id += 1
                self._callbacks[callback_id] = callback
        if callback_id == -1:
            self._invoke(callback)
            return _noop

        def unregister() -> None:
            with self._lock:
                self._callbacks.pop(callback_id, None)

        return unregister

    def cancel(self) -> bool:
        """Cancel once; invoke callbacks in registration order outside the lock."""
        with self._lock:
            if self._cancelled:
                return False
            self._cancelled = True
            callbacks = list(self._callbacks.values())
            self._callbacks.clear()
            parent_unregister = self._parent_unregister
            self._parent_unregister = None
        if parent_unregister is not None:
            parent_unregister()
        for callback in callbacks:
            self._invoke(callback)
        return True

    def close(self) -> None:
        """Detach from the parent token without cancelling this token."""
        with self._lock:
            parent_unregister = self._parent_unregister
            self._parent_unregister = None
        if parent_unregister is not None:
            parent_unregister()

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise ProcessCancelError(f"{self._name} cancelled")

    @staticmethod
    def _invoke(callback: Callable[[], None]) -> None:
        try:
            callback()
        except (OSError, RuntimeError):
            # A callback's OS/runtime failure must not block the remaining
            # cancellation fan-out; programmer errors propagate.
            logger.debug("process cancel callback failed", exc_info=True)


_CURRENT_CANCEL_TOKEN: ContextVar[ProcessCancelToken | None] = ContextVar(
    "amussis_process_cancel_token", default=None
)


def current_process_cancel_token() -> ProcessCancelToken | None:
    """Return the ambient cancellation token, if a scope is active."""
    return _CURRENT_CANCEL_TOKEN.get()


@contextmanager
def process_cancel_scope(
    token: ProcessCancelToken | None,
) -> Iterator[ProcessCancelToken | None]:
    """Bind *token* as the ambient token for the duration of the block."""
    reset = _CURRENT_CANCEL_TOKEN.set(token)
    try:
        yield token
    finally:
        _CURRENT_CANCEL_TOKEN.reset(reset)
