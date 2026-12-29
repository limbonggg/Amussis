"""Import-statement rewriting helpers for TypeScript fixers."""

from __future__ import annotations

import re
from dataclasses import dataclass


def _normalize_binding_name(token: str) -> str:
    normalized = token.strip().rstrip(",")
    if normalized.startswith("type "):
        normalized = normalized[len("type "):].strip()
    return normalized


def _binding_symbol_names(binding: str) -> set[str]:
    binding = binding.strip().rstrip(",")
    if not binding:
        return set()
    parts = re.split(r"\s+as\s+", binding, maxsplit=1)
    names = {_normalize_binding_name(parts[0])}
    if len(parts) == 2:
        names.add(_normalize_binding_name(parts[1]))
    return {name for name in names if name and name != "*"}


_FROM_CLAUSE_RE = re.compile(
    r"""from\s+(?P<module>['"][^'"]+['"])(?P<attrs>\s+(?:assert|with)\s*\{.*?\})?\s*;?(?P<trailing>\s*(?://.*|/\*.*?\*/\s*)?)$""",
    re.DOTALL,
)


def _parse_import_from_clause(stmt: str) -> tuple[str, str] | None:
    from_match = _FROM_CLAUSE_RE.search(stmt)
    if not from_match:
        return None
    module_part = from_match.group("module")
    attrs = from_match.group("attrs") or ""
    trailing = (from_match.group("trailing") or "").strip()
    from_clause = f"from {module_part}{attrs};"
    if trailing:
        from_clause += f" {trailing}"
    before_from = stmt[:from_match.start()].strip()
    return from_clause, before_from


def _parse_import_prefix(before_from: str) -> tuple[str, str] | None:
    if before_from.startswith("import type"):
        return "type ", before_from[len("import type"):].strip()
    if before_from.startswith("import"):
        return "", before_from[len("import"):].strip()
    return None


def _parse_named_bindings(
    before_from: str, brace_match: re.Match[str]
) -> tuple[str | None, str | None, list[str]]:
    named_str = brace_match.group(1)
    named_imports = [name.strip() for name in named_str.split(",") if name.strip()]
    before_brace = before_from[:brace_match.start()].strip().rstrip(",").strip()
    return (before_brace or None), None, named_imports


def _parse_bare_bindings(
    bare_import: str,
) -> tuple[str | None, str | None, list[str]]:
    if "," in bare_import:
        first, second = [part.strip() for part in bare_import.split(",", 1)]
        return (first or None), (second or None), []
    if bare_import.startswith("* as "):
        return None, bare_import, []
    return (bare_import or None), None, []


def _parse_import_bindings(
    before_from: str,
) -> tuple[str | None, str | None, list[str]]:
    brace_match = re.search(r"\{([^}]*)\}", before_from, re.DOTALL)
    if brace_match:
        return _parse_named_bindings(before_from, brace_match)
    bare_import = before_from.strip().rstrip(",").strip()
    return _parse_bare_bindings(bare_import)


def _remove_binding(
    binding: str | None,
    symbols_to_remove: set[str],
    removed_symbols: set[str],
) -> bool:
    matched = _binding_symbol_names(binding or "") & symbols_to_remove
    if not matched:
        return False
    removed_symbols.update(matched)
    return True


def _partition_named_imports(
    named_imports: list[str],
    symbols_to_remove: set[str],
    removed_symbols: set[str],
) -> list[str]:
    remaining: list[str] = []
    for named in named_imports:
        if _remove_binding(named, symbols_to_remove, removed_symbols):
            continue
        remaining.append(named)
    return remaining


def _kept_binding(removed: bool, binding: str | None) -> str | None:
    if removed:
        return None
    return binding


def _format_named_part(named_imports: list[str]) -> str:
    if len(named_imports) <= 3:
        return "{ " + ", ".join(named_imports) + " }"
    inner = ",\n  ".join(named_imports)
    return "{\n  " + inner + "\n}"


def _format_import_parts(
    default_import: str | None,
    namespace_import: str | None,
    named_imports: list[str],
) -> list[str]:
    parts: list[str] = []
    if default_import:
        parts.append(default_import)
    if namespace_import:
        parts.append(namespace_import)
    if named_imports:
        parts.append(_format_named_part(named_imports))
    return parts


def _leading_indent(text: str) -> str:
    indent = ""
    for ch in text:
        if ch not in " \t":
            break
        indent += ch
    return indent


@dataclass(frozen=True)
class _ImportClause:
    type_prefix: str
    from_clause: str
    default_import: str | None
    namespace_import: str | None
    named_imports: list[str]


def _rebuild_import_line(import_stmt: str, clause: _ImportClause) -> str | None:
    if not any(
        (
            clause.default_import,
            clause.namespace_import,
            clause.named_imports,
        )
    ):
        return None
    parts = _format_import_parts(
        clause.default_import,
        clause.namespace_import,
        clause.named_imports,
    )
    indent = _leading_indent(import_stmt)
    return f"{indent}import {clause.type_prefix}{', '.join(parts)} {clause.from_clause}\n"


