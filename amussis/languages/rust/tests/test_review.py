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


_WRAPPER_RS = """
pub struct Inner;

impl Inner {
    pub fn fetch(&self, id: u64) {}
    pub fn store(&self, id: u64) {}
    pub fn close(&self) {}
}

pub struct Client {
    pub inner: Inner,
}

impl Client {
    pub fn fetch(&self, id: u64) { self.inner.fetch(id) }
    pub fn store(&self, id: u64) { self.inner.store(id); }
    pub fn close(&self) { self.inner.close() }
    pub fn shutdown(&self) { self.inner.close() }
    pub async fn load(&self, id: u64) { self.inner.fetch(id).await }
    pub fn must(&self, id: u64) -> Result<(), String> { self.inner.store(id)? }
    pub fn real_work(&self) {
        let value = compute();
        println!("{value}");
    }
}

fn compute() {}
"""


def test_abstraction_signals_detect_passthrough_and_delegation():
    from amussis.languages.rust.review import review_abstraction_signals

    signals = review_abstraction_signals({"src/client.rs": _WRAPPER_RS})

    wrappers = signals["wrappers_by_file"]
    assert wrappers == [
        {
            "file": "src/client.rs",
            "count": 6,
            "samples": [
                "fetch->self.inner.fetch",
                "store->self.inner.store",
                "close->self.inner.close",
                "shutdown->self.inner.close",
                "load->self.inner.fetch",
            ],
        }
    ]
    assert signals["function_signatures"] >= 8
    delegation = signals["delegation_classes"]
    assert len(delegation) == 1
    entry = delegation[0]
    assert entry["file"] == "src/client.rs"
    assert entry["class_name"] == "Client"
    assert entry["delegate_target"] == "inner"
    assert entry["delegation_ratio"] == 0.86
    assert entry["method_count"] == 7
    assert entry["delegate_count"] == 6


def test_abstraction_signals_facade_trait_and_type_shapes():
    from amussis.languages.rust.review import review_abstraction_signals

    signals = review_abstraction_signals(
        {
            "src/lib.rs": (
                "pub use crate::client::Client;\n"
                "pub use crate::client::Inner;\n"
                "pub use crate::other::Thing;\n"
                "pub use crate::other::compute;\n"
            ),
            "src/render.rs": (
                "pub trait Render { fn render(&self); }\n"
                "pub struct Icon;\n"
                "impl Render for Icon { fn render(&self) {} }\n"
                "pub struct Alpha { pub id: u64, pub name: String }\n"
            ),
            "src/copy.rs": (
                "pub struct Beta { pub name: String, pub id: u64 }\n"
                "pub struct Gamma { pub other: bool }\n"
            ),
        }
    )

    facades = signals["facade_modules"]
    assert len(facades) == 1
    assert facades[0]["file"] == "src/lib.rs"
    assert facades[0]["re_export_ratio"] == 1.0
    assert facades[0]["defined_symbols"] == 0
    assert facades[0]["re_exported_symbols"] == 4
    assert signals["trait_declarations"] == [
        {"name": "Render", "file": "src/render.rs"}
    ]
    assert signals["trait_implementations"] == [
        {"name": "Render", "file": "src/render.rs"}
    ]
    assert signals["type_shapes"] == [
        {
            "fields": ["id", "name"],
            "types": ["Alpha", "Beta"],
            "files": ["src/copy.rs", "src/render.rs"],
            "type_count": 2,
        }
    ]


def test_abstractions_collector_consumes_rust_hook_signals():
    """The additive hook fills the collector's previously rust-blind AST parts."""
    from amussis.intelligence.review.context_holistic.budget.scan import (
        _abstractions_context,
    )
    from amussis.languages.rust.review import review_abstraction_signals

    file_contents = {
        "src/client.rs": _WRAPPER_RS,
        "src/render.rs": (
            "pub trait Render { fn render(&self); }\n"
            "pub struct Icon;\n"
            "impl Render for Icon { fn render(&self) {} }\n"
        ),
    }

    baseline = _abstractions_context(file_contents)
    assert baseline["summary"]["total_wrappers"] == 0
    assert baseline["summary"]["delegation_heavy_class_count"] == 0
    assert baseline["summary"]["one_impl_interface_count"] == 0

    context = _abstractions_context(
        file_contents, hook=review_abstraction_signals
    )

    assert context["summary"]["total_wrappers"] == 6
    assert context["summary"]["total_function_signatures"] >= 8
    assert context["summary"]["wrapper_rate"] > 0
    assert context["pass_through_wrappers"][0]["samples"][0] == (
        "fetch->self.inner.fetch"
    )
    assert context["summary"]["delegation_heavy_class_count"] == 1
    assert context["delegation_heavy_classes"][0]["class_name"] == "Client"
    assert context["summary"]["one_impl_interface_count"] == 1
    assert context["one_impl_interfaces"] == [
        {
            "interface": "Render",
            "declared_in": ["src/render.rs"],
            "implemented_in": ["src/render.rs"],
        }
    ]


