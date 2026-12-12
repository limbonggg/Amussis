"""Shared Rust path, manifest, and import-resolution helpers."""

from __future__ import annotations

from amussis.languages.rust.support_manifest import (
    find_manifest_dir,
    find_workspace_root,
    is_publishable_package,
    normalize_crate_name,
    package_has_version,
    read_library_crate_name,
    read_package_name,
    read_text_or_none,
)
from amussis.languages.rust.support_modules import (
    RUST_FILE_EXCLUSIONS,
    RustFileContext,
    RustProductionFileIndex,
    build_local_dependency_alias_index,
    build_production_file_index,
    build_workspace_package_index,
    describe_rust_file,
    find_rust_files,
)
from amussis.languages.rust.support_resolve import (
    match_production_candidate,
    resolve_barrel_targets,
    resolve_include_file,
    resolve_mod_declaration,
    resolve_use_spec,
)
from amussis.languages.rust.support_text import (
    PUB_USE_STATEMENT_RE,
    USE_STATEMENT_RE,
    has_public_api_markers,
    iter_include_files,
    iter_mod_declarations,
    iter_mod_targets,
    iter_pub_use_specs,
    iter_use_specs,
    mask_rust_string_literals_preserve_lines,
    normalize_rust_body,
    strip_rust_comments,
)

__all__ = [
    "RUST_FILE_EXCLUSIONS",
    "PUB_USE_STATEMENT_RE",
    "RustFileContext",
    "RustProductionFileIndex",
    "USE_STATEMENT_RE",
    "build_production_file_index",
    "build_workspace_package_index",
    "build_local_dependency_alias_index",
    "describe_rust_file",
    "find_manifest_dir",
    "find_rust_files",
    "find_workspace_root",
    "has_public_api_markers",
    "is_publishable_package",
    "iter_mod_declarations",
    "iter_mod_targets",
    "iter_include_files",
    "iter_pub_use_specs",
    "iter_use_specs",
    "match_production_candidate",
    "normalize_crate_name",
    "normalize_rust_body",
    "package_has_version",
    "mask_rust_string_literals_preserve_lines",
    "read_text_or_none",
    "read_library_crate_name",
    "read_package_name",
    "resolve_barrel_targets",
    "resolve_mod_declaration",
    "resolve_include_file",
    "resolve_use_spec",
    "strip_rust_comments",
]
