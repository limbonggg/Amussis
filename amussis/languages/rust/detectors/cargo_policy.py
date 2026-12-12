"""Rust manifest and doctest policy detectors."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable
from pathlib import Path

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.languages.rust._source_cache import (
    masked_views_of,
    read_rust_stripped_lines,
    read_rust_text,
)
from amussis.languages.rust.support import (
    find_manifest_dir,
    find_rust_files,
    find_workspace_root,
    mask_rust_string_literals_preserve_lines,
    read_text_or_none,
    strip_rust_comments,
)

from ._shared import (
    _entry,
    _group_files_by_manifest,
    _line_number,
)


def detect_feature_hygiene(path: Path) -> tuple[list[dict], int]:
    """Flag referenced cfg features that are missing from Cargo.toml."""
    entries: list[dict] = []
    by_manifest = _group_files_by_manifest(path)
    for manifest_dir, files in by_manifest.items():
        manifest_path = manifest_dir / "Cargo.toml"
        if manifest_ownership_skip_reason(manifest_path) is not None:
            continue
        declared = _declared_features(manifest_path)
        if declared is None:
            continue
        seen: set[str] = set()
        for filepath in files:
            absolute = Path(resolve_path(filepath))
            content = read_rust_stripped_lines(absolute)
            if content is None:
                continue
            stripped = content
            # A real `#[cfg(feature = "x")]` carries its feature name inside
            # the string literal, so masking strings would blank real refs.
            # Instead, locate refs on stripped text and drop only matches
            # whose `feature =` head lies inside a string/char literal (the
            # raw-string-constant FP shape). Masked spans map 1:1.
            masked = masked_views_of(stripped)[1]
            for match in _FEATURE_REF_RE.finditer(stripped):
                if _inside_masked_span(masked, match.start()):
                    continue
                feature = match.group(1).strip()
                if not feature or feature in declared or feature in seen:
                    continue
                seen.add(feature)
                entries.append(
                    _entry(
                        manifest_path,
                        line=1,
                        name=feature,
                        summary=(
                            f"Feature `{feature}` is referenced in Rust cfgs but not declared in Cargo.toml"
                        ),
                        tier=2,
                        confidence="high",
                        detail=dict(
                            feature=feature,
                            manifest=rel(manifest_path),
                            source_file=rel(absolute),
                            source_line=_line_number(stripped, match.start()),
                        ),
                    )
                )
    return entries, len(find_rust_files(path))


def detect_doctest_hygiene(path: Path) -> tuple[list[dict], int]:
    """Flag library crates whose README examples are not wired into doctests."""
    entries: list[dict] = []
    by_manifest = _group_files_by_manifest(path)
    for manifest_dir in by_manifest:
        lib_rs = manifest_dir / "src" / "lib.rs"
        readme = manifest_dir / "README.md"
        if not lib_rs.is_file() or not readme.is_file():
            continue
        readme_text = read_text_or_none(readme)
        lib_text = read_text_or_none(lib_rs)
        if readme_text is None or lib_text is None:
            continue
        if not _README_RUST_FENCE_RE.search(readme_text):
            continue
        if _has_readme_doctest_harness(lib_text):
            continue
        if _has_inline_rust_doc_examples(lib_text):
            continue
        entries.append(
            _entry(
                lib_rs,
                line=1,
                name="readme_doctests",
                summary="README Rust examples are not included in crate doctests",
                tier=2,
                confidence="high",
                detail=dict(
                    manifest=rel(manifest_dir / "Cargo.toml"),
                    readme=rel(readme),
                ),
            )
        )
    return entries, len(find_rust_files(path))


def iter_missing_features(path: Path) -> dict[str, list[str]]:
    """Return manifest-relative missing feature declarations grouped by manifest."""
    entries, _ = detect_feature_hygiene(path)
    grouped: dict[str, set[str]] = {}
    for entry in entries:
        manifest = entry["detail"]["manifest"]
        grouped.setdefault(manifest, set()).add(entry["detail"]["feature"])
    return {manifest: sorted(features) for manifest, features in grouped.items()}


def missing_readme_doctest_harnesses(path: Path) -> list[str]:
    """Return library crate roots that need a README doctest harness."""
    entries, _ = detect_doctest_hygiene(path)
    return [entry["file"] for entry in entries]


def manifest_ownership_skip_reason(
    manifest_path: str | Path, source_file: str | Path | None = None
) -> str | None:
    """Return why ``manifest_path`` must not be mutated for ``source_file``.

    A manifest owns a source file only when it exists, parses as TOML,
    declares a ``[package]`` (so it is not a virtual workspace root), and
    is the nearest manifest to the source file. Returns ``None`` when no
    refusal applies. Manifests are never mutated when this returns a
    reason, even if the manifest has no ``[features]`` table yet.
    """
    absolute = Path(resolve_path(str(manifest_path)))
    if not absolute.is_file():
        return "manifest_missing"
    data = _parse_manifest(absolute)
    if data is None:
        return "manifest_unparseable"
    if not isinstance(data.get("package"), dict):
        return "manifest_not_package"
    if source_file is None:
        return None
    manifest_dir = absolute.parent.resolve()
    try:
        Path(resolve_path(str(source_file))).resolve().relative_to(manifest_dir)
    except ValueError:
        return "manifest_not_owner"
    owner_dir = find_manifest_dir(source_file)
    if owner_dir is None or owner_dir.resolve() != manifest_dir:
        return "manifest_not_owner"
    return None


def add_missing_features_to_manifest(
    manifest_path: str, missing_features: list[str]
) -> str | None:
    """Insert missing feature declarations into a Cargo.toml manifest.

    Returns ``None`` without mutating anything when the manifest is
    missing, unparseable, or does not own a package (see
    :func:`manifest_ownership_skip_reason`), or when its ``[features]``
    table cannot be located textually despite being present in the
    parsed TOML. Already-declared features are filtered out via the
    parsed TOML, so re-applying a stale feature list is a no-op.

    The parsed TOML is authoritative for whether a ``[features]`` table
    exists: heading-shaped lines inside multiline strings are quoted
    snippets, never table headings, in either direction.
    """
    absolute = Path(resolve_path(manifest_path))
    if manifest_ownership_skip_reason(absolute) is not None:
        return None
    raw = read_text_or_none(absolute)
    data = _parse_manifest(absolute)
    if raw is None or data is None:
        return None
    declared = _declared_features_from_data(data)
    missing = [
        feature
        for feature in missing_features
        if feature and feature not in declared
    ]
    if not missing:
        return raw

    lines = raw.splitlines()
    lines_in_multiline_strings = _lines_inside_multiline_strings(lines)
    # The parse decides whether a [features] table exists; the textual
    # scan only locates it. A heading-shaped line inside a multiline
    # string is a quoted snippet and must never count in either direction.
    parsed_has_features = isinstance(data.get("features"), dict)
    feature_section_index = None
    if parsed_has_features:
        for index, line in enumerate(lines):
            if index not in lines_in_multiline_strings and _FEATURES_HEADING_RE.match(
                line
            ):
                feature_section_index = index
                break

    additions = [f"{feature} = []" for feature in missing]
    if feature_section_index is None:
        if parsed_has_features:
            return None
        suffix = "\n" if raw.endswith("\n") else "\n\n"
        block = "[features]\n" + "\n".join(additions) + "\n"
        return raw + suffix + block

    insert_at = len(lines)
    for index in range(feature_section_index + 1, len(lines)):
        if index not in lines_in_multiline_strings and _TABLE_HEADING_RE.match(
            lines[index]
        ):
            insert_at = index
            break
    updated = lines[:insert_at] + additions + lines[insert_at:]
    return "\n".join(updated) + ("\n" if raw.endswith("\n") or updated else "")


def ensure_readme_doctest_harness(lib_path: str) -> str:
    """Append the standard README doctest harness to `src/lib.rs` if needed."""
    absolute = Path(resolve_path(lib_path))
    content = absolute.read_text(errors="replace")
    if _has_readme_doctest_harness(content):
        return content
    snippet = (
        "\n\n#[cfg(doctest)]\n"
        "#[doc = include_str!(\"../README.md\")]\n"
        "mod readme_doctests {}\n"
    )
    return content.rstrip() + snippet




_FEATURES_HEADING_RE = re.compile(r"^\s*\[\s*features\s*\]\s*(?:#.*)?$")

_TABLE_HEADING_RE = re.compile(r"^\s*(?:\[\[?[^\]\n]+\]\]?)\s*(?:#.*)?$")

_FEATURE_REF_RE = re.compile(r'feature\s*=\s*"([^"\n]+)"')


def _inside_masked_span(masked: str, offset: int) -> bool:
    """True when ``offset`` falls inside a blanked (masked) span.

    Masking blanks literal interiors with spaces, so a match starting in
    whitespace that was code is False; a match whose head text was blanked
    (inside a string) is True. The opening quote itself is also blanked,
    hence testing the first non-space char at/after offset is not safe —
    instead check whether the masked char at offset is a space where the
    original head char was not. Callers compare against stripped text.
    """
    if offset >= len(masked):
        return False
    return masked[offset] == " "


_README_RUST_FENCE_RE = re.compile(
    r"(?ms)^```(?:rust|no_run|ignore|compile_fail|should_panic)\b.*?^```"
)


_RUST_DOC_FENCE_ALLOWED_TAGS = {"", "rust", "no_run", "ignore", "compile_fail", "should_panic"}


def _parse_manifest(manifest_path: Path) -> dict | None:
    """Parse a Cargo manifest, returning ``None`` when it cannot be read."""
    text = read_text_or_none(manifest_path)
    if text is None:
        return None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _declared_features(manifest_path: Path) -> set[str] | None:
    """Declared feature names, or ``None`` when the manifest cannot be parsed."""
    data = _parse_manifest(manifest_path)
    if data is None:
        return None
    workspace_root = find_workspace_root(manifest_path.parent)
    return _declared_features_from_data(data, workspace_root)


def undeclared_features(manifest_path: str | Path, features: Iterable[str]) -> set[str] | None:
    """Subset of ``features`` not already declared in the manifest.

    Returns ``None`` when the manifest cannot be parsed.
    """
    declared = _declared_features(Path(resolve_path(str(manifest_path))))
    if declared is None:
        return None
    return {feature for feature in features if feature and feature not in declared}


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
        position = 0
        while position < len(line):
            if multiline_quote is not None:
                if multiline_quote == '"""' and line[position] == "\\":
                    position += 2
                    continue
                if line.startswith(multiline_quote, position) and not line.startswith(
                    multiline_quote[0], position + 3
                ):
                    multiline_quote = None
                    position += 3
                    continue
                position += 1
                continue
            char = line[position]
            if char == "#":
                break
            if char == '"':
                if line.startswith('"""', position):
                    multiline_quote = '"""'
                    position += 3
                else:
                    position += 1
                    while position < len(line):
                        if line[position] == "\\":
                            position += 2
                            continue
                        if line[position] == '"':
                            position += 1
                            break
                        position += 1
                continue
            if char == "'":
                if line.startswith("'''", position):
                    multiline_quote = "'''"
                    position += 3
                else:
                    closing = line.find("'", position + 1)
                    position = len(line) if closing == -1 else closing + 1
                continue
            position += 1
    return inside


