"""Rust manifest and doctest policy detectors."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.languages.rust._source_cache import (
    masked_views_of,
    read_rust_stripped_lines,
)
from amussis.languages.rust.support import (
    find_manifest_dir,
    find_rust_files,
    find_workspace_root,
    read_text_or_none,
)

from ._shared import (
    _entry,
    _group_files_by_manifest,
    _line_number,
)
from .cargo_policy_manifest import (
    _append_features_section,
    _features_heading_index,
    _insert_feature_declarations,
    _lines_inside_multiline_strings,
    _new_missing_features,
    _next_table_heading_index,
)

_DEPENDENCY_SECTIONS = ("dependencies", "dev-dependencies", "build-dependencies")


def detect_feature_hygiene(path: Path) -> tuple[list[dict], int]:
    """Flag referenced cfg features that are missing from Cargo.toml."""
    entries: list[dict] = []
    by_manifest = _group_files_by_manifest(path)
    for manifest_dir, files in by_manifest.items():
        entries.extend(_manifest_feature_entries(manifest_dir, files))
    return entries, len(find_rust_files(path))


def _manifest_feature_entries(manifest_dir: Path, files: list[str]) -> list[dict]:
    manifest_path = manifest_dir / "Cargo.toml"
    absolute = Path(resolve_path(str(manifest_path)))
    data, failure = _load_owned_manifest(absolute)
    if failure is not None or data is None:
        return []
    declared = _declared_features_from_data(
        data, find_workspace_root(manifest_path.parent)
    )
    seen: set[str] = set()
    entries: list[dict] = []
    for filepath in files:
        entries.extend(_file_feature_entries(manifest_path, filepath, declared, seen))
    return entries


def _file_feature_entries(
    manifest_path: Path, filepath: str, declared: set[str], seen: set[str]
) -> list[dict]:
    absolute = Path(resolve_path(filepath))
    stripped = read_rust_stripped_lines(absolute)
    if stripped is None:
        return []
    # A real `#[cfg(feature = "x")]` carries its feature name inside
    # the string literal, so masking strings would blank real refs.
    # Instead, locate refs on stripped text and drop only matches
    # whose `feature =` head lies inside a string/char literal (the
    # raw-string-constant FP shape). Masked spans map 1:1.
    masked = masked_views_of(stripped)[1]
    entries: list[dict] = []
    for match in _FEATURE_REF_RE.finditer(stripped):
        if _inside_masked_span(masked, match.start()):
            continue
        feature = match.group(1).strip()
        if not feature or feature in declared or feature in seen:
            continue
        seen.add(feature)
        entries.append(
            _feature_hygiene_entry(
                manifest_path,
                absolute,
                stripped,
                _FeatureRef(feature, match.start()),
            )
        )
    return entries


class _FeatureRef(NamedTuple):
    """One feature reference located in a Rust source file."""

    name: str
    offset: int


def _feature_hygiene_entry(
    manifest_path: Path,
    absolute: Path,
    stripped: str,
    ref: _FeatureRef,
) -> dict:
    feature = ref.name
    return _entry(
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
            source_line=_line_number(stripped, ref.offset),
        ),
    )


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


def _load_owned_manifest(manifest_path: Path) -> tuple[dict | None, str | None]:
    if not manifest_path.is_file():
        return None, "manifest_missing"
    data = _parse_manifest(manifest_path)
    if data is None:
        return None, "manifest_unparseable"
    if not isinstance(data.get("package"), dict):
        return None, "manifest_not_package"
    return data, None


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
    _data, failure = _load_owned_manifest(absolute)
    if failure is not None:
        return failure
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
    missing = _new_missing_features(missing_features, declared)
    if not missing:
        return raw

    lines = raw.splitlines()
    lines_in_multiline_strings = _lines_inside_multiline_strings(lines)
    # The parse decides whether a [features] table exists; the textual
    # scan only locates it. A heading-shaped line inside a multiline
    # string is a quoted snippet and must never count in either direction.
    if not isinstance(data.get("features"), dict):
        return _append_features_section(raw, missing)
    feature_section_index = _features_heading_index(lines, lines_in_multiline_strings)
    if feature_section_index is None:
        return None
    insert_at = _next_table_heading_index(
        lines, feature_section_index, lines_in_multiline_strings
    )
    return _insert_feature_declarations(raw, lines, insert_at, missing)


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


def _declared_features_from_data(
    data: dict, workspace_root: Path | None = None
) -> set[str]:
    declared: set[str] = set()
    features = data.get("features")
    if isinstance(features, dict):
        declared.update(str(name) for name in features)
    for section_name in _DEPENDENCY_SECTIONS:
        declared.update(_optional_dependency_features(data, section_name))
    declared.update(_target_optional_dependency_features(data.get("target")))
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
    declared.update(
        _workspace_opted_in_dependency_features(data, workspace_deps)
    )
    return declared


def _target_optional_dependency_features(target: object) -> set[str]:
    if not isinstance(target, dict):
        return set()
    features: set[str] = set()
    for section in target.values():
        if not isinstance(section, dict):
            continue
        for dependency_group in _DEPENDENCY_SECTIONS:
            features.update(_optional_dependency_features(section, dependency_group))
    return features


def _inherits_optional_workspace_dep(
    dep_name: str, dep_value: object, workspace_deps: dict
) -> bool:
    if not (isinstance(dep_value, dict) and dep_value.get("workspace") is True):
        return False
    ws_dep = workspace_deps.get(dep_name)
    return isinstance(ws_dep, dict) and ws_dep.get("optional") is True


def _workspace_opted_in_dependency_features(
    data: dict, workspace_deps: dict
) -> set[str]:
    declared: set[str] = set()
    for section_name in _DEPENDENCY_SECTIONS:
        section = data.get(section_name)
        if not isinstance(section, dict):
            continue
        for dep_name, dep_value in section.items():
            if _inherits_optional_workspace_dep(dep_name, dep_value, workspace_deps):
                declared.add(str(dep_name))
    return declared


def _workspace_deps_from_manifest_data(data: dict) -> dict | None:
    workspace = data.get("workspace")
    if not isinstance(workspace, dict):
        return None
    deps = workspace.get("dependencies")
    return deps if isinstance(deps, dict) else None


def _workspace_root_deps(workspace_root: Path | None) -> dict | None:
    if workspace_root is None:
        return None
    root_data = _parse_manifest(workspace_root / "Cargo.toml")
    if root_data is None:
        return None
    return _workspace_deps_from_manifest_data(root_data)


def _workspace_dependency_section(data: dict, workspace_root: Path | None) -> dict:
    """Workspace `[workspace.dependencies]` for a member manifest dict.

    Reads from the manifest dict itself when it carries a workspace table
    (virtual root), else from the workspace root manifest when known.
    """
    deps = _workspace_deps_from_manifest_data(data)
    if deps is None:
        deps = _workspace_root_deps(workspace_root)
    return deps if deps is not None else {}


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
