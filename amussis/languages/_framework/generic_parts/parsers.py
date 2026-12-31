"""Output parser catalog for generic language plugins."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from amussis.languages._framework.generic_parts.parsers_helpers import (
    ToolParserError,
    _cargo_line_entry,
    _coerce_line,
    _eslint_file_entries,
    _ktlint_file_entries,
    _load_json_output,
    _looks_like_json,
    _next_lint_entries,
    _parse_json_item,
    _phpstan_file_entries,
    _require_json_array,
    _require_json_field,
    _require_json_object,
    _rubocop_entries,
)


def _diagnostic_entry(
    filename: object,
    line: object,
    message: object,
    *,
    detail: dict | None = None,
) -> dict | None:
    """Shape one parsed diagnostic; an incomplete row returns ``None``."""
    number = _coerce_line(line)
    if not isinstance(filename, str):
        return None
    if not filename:
        return None
    if number is None:
        return None
    if not isinstance(message, str):
        return None
    if not message:
        return None
    entry: dict = {"file": filename, "line": number, "message": message}
    if detail:
        entry["detail"] = detail
    return entry


def parse_gnu(output: str, scan_path: Path) -> list[dict]:
    """Parse `file:line: message` or `file:line:col: message` format."""
    entries: list[dict] = []
    for line in output.splitlines():
        match = re.match(r"^(.+?):(\d+):(?:(?:(\d+):\s*(\S.*))|(?!\d+(?::|\s|$))\s*(\S.*))$", line)
        if match:
            entries.append(
                {
                    "file": match.group(1).strip(),
                    "line": int(match.group(2)),
                    "message": (match.group(4) or match.group(5)).strip(),
                }
            )
    if not entries and (
        _looks_like_json(output)
        or any(re.match(r"^.+?:\d+(?::\d+)?(?::|\s|$)", line) for line in output.splitlines())
    ):
        raise ToolParserError("gnu parser could not parse diagnostic-shaped output")
    return entries


def parse_golangci(output: str, scan_path: Path) -> list[dict]:
    """Parse golangci-lint JSON output: `{"Issues": [...]}`."""
    del scan_path
    entries: list[dict] = []
    data = _require_json_object(
        _load_json_output(output, parser_name="golangci"),
        parser_name="golangci",
    )
    issues = _require_json_field(
        data,
        "Issues",
        parser_name="golangci",
        expected=list,
        allow_none=True,
    )
    for issue in issues or []:
        pos = issue.get("Pos") or {}
        filename = pos.get("Filename", "")
        line = _coerce_line(pos.get("Line", 0))
        text = issue.get("Text", "")
        if filename and text and line is not None:
            entries.append({"file": str(filename), "line": line, "message": str(text)})
    return entries


def parse_json(output: str, scan_path: Path) -> list[dict]:
    """Parse flat JSON array with field aliases."""
    del scan_path
    entries: list[dict] = []
    data = _require_json_array(
        _load_json_output(output, parser_name="json"),
        parser_name="json",
    )
    for item in data:
        entry = _parse_json_item(item)
        if entry is not None:
            entries.append(entry)
    return entries


def parse_hlint(output: str, scan_path: Path) -> list[dict]:
    """Parse HLint JSON ideas (``startLine``/``hint``, not parse_json aliases)."""
    del scan_path
    data = _load_json_output(output, parser_name="hlint")
    if not isinstance(data, list):
        raise ToolParserError("hlint output must be a JSON array of ideas")
    entries: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            raise ToolParserError("hlint idea must be a JSON object")
        entry = _diagnostic_entry(
            item.get("file"),
            item.get("startLine"),
            item.get("hint"),
        )
        if entry is not None:
            entries.append(entry)
    return entries


def parse_clj_kondo(output: str, scan_path: Path) -> list[dict]:
    """Parse clj-kondo's one JSON object (``findings`` array, not a root list)."""
    del scan_path
    data = _load_json_output(output, parser_name="clj_kondo")
    if not isinstance(data, dict):
        raise ToolParserError("clj-kondo output must be a JSON object")
    findings = data.get("findings")
    if not isinstance(findings, list):
        raise ToolParserError("clj-kondo output is missing its findings array")
    entries: list[dict] = []
    for finding in findings:
        if not isinstance(finding, dict):
            raise ToolParserError("clj-kondo finding must be a JSON object")
        entry = _diagnostic_entry(
            finding.get("filename"),
            finding.get("row"),
            finding.get("message"),
        )
        if entry is not None:
            entries.append(entry)
    return entries


def parse_psscriptanalyzer(output: str, scan_path: Path) -> list[dict]:
    """Parse PSScriptAnalyzer diagnostics serialized by ``ConvertTo-Json``.

    Only ``ScriptPath`` identifies the source file: ``ScriptName`` is a
    basename and would collapse findings from different directories onto one
    file, so a row without ``ScriptPath`` (or any incomplete row) is skipped.
    """
    del scan_path
    data = _load_json_output(output, parser_name="psscriptanalyzer")
    if not isinstance(data, list):
        raise ToolParserError("PSScriptAnalyzer output must be a JSON array")
    entries: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            raise ToolParserError("PSScriptAnalyzer diagnostic must be a JSON object")
        rule = item.get("RuleName")
        entry = _diagnostic_entry(
            item.get("ScriptPath"),
            item.get("Line"),
            item.get("Message"),
            detail={"rule": rule} if isinstance(rule, str) and rule else None,
        )
        if entry is not None:
            entries.append(entry)
    return entries


