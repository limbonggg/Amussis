"""Pure helpers for scripting-language import resolvers."""

from __future__ import annotations

import json
import os


def _load_composer_mappings(composer_path: str) -> tuple[dict[str, str], bool]:
    mappings: dict[str, str] = {}
    try:
        with open(composer_path) as f:
            data = json.load(f)
        for section in ("autoload", "autoload-dev"):
            psr4 = data.get(section, {}).get("psr-4", {})
            for prefix, dirs in psr4.items():
                if isinstance(dirs, str):
                    mappings[prefix] = dirs
                elif isinstance(dirs, list) and dirs:
                    mappings[prefix] = dirs[0]
    except (OSError, ValueError, TypeError, AttributeError):
        return mappings, False
    return mappings, True


def _php_psr4_candidate(
    ns_lookup: str, prefix: str, directory: str, scan_path: str
) -> str | None:
    norm_prefix = prefix.rstrip("\\") + "\\"
    if not (ns_lookup.startswith(norm_prefix) or ns_lookup + "\\" == norm_prefix):
        return None
    remainder = ns_lookup[len(norm_prefix):]
    if not remainder:
        return None
    rel_path = remainder.replace("\\", os.sep) + ".php"
    candidate = os.path.normpath(os.path.join(scan_path, directory, rel_path))
    if not os.path.isfile(candidate):
        return None
    return candidate


def _resolve_php_psr4(
    import_text: str, scan_path: str, psr4: dict[str, str]
) -> str | None:
    ns_lookup = import_text.replace("/", "\\")
    for prefix, directory in sorted(psr4.items(), key=lambda x: -len(x[0])):
        candidate = _php_psr4_candidate(
            ns_lookup, prefix, directory, scan_path
        )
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
