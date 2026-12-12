"""W7 coverage-honesty / extractor regression pins (fail-pre, pass-post).

Run pre-fix (2026-12-12, worktree w7-rustdet @ fix/rust-coverage-honesty):
Batch 1 — 6 failed (crate-root promotion, async attrs, masked inline,
lifetime body, params, use-tree alias). Batch 2 pre-fix run recorded in
the w7 report; every pin below failed before its fix and passes after.
"""

from __future__ import annotations

from pathlib import Path

import amussis.languages.rust.test_coverage as rust_cov
from amussis.languages.rust.extractors import extract_rust_functions
from amussis.languages.rust.support import iter_use_specs


def _write(path: Path, rel_path: str, content: str) -> Path:
    target = path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return target


# §11.1 crate-root declared-sibling over-promotion
def test_crate_root_plain_mod_siblings_not_promoted(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
    lib = _write(tmp_path, "src/lib.rs", "pub mod a;\npub mod b;\npub mod c;\n")
    a = _write(tmp_path, "src/a.rs", "pub fn run_a() {}\n")
    b = _write(tmp_path, "src/b.rs", "pub fn run_b() {}\n")
    c = _write(tmp_path, "src/c.rs", "pub fn run_c() {}\n")
    production = {str(p.resolve()) for p in (lib, a, b, c)}
    promoted = rust_cov.promote_owner_covered_files(
        {str(a.resolve())}, {str(b.resolve()), str(c.resolve())}, production
    )
    assert promoted == set()


# §11.2 non-plain test attributes count as test functions
def test_test_function_re_matches_async_and_macro_test_attrs():
    samples = [
        "#[tokio::test]\nasync fn it_works() {}\n",
        "#[async_std::test]\nasync fn it_works() {}\n",
        "#[rstest]\nfn it_works() {}\n",
        "#[test_case(1)]\nfn it_works(_x: i32) {}\n",
        "#[test]\nfn it_works() {}\n",
    ]
    for sample in samples:
        assert rust_cov.TEST_FUNCTION_RE.search(sample), sample


# §11.3 inline-test detection ignores comments and strings
def test_has_inline_tests_ignores_comments_and_strings():
    assert rust_cov.has_inline_tests("src/lib.rs", "pub fn f() {}\n// #[test]\n") is False
    assert (
        rust_cov.has_inline_tests(
            "src/lib.rs", 'pub const S: &str = "#[cfg(test)]";\npub fn f() {}\n'
        )
        is False
    )
    real = "#[cfg(test)]\nmod tests {\n    #[test]\n    fn it_works() {}\n}\n"
    assert rust_cov.has_inline_tests("src/lib.rs", real) is True


# §9.1 lifetime apostrophe must not swallow braces / next function
def test_extractor_lifetime_apostrophe_does_not_swallow_next_function(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        """
pub fn with_lifetime() -> &'static str {
    let label: &'static str = "label";
    let brace = '}';
    let marker = 1;
    let _ = marker;
    label
}

pub fn next_fn() -> i32 {
    let a = 1;
    let b = 2;
    a + b
}
""",
    )
    functions = {fn.name: fn for fn in extract_rust_functions(str(filepath))}
    assert "with_lifetime" in functions
    assert "next_fn" in functions
    assert "next_fn" not in functions["with_lifetime"].body
    assert "let a = 1;" in functions["next_fn"].body


# §9.2 depth-aware param splitting (tuple + fn-pointer types)
def test_extractor_params_split_depth_aware(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        """
pub fn pair(y: (i32, i32), z: i32) -> i32 {
    let a = y.0;
    let b = z;
    a + b
}

pub fn apply(f: fn(i32) -> i32, v: i32) -> i32 {
    let x = f(v);
    let y = x + 1;
    y
}
""",
    )
    functions = {fn.name: fn for fn in extract_rust_functions(str(filepath))}
    assert functions["pair"].params == ["y", "z"]
    assert functions["apply"].params == ["f", "v"]


# §11.4 entrypoint: trait decls / strings must not count as `fn main`
def test_is_runtime_entrypoint_ignores_trait_and_string_main():
    trait_src = "pub trait T {\n    fn main(&self);\n}\n"
    assert rust_cov.is_runtime_entrypoint("src/lib.rs", trait_src) is False
    assert (
        rust_cov.is_runtime_entrypoint(
            "src/lib.rs", 'pub const S: &str = "fn main() {}";\n'
        )
        is False
    )
    real_main = "fn main() {\n    run();\n}\nfn run() {}\n"
    assert rust_cov.is_runtime_entrypoint("src/app.rs", real_main) is True
    assert rust_cov.is_runtime_entrypoint("src/main.rs", "pub fn f() {}\n") is True


# §11.6 coverage resolution must not credit crate root for unknown own-crate paths
def test_resolve_import_spec_no_crate_root_fallback_for_unknown_path(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo-app"\nversion = "0.1.0"\n')
    lib = _write(tmp_path, "src/lib.rs", "pub mod service;\n")
    service = _write(tmp_path, "src/service.rs", "pub struct Service;\n")
    test_file = _write(
        tmp_path, "tests/bad.rs", "use demo_app::nonexistent::deep::Thing;\n"
    )
    resolved = rust_cov.resolve_import_spec(
        "demo_app::nonexistent::deep::Thing",
        str(test_file.resolve()),
        {str(lib.resolve()), str(service.resolve())},
    )
    assert resolved is None


# §11.8 explicit #[path] target must not fall back to conventional sibling
def test_resolve_mod_declaration_no_fallback_past_explicit_path(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
    parent = _write(
        tmp_path,
        "src/main.rs",
        '#[path = "generated/missing.rs"]\nmod commands;\n',
    )
    conventional = _write(tmp_path, "src/commands.rs", "pub fn run() {}\n")

    def _read(path_str: str):
        return Path(path_str).read_text() if Path(path_str).is_file() else None

    resolved = rust_cov.promote_owner_covered_files(
        {str(conventional.resolve())},
        {str(conventional.resolve())},
        {str(parent.resolve()), str(conventional.resolve())},
        read_text_fn=_read,
    )
    # The conventional sibling is a DIFFERENT file than #[path] names; the
    # resolver must not credit it as the declared module. Verified directly:
    from amussis.languages.rust.support import resolve_mod_declaration

    direct = resolve_mod_declaration(
        "commands",
        str(parent.resolve()),
        {str(parent.resolve()), str(conventional.resolve())},
        declared_path="generated/missing.rs",
    )
    assert direct is None
    assert resolved == set()


# §9.4/§9.5 masked block readers + multi-line attribute walker + repr(C, packed)
def test_public_block_readers_ignore_strings_and_comments(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo-app"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "src/lib.rs",
        r'''
pub const FIXTURE: &str = r#"
pub fn fake() {}
pub struct Fake { pub x: i32, pub y: i32 }
"#;
// pub fn commented() {}
pub fn real_fn() -> i32 {
    let a = 1;
    let b = 2;
    a + b
}
#[cfg(
    feature = "x"
)]
#[non_exhaustive]
pub struct Marked {
    pub a: i32,
    pub b: i32,
    pub c: i32,
}
''',
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors._shared import _iter_public_functions, _iter_public_types
    from amussis.languages.rust.detectors.api import detect_future_proofing

    content = (tmp_path / "src/lib.rs").read_text()
    fn_names = {b.name for b in _iter_public_functions(content)}
    assert "fake" not in fn_names
    assert "commented" not in fn_names
    assert "real_fn" in fn_names
    type_blocks = {b.name: b for b in _iter_public_types(content)}
    assert "Fake" not in type_blocks
    assert "non_exhaustive" in type_blocks["Marked"].attrs

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_future_proofing(tmp_path)
    assert [e["name"] for e in entries] == []


def test_repr_packed_and_spaced_attrs_skip_future_proofing(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo-app"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "src/lib.rs",
        """
#[repr(C, packed)]
pub struct Packed {
    pub a: i32,
    pub b: i32,
    pub c: i32,
}
#[repr( C )]
pub struct Spaced {
    pub a: i32,
    pub b: i32,
    pub c: i32,
}
""",
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.api import detect_future_proofing

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_future_proofing(tmp_path)
    assert entries == []


# §10.2 error-boundary panic-path scope honestly names lock poisoning (+ plain unwrap in pub bodies)
def test_error_boundary_flags_plain_unwrap_and_names_lock_scope(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo-app"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "src/lib.rs",
        """
pub fn parse_it(s: &str) -> i32 {
    let v: i32 = s.parse().unwrap();
    let w = v + 1;
    w
}
pub fn locked() -> i32 {
    let guard = std::sync::Mutex::new(1).lock().unwrap();
    *guard
}
""",
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.api import detect_error_boundaries

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_error_boundaries(tmp_path)
    names = {e["name"] for e in entries}
    assert "panic_path::parse_it" in names
    assert "panic_path::locked" in names


# §10.3 member-crate tests corpus (crates/x/tests/)
def test_thread_safety_credits_member_crate_tests_dir(tmp_path):
    _write(
        tmp_path,
        "Cargo.toml",
        '[workspace]\nmembers = ["crates/x"]\nresolver = "2"\n',
    )
    _write(
        tmp_path,
        "crates/x/Cargo.toml",
        '[package]\nname = "demo-x"\nversion = "0.1.0"\nedition = "2021"\n',
    )
    _write(
        tmp_path,
        "crates/x/src/lib.rs",
        """
pub struct Handle {
    pub id: i32,
}
unsafe impl Send for Handle {}
""",
    )
    _write(
        tmp_path,
        "crates/x/tests/common.rs",
        "fn assert_it() { fn _check(_: &dyn Send) {} let _ = _check; }\n"
        "pub fn probe(h: &crate::Handle) { fn _s(_: &impl Send) {} _s(h); }\n",
    )
    # Stronger corpus marker: Send assertion naming the type nearby in a member test.
    _write(
        tmp_path,
        "crates/x/tests/contracts.rs",
        "use demo_x::Handle;\nfn assert_send() { fn _a(_: &dyn Send) {} _a(&Handle { id: 1 }); }\n",
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.api import detect_thread_safety_contracts

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_thread_safety_contracts(tmp_path)
    assert entries == []


# §10.4 feature hygiene: string masking + workspace/dev optional-dep credit
def test_feature_hygiene_ignores_feature_refs_inside_strings(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo-app"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "src/lib.rs",
        """
pub const DOC: &str = "cfg(feature = \\"ghost2\\")";
pub fn run() {}
""",
    )
    # Also raw string containing the shape (the reproduced FP form).
    _write(
        tmp_path,
        "src/extra.rs",
        'pub const RAW: &str = r#"cfg(feature = "ghost3")"#;\npub fn go() {}\n',
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.cargo_policy import detect_feature_hygiene

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_feature_hygiene(tmp_path)
    assert entries == []


def test_feature_hygiene_credits_workspace_and_dev_optional_deps(tmp_path):
    _write(
        tmp_path,
        "Cargo.toml",
        """
[workspace]
members = ["app"]
[workspace.dependencies]
foo = { path = "crates/foo", optional = true }
""",
    )
    _write(tmp_path, "crates/foo/Cargo.toml", '[package]\nname = "foo"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "app/Cargo.toml",
        """
[package]
name = "app"
version = "0.1.0"
[dependencies]
foo = { workspace = true }
[dev-dependencies]
bar = { path = "../crates/foo", optional = true }
[target.'cfg(unix)'.dependencies]
baz = { path = "../crates/foo", optional = true }
""",
    )
    _write(
        tmp_path,
        "app/src/lib.rs",
        '#[cfg(feature = "foo")]\npub fn a() {}\n'
        '#[cfg(feature = "bar")]\npub fn b() {}\n'
        '#[cfg(feature = "baz")]\npub fn c() {}\n',
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.cargo_policy import detect_feature_hygiene

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_feature_hygiene(tmp_path)
    assert entries == []


def test_feature_hygiene_flags_non_inherited_workspace_optional_dep(tmp_path):
    _write(
        tmp_path,
        "Cargo.toml",
        """
[workspace]
members = ["app"]
[workspace.dependencies]
foo = { path = "crates/foo", optional = true }
""",
    )
    _write(tmp_path, "crates/foo/Cargo.toml", '[package]\nname = "foo"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "app/Cargo.toml",
        '[package]\nname = "app"\nversion = "0.1.0"\n',
    )
    _write(
        tmp_path,
        "app/src/lib.rs",
        '#[cfg(feature = "foo")]\npub fn a() {}\n',
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.cargo_policy import detect_feature_hygiene

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_feature_hygiene(tmp_path)
    assert [e["name"] for e in entries] == ["foo"]


# §10.1 future_proofing gate: publishable+versioned only (real suppression).
# Entry tier=4 is a display label only; scoring policy derives from the
# catalog (tier 3), so no zero-weight claim is made here.
def test_future_proofing_gated_to_versioned_packages(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo-app"\n')
    _write(
        tmp_path,
        "src/lib.rs",
        """
pub struct Config {
    pub host: String,
    pub port: u16,
    pub tls: bool,
}
""",
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.api import detect_future_proofing

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_future_proofing(tmp_path)
    assert entries == []


def test_future_proofing_entries_are_tier4(tmp_path):
    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo-app"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "src/lib.rs",
        """
pub struct Config {
    pub host: String,
    pub port: u16,
    pub tls: bool,
}
""",
    )
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.detectors.api import detect_future_proofing

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_future_proofing(tmp_path)
    assert entries
    assert all(e["tier"] == 4 for e in entries)


# Cache soundness: no wrong hit after address reuse; stale files re-read
def test_masked_views_of_never_returns_wrong_hit_after_free(tmp_path):
    import gc

    from amussis.languages.rust._source_cache import clear_rust_text_cache, masked_views_of

    clear_rust_text_cache()
    first = "pub fn a() { let x = 1; }\n"
    _, masked_first = masked_views_of(first)
    assert "pub fn a" in masked_first
    del first
    gc.collect()
    second = "pub fn b() { let y = 2; }\n"
    assert len(second) == len("pub fn a() { let x = 1; }\n")
    _, masked_second = masked_views_of(second)
    assert "pub fn b" in masked_second
    clear_rust_text_cache()


def test_rust_text_cache_revalidates_stale_file(tmp_path):
    from amussis.base.discovery.source import file_cache_scope
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust._source_cache import clear_rust_text_cache, read_rust_text

    clear_rust_text_cache()
    target = _write(tmp_path, "src/lib.rs", "pub fn one() {}\n")
    with runtime_scope(RuntimeContext(project_root=tmp_path)), file_cache_scope():
        assert "one" in (read_rust_text(str(target)) or "")
        target.write_text("pub fn two() {}\n// padding to change size\n")
        assert "two" in (read_rust_text(str(target)) or "")
    clear_rust_text_cache()


# §9.3 signature wiring: config exposes extract_signature_functions and
# phase_signature (shared) prefers it, so 1-line accessors reach signatures.
def test_signature_extractor_registered_and_includes_short_accessors(tmp_path, monkeypatch):
    import amussis.languages.rust.extractors as extractors_mod
    from amussis.languages.rust import RustConfig

    _write(tmp_path, "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
    _write(
        tmp_path,
        "src/lib.rs",
        """
pub struct S { v: i32 }
impl S {
    pub fn value(&self) -> i32 { self.v }
}
pub fn big(x: i32) -> i32 {
    let a = x + 1;
    let b = a + 1;
    b
}
""",
    )
    monkeypatch.setattr(extractors_mod, "is_available", lambda: False)
    config = RustConfig()
    assert config.extract_signature_functions is not None
    sig_names = {fn.name for fn in config.extract_signature_functions(tmp_path)}
    dup_names = {fn.name for fn in config.extract_functions(tmp_path)}
    assert "value" in sig_names
    assert "big" in sig_names
    assert "value" not in dup_names


# §9.3 short accessors visible via the unfiltered extractor contract
def test_short_accessors_included_in_all_functions_variant(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        """
pub struct S { v: i32 }
impl S {
    pub fn value(&self) -> i32 { self.v }
}
""",
    )
    from amussis.languages.rust.extractors import extract_all_rust_functions

    names = {fn.name for fn in extract_all_rust_functions(str(filepath))}
    assert "value" in names


# §11.5 braced use-tree aliases expand per item
def test_expand_use_tree_alias_inside_braces():
    specs = iter_use_specs("use foo::{bar as baz, qux};\n")
    assert specs == ["foo::bar", "foo::qux"]
    specs_glob_alias = iter_use_specs("use std::io::{Read as _, Write};\n")
    assert specs_glob_alias == ["std::io::Read", "std::io::Write"]
