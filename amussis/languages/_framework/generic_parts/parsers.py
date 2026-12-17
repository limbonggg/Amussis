"""Output parser catalog for generic language plugins."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

from amussis.languages._framework.generic_parts.external_parsers import (
    parse_clj_kondo,
    parse_hlint,
    parse_jarl,
    parse_psscriptanalyzer,
    parse_shellcheck,
)
from amussis.languages._framework.generic_parts.parser_common import (
    ToolParserError,
    _coerce_line,
    _load_json_output,
    require_line,
    require_list,
    require_mapping,
    require_text,
)


def _first_value(record: dict, keys: tuple[str, ...]) -> object:
    """Return the first present, non-null value among *keys*."""
    for key in keys:
        if record.get(key) is not None:
            return record[key]
    return None


def _looks_like_json(output: str) -> bool:
    """Return True when *output* looks like JSON (even if malformed)."""
    for line in output.splitlines():
        text = line.strip()
        if text.startswith("{") or re.match(r'^\[\s*(?:[\[\]{}"0-9-]|$)', text):
            return True
    return False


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
    data = _load_json_output(output, parser_name="golangci")
    root = require_mapping(data, parser_name="golangci", context="the output root")
    if "Issues" not in root:
        raise ToolParserError("golangci parser expected an Issues field")
    issues = root["Issues"]
    if issues is None:
        return entries
    for issue in require_list(issues, parser_name="golangci", context="Issues"):
        record = require_mapping(issue, parser_name="golangci", context="each issue")
        pos = require_mapping(
            record.get("Pos"), parser_name="golangci", context="issue Pos"
        )
        filename = require_text(
            pos.get("Filename"), parser_name="golangci", context="issue Pos.Filename"
        )
        line = require_line(
            pos.get("Line"), parser_name="golangci", context="issue Pos.Line"
        )
        text = require_text(
            record.get("Text"), parser_name="golangci", context="issue Text"
        )
        entries.append({"file": filename, "line": line, "message": text})
    return entries


def parse_json(output: str, scan_path: Path) -> list[dict]:
    """Parse flat JSON array with field aliases."""
    del scan_path
    entries: list[dict] = []
    data = _load_json_output(output, parser_name="json")
    items = require_list(data, parser_name="json", context="the output root")
    for item in items:
        record = require_mapping(item, parser_name="json", context="each entry")
        filename = require_text(
            _first_value(record, ("file", "filename", "path")),
            parser_name="json",
            context="the entry file path",
        )
        line = require_line(
            _first_value(record, ("line", "line_no", "row")),
            parser_name="json",
            context="the entry line",
        )
        message = require_text(
            _first_value(record, ("message", "text", "reason")),
            parser_name="json",
            context="the entry message",
        )
        entries.append({"file": filename, "line": line, "message": message})
    return entries


def parse_ktlint(output: str, scan_path: Path) -> list[dict]:
    """Parse ktlint's per-file JSON objects containing nested errors."""
    del scan_path
    data = _load_json_output(output, parser_name="ktlint")
    if not isinstance(data, list):
        raise ToolParserError("ktlint output must be a JSON array")
    entries: list[dict] = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("errors"), list):
            raise ToolParserError("ktlint file entry must contain an errors array")
        filename = item.get("file")
        if not isinstance(filename, str) or not filename:
            raise ToolParserError("ktlint file entry is missing its filename")
        for error in item["errors"]:
            if not isinstance(error, dict):
                raise ToolParserError("ktlint error must be an object")
            line = _coerce_line(error.get("line"))
            column = _coerce_line(error.get("column"))
            message, rule = error.get("message"), error.get("rule")
            if line is None or column is None or not isinstance(message, str) or not isinstance(rule, str):
                raise ToolParserError("ktlint error is missing location, message or rule")
            entries.append({
                "file": filename, "line": line, "message": message,
                "id": f"ktlint_violation::{rule}::{hashlib.sha1(message.encode('utf-8')).hexdigest()[:8]}",
                "detail": {"rule": rule, "column": column},
            })
    return entries