def _declared_features_from_data(
    data: dict, workspace_root: Path | None = None
) -> set[str]:
    declared: set[str] = set()
    features = data.get("features")
    if isinstance(features, dict):
        declared.update(str(name) for name in features)
    for section_name in ("dependencies", "dev-dependencies", "build-dependencies"):
        declared.update(_optional_dependency_features(data, section_name))
    target = data.get("target")
    if isinstance(target, dict):
        for section in target.values():
            if not isinstance(section, dict):
                continue
            for dependency_group in (
                "dependencies",
                "dev-dependencies",
                "build-dependencies",
            ):
                declared.update(_optional_dependency_features(section, dependency_group))
    # Workspace inheritance: a member opting into a workspace dependency
    # (`foo = { workspace = true }`) whose workspace declaration is optional
    # is credited with feature `foo`. The historical dotted-key lookup
    # (`data.get("workspace.dependencies")`) was dead — always None against
    # the nested dict — and resolved members are re-checked at their own
    # manifest, so only workspace-true opt-ins credit here.
    workspace_deps = _workspace_dependency_section(data, workspace_root)
    # Only workspace=true opt-ins credit (below). Crediting every optional
    # workspace dep here would suppress real findings for deps this member
    # never inherits.
    for section_name in ("dependencies", "dev-dependencies", "build-dependencies"):
        section = data.get(section_name)
        if not isinstance(section, dict):
            continue
        for dep_name, dep_value in section.items():
            if not (isinstance(dep_value, dict) and dep_value.get("workspace") is True):
                continue
            ws_dep = workspace_deps.get(dep_name)
            if isinstance(ws_dep, dict) and ws_dep.get("optional") is True:
                declared.add(str(dep_name))
    return declared