def remove_symbols_from_import_stmt(
    import_stmt: str,
    symbols_to_remove: set[str],
) -> tuple[str | None, set[str]]:
    """Remove specific symbols from an import statement."""
    stmt = import_stmt.strip()
    parsed_from = _parse_import_from_clause(stmt)
    if parsed_from is None:
        return import_stmt, set()
    from_clause, before_from = parsed_from
    parsed_prefix = _parse_import_prefix(before_from)
    if parsed_prefix is None:
        return import_stmt, set()
    type_prefix, spec = parsed_prefix
    default_import, namespace_import, named_imports = _parse_import_bindings(spec)
    removed_symbols: set[str] = set()
    remove_default = _remove_binding(
        default_import, symbols_to_remove, removed_symbols
    )
    remove_namespace = _remove_binding(
        namespace_import, symbols_to_remove, removed_symbols
    )
    remaining_named = _partition_named_imports(
        named_imports, symbols_to_remove, removed_symbols
    )
    if not removed_symbols:
        return import_stmt, set()
    rebuilt = _rebuild_import_line(
        import_stmt,
        _ImportClause(
            type_prefix=type_prefix,
            from_clause=from_clause,
            default_import=_kept_binding(remove_default, default_import),
            namespace_import=_kept_binding(remove_namespace, namespace_import),
            named_imports=remaining_named,
        ),
    )
    if rebuilt is None:
        return None, removed_symbols
    return rebuilt, removed_symbols


def process_unused_import_lines(
    lines: list[str],
    unused_symbols: set[str],
    unused_by_line: dict[int, list[str]],
) -> tuple[list[str], set[str]]:
    """Process TS lines and remove/import-trim unused import statements."""
    result: list[str] = []
    removed_symbols: set[str] = set()
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip().startswith("import "):
            result.append(line)
            index += 1
            continue

        next_idx, replacement = _process_import_statement(
            lines=lines,
            start=index,
            unused_symbols=unused_symbols,
            unused_by_line=unused_by_line,
            prior_output=result,
        )
        if replacement.removed_symbols:
            removed_symbols.update(replacement.removed_symbols)
        if replacement:
            result.extend(replacement.lines)
        index = next_idx
    return result, removed_symbols


class _ImportReplacement:
    """Container for optional import replacement lines and removed symbols."""

    def __init__(self, lines: list[str], removed_symbols: set[str] | None = None):
        self.lines = lines
        self.removed_symbols = removed_symbols or set()

    def __bool__(self):
        return bool(self.lines)


def _process_import_statement(
    *,
    lines: list[str],
    start: int,
    unused_symbols: set[str],
    unused_by_line: dict[int, list[str]],
    prior_output: list[str],
) -> tuple[int, _ImportReplacement]:
    import_lines, import_end = _collect_import_statement(lines, start)
    line_start = start + 1
    line_range = range(line_start, line_start + len(import_lines))
    if _should_remove_entire_import(unused_symbols, unused_by_line, line_range):
        return _advance_after_removed_import(lines, import_end, prior_output), _ImportReplacement(
            [],
            {"(entire import)"},
        )

    symbols_on_import = _symbols_for_line_range(unused_by_line, line_range)
    if not symbols_on_import:
        return import_end + 1, _ImportReplacement(import_lines)

    cleaned, removed = remove_symbols_from_import_stmt("".join(import_lines), symbols_on_import)
    if cleaned is None:
        return _advance_after_removed_import(lines, import_end, prior_output), _ImportReplacement(
            [],
            removed,
        )
    if not removed:
        return import_end + 1, _ImportReplacement(import_lines)
    return import_end + 1, _ImportReplacement([cleaned], removed)


def _collect_import_statement(lines: list[str], start: int) -> tuple[list[str], int]:
    import_lines = [lines[start]]
    idx = start
    while not _is_import_complete("".join(import_lines)):
        idx += 1
        if idx >= len(lines):
            break
        import_lines.append(lines[idx])
    return import_lines, idx


def _should_remove_entire_import(
    unused_symbols: set[str],
    unused_by_line: dict[int, list[str]],
    line_range: range,
) -> bool:
    if "(entire import)" not in unused_symbols:
        return False
    return any("(entire import)" in unused_by_line.get(line_no, []) for line_no in line_range)


def _symbols_for_line_range(unused_by_line: dict[int, list[str]], line_range: range) -> set[str]:
    symbols: set[str] = set()
    for line_no in line_range:
        for symbol in unused_by_line.get(line_no, []):
            if symbol != "(entire import)":
                symbols.add(symbol)
    return symbols


def _advance_after_removed_import(lines: list[str], import_end: int, prior_output: list[str]) -> int:
    next_idx = import_end + 1
    if next_idx < len(lines) and lines[next_idx].strip() == "" and prior_output and prior_output[-1].strip() == "":
        next_idx += 1
    return next_idx


def _quoted_module_complete(trailing: str, quote: str) -> bool:
    return trailing.startswith(quote) and trailing.count(quote) >= 2


def _is_import_complete(text: str) -> bool:
    stripped = text.strip()
    if stripped.endswith(";"):
        return True
    if "from " not in stripped:
        return False
    trailing = stripped.split("from ", 1)[-1].strip()
    return _quoted_module_complete(trailing, "'") or _quoted_module_complete(
        trailing, '"'
    )


__all__ = [
    "_collect_import_statement",
    "process_unused_import_lines",
    "remove_symbols_from_import_stmt",
]
