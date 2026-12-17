"""Shared types and decoding helpers for generic tool-output parsers."""

from __future__ import annotations

import json


class ToolParserError(ValueError):
    """Raised when a parser cannot decode tool output for its declared format."""


def _load_json_output(output: str, *, parser_name: str) -> object:
    """Decode JSON output or raise a typed parser error."""
    try:
        return json.loads(output)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ToolParserError(
            f"{parser_name} parser could not decode JSON output"
        ) from exc


def _coerce_line(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def require_mapping(value: object, *, parser_name: str, context: str) -> dict:
    """Return *value* when it is a JSON object, else raise a parser error.

    A decoder that returns the wrong shape for a declared format must fail
    the tool run (reduced coverage), never read as a clean empty result.
    """
    if not isinstance(value, dict):
        raise ToolParserError(f"{parser_name} parser expected {context} to be an object")
    return value


def require_list(value: object, *, parser_name: str, context: str) -> list:
    """Return *value* when it is a JSON array, else raise a parser error."""
    if not isinstance(value, list):
        raise ToolParserError(f"{parser_name} parser expected {context} to be an array")
    return value


def require_text(value: object, *, parser_name: str, context: str) -> str:
    """Return *value* when it is a non-empty string, else raise a parser error."""
    if not isinstance(value, str) or not value.strip():
        raise ToolParserError(
            f"{parser_name} parser expected {context} to be a non-empty string"
        )
    return value


def require_line(value: object, *, parser_name: str, context: str) -> int:
    """Return *value* coerced to a line number, else raise a parser error."""
    line = _coerce_line(value)
    if line is None:
        raise ToolParserError(f"{parser_name} parser expected {context} to be a line number")
    return line
