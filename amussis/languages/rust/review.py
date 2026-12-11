"""Rust-specific review heuristics and guidance."""

from __future__ import annotations

import re

from amussis.base.discovery.file_paths import rel_to_project
from amussis.languages.rust.support import (
    USE_STATEMENT_RE,
    iter_pub_use_specs,
    iter_use_specs,
    mask_rust_string_literals_preserve_lines,
    strip_rust_comments,
)

HOLISTIC_REVIEW_DIMENSIONS: list[str] = [
    "cross_module_architecture",
    "error_consistency",
    "abstraction_fitness",
    "test_strategy",
    "api_surface_coherence",
    "design_coherence",
]

REVIEW_GUIDANCE = {
    "patterns": [
        "Prefer explicit crate/module boundaries over broad prelude-style re-exports.",
        "Use domain-specific error types in library code; keep `anyhow` at application boundaries.",
        "Check trait abstractions for real leverage instead of one-implementation indirection.",
        "Watch for `unwrap`, `expect`, `panic!`, `todo!`, and `unimplemented!` in production paths.",
        "Ensure public structs/traits are documented and future-proofed against breaking changes.",
    ],
    "auth": [
        "Audit CLI/server entrypoints for permission checks before mutating external state.",
        "Check secret-bearing environment variables and token handling for accidental logging.",
    ],
    "naming": (
        "Rust public APIs should use idiomatic names: `as_*/to_*/into_*`, clear getter "
        "and iterator naming, and trait impls that match standard-library expectations."
    ),
}

MIGRATION_PATTERN_PAIRS = [
    (
        "thiserror→anyhow boundary drift",
        re.compile(r"\bthiserror::Error\b"),
        re.compile(r"\banyhow::(?:Error|Result|Context)\b"),
    ),
]

MIGRATION_MIXED_EXTENSIONS: set[str] = set()

_PUB_TYPE_RE = re.compile(
    r"(?m)^\s*pub\s+(?:struct|enum|trait|type)\s+([A-Za-z_]\w*)"
)
_PUB_FN_RE = re.compile(
    r"(?m)^\s*pub\s+(?:(?:const|async|unsafe|extern)(?:\s+|$))*fn\s+([A-Za-z_]\w*)\s*\("
)
_PUB_CONST_RE = re.compile(
    r"(?m)^\s*pub\s+(?:const|static)\s+(?!fn\b)([A-Za-z_]\w*)"
)
_PUB_SURFACE_RE = re.compile(r"(?m)^\s*pub\s+(?:mod|use)\b")
_IMPL_RE = re.compile(r"(?m)^\s*impl(?:<[^>]+>)?\s+([A-Za-z_]\w*)\s+for\s+([A-Za-z_]\w*)")

_RUST_FN_RE = re.compile(
    r"(?m)^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?"
    r"(?:(?:const|async|unsafe)[ \t]+)*"
    r"(?:extern[ \t]+\"[^\"]*\"[ \t]+)?"
    r"fn[ \t]+([A-Za-z_]\w*)[ \t]*(?:<[^>{};]*>)?[ \t]*\("
)
_IMPL_BLOCK_RE = re.compile(
    r"(?m)^[ \t]*impl(?:[ \t]*<[^>{};]*>)?[ \t]+"
    r"([A-Za-z_][\w:]*(?:::[A-Za-z_]\w*)*)"
)
_TRAIT_DECL_RE = re.compile(
    r"(?m)^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?(?:unsafe[ \t]+|auto[ \t]+)?trait[ \t]+([A-Za-z_]\w*)"
)
_STRUCT_DECL_RE = re.compile(
    r"(?m)^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)*struct[ \t]+([A-Za-z_]\w*)"
)
_FIELD_RE = re.compile(r"(?:pub(?:\([^)]*\))?[ \t]+)?([A-Za-z_]\w*)[ \t]*:")
_CALL_RE = re.compile(
    r"^(?P<target>self\.\w+\.\w+|self\.\w+|(?:::)?[A-Za-z_]\w*(?:::<[^>{}]*>)?(?:::[A-Za-z_]\w*(?:::<[^>{}]*>)?)*)\s*\(",
    re.DOTALL,
)

# Result/Option construction is how Rust functions terminate, not forwarding:
# counting `Ok(x)` bodies as passthroughs would punish idiomatic style and
# distort the wrapper-rate sub-axis.
_CONSTRUCTOR_TARGETS = frozenset({"Ok", "Err", "Some"})


def _prepared(content: str) -> str:
    """Comment-stripped, string-masked source for structural regex scans."""
    stripped = strip_rust_comments(content, preserve_lines=True)
    return mask_rust_string_literals_preserve_lines(stripped)


