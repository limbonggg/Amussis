"""TOML line-scan and feature-insertion helpers for Cargo manifests.

Extracted from :mod:`amussis.languages.rust.detectors.cargo_policy` so the
detector module stays within its size budget while preserving Cargo.toml
multiline-string and insertion semantics.
"""

import re

_FEATURES_HEADING_RE = re.compile(r"^\s*\[\s*features\s*\]\s*(?:#.*)?$")

_TABLE_HEADING_RE = re.compile(r"^\s*(?:\[\[?[^\]\n]+\]\]?)\s*(?:#.*)?$")


def _advance_multiline_string(
    line: str, position: int, quote: str
) -> tuple[int, str | None]:
    if quote == '"""' and line[position] == "\\":
        return position + 2, quote
    if line.startswith(quote, position) and not line.startswith(
        quote[0], position + 3
    ):
        return position + 3, None
    return position + 1, quote


def _skip_basic_string(line: str, position: int) -> int:
    position += 1
    while position < len(line):
        if line[position] == "\\":
            position += 2
            continue
        if line[position] == '"':
            return position + 1
        position += 1
    return position


def _skip_literal_string(line: str, position: int) -> int:
    closing = line.find("'", position + 1)
    return len(line) if closing == -1 else closing + 1


def _line_multiline_quote(line: str, quote: str | None) -> str | None:
    position = 0
    while position < len(line):
        if quote is not None:
            position, quote = _advance_multiline_string(line, position, quote)
            continue
        char = line[position]
        if char == "#":
            break
        if char == '"':
            if line.startswith('"""', position):
                quote = '"""'
                position += 3
            else:
                position = _skip_basic_string(line, position)
            continue
        if char == "'":
            if line.startswith("'''", position):
                quote = "'''"
                position += 3
            else:
                position = _skip_literal_string(line, position)
            continue
        position += 1
    return quote


def _lines_inside_multiline_strings(lines: list[str]) -> set[int]:
    """Line indexes whose first character lies inside a multiline string.

    Heading-shaped lines inside TOML multiline strings (``\"\"\"``/``'''``)
    quote manifest snippets; they are not table headings. Single-line
    strings and comments never span lines in valid TOML, so only
    multiline state carries across lines. Callers only pass manifests
    that already parsed successfully.
    """
    inside: set[int] = set()
    multiline_quote: str | None = None
    for index, line in enumerate(lines):
        if multiline_quote is not None:
            inside.add(index)
        multiline_quote = _line_multiline_quote(line, multiline_quote)
    return inside


def _features_heading_index(
    lines: list[str], lines_in_multiline_strings: set[int]
) -> int | None:
    for index, line in enumerate(lines):
        if (
            index not in lines_in_multiline_strings
            and _FEATURES_HEADING_RE.match(line)
        ):
            return index
    return None


def _next_table_heading_index(
    lines: list[str],
    feature_section_index: int,
    lines_in_multiline_strings: set[int],
) -> int:
    for index in range(feature_section_index + 1, len(lines)):
        if (
            index not in lines_in_multiline_strings
            and _TABLE_HEADING_RE.match(lines[index])
        ):
            return index
    return len(lines)


def _new_missing_features(
    missing_features: list[str], declared: set[str]
) -> list[str]:
    return [
        feature
        for feature in missing_features
        if feature and feature not in declared
    ]


def _append_features_section(raw: str, missing: list[str]) -> str:
    suffix = "\n" if raw.endswith("\n") else "\n\n"
    block = "[features]\n" + "\n".join(f"{feature} = []" for feature in missing) + "\n"
    return raw + suffix + block


def _insert_feature_declarations(
    raw: str, lines: list[str], insert_at: int, missing: list[str]
) -> str:
    additions = [f"{feature} = []" for feature in missing]
    updated = lines[:insert_at] + additions + lines[insert_at:]
    return "\n".join(updated) + ("\n" if raw.endswith("\n") or updated else "")