def _workspace_dependency_section(data: dict, workspace_root: Path | None) -> dict:
    """Workspace `[workspace.dependencies]` for a member manifest dict.

    Reads from the manifest dict itself when it carries a workspace table
    (virtual root), else from the workspace root manifest when known.
    """
    workspace = data.get("workspace")
    if isinstance(workspace, dict):
        deps = workspace.get("dependencies")
        if isinstance(deps, dict):
            return deps
    if workspace_root is not None:
        root_data = _parse_manifest(workspace_root / "Cargo.toml")
        if root_data is not None:
            root_ws = root_data.get("workspace")
            if isinstance(root_ws, dict):
                deps = root_ws.get("dependencies")
                if isinstance(deps, dict):
                    return deps
    return {}


def _has_readme_doctest_harness(content: str) -> bool:
    return 'include_str!("../README.md")' in content or "cfg(doctest)" in content


def _has_inline_rust_doc_examples(content: str) -> bool:
    in_fence = False
    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not (stripped.startswith("///") or stripped.startswith("//!")):
            continue
        payload = stripped[3:].strip()
        if not payload.startswith("```"):
            continue
        if in_fence:
            in_fence = False
            continue
        tag = payload[3:].strip()
        if _is_rust_doc_fence_tag(tag):
            return True
        in_fence = True
    return False


def _optional_dependency_features(data: dict, section_name: str) -> set[str]:
    section = data.get(section_name)
    if not isinstance(section, dict):
        return set()
    features: set[str] = set()
    for dep_name, dep_value in section.items():
        if isinstance(dep_value, dict) and dep_value.get("optional") is True:
            features.add(str(dep_name))
    return features


def _is_rust_doc_fence_tag(tag: str) -> bool:
    normalized = tag.strip()
    if not normalized:
        return True
    head = re.split(r"[\s,]", normalized, maxsplit=1)[0]
    return head in _RUST_DOC_FENCE_ALLOWED_TAGS


__all__ = [
    "add_missing_features_to_manifest",
    "detect_doctest_hygiene",
    "detect_feature_hygiene",
    "manifest_ownership_skip_reason",
    "undeclared_features",
    "ensure_readme_doctest_harness",
    "iter_missing_features",
    "missing_readme_doctest_harnesses",
]