def _matching_brace(text: str, open_pos: int) -> int | None:
    depth = 0
    for index in range(open_pos, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def _fn_body(text: str, start: int) -> str | None:
    """Body text (without braces) for the fn whose params end before *start*."""
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and char == ";":
            return None
        elif depth == 0 and char == "{":
            close = _matching_brace(text, index)
            return None if close is None else text[index + 1 : close]
        index += 1
    return None


def _body_statements(body: str) -> list[str]:
    statements: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(body):
        if char in "{([":
            depth += 1
        elif char in "})]":
            depth = max(0, depth - 1)
        elif char == ";" and depth == 0:
            statement = body[start:index].strip()
            if statement:
                statements.append(statement)
            start = index + 1
    tail = body[start:].strip()
    if tail:
        statements.append(tail)
    return statements


def _passthrough_target(statement: str) -> str | None:
    """Call target when *statement* is exactly one call expression."""
    text = statement
    if text.startswith("return "):
        text = text[len("return ") :].lstrip()
    match = _CALL_RE.match(text)
    if match is None:
        return None
    open_pos = match.end() - 1
    depth = 0
    close_pos: int | None = None
    for index in range(open_pos, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                close_pos = index
                break
    if close_pos is None:
        return None
    tail = text[close_pos + 1 :].strip()
    while tail.endswith(".await") or tail.endswith("?"):
        tail = tail[: -len(".await")] if tail.endswith(".await") else tail[:-1]
        tail = tail.rstrip()
    if tail:
        return None
    target = match.group("target")
    if target.startswith("self."):
        return target
    return target.split("::<", 1)[0].rsplit("::", 1)[-1]


def _impl_blocks(text: str):
    """Yield (start, close, first_path, header) for each impl block."""
    for match in _IMPL_BLOCK_RE.finditer(text):
        open_pos = text.find("{", match.end())
        if open_pos == -1:
            continue
        close = _matching_brace(text, open_pos)
        if close is None:
            continue
        yield match.start(), close, match.group(1), text[match.end() : open_pos]


def _split_top_level(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in body:
        if char in "<([{":
            depth += 1
        elif char in ">)]}":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            segment = "".join(current).strip()
            if segment:
                parts.append(segment)
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _struct_fields(text: str) -> dict[str, set[str]]:
    """Map braced-struct type names to their field names."""
    fields_by_type: dict[str, set[str]] = {}
    for match in _STRUCT_DECL_RE.finditer(text):
        boundary = min(
            (pos for pos in (text.find(ch, match.end()) for ch in "{(;") if pos != -1),
            default=-1,
        )
        if boundary == -1 or text[boundary] != "{":
            continue
        close = _matching_brace(text, boundary)
        if close is None:
            continue
        names: set[str] = set()
        for segment in _split_top_level(text[boundary + 1 : close]):
            candidate = segment.rsplit("]", 1)[-1].strip()
            field_match = _FIELD_RE.match(candidate)
            if field_match and field_match.group(1) != "where":
                names.add(field_match.group(1))
        if names:
            fields_by_type.setdefault(match.group(1), set()).update(names)
    return fields_by_type


def module_patterns(content: str) -> list[str]:
    """Return Rust-specific review markers for a file."""
    stripped = content
    out: list[str] = []
    if USE_STATEMENT_RE.search(stripped):
        out.append("use_declarations")
    if re.search(r"(?m)^\s*pub(?:\([^)]*\))?\s+trait\s+", stripped):
        out.append("public_traits")
    if re.search(r"(?m)^\s*impl(?:<[^>]+>)?\s+(?:From|TryFrom|Into|Iterator)\b", stripped):
        out.append("std_trait_impls")
    if re.search(r"\b(?:unwrap|expect|panic!|todo!|unimplemented!)", stripped):
        out.append("panic_paths")
    return out


def api_surface(file_contents: dict[str, str]) -> dict[str, list[str]]:
    """Summarize public Rust API shape across scanned files."""
    public_types: set[str] = set()
    public_functions: set[str] = set()
    trait_impls: set[str] = set()
    definition_files: set[str] = set()

    for filepath, content in file_contents.items():
        defines_public = False
        for match in _PUB_TYPE_RE.finditer(content):
            public_types.add(match.group(1))
            defines_public = True
        for match in _PUB_FN_RE.finditer(content):
            public_functions.add(match.group(1))
            defines_public = True
        for match in _IMPL_RE.finditer(content):
            trait_impls.add(f"{match.group(2)}::{match.group(1)}")
            defines_public = True
        if _PUB_SURFACE_RE.search(content):
            # pub mod / pub use re-export facades define the public surface
            # without producing type or function names of their own.
            defines_public = True
        if defines_public:
            definition_files.add(rel_to_project(filepath))

    return {
        "public_types": sorted(public_types),
        "public_functions": sorted(public_functions),
        "trait_impls": sorted(trait_impls),
        "definition_files": sorted(definition_files),
    }


def review_abstraction_signals(file_contents: dict[str, str]) -> dict:
    """Collector-shaped abstraction signals for the AST-gated collector parts.

    The generic abstractions collector fills pass-through wrappers,
    delegation-heavy classes, and facade modules from the Python AST, which
    never parses here. This hook supplies the same entry shapes from a
    masked-text scan: thin forwarding fns, inherent-impl delegation to one
    inner field, ``pub use`` facade files, trait declarations/implementations
    (feeding one-impl-interface honesty), and struct field-shape clusters
    (same field-name set under different type names). Entry shapes mirror
    ``_abstractions_context`` exactly so the collector can merge them before
    deriving counts and sub-axes.
    """
    wrappers_by_file: list[dict] = []
    delegation_classes: list[dict] = []
    facade_modules: list[dict] = []
    trait_declarations: list[dict] = []
    trait_implementations: list[dict] = []
    shape_map: dict[tuple[str, ...], dict[str, set[str]]] = {}
    total_signatures = 0
    global_fields: dict[str, set[str]] = {}
    global_methods: dict[str, list[tuple[str, str | None, str]]] = {}
    file_method_counts: dict[str, dict[str, int]] = {}
    block_line_by_type_file: dict[tuple[str, str], int] = {}

    for filepath in sorted(file_contents):
        content = file_contents[filepath]
        rpath = rel_to_project(filepath)
        text = _prepared(content)
        total_signatures += sum(1 for _ in _RUST_FN_RE.finditer(text))

        for match in _TRAIT_DECL_RE.finditer(text):
            trait_declarations.append({"name": match.group(1), "file": rpath})

        fields_by_type = _struct_fields(text)
        for type_name, field_names in fields_by_type.items():
            shape = shape_map.setdefault(
                tuple(sorted(field_names)), {"types": set(), "files": set()}
            )
            shape["types"].add(type_name)
            shape["files"].add(rpath)
        for type_name, field_names in fields_by_type.items():
            global_fields.setdefault(type_name, set()).update(field_names)

        inherent_blocks: list[tuple[str, int, int]] = []
        block_start_by_type: dict[str, int] = {}
        for start, close, first_path, header in _impl_blocks(text):
            if re.search(r"\bfor\b", header):
                trait_implementations.append(
                    {"name": first_path.rsplit("::", 1)[-1], "file": rpath}
                )
                continue
            type_name = first_path.rsplit("::", 1)[-1]
            inherent_blocks.append((type_name, start, close))
            block_start_by_type.setdefault(type_name, start)

        wrappers: list[str] = []
        methods_by_type: dict[str, list[tuple[str, str | None]]] = {}
        for match in _RUST_FN_RE.finditer(text):
            owner = next(
                (
                    type_name
                    for type_name, start, close in inherent_blocks
                    if start <= match.start() <= close
                ),
                None,
            )
            body = _fn_body(text, match.end())
            target: str | None = None
            if body is not None:
                statements = _body_statements(body)
                if len(statements) == 1:
                    target = _passthrough_target(statements[0])
            if (
                target is not None
                and target != match.group(1)
                and target not in _CONSTRUCTOR_TARGETS
            ):
                wrappers.append(f"{match.group(1)}->{target}")
            if owner is not None:
                methods_by_type.setdefault(owner, []).append((match.group(1), target))

        if wrappers:
            wrappers_by_file.append(
                {"file": rpath, "count": len(wrappers), "samples": wrappers[:5]}
            )

        for type_name, methods in methods_by_type.items():
            global_methods.setdefault(type_name, []).extend(
                (method_name, target, rpath) for method_name, target in methods
            )
            counts = file_method_counts.setdefault(type_name, {})
            counts[rpath] = counts.get(rpath, 0) + len(methods)
            block_line_by_type_file.setdefault(
                (type_name, rpath),
                text.count("\n", 0, block_start_by_type[type_name]) + 1,
            )

        defined_names = (
            {m.group(1) for m in _PUB_TYPE_RE.finditer(text)}
            | {m.group(1) for m in _PUB_FN_RE.finditer(text)}
            | {m.group(1) for m in _PUB_CONST_RE.finditer(text)}
        )
        public_defined = {n for n in defined_names if not n.startswith("_")}
        re_exported_names: set[str] = set()
        for spec in iter_pub_use_specs(content):
            leaf = spec.rsplit("::", 1)[-1]
            if leaf.isidentifier():
                re_exported_names.add(leaf)
        re_exported = re_exported_names - public_defined
        total_public = len(public_defined | re_exported_names)
        if total_public >= 3 and len(public_defined) <= 3:
            ratio = len(re_exported) / total_public
            if ratio >= 0.7:
                facade_modules.append(
                    {
                        "file": rpath,
                        "re_export_ratio": round(ratio, 2),
                        "defined_symbols": len(public_defined),
                        "re_exported_symbols": len(re_exported),
                        "samples": sorted(re_exported)[:5],
                        "loc": len(content.splitlines()),
                    }
                )

    # Delegation aggregates methods by type across files against the global
    # field set: a struct defined in one file gates self.<field> forwards in
    # another (self.<own-method> calls are not field delegation), and split
    # inherent impls share one method_count. Entries attribute to the file
    # holding the most methods of the type (name tiebreak).
    for type_name in sorted(global_methods):
        methods = global_methods[type_name]
        if len(methods) <= 3:
            continue
        known_fields = global_fields.get(type_name)
        delegating: dict[str, list[str]] = {}
        for method_name, target, _rpath in methods:
            if target is None or not target.startswith("self."):
                continue
            field = target[len("self.") :].split(".")[0]
            if known_fields is not None and field not in known_fields:
                continue
            delegating.setdefault(field, []).append(method_name)
        if not delegating:
            continue
        top_field = max(sorted(delegating), key=lambda f: len(delegating[f]))
        ratio = len(delegating[top_field]) / len(methods)
        if ratio > 0.5:
            dominant_file = sorted(
                file_method_counts[type_name].items(),
                key=lambda item: (-item[1], item[0]),
            )[0][0]
            delegation_classes.append(
                {
                    "file": dominant_file,
                    "class_name": type_name,
                    "line": block_line_by_type_file[(type_name, dominant_file)],
                    "delegation_ratio": round(ratio, 2),
                    "method_count": len(methods),
                    "delegate_count": len(delegating[top_field]),
                    "delegate_target": top_field,
                    "sample_methods": delegating[top_field][:5],
                }
            )

    type_shapes = [
        {
            "fields": list(fields),
            "types": sorted(shape["types"]),
            "files": sorted(shape["files"]),
            "type_count": len(shape["types"]),
        }
        for fields, shape in shape_map.items()
        if len(shape["types"]) >= 2
    ]
    type_shapes.sort(key=lambda item: (-item["type_count"], item["fields"]))
    wrappers_by_file.sort(key=lambda item: (-item["count"], item["file"]))
    delegation_classes.sort(key=lambda item: (-item["delegation_ratio"], item["file"]))
    facade_modules.sort(key=lambda item: (-item["re_export_ratio"], item["file"]))
    trait_declarations = [
        {"name": name, "file": file}
        for name, file in dict.fromkeys(
            (item["name"], item["file"]) for item in trait_declarations
        )
    ]
    trait_implementations = [
        {"name": name, "file": file}
        for name, file in dict.fromkeys(
            (item["name"], item["file"]) for item in trait_implementations
        )
    ]
    return {
        "wrappers_by_file": wrappers_by_file,
        "delegation_classes": delegation_classes,
        "facade_modules": facade_modules,
        "trait_declarations": trait_declarations,
        "trait_implementations": trait_implementations,
        "type_shapes": type_shapes,
        "function_signatures": total_signatures,
    }


_LOCAL_USE_PREFIXES = ("crate::", "self::", "super::")


def review_sibling_imports(file_contents: dict[str, str]) -> dict[str, list[str]]:
    """Crate-local imported names per file for sibling-behavior context.

    The generic extractor only understands Python ``import`` lines, which
    never match Rust. This hook returns the leaf names of ``crate::`` /
    ``super::`` / ``self::`` use specs (brace-expanded), keyed by the same
    paths the collector iterates, so directories of Rust siblings share
    patterns and outliers exactly like Python ones.
    """
    imports: dict[str, list[str]] = {}
    for filepath in sorted(file_contents):
        names: set[str] = set()
        for spec in iter_use_specs(file_contents[filepath]):
            if not spec.startswith(_LOCAL_USE_PREFIXES):
                continue
            leaf = spec.rsplit("::", 1)[-1]
            if leaf.isidentifier():
                names.add(leaf)
        if names:
            imports[filepath] = sorted(names)
    return imports



__all__ = [
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_MIXED_EXTENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "REVIEW_GUIDANCE",
    "api_surface",
    "module_patterns",
    "review_abstraction_signals",
    "review_sibling_imports",
]
