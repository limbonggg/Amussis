"""Fixer registry assembly for Rust."""

from __future__ import annotations

from pathlib import Path

from amussis.base.coercions import coerce_mapping
from amussis.base.discovery.file_paths import rel, resolve_path, safe_write_text
from amussis.base.discovery.paths import get_project_root, is_within
from amussis.languages._framework.base.types import FixResult, FixerConfig
from amussis.languages.rust.detectors.api import (
    detect_import_hygiene,
    replace_same_crate_imports,
)
from amussis.languages.rust.detectors.cargo_policy import (
    add_missing_features_to_manifest,
    detect_doctest_hygiene,
    detect_feature_hygiene,
    ensure_readme_doctest_harness,
    manifest_ownership_skip_reason,
    undeclared_features,
)
from amussis.languages.rust.support import read_text_or_none

_README_DOCTEST_WARNING = (
    "Run `cargo test --doc` to verify the README examples compile; "
    "broken examples will fail the doctest run"
)


def _contained_path(filepath: str) -> Path | None:
    """Resolved absolute path for *filepath*, or ``None`` when it escapes.

    ``resolve_path`` already follows ``..`` and symlinks, so a resolved
    target outside the resolved project root is an escape (parent or
    final symlink, or dot-segment traversal) and the caller must skip
    the write rather than perform it.
    """
    try:
        resolved = Path(resolve_path(filepath))
        root = get_project_root().resolve()
    except (OSError, RuntimeError):
        return None
    return resolved if is_within(resolved, root) else None


def _detect_crate_imports(path: Path) -> list[dict]:
    return detect_import_hygiene(path)[0]


def _detect_missing_features(path: Path) -> list[dict]:
    return detect_feature_hygiene(path)[0]


def _detect_missing_readme_doctests(path: Path) -> list[dict]:
    return detect_doctest_hygiene(path)[0]


def fix_crate_imports(
    entries: list[dict], *, dry_run: bool = False, path: Path | None = None
) -> FixResult:
    """Rewrite same-crate imports to `crate::...`."""
    results: list[dict] = []
    skip_reasons: dict[str, int] = {}
    seen_files: set[str] = set()
    for entry in entries:
        filepath = entry["file"]
        if filepath in seen_files:
            continue
        seen_files.add(filepath)
        absolute = _contained_path(filepath)
        if absolute is None:
            skip_reasons["file_outside_root"] = skip_reasons.get(
                "file_outside_root", 0
            ) + sum(1 for candidate in entries if candidate["file"] == filepath)
            continue
        updated, replacements = replace_same_crate_imports(filepath)
        if replacements == 0:
            continue
        if not dry_run:
            safe_write_text(absolute, updated)
        results.append(
            {
                "file": rel(absolute),
                "removed": [
                    candidate["name"]
                    for candidate in entries
                    if candidate["file"] == filepath
                ],
                "lines_removed": replacements,
            }
        )
    return FixResult(entries=results, skip_reasons=skip_reasons)


