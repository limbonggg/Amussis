"""Tests for Rust support helpers."""

from __future__ import annotations

import tomllib
from pathlib import Path

import amussis.languages.rust.support_manifest as support_manifest
from amussis.languages.rust.support import (
    build_production_file_index,
    find_workspace_root,
    iter_use_specs,
    match_production_candidate,
    read_package_name,
    read_text_or_none,
    strip_rust_comments,
)


def _write(tmp_path: Path, relpath: str, content: str) -> Path:
    path = tmp_path / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def test_strip_rust_comments_removes_comments_but_keeps_string_literals():
    content = """
/// crate docs
fn render() {
    let url = "https://example.com";
    let literal = "// not a comment";
    // real comment
    println!("{}", literal);
}
"""

    stripped = strip_rust_comments(content)

    assert "crate docs" not in stripped
    assert "real comment" not in stripped
    assert '    let url = "https://example.com";' in stripped.splitlines()
    assert '"// not a comment"' in stripped


def test_strip_rust_comments_preserves_line_count_when_requested():
    content = "fn render() {\n    /// docs\n    let value = 1; // trailing\n}\n"

    stripped = strip_rust_comments(content, preserve_lines=True)

    assert stripped.count("\n") == content.count("\n")
    assert "let value = 1;" in stripped


def test_strip_rust_comments_removes_doc_examples_with_markdown_backticks():
    content = (
        "impl<'a> Demo<'a> {\n"
        "    pub fn get(&'a self) -> &'a str {\n"
        '        "value"\n'
        "    }\n"
        "}\n"
        "/// Returns an `Entry`.\n"
        "///\n"
        "/// ```\n"
        "/// match map.entry(\"key\") {\n"
        "///     Entry::Vacant(_) => unimplemented!(),\n"
        "/// }\n"
        "/// ```\n"
        "pub fn run() {}\n"
    )

    stripped = strip_rust_comments(content, preserve_lines=True)

    assert "unimplemented!" not in stripped
    assert "Returns an `Entry`." not in stripped
    assert stripped.count("\n") == content.count("\n")


def test_read_text_or_none_returns_none_for_missing_file(tmp_path):
    assert read_text_or_none(tmp_path / "missing.rs") is None


def test_find_workspace_root_skips_invalid_nested_manifest(tmp_path):
    _write(tmp_path, "Cargo.toml", "[workspace]\nmembers = ['app']\n")
    _write(tmp_path, "app/Cargo.toml", "[package]\nname = 'broken'\ninvalid = [\n")
    source = _write(tmp_path, "app/src/lib.rs", "pub fn run() {}\n")

    assert find_workspace_root(source) == tmp_path.resolve()


def test_find_workspace_root_skips_directory_named_cargo_toml(tmp_path):
    # A directory named Cargo.toml is not a manifest: with no regular-file
    # manifest anywhere, the fallback is the candidate dir, not its parent.
    (tmp_path / "app" / "Cargo.toml").mkdir(parents=True)
    source = _write(tmp_path, "app/src/lib.rs", "pub fn run() {}\n")

    assert find_workspace_root(source) == (tmp_path / "app" / "src").resolve()


def test_iter_use_specs_ignores_use_text_inside_strings():
    content = r'''
fn registry() {
    let description = r#"
    use this wording in docs only; still not an import.
    "#;
}
use crate::real::Thing;
'''

    specs = iter_use_specs(content)

    assert specs == ["crate::real::Thing"]


def test_match_production_candidate_uses_relative_index_key(tmp_path):
    prod = _write(tmp_path, "src/lib.rs", "pub fn run() {}\n")
    production_files = {"src/lib.rs"}

    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        index = build_production_file_index(production_files)
        assert match_production_candidate(prod, production_files) == "src/lib.rs"
        assert index.by_relative["src/lib.rs"] == "src/lib.rs"


def test_production_file_index_is_reused_for_stable_scan_scope(tmp_path):
    _write(tmp_path, "src/lib.rs", "pub fn run() {}\n")
    production_files = {"src/lib.rs"}

    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        first = build_production_file_index(production_files)
        second = build_production_file_index(set(production_files))

    assert second is first


