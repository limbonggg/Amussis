"""Strict JSON parsers for clj-kondo, HLint, ShellCheck and PSScriptAnalyzer."""

from __future__ import annotations

from pathlib import Path

from amussis.languages._framework.generic_parts.parser_common import (
    ToolParserError,
    _coerce_line,
    _load_json_output,
    require_line,
    require_list,
    require_mapping,
    require_text,
)


def _json_record_list(
    output: str, *, parser_name: str, key: str | None = None
) -> list[dict]:
    """Return the record list from either a bare array or an object field."""
    data = _load_json_output(output, parser_name=parser_name)
    if key is not None:
        if not isinstance(data, dict) or not isinstance(data.get(key), list):
            raise ToolParserError(
                f"{parser_name} output must be an object with a {key!r} array"
            )
        records = data[key]
    elif isinstance(data, list):
        records = data
    else:
        raise ToolParserError(f"{parser_name} output must be a JSON array")
    if not all(isinstance(item, dict) for item in records):
        raise ToolParserError(f"{parser_name} records must be objects")
    return records


def _required_text(record: dict, key: str, *, parser_name: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolParserError(
            f"{parser_name} record is missing a non-empty {key!r} string"
        )
    return value


def _optional_int(
    record: dict, key: str, *, parser_name: str, fallback: object = None
) -> int | None:
    raw = record.get(key)
    raw = fallback if raw is None else raw
    if raw is None:
        return None
    value = _coerce_line(raw)
    if value is None:
        raise ToolParserError(f"{parser_name} record has a non-numeric {key!r}")
    return value


def _required_int(record: dict, key: str, *, parser_name: str) -> int:
    value = _optional_int(record, key, parser_name=parser_name)
    if value is None:
        raise ToolParserError(f"{parser_name} record is missing {key!r}")
    return value


def parse_clj_kondo(output: str, scan_path: Path) -> list[dict]:
    """Parse clj-kondo JSON: ``{"findings": [{"filename", "row", ...}]}``."""
    del scan_path
    name = "clj_kondo"
    entries: list[dict] = []
    for finding in _json_record_list(output, parser_name=name, key="findings"):
        level = finding.get("level")
        entries.append(
            {
                "file": _required_text(finding, "filename", parser_name=name),
                "line": _optional_int(finding, "row", parser_name=name) or 0,
                "message": _required_text(finding, "message", parser_name=name),
                "detail": {
                    "column": _optional_int(finding, "col", parser_name=name),
                    "level": level if isinstance(level, str) and level else None,
                    "end_line": _optional_int(
                        finding, "end-row", parser_name=name
                    ),
                    "end_column": _optional_int(
                        finding, "end-col", parser_name=name
                    ),
                },
            }
        )
    return entries


def parse_hlint(output: str, scan_path: Path) -> list[dict]:
    """Parse HLint JSON ideas array."""
    del scan_path
    name = "hlint"
    entries: list[dict] = []
    for idea in _json_record_list(output, parser_name=name):
        hint, fallback = idea.get("hint"), idea.get("message")
        message = hint if isinstance(hint, str) and hint.strip() else fallback
        if not isinstance(message, str) or not message.strip():
            raise ToolParserError("hlint idea is missing its hint/message")
        severity = idea.get("severity")
        entries.append(
            {
                "file": _required_text(idea, "file", parser_name=name),
                "line": _required_int(idea, "startLine", parser_name=name),
                "message": message,
                "detail": {
                    "hint": hint if isinstance(hint, str) and hint else None,
                    "severity": (
                        severity
                        if isinstance(severity, str) and severity
                        else None
                    ),
                    "column": _optional_int(
                        idea, "startColumn", parser_name=name
                    ),
                    "end_line": _optional_int(idea, "endLine", parser_name=name),
                    "end_column": _optional_int(
                        idea, "endColumn", parser_name=name
                    ),
                },
            }
        )
    return entries


def parse_jarl(output: str, scan_path: Path) -> list[dict]:
    """Parse ``jarl check --output-format json`` diagnostics.

    jarl's human formats are annotated code frames (``full``) or
    ``path [row:col] rule message`` lines whose rule name is an OSC-8
    hyperlink unless ``NO_COLOR`` is set (``concise``); neither is
    line-oriented compiler output, so the adapter asks for JSON and fails
    closed on a shape it does not recognize.
    """
    del scan_path
    name = "jarl"
    root = require_mapping(
        _load_json_output(output, parser_name=name),
        parser_name=name,
        context="the output root",
    )
    if "diagnostics" not in root:
        raise ToolParserError("jarl parser expected a diagnostics field")
    diagnostics = require_list(
        root["diagnostics"], parser_name=name, context="diagnostics"
    )
    entries: list[dict] = []
    for diagnostic in diagnostics:
        record = require_mapping(
            diagnostic, parser_name=name, context="each diagnostic"
        )
        message = require_mapping(
            record.get("message"),
            parser_name=name,
            context="diagnostic message",
        )
        rule = require_text(
            message.get("name"), parser_name=name, context="the rule name"
        )
        body = require_text(
            message.get("body"), parser_name=name, context="the rule body"
        )
        location = require_mapping(
            record.get("location"),
            parser_name=name,
            context="diagnostic location",
        )
        suggestion = message.get("suggestion")
        column = _optional_int(location, "column", parser_name=name)
        entries.append(
            {
                "file": require_text(
                    record.get("filename"),
                    parser_name=name,
                    context="the file name",
                ),
                "line": require_line(
                    location.get("row"),
                    parser_name=name,
                    context="the diagnostic row",
                ),
                "message": f"[{rule}] {body}",
                "detail": {
                    # jarl stores columns 0-based and displays them 1-based.
                    "column": column + 1 if column is not None else None,
                    "rule": rule,
                    "suggestion": (
                        suggestion
                        if isinstance(suggestion, str) and suggestion.strip()
                        else None
                    ),
                },
            }
        )
    return entries


def parse_shellcheck(output: str, scan_path: Path) -> list[dict]:
    """Parse ShellCheck json1 output: ``{"comments": [...]}``."""
    del scan_path
    name = "shellcheck"
    entries: list[dict] = []
    for comment in _json_record_list(output, parser_name=name, key="comments"):
        code, level = comment.get("code"), comment.get("level")
        if isinstance(code, bool) or not isinstance(code, (int, str)):
            code = None
        entries.append(
            {
                "file": _required_text(comment, "file", parser_name=name),
                "line": _required_int(comment, "line", parser_name=name),
                "message": _required_text(comment, "message", parser_name=name),
                "detail": {
                    "column": _optional_int(
                        comment, "column", parser_name=name
                    ),
                    "end_line": _optional_int(
                        comment, "endLine", parser_name=name
                    ),
                    "end_column": _optional_int(
                        comment, "endColumn", parser_name=name
                    ),
                    "code": code,
                    "level": level if isinstance(level, str) and level else None,
                },
            }
        )
    return entries


def parse_psscriptanalyzer(output: str, scan_path: Path) -> list[dict]:
    """Parse PSScriptAnalyzer projected JSON array records."""
    del scan_path
    name = "psscriptanalyzer"
    entries: list[dict] = []
    for record in _json_record_list(output, parser_name=name):
        extent = record.get("Extent")
        if not isinstance(extent, dict):
            extent = {}

        def _loc(flat: str, nested: str) -> int | None:
            return _optional_int(
                record, flat, parser_name=name, fallback=extent.get(nested)
            )

        rule, severity = record.get("RuleName"), record.get("Severity")
        line = _loc("StartLine", "StartLineNumber")
        if line is None:
            raise ToolParserError(
                "psscriptanalyzer record is missing its start line"
            )
        entries.append(
            {
                "file": _required_text(record, "ScriptPath", parser_name=name),
                "line": line,
                "message": _required_text(record, "Message", parser_name=name),
                "detail": {
                    "column": _loc("StartColumn", "StartColumnNumber"),
                    "end_line": _loc("EndLine", "EndLineNumber"),
                    "end_column": _loc("EndColumn", "EndColumnNumber"),
                    "rule": rule if isinstance(rule, str) and rule else None,
                    "severity": (
                        severity
                        if isinstance(severity, str) and severity
                        else None
                    ),
                },
            }
        )
    return entries


__all__ = [
    "parse_clj_kondo",
    "parse_hlint",
    "parse_jarl",
    "parse_psscriptanalyzer",
    "parse_shellcheck",
]