def test_sibling_imports_extract_crate_super_and_self_paths():
    from amussis.intelligence.review.context_holistic.selection.contexts import (
        sibling_behavior_context,
    )
    from amussis.languages.rust.review import review_sibling_imports

    file_contents = {
        "src/mod_a.rs": "use crate::shared::Config;\nuse std::fmt;\n",
        "src/mod_b.rs": "use crate::shared::Config;\nuse crate::shared::Error;\n",
        "src/mod_c.rs": "use super::shared::Config;\nuse self::sub::Helper;\n",
        "src/mod_d.rs": "use crate::other::Thing;\n",
    }

    assert review_sibling_imports(file_contents) == {
        "src/mod_a.rs": ["Config"],
        "src/mod_b.rs": ["Config", "Error"],
        "src/mod_c.rs": ["Config", "Helper"],
        "src/mod_d.rs": ["Thing"],
    }
    assert sibling_behavior_context(file_contents) == {}

    context = sibling_behavior_context(file_contents, hook=review_sibling_imports)

    assert context["src/"]["shared_patterns"] == {
        "Config": {"count": 3, "total": 4}
    }
    assert context["src/"]["outliers"] == [
        {"file": "src/mod_d.rs", "missing": ["Config"]}
    ]


def test_abstraction_signals_count_free_function_forwarding():
    """Bare, path-qualified, and turbofish free calls are passthroughs too."""
    from amussis.languages.rust.review import review_abstraction_signals

    signals = review_abstraction_signals(
        {
            "src/fwd.rs": (
                "fn a(id: u64) { inner(id) }\n"
                "fn b(id: u64) { crate::inner::go(id) }\n"
                "fn c(id: u64) { inner::<u64>(id) }\n"
                "fn d(id: u64) { let x = compute(id); }\n"
                "fn e(id: u64) -> Result<u64, String> { Ok(id) }\n"
            )
        }
    )

    assert signals["wrappers_by_file"] == [
        {
            "file": "src/fwd.rs",
            "count": 3,
            "samples": ["a->inner", "b->go", "c->inner"],
        }
    ]


def test_abstraction_signals_delegation_uses_global_struct_fields():
    """Struct fields resolve across files; split impls aggregate by type."""
    from amussis.languages.rust.review import review_abstraction_signals

    types_rs = "pub struct Inner;\npub struct Client { pub inner: Inner }\n"

    own_method = review_abstraction_signals(
        {
            "src/types.rs": types_rs,
            "src/impl.rs": (
                "impl Client {\n"
                "    pub fn a(&self) { self.helper() }\n"
                "    pub fn b(&self) { self.helper() }\n"
                "    pub fn c(&self) { self.helper() }\n"
                "    pub fn d(&self) { self.helper() }\n"
                "    pub fn helper(&self) {}\n"
                "}\n"
            ),
        }
    )
    # self.helper() forwards to an own method, not a field: no delegation.
    assert own_method["delegation_classes"] == []

    split = review_abstraction_signals(
        {
            "src/types.rs": types_rs,
            "src/a_impl.rs": (
                "impl Client {\n"
                "    pub fn fetch(&self, id: u64) { self.inner.fetch(id) }\n"
                "    pub fn store(&self, id: u64) { self.inner.store(id) }\n"
                "    pub fn close(&self) { self.inner.close() }\n"
                "}\n"
            ),
            "src/b_impl.rs": (
                "impl Client {\n"
                "    pub fn shutdown(&self) { self.inner.close() }\n"
                "    pub fn real_work(&self) { let value = compute(); }\n"
                "}\n"
            ),
        }
    )
    assert len(split["delegation_classes"]) == 1
    entry = split["delegation_classes"][0]
    assert entry["file"] == "src/a_impl.rs"  # dominant impl file (3 of 5 methods)
    assert entry["class_name"] == "Client"
    assert entry["delegate_target"] == "inner"
    assert entry["delegation_ratio"] == 0.8
    assert entry["method_count"] == 5
    assert entry["delegate_count"] == 4


def test_abstraction_signals_facade_counts_pub_const_as_defined():
    """A pub const is a definition, matching the Python facade rule."""
    from amussis.languages.rust.review import review_abstraction_signals

    signals = review_abstraction_signals(
        {
            "src/lib.rs": (
                "pub const MAX: usize = 3;\n"
                "pub use crate::a::A;\n"
                "pub use crate::b::B;\n"
                "pub use crate::c::C;\n"
                "pub use crate::d::D;\n"
            )
        }
    )

    assert signals["facade_modules"] == [
        {
            "file": "src/lib.rs",
            "re_export_ratio": 0.8,
            "defined_symbols": 1,
            "re_exported_symbols": 4,
            "samples": ["A", "B", "C", "D"],
            "loc": 5,
        }
    ]


def test_holistic_context_populates_rust_hooks_via_config(tmp_path, set_project_root):
    """build_holistic_context reaches the rust hooks through lang attrs alone.

    Pins the orchestrator getattr seam: if it stops forwarding
    review_abstraction_signals_fn / review_sibling_imports_fn, rust
    abstractions and sibling_behavior silently go empty again.
    """
    from amussis.intelligence.review import build_holistic_context
    from amussis.languages._framework.runtime_support.runtime import LangRun
    from amussis.languages.rust import RustConfig
    from amussis.state import empty_state

    src = tmp_path / "src"
    src.mkdir()
    files = {
        "client.rs": _WRAPPER_RS + "\nuse crate::shared::Config;\n",
        "a.rs": "use crate::shared::Config;\npub fn a() {}\n",
        "b.rs": "use crate::shared::Config;\npub fn b() {}\n",
        "c.rs": "use crate::other::Thing;\npub fn c() {}\n",
    }
    paths = []
    for name, content in files.items():
        path = src / name
        path.write_text(content)
        paths.append(str(path))

    ctx = build_holistic_context(
        tmp_path, LangRun(config=RustConfig()), empty_state(), files=paths
    )

    assert ctx["abstractions"]["summary"]["total_wrappers"] >= 4
    assert ctx["abstractions"]["summary"]["delegation_heavy_class_count"] == 1
    assert "src/" in ctx["conventions"]["sibling_behavior"]
