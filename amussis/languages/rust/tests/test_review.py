"""Tests for Rust review helpers."""

from __future__ import annotations

from amussis.languages.rust.review import api_surface, module_patterns


def test_module_patterns_marks_public_surface_and_panic_paths():
    content = """
use crate::api::Client;

pub trait Render {
    fn render(&self);
}

pub struct Stream;

impl Iterator for Stream {
    type Item = usize;
    fn next(&mut self) -> Option<Self::Item> { None }
}

pub fn render() {
    panic!("boom");
}
"""

    patterns = module_patterns(content)

    assert patterns == [
        "use_declarations",
        "public_traits",
        "std_trait_impls",
        "panic_paths",
    ]


def test_api_surface_collects_public_items_and_trait_impls():
    file_contents = {
        "src/lib.rs": """
pub struct Client;
pub enum State { Ready }
pub fn render() {}

impl Iterator for Client {
    type Item = usize;
    fn next(&mut self) -> Option<Self::Item> { None }
}
"""
    }

    surface = api_surface(file_contents)

    assert surface == {
        "public_types": ["Client", "State"],
        "public_functions": ["render"],
        "trait_impls": ["Client::Iterator"],
        "definition_files": ["src/lib.rs"],
    }


def test_api_surface_definition_files_only_for_public_items(tmp_path, set_project_root):
    public = tmp_path / "crates" / "x" / "src" / "lib.rs"
    private = tmp_path / "crates" / "x" / "src" / "private.rs"
    public.parent.mkdir(parents=True, exist_ok=True)
    public.write_text("pub fn serve() {}\n")
    private.write_text("fn helper() {}\n")

    surface = api_surface({str(public): public.read_text(), str(private): private.read_text()})

    assert surface["definition_files"] == ["crates/x/src/lib.rs"]
    assert surface["public_functions"] == ["serve"]

def test_api_surface_definition_files_cover_fn_qualifiers_and_reexport_facades():
    """pub const/unsafe fn and pub mod/pub use facades define API surface too.

    Reviewer finding: a crate root of pure re-exports (the canonical lib.rs
    facade) and functions carrying const/unsafe qualifiers produced no
    definition_files entry at all, silently erasing exactly the files that
    define the public surface.
    """
    surface = api_surface(
        {
            "src/lib.rs": "pub mod inner;\npub use inner::Type;\n",
            "src/ops.rs": "pub const fn answer() -> u32 { 42 }\npub unsafe fn raw() {}\n",
            "src/hidden.rs": "fn private_only() {}\n",
        }
    )

    files = surface["definition_files"]
    assert "src/lib.rs" in files
    assert "src/ops.rs" in files
    assert "src/hidden.rs" not in files
    assert "answer" in surface["public_functions"]
    assert "raw" in surface["public_functions"]

