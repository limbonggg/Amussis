"""Helper routines for the generic language tool output parsers."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Literal, overload

logger = logging.getLogger(__name__)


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


def _require_json_array(data: object, *, parser_name: str) -> list:
    """Require a tool's top-level JSON payload to be an array."""
    if not isinstance(data, list):
        raise ToolParserError(f"{parser_name} output must be a JSON array")
    return data


def _require_json_object(data: object, *, parser_name: str) -> dict:
    """Require a tool's top-level JSON payload to be an object."""
    if not isinstance(data, dict):
        raise ToolParserError(f"{parser_name} output must be a JSON object")
    return data


@overload
def _require_json_field(
    data: dict,
    key: str,
    *,
    parser_name: str,
    expected: type[list],
    allow_none: Literal[False] = False,
) -> list: ...


@overload
def _require_json_field(
    data: dict,
    key: str,
    *,
    parser_name: str,
    expected: type[list],
    allow_none: Literal[True],
) -> list | None: ...


@overload
def _require_json_field(
    data: dict,
    key: str,
    *,
    parser_name: str,
    expected: type[dict],
    allow_none: Literal[False] = False,
) -> dict: ...


@overload
def _require_json_field(
    data: dict,
    key: str,
    *,
    parser_name: str,
    expected: type,
    allow_none: bool = False,
) -> object: ...


def _require_json_field(
    data: dict,
    key: str,
    *,
    parser_name: str,
    expected: type,
    allow_none: bool = False,
) -> object:
    """Require an object payload to carry *key* with the expected JSON type."""
    if key not in data:
        raise ToolParserError(f"{parser_name} output is missing its {key!r} field")
    value = data[key]
    if value is None and allow_none:
        return None
    if not isinstance(value, expected):
        kind = "array" if expected is list else "object"
        raise ToolParserError(
            f"{parser_name} output field {key!r} must be a JSON {kind}"
        )
    return value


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


def _looks_like_json(output: str) -> bool:
    """Return True when *output* looks like JSON (even if malformed)."""
    for line in output.splitlines():
        text = line.strip()
        if text.startswith("{") or re.match(r'^\[\s*(?:[\[\]{}"0-9-]|$)', text):
            return True
    return False


def _relativize_to_project_root(filepath: str, *, scan_path: Path) -> str:
    """Resolve a tool-emitted path to a project-root-relative string when possible."""
    from amussis.base.discovery.paths import get_project_root

    project_root = get_project_root().resolve()
    try:
        p = Path(filepath)
        abs_path = p.resolve() if p.is_absolute() else (scan_path / p).resolve()
        try:
            return str(abs_path.relative_to(project_root)).replace("\\", "/")
        except ValueError:
            return str(abs_path)
    except Exception:  # pragma: no cover
        return filepath


_FILE_ALIASES = ("file", "filename", "path")
_LINE_ALIASES = ("line", "line_no", "row")
_MESSAGE_ALIASES = ("message", "text", "reason")


def _first_present(item: dict, keys: tuple[str, ...]) -> object:
    for key in keys:
        value = item.get(key)
        if value:
            return value
    return ""


def _parse_json_item(item: object) -> dict | None:
    if not isinstance(item, dict):
        return None
    filename = _first_present(item, _FILE_ALIASES)
    line = _coerce_line(_first_present(item, _LINE_ALIASES) or 0)
    message = _first_present(item, _MESSAGE_ALIASES)
    if not (filename and message and line is not None):
        return None
    return {"file": str(filename), "line": line, "message": str(message)}


def _ktlint_error_entry(filename: str, error: object) -> dict:
    if not isinstance(error, dict):
        raise ToolParserError("ktlint error must be an object")
    line = _coerce_line(error.get("line"))
    column = _coerce_line(error.get("column"))
    message = error.get("message")
    rule = error.get("rule")
    if line is None or column is None:
        raise ToolParserError("ktlint error is missing location, message or rule")
    if not isinstance(message, str) or not isinstance(rule, str):
        raise ToolParserError("ktlint error is missing location, message or rule")
    return {
        "file": filename,
        "line": line,
        "message": message,
        "id": f"ktlint_violation::{rule}::{hashlib.sha1(message.encode('utf-8')).hexdigest()[:8]}",
        "detail": {"rule": rule, "column": column},
    }


def _ktlint_file_entries(item: object) -> list[dict]:
    if not isinstance(item, dict) or not isinstance(item.get("errors"), list):
        raise ToolParserError("ktlint file entry must contain an errors array")
    filename = item.get("file")
    if not isinstance(filename, str) or not filename:
        raise ToolParserError("ktlint file entry is missing its filename")
    return [_ktlint_error_entry(filename, error) for error in item["errors"]]