def _group_feature_entries(
    entries: list[dict],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    grouped: dict[str, set[str]] = {}
    sources: dict[str, set[str]] = {}
    for entry in entries:
        detail = coerce_mapping(entry.get("detail"))
        manifest = detail.get("manifest", entry["file"])
        feature = detail.get("feature")
        if feature:
            grouped.setdefault(manifest, set()).add(feature)
            source_file = detail.get("source_file")
            if source_file:
                sources.setdefault(manifest, set()).add(str(source_file))
    return grouped, sources


def _bump_skip_reason(
    skip_reasons: dict[str, int], reason: str, count: int
) -> None:
    skip_reasons[reason] = skip_reasons.get(reason, 0) + count


def _manifest_ownership_refusal(
    manifest: str, sources: dict[str, set[str]]
) -> str | None:
    refusal: str | None = None
    for source_file in sorted(sources.get(manifest, set())):
        refusal = manifest_ownership_skip_reason(manifest, source_file)
        if refusal is not None:
            break
    if refusal is None and manifest not in sources:
        refusal = manifest_ownership_skip_reason(manifest)
    return refusal


def _updated_manifest_for_features(
    manifest: str, features: set[str]
) -> tuple[str, set[str]] | None:
    added = undeclared_features(manifest, features)
    if added is None:
        return None
    updated = add_missing_features_to_manifest(manifest, sorted(added))
    if updated is None:
        return None
    return updated, added


def _removed_feature_names(
    entries: list[dict], manifest: str, added: set[str]
) -> list[str]:
    names: list[str] = []
    for entry in entries:
        detail = coerce_mapping(entry.get("detail"))
        if detail.get("manifest") == manifest and detail.get("feature") in added:
            names.append(entry["name"])
    return names


def fix_missing_features(
    entries: list[dict], *, dry_run: bool = False, path: Path | None = None
) -> FixResult:
    """Add missing `[features]` declarations to Cargo.toml."""
    grouped, sources = _group_feature_entries(entries)
    results: list[dict] = []
    skip_reasons: dict[str, int] = {}
    for manifest, features in grouped.items():
        absolute = _contained_path(manifest)
        if absolute is None:
            _bump_skip_reason(skip_reasons, "manifest_outside_root", len(features))
            continue
        refusal = _manifest_ownership_refusal(manifest, sources)
        if refusal is not None:
            _bump_skip_reason(skip_reasons, refusal, len(features))
            continue
        outcome = _updated_manifest_for_features(manifest, features)
        if outcome is None:
            _bump_skip_reason(skip_reasons, "manifest_unmutable", len(features))
            continue
        updated, added = outcome
        current = read_text_or_none(absolute)
        if updated == current:
            # Nothing needed adding (stale entries): claim nothing.
            continue
        if not dry_run:
            safe_write_text(absolute, updated)
        results.append(
            {
                "file": rel(absolute),
                "removed": _removed_feature_names(entries, manifest, added),
                "lines_removed": len(added),
            }
        )
    return FixResult(entries=results, skip_reasons=skip_reasons)


def fix_readme_doctests(
    entries: list[dict], *, dry_run: bool = False, path: Path | None = None
) -> FixResult:
    """Append README doctest harnesses to `src/lib.rs` files."""
    results: list[dict] = []
    skip_reasons: dict[str, int] = {}
    seen_files: set[str] = set()
    for entry in entries:
        filepath = entry["file"]
        if filepath in seen_files:
            continue
        seen_files.add(filepath)
        absolute = _contained_path(filepath)
        if absolute is None:
            skip_reasons["file_outside_root"] = skip_reasons.get(
                "file_outside_root", 0
            ) + sum(1 for candidate in entries if candidate["file"] == filepath)
            continue
        updated = ensure_readme_doctest_harness(filepath)
        current = absolute.read_text(errors="replace")
        if updated == current:
            continue
        if not dry_run:
            safe_write_text(absolute, updated)
        results.append(
            {
                "file": rel(absolute),
                "removed": [
                    candidate["name"]
                    for candidate in entries
                    if candidate["file"] == filepath
                ],
                "lines_removed": 3,
                "warning": _README_DOCTEST_WARNING,
            }
        )
    return FixResult(entries=results, skip_reasons=skip_reasons)


def get_rust_fixers() -> dict[str, FixerConfig]:
    """Build the Rust fixer registry."""
    return {
        "crate-imports": FixerConfig(
            "same-crate imports",
            _detect_crate_imports,
            fix_crate_imports,
            "rust_import_hygiene",
            "Rewrote",
            "Would rewrite",
        ),
        "cargo-features": FixerConfig(
            "missing Cargo features",
            _detect_missing_features,
            fix_missing_features,
            "rust_feature_hygiene",
            "Added",
            "Would add",
        ),
        "readme-doctests": FixerConfig(
            "README doctest harnesses",
            _detect_missing_readme_doctests,
            fix_readme_doctests,
            "rust_doctest",
            "Added",
            "Would add",
        ),
    }


__all__ = [
    "fix_crate_imports",
    "fix_missing_features",
    "fix_readme_doctests",
    "get_rust_fixers",
]