def parse_rubocop(output: str, scan_path: Path) -> list[dict]:
    """Parse RuboCop JSON: `{"files": [{"path": ..., "offenses": [...]}]}`."""
    del scan_path
    entries: list[dict] = []
    data = _load_json_output(output, parser_name="rubocop")
    root = require_mapping(data, parser_name="rubocop", context="the output root")
    if "files" not in root:
        raise ToolParserError("rubocop parser expected a files field")
    for fobj in require_list(root["files"], parser_name="rubocop", context="files"):
        record = require_mapping(
            fobj, parser_name="rubocop", context="each file entry"
        )
        filepath = require_text(
            record.get("path"), parser_name="rubocop", context="the file path"
        )
        for offense in require_list(
            record.get("offenses"), parser_name="rubocop", context="file offenses"
        ):
            item = require_mapping(
                offense, parser_name="rubocop", context="each offense"
            )
            loc = require_mapping(
                item.get("location"), parser_name="rubocop", context="offense location"
            )
            line = require_line(
                loc.get("line"), parser_name="rubocop", context="offense location.line"
            )
            message = require_text(
                item.get("message"), parser_name="rubocop", context="the offense message"
            )
            entries.append({"file": filepath, "line": line, "message": message})
    return entries


def parse_cargo(output: str, scan_path: Path) -> list[dict]:
    """Parse cargo clippy/check JSON Lines output.

    Every non-blank line must be a JSON object carrying a ``reason``. Other
    reasons are valid non-diagnostic records; a ``compiler-message`` must
    carry text, and its first span (when present) must name a file and line.
    """
    del scan_path
    entries: list[dict] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ToolParserError(
                "cargo parser could not decode a JSON output line"
            ) from exc
        record = require_mapping(
            data, parser_name="cargo", context="each output line"
        )
        reason = record.get("reason")
        if not isinstance(reason, str):
            raise ToolParserError("cargo parser expected each output line to carry a reason")
        if reason != "compiler-message":
            continue
        msg = require_mapping(
            record.get("message"),
            parser_name="cargo",
            context="compiler-message.message",
        )
        rendered = require_text(
            msg.get("rendered") or msg.get("message"),
            parser_name="cargo",
            context="compiler message text",
        )
        spans = msg.get("spans")
        spans = (
            []
            if spans is None
            else require_list(spans, parser_name="cargo", context="compiler message spans")
        )
        if not spans:
            # Spanless compiler messages (summaries, abort notices) are valid
            # cargo output and carry no finding location.
            continue
        span = require_mapping(
            spans[0], parser_name="cargo", context="the first message span"
        )
        filename = require_text(
            span.get("file_name"), parser_name="cargo", context="span file_name"
        )
        line_no = require_line(
            span.get("line_start"), parser_name="cargo", context="span line_start"
        )
        summary = rendered.split("\n")[0].strip()
        if not summary:
            raise ToolParserError("cargo parser expected a non-empty message summary")
        entries.append({"file": filename, "line": line_no, "message": summary})
    return entries


def parse_credo(output: str, scan_path: Path) -> list[dict]:
    """Parse Credo JSON: ``{"issues": [{"filename", "line_no", "message", ...}]}``."""
    del scan_path
    entries: list[dict] = []
    data = _load_json_output(output, parser_name="credo")
    root = require_mapping(data, parser_name="credo", context="the output root")
    if "issues" not in root:
        raise ToolParserError("credo parser expected an issues field")
    for issue in require_list(root["issues"], parser_name="credo", context="issues"):
        record = require_mapping(issue, parser_name="credo", context="each issue")
        filename = require_text(
            record.get("filename"), parser_name="credo", context="the issue filename"
        )
        line = require_line(
            record.get("line_no"), parser_name="credo", context="the issue line_no"
        )
        message = require_text(
            record.get("message"), parser_name="credo", context="the issue message"
        )
        category = record.get("category") or ""
        check = record.get("check") or ""
        if category and not isinstance(category, str):
            raise ToolParserError("credo parser expected the issue category to be a string")
        if check and not isinstance(check, str):
            raise ToolParserError("credo parser expected the issue check to be a string")
        if category:
            message = f"[{category}] {message}"
        if check:
            message = f"{message} ({check})"
        entries.append({"file": filename, "line": line, "message": message})
    return entries