def test_workspace_resolution_parses_each_manifest_once(tmp_path, monkeypatch):
    """Repeated root/package lookups must not re-parse the same Cargo.toml.

    Pins the memoization that keeps ``use``-spec resolution from parsing
    every ancestor manifest on every call: after the first (cold) lookup,
    further lookups — ``Path`` or ``str`` form — add zero TOML loads and
    return identical results.
    """
    _write(tmp_path, "Cargo.toml", "[workspace]\nmembers = ['app']\n")
    _write(
        tmp_path,
        "app/Cargo.toml",
        "[package]\nname = 'app-one'\nversion = '0.1.0'\n",
    )
    source = _write(tmp_path, "app/src/lib.rs", "pub fn run() {}\n")

    support_manifest._load_toml_dict.cache_clear()
    support_manifest._find_workspace_root_cached.cache_clear()
    loads: list[str] = []
    real_loads = tomllib.loads

    def counting_loads(text, *args, **kwargs):
        loads.append(text)
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(tomllib, "loads", counting_loads)

    first_root = find_workspace_root(source)
    first_name = read_package_name(tmp_path / "app")
    # Cold walk parses the member manifest, then the workspace manifest.
    assert len(loads) == 2

    for _ in range(5):
        assert find_workspace_root(source) == first_root
        assert find_workspace_root(str(source)) == first_root
        assert read_package_name(tmp_path / "app") == first_name
    assert len(loads) == 2
    assert first_root == tmp_path.resolve()
    assert first_name == "app_one"

    # Editing the manifest with no cache_clear re-parses exactly that file.
    _write(
        tmp_path,
        "app/Cargo.toml",
        "[package]\nname = 'app-one-longer'\nversion = '0.1.0'\n",
    )
    assert read_package_name(tmp_path / "app") == "app_one_longer"
    assert len(loads) == 3


def test_manifest_caches_see_edits_creation_and_caller_mutation(tmp_path):
    """Stat-keyed caches must never serve a stale manifest in one process."""
    _write(
        tmp_path,
        "app/Cargo.toml",
        "[package]\nname = 'app-one'\nversion = '0.1.0'\n",
    )
    source = _write(tmp_path, "app/src/lib.rs", "pub fn run() {}\n")
    manifest = tmp_path / "app" / "Cargo.toml"

    # Missing files are uncached: visible as soon as they are created.
    assert support_manifest._load_toml_dict(tmp_path / "later.toml") is None
    _write(tmp_path, "later.toml", "[package]\nname = 'later'\n")
    later = support_manifest._load_toml_dict(tmp_path / "later.toml")
    assert later is not None and later["package"]["name"] == "later"

    # No workspace manifest anywhere: root falls back to the nearest crate.
    assert find_workspace_root(source) == (tmp_path / "app").resolve()
    _write(tmp_path, "Cargo.toml", "[workspace]\nmembers = ['app']\n")
    assert find_workspace_root(source) == tmp_path.resolve()
    _write(tmp_path, "Cargo.toml", "[package]\nname = 'root-pkg'\nversion = '0.1.0'\n")
    assert find_workspace_root(source) == (tmp_path / "app").resolve()

    # Edited manifests re-parse; caller mutation never reaches the cache.
    first = support_manifest._load_toml_dict(manifest)
    assert first is not None and first["package"]["name"] == "app-one"
    first["package"]["name"] = "mutated-by-caller"
    second = support_manifest._load_toml_dict(manifest)
    assert second is not None and second["package"]["name"] == "app-one"
    _write(
        tmp_path,
        "app/Cargo.toml",
        "[package]\nname = 'app-two-longer'\nversion = '0.1.0'\n",
    )
    third = support_manifest._load_toml_dict(manifest)
    assert third is not None and third["package"]["name"] == "app-two-longer"
    assert read_package_name(tmp_path / "app") == "app_two_longer"
