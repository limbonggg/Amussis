"""Pure helpers for scripting-language import resolvers."""

from __future__ import annotations

import json
import os


def _composer_directories(dirs: object) -> list[str] | None:
    if isinstance(dirs, str):
        return [dirs]
    if isinstance(dirs, list):
        return [directory for directory in dirs if isinstance(directory, str)]
    return None


def _load_composer_mappings(
    composer_path: str,
) -> tuple[dict[str, str | list[str]], bool]:
    mappings: dict[str, str | list[str]] = {}
    try:
        with open(composer_path) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return mappings, False
        for section in ("autoload", "autoload-dev"):
            section_data = data.get(section)
            if not isinstance(section_data, dict):
                continue
            psr4 = section_data.get("psr-4")
            if not isinstance(psr4, dict):
                continue
            for prefix, dirs in psr4.items():
                valid = _composer_directories(dirs)
                if not valid:
                    continue
                existing = mappings.get(prefix)
                if existing is None:
                    combined = valid
                elif isinstance(existing, str):
                    combined = [existing, *valid]
                else:
                    combined = [*existing, *valid]
                unique = list(dict.fromkeys(combined))
                mappings[prefix] = unique[0] if len(unique) == 1 else unique
    except (OSError, ValueError, TypeError, AttributeError):
        return mappings, False
    return mappings, True


def _php_psr4_candidate(
    ns_lookup: str, prefix: str, directory: str, scan_path: str
) -> str | None:
    if prefix:
        norm_prefix = prefix.rstrip("\\") + "\\"
        if not (ns_lookup.startswith(norm_prefix) or ns_lookup + "\\" == norm_prefix):
            return None
        remainder = ns_lookup[len(norm_prefix):]
    else:
        remainder = ns_lookup
    if not remainder:
        return None
    rel_path = remainder.replace("\\", os.sep) + ".php"
    candidate = os.path.normpath(os.path.join(scan_path, directory, rel_path))
    if not os.path.isfile(candidate):
        return None
    return candidate


def _resolve_php_psr4(
    import_text: str, scan_path: str, psr4: dict[str, str | list[str]]
) -> str | None:
    ns_lookup = import_text.replace("/", "\\")
    for prefix, dirs in sorted(psr4.items(), key=lambda x: -len(x[0])):
        candidates = [dirs] if isinstance(dirs, str) else dirs
        for directory in candidates:
            candidate = _php_psr4_candidate(ns_lookup, prefix, directory, scan_path)
            if candidate is not None:
                return candidate
    return None


def _php_src_root_candidate(parts: list[str], scan_path: str) -> str | None:
    for prefix_len in range(1, min(3, len(parts))):
        rel_path = os.path.join(*parts[prefix_len:]) + ".php"
        for src_root in ["src", "app", "lib", "."]:
            candidate = os.path.join(scan_path, src_root, rel_path)
            if os.path.isfile(candidate):
                return candidate
    return None


def _jsonc_string_end(text: str, start: int) -> int:
    index = start + 1
    escaped = False
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            return index + 1
        index += 1
    return index


def _jsonc_line_comment_end(text: str, index: int) -> int:
    while index < len(text) and text[index] != "\n":
        index += 1
    return index