def _rubocop_offense_entry(filepath: object, offense: dict) -> dict | None:
    loc = offense.get("location") or {}
    line = _coerce_line(loc.get("line", 0))
    message = offense.get("message", "")
    if filepath and message and line is not None:
        return {"file": str(filepath), "line": line, "message": str(message)}
    return None


def _rubocop_entries(data: object) -> list[dict]:
    root = _require_json_object(data, parser_name="rubocop")
    files = _require_json_field(
        root, "files", parser_name="rubocop", expected=list
    )
    entries: list[dict] = []
    for fobj in files:
        filepath = fobj.get("path", "")
        for offense in fobj.get("offenses") or []:
            entry = _rubocop_offense_entry(filepath, offense)
            if entry is not None:
                entries.append(entry)
    return entries


def _cargo_span_entry(span: dict, rendered: str) -> dict | None:
    filename = span.get("file_name", "")
    line_no = _coerce_line(span.get("line_start", 0))
    summary = rendered.split("\n")[0].strip() if rendered else ""
    if filename and summary and line_no is not None:
        return {"file": str(filename), "line": line_no, "message": summary}
    return None


def _cargo_message_entry(data: dict) -> dict | None:
    if data.get("reason") != "compiler-message":
        return None
    msg = data.get("message") or {}
    spans = msg.get("spans") or []
    rendered = msg.get("rendered") or msg.get("message") or ""
    if not spans or not rendered:
        return None
    return _cargo_span_entry(spans[0], rendered)


def _cargo_line_entry(line: str) -> dict | None:
    try:
        data = json.loads(line)
    except (json.JSONDecodeError, ValueError) as exc:
        logger.debug("Skipping unparseable cargo output line: %s", exc)
        return None
    return _cargo_message_entry(data)


def _eslint_file_entries(fobj: dict) -> list[dict]:
    filepath = fobj.get("filePath", "")
    entries: list[dict] = []
    for msg in fobj.get("messages") or []:
        line = _coerce_line(msg.get("line", 0))
        message = msg.get("message", "")
        if filepath and message and line is not None:
            entries.append({"file": str(filepath), "line": line, "message": str(message)})
    return entries


def _phpstan_message_entry(filepath: object, msg: dict) -> dict | None:
    line = _coerce_line(msg.get("line", 0))
    message = msg.get("message", "")
    if filepath and message and line is not None:
        return {"file": str(filepath), "line": line, "message": str(message)}
    return None


def _phpstan_file_entries(filepath: object, fdata: dict) -> list[dict]:
    entries: list[dict] = []
    for msg in fdata.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        entry = _phpstan_message_entry(filepath, msg)
        if entry is not None:
            entries.append(entry)
    return entries


def _next_lint_message(m: dict) -> dict:
    raw_rule = m.get("ruleId", "")
    raw_message = m.get("message", "")
    return {
        "line": _coerce_line(m.get("line", 0)) or 0,
        "column": _coerce_line(m.get("column", 0)) or 0,
        "ruleId": raw_rule if isinstance(raw_rule, str) else "",
        "message": raw_message if isinstance(raw_message, str) else "",
        "severity": _coerce_line(m.get("severity", 0)) or 0,
    }


def _next_lint_messages(messages: list) -> list[dict]:
    return [_next_lint_message(m) for m in messages if isinstance(m, dict)][:50]


def _next_lint_first_message(messages: list) -> dict | None:
    return next((m for m in messages if isinstance(m, dict)), None)


def _next_lint_message_text(first: dict) -> str:
    raw_message = first.get("message")
    return raw_message if isinstance(raw_message, str) else "Lint issue"


def _next_lint_file_entry(fobj: dict, scan_path: Path) -> dict | None:
    file_path = fobj.get("filePath") or ""
    if not file_path:
        return None
    messages = fobj.get("messages") or []
    if not isinstance(messages, list):
        return None
    first = _next_lint_first_message(messages)
    if first is None:
        return None
    line = max(_coerce_line(first.get("line", 0)) or 0, 1)
    msg = _next_lint_message_text(first)
    rel = _relativize_to_project_root(str(file_path), scan_path=scan_path)
    return {
        "file": rel,
        "line": line,
        "id": "lint",
        "message": f"Next.js ESLint: {msg} ({len(messages)} issue(s) in file)",
        "detail": {
            "count": len(messages),
            "messages": _next_lint_messages(messages),
        },
    }


def _next_lint_entries(items: list, scan_path: Path) -> list[dict]:
    entries: list[dict] = []
    for fobj in items:
        if not isinstance(fobj, dict):
            continue
        entry = _next_lint_file_entry(fobj, scan_path)
        if entry is not None:
            entries.append(entry)
    return entries