def parse_eslint(output: str, scan_path: Path) -> list[dict]:
    """Parse ESLint JSON: `[{"filePath": ..., "messages": [...]}]`."""
    del scan_path
    entries: list[dict] = []
    data = _load_json_output(output, parser_name="eslint")
    for fobj in require_list(data, parser_name="eslint", context="the output root"):
        record = require_mapping(
            fobj, parser_name="eslint", context="each file result"
        )
        filepath = require_text(
            record.get("filePath"), parser_name="eslint", context="the file path"
        )
        for msg in require_list(
            record.get("messages"), parser_name="eslint", context="file messages"
        ):
            item = require_mapping(
                msg, parser_name="eslint", context="each message"
            )
            line = require_line(
                item.get("line"), parser_name="eslint", context="the message line"
            )
            message = require_text(
                item.get("message"), parser_name="eslint", context="the message text"
            )
            entries.append({"file": filepath, "line": line, "message": message})
    return entries


def parse_phpstan(output: str, scan_path: Path) -> list[dict]:
    """Parse PHPStan JSON: ``{"files": {"<path>": {"messages": [{"message": "...", "line": 42}]}}}``."""
    del scan_path
    entries: list[dict] = []
    data = _load_json_output(output, parser_name="phpstan")
    root = require_mapping(data, parser_name="phpstan", context="the output root")
    if "files" not in root:
        raise ToolParserError("phpstan parser expected a files field")
    files = require_mapping(root["files"], parser_name="phpstan", context="files")
    for filepath, fdata in files.items():
        path_text = require_text(
            filepath, parser_name="phpstan", context="each file path"
        )
        record = require_mapping(
            fdata, parser_name="phpstan", context="each file entry"
        )
        for msg in require_list(
            record.get("messages"), parser_name="phpstan", context="file messages"
        ):
            item = require_mapping(
                msg, parser_name="phpstan", context="each message"
            )
            line = require_line(
                item.get("line"), parser_name="phpstan", context="the message line"
            )
            message = require_text(
                item.get("message"), parser_name="phpstan", context="the message text"
            )
            entries.append({"file": path_text, "line": line, "message": message})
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

    potential = len(data)
    entries: list[dict] = []
    for fobj in data:
        record = require_mapping(
            fobj, parser_name="next_lint", context="each file result"
        )
        file_path = require_text(
            record.get("filePath"), parser_name="next_lint", context="the file path"
        )
        messages = require_list(
            record.get("messages"), parser_name="next_lint", context="file messages"
        )
        if not messages:
            continue
        for message_item in messages:
            require_mapping(
                message_item, parser_name="next_lint", context="each message"
            )

        rel = _relativize_to_project_root(file_path, scan_path=scan_path)
        first = messages[0]
        line = _coerce_line(first.get("line", 0)) or 1
        msg = first.get("message") if isinstance(first.get("message"), str) else "Lint issue"
        entries.append(
            {
                "file": rel,
                "line": line if line > 0 else 1,
                "id": "lint",
                "message": f"Next.js ESLint: {msg} ({len(messages)} issue(s) in file)",
                "detail": {
                    "count": len(messages),
                    "messages": [
                        {
                            "line": _coerce_line(m.get("line", 0)) or 0,
                            "column": _coerce_line(m.get("column", 0)) or 0,
                            "ruleId": m.get("ruleId", "") if isinstance(m.get("ruleId", ""), str) else "",
                            "message": m.get("message", "") if isinstance(m.get("message", ""), str) else "",
                            "severity": _coerce_line(m.get("severity", 0)) or 0,
                        }
                        for m in messages
                    ][:50],
                },
            }
        )

    return entries, {"potential": potential}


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
    "ktlint": parse_ktlint,
    "credo": parse_credo,
    "phpstan": parse_phpstan,
    "rubocop": parse_rubocop,
    "cargo": parse_cargo,
    "eslint": parse_eslint,
    "next_lint": parse_next_lint,
    "air": parse_air,
    "jarl": parse_jarl,
    "clj_kondo": parse_clj_kondo,
    "hlint": parse_hlint,
    "shellcheck": parse_shellcheck,
    "psscriptanalyzer": parse_psscriptanalyzer,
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
    "parse_next_lint",
    "parse_phpstan",
    "parse_psscriptanalyzer",
    "parse_rubocop",
    "parse_shellcheck",
]
