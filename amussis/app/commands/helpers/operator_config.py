"""Shared translation for operator-config write refusals.

``OperatorConfigInTreeError`` means the operator config cannot be written where
the user asked. Every command that writes it must surface the same usage error
with the same message, so the translation lives here instead of being copied
into each write site.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from amussis.base import config as config_mod
from amussis.base.exception_sets import UsageError

__all__ = ["translate_operator_config_error"]


@contextmanager
def translate_operator_config_error() -> Iterator[None]:
    """Translate an in-tree operator-config refusal into a usage error."""
    try:
        yield
    except config_mod.OperatorConfigInTreeError as exc:
        raise UsageError(f"could not write operator config: {exc}") from exc
