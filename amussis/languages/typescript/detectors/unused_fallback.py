"""Fallback scanner helpers for TypeScript unused detection."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_ts_and_tsx_files, read_file_text
from amussis.base.text_utils import strip_c_style_comments

_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_DENO_IMPORT_RE = re.compile(
    r"""(?:from\s+['\"](?:https://(?:deno\.land|esm\.sh)|npm:|jsr:)|^\s*import\s+['\"](?:https://(?:deno\.land|esm\.sh)|npm:|jsr:))"""
)
_DECL_RE = re.compile(
    r"^\s*(export\s+)?(?:const|let|var|function|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"
)

logger = logging.getLogger(__name__)


def _identifier_occurrences(content: str, name: str) -> int:
    pat = re.compile(rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])")
    return len(pat.findall(content))


def _import_clause(line: str) -> str | None:
    if " from " not in line:
        return None
    left = line.split(" from ", 1)[0].strip()
    if not left.startswith("import "):
        return None
    clause = left[len("import ") :].strip()
    if clause.startswith("type "):
        clause = clause[len("type ") :].strip()
    return clause or None


def _star_alias(clause: str) -> str | None:
    star_match = re.search(r"\*\s+as\s+([A-Za-z_$][A-Za-z0-9_$]*)", clause)
    return star_match.group(1) if star_match else None


def _default_binding(clause: str) -> str | None:
    default_part = clause.split(",", 1)[0].strip()
    if not default_part or default_part.startswith(("{", "*")):
        return None
    if not _IDENT_RE.match(default_part):
        return None
    return default_part


def _named_binding_local_name(item: str) -> str | None:
    token = item.strip()
    if not token:
        return None
    if token.startswith("type "):
        token = token[len("type ") :].strip()
    local_name = re.split(r"\s+as\s+", token)[-1].strip()
    return local_name if _IDENT_RE.match(local_name) else None


def _named_bindings(clause: str) -> list[str]:
    names: list[str] = []
    for block in re.findall(r"\{([^}]*)\}", clause):
        for item in block.split(","):
            local_name = _named_binding_local_name(item)
            if local_name is not None:
                names.append(local_name)
    return names


def _dedupe_names(names: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        deduped.append(name)
    return deduped


def _extract_import_names(line: str) -> list[str]:
    """Return local identifier names declared by an import line."""
    clause = _import_clause(line)
    if clause is None:
        return []
    names: list[str] = []
    star = _star_alias(clause)
    if star:
        names.append(star)
    default = _default_binding(clause)
    if default:
        names.append(default)
    names.extend(_named_bindings(clause))
    return _dedupe_names(names)


@dataclass(frozen=True)
class _SourceLine:
    filepath: str
    lineno: int
    line: str


def _unused_entry(source: _SourceLine, name: str, category: str) -> dict:
    return {
        "file": source.filepath,
        "line": source.lineno,
        "col": max(1, source.line.find(name) + 1),
        "name": name,
        "category": category,
    }


def _unused_import_entries(source: _SourceLine, code: str) -> list[dict]:
    entries: list[dict] = []
    for name in _extract_import_names(source.line):
        if name.startswith("_"):
            continue
        if _identifier_occurrences(code, name) > 1:
            continue
        entries.append(_unused_entry(source, name, "imports"))
    return entries


def _import_entries(filepath: str, lines: list[str], code: str) -> list[dict]:
    entries: list[dict] = []
    for lineno, line in enumerate(lines, 1):
        if line.lstrip() != line:
            continue
        if not line.strip().startswith("import "):
            continue
        source = _SourceLine(filepath, lineno, line)
        entries.extend(_unused_import_entries(source, code))
    return entries


def _var_entries(filepath: str, lines: list[str], code: str) -> list[dict]:
    entries: list[dict] = []
    for lineno, line in enumerate(lines, 1):
        if line.lstrip() != line:
            continue
        match = _DECL_RE.match(line)
        if not match:
            continue
        exported, name = match.group(1), match.group(2)
        if exported or name.startswith("_"):
            continue
        if _identifier_occurrences(code, name) > 1:
            continue
        entries.append(
            _unused_entry(_SourceLine(filepath, lineno, line), name, "vars")
        )
    return entries


def detect_unused_fallback(path: Path, category: str) -> tuple[list[dict], int]:
    """Conservative source-based fallback for Deno/edge TS projects."""
    files = find_ts_and_tsx_files(path)
    entries: list[dict] = []

    for filepath in files:
        full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
        raw = read_file_text(str(full))
        if raw is None:
            continue
        code = strip_c_style_comments(raw)
        lines = raw.splitlines()
        if category in {"all", "imports"}:
            entries.extend(_import_entries(filepath, lines, code))
        if category in {"all", "vars"}:
            entries.extend(_var_entries(filepath, lines, code))

    return entries, len(files)


def _contains_deno_markers(path: Path) -> bool:
    """Return True when scan path is inside a Deno project boundary."""
    markers = ("deno.json", "deno.jsonc", "import_map.json")
    current = path.resolve()
    root = get_project_root().resolve()
    for parent in (current, *current.parents):
        for marker in markers:
            if (parent / marker).is_file():
                return True
        if parent == root:
            break
    return False


def _has_deno_import_syntax(ts_files: list[str]) -> bool:
    for filepath in ts_files:
        full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
        content = read_file_text(str(full))
        if content and _DENO_IMPORT_RE.search(content):
            return True
    return False


def should_use_deno_fallback(path: Path, ts_files: list[str]) -> bool:
    normalized = path.resolve().as_posix().lower()
    if normalized.endswith("/supabase/functions") or "/supabase/functions/" in normalized:
        return True
    if _contains_deno_markers(path):
        return True
    return _has_deno_import_syntax(ts_files)


__all__ = [
    "_contains_deno_markers",
    "_extract_import_names",
    "_has_deno_import_syntax",
    "_identifier_occurrences",
    "detect_unused_fallback",
    "should_use_deno_fallback",
]
