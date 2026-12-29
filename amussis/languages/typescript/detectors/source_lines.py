"""Shared best-effort source-line reading for TypeScript detectors."""

from __future__ import annotations

import logging

from amussis.languages.typescript.detectors.io import resolve_typescript_source


def read_source_lines(
    filepath: str,
    logger: logging.Logger,
    action: str,
) -> list[str] | None:
    """Read *filepath* as text lines, logging *action* on failure and returning None."""
    try:
        return resolve_typescript_source(filepath).read_text().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("%s: %s", action, exc)
        return None


__all__ = ["read_source_lines"]