def parse_ktlint(output: str, scan_path: Path) -> list[dict]:
    """Parse ktlint's per-file JSON objects containing nested errors."""
    del scan_path
    data = _load_json_output(output, parser_name="ktlint")
    if not isinstance(data, list):
        raise ToolParserError("ktlint output must be a JSON array")
    entries: list[dict] = []
    for item in data:
        entries.extend(_ktlint_file_entries(item))
    return entries


def parse_rubocop(output: str, scan_path: Path) -> list[dict]:
    """Parse RuboCop JSON: `{"files": [{"path": ..., "offenses": [...]}]}`."""
    del scan_path
    data = _load_json_output(output, parser_name="rubocop")
    return _rubocop_entries(data)


def parse_cargo(output: str, scan_path: Path) -> list[dict]:
    """Parse cargo clippy/check JSON Lines output."""
    entries: list[dict] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        entry = _cargo_line_entry(line)
        if entry is not None:
            entries.append(entry)
    return entries


def parse_credo(output: str, scan_path: Path) -> list[dict]:
    """Parse Credo JSON: ``{"issues": [{"filename", "line_no", "message", ...}]}``."""
    del scan_path
    entries: list[dict] = []
    data = _require_json_object(
        _load_json_output(output, parser_name="credo"),
        parser_name="credo",
    )
    issues = _require_json_field(
        data,
        "issues",
        parser_name="credo",
        expected=list,
        allow_none=True,
    )
    for issue in issues or []:
        filename = issue.get("filename", "")
        line = _coerce_line(issue.get("line_no", 0))
        message = issue.get("message", "")
        category = issue.get("category", "")
        check = issue.get("check", "")
        if category and message:
            message = f"[{category}] {message}"
        if check:
            message = f"{message} ({check})"
        if filename and message and line is not None:
            entries.append({"file": str(filename), "line": line, "message": str(message)})
    return entries


def parse_eslint(output: str, scan_path: Path) -> list[dict]:
    """Parse ESLint JSON: `[{"filePath": ..., "messages": [...]}]`."""
    del scan_path
    entries: list[dict] = []
    data = _require_json_array(
        _load_json_output(output, parser_name="eslint"),
        parser_name="eslint",
    )
    for fobj in data:
        if not isinstance(fobj, dict):
            continue
        entries.extend(_eslint_file_entries(fobj))
    return entries


def parse_phpstan(output: str, scan_path: Path) -> list[dict]:
    """Parse PHPStan JSON: ``{"files": {"<path>": {"messages": [{"message": "...", "line": 42}]}}}``."""
    del scan_path
    entries: list[dict] = []
    data = _require_json_object(
        _load_json_output(output, parser_name="phpstan"),
        parser_name="phpstan",
    )
    files = _require_json_field(
        data,
        "files",
        parser_name="phpstan",
        expected=dict,
    )
    for filepath, fdata in files.items():
        if not isinstance(fdata, dict):
            continue
        entries.extend(_phpstan_file_entries(filepath, fdata))
    return entries


def _extract_json_array(text: str) -> str | None:
    """Best-effort: return the first JSON array substring in *text*."""
    start = text.find("[")
    if start == -1:
        return None
    end = text.rfind("]")
    if end == -1 or end <= start:
        return None
    return text[start : end + 1]



def parse_next_lint(output: str, scan_path: Path) -> tuple[list[dict], dict]:
    """Parse ESLint CLI JSON output for a Next.js project.

    Returns ``(entries, meta)`` where:
    - entries are *per-file* aggregates: {file, line, message, id, detail}
    - meta includes ``potential`` (number of files lint reported on)
    """
    raw = (output or "").strip()
    json_text = _extract_json_array(raw)
    if not json_text:
        raise ToolParserError("next_lint parser could not find JSON output array")

    data = _load_json_output(json_text, parser_name="next_lint")
    if not isinstance(data, list):
        raise ToolParserError("next_lint parser expected a JSON array")

    return _next_lint_entries(data, scan_path), {"potential": len(data)}


def parse_air(output: str, scan_path: Path) -> list[dict]:
    """Parse air format --check output."""
    del scan_path
    entries: list[dict] = []
    for line in output.splitlines():
        match = re.match(r"^Would reformat:\s+(\S.*)$", line)
        if match:
            entries.append(
                {
                    "file": match.group(1).strip(),
                    "line": 0,
                    "message": "needs formatting (air)",
                }
            )
    if not entries and (
        _looks_like_json(output)
        or any(line.strip().lower().startswith("would reformat") for line in output.splitlines())
    ):
        raise ToolParserError("air parser could not parse diagnostic-shaped output")
    return entries


ToolParseResult = list[dict] | tuple[list[dict], dict]
ToolParser = Callable[[str, Path], ToolParseResult]


PARSERS: dict[str, ToolParser] = {
    "gnu": parse_gnu,
    "golangci": parse_golangci,
    "json": parse_json,
    "hlint": parse_hlint,
    "clj_kondo": parse_clj_kondo,
    "psscriptanalyzer": parse_psscriptanalyzer,
    "ktlint": parse_ktlint,
    "credo": parse_credo,
    "phpstan": parse_phpstan,
    "rubocop": parse_rubocop,
    "cargo": parse_cargo,
    "ktlint": parse_ktlint,
    "eslint": parse_eslint,
    "next_lint": parse_next_lint,
    "air": parse_air,
}


__all__ = [
    "PARSERS",
    "ToolParserError",
    "ToolParseResult",
    "ToolParser",
    "parse_air",
    "parse_cargo",
    "parse_clj_kondo",
    "parse_credo",
    "parse_eslint",
    "parse_gnu",
    "parse_golangci",
    "parse_hlint",
    "parse_json",
    "parse_ktlint",
    "parse_phpstan",
    "parse_next_lint",
    "parse_psscriptanalyzer",
    "parse_rubocop",
]
