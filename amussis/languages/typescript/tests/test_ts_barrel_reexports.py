"""Tests for TypeScript barrel re-export chain resolution."""

from __future__ import annotations

from amussis.languages.typescript import test_coverage as ts_cov


def _write(root, relative_path, content):
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return str(path)


def test_synthetic_monorepo_two_hop_barrel_chain_resolves_leaf(tmp_path):
    """index.ts -> lib/index.ts -> impl.ts credits the leaf module.

    Monorepo barrels chain; the engine expands barrels from a single scan, so
    a one-hop resolver left the leaf behind the chain flagged transitive_only.
    Synthetic fixture: this worktree contains no real .ts project, so chain
    shapes are covered by constructed trees only.
    """
    impl = _write(tmp_path, "src/lib/impl.ts", "export const impl = 1;\n")
    lib_barrel = _write(tmp_path, "src/lib/index.ts", "export * from './impl';\n")
    root_barrel = _write(tmp_path, "src/index.ts", "export * from './lib';\n")

    result = ts_cov.resolve_barrel_reexports(
        root_barrel, {impl, lib_barrel, root_barrel}
    )

    assert impl in result
    assert lib_barrel in result


def test_synthetic_monorepo_mixed_intermediate_barrel_chain_resolves_leaf(tmp_path):
    """An intermediate barrel with its own logic still forwards its re-exports.

    Synthetic monorepo fixture — see the two-hop test above.
    """
    impl = _write(tmp_path, "src/lib/impl.ts", "export const impl = 1;\n")
    lib_barrel = _write(
        tmp_path,
        "src/lib/index.ts",
        "export * from './impl';\nexport function libHelper(): number {\n"
        "  return 2;\n}\n",
    )
    root_barrel = _write(tmp_path, "src/index.ts", "export * from './lib';\n")

    result = ts_cov.resolve_barrel_reexports(
        root_barrel, {impl, lib_barrel, root_barrel}
    )

    assert impl in result


def test_synthetic_monorepo_barrel_cycle_terminates(tmp_path):
    """Mutually re-exporting barrels resolve without looping.

    Synthetic monorepo fixture — see the two-hop test above.
    """
    a = _write(tmp_path, "src/a/index.ts", "export * from '../b';\n")
    b = _write(tmp_path, "src/b/index.ts", "export * from '../a';\n")

    result = ts_cov.resolve_barrel_reexports(a, {a, b})

    assert result == {a, b}


def test_synthetic_monorepo_chain_stops_at_non_barrel_module(tmp_path):
    """Only barrel basenames forward re-exports; a helper's re-export is a leaf.

    The resolver follows explicit re-export statements from barrel files. A
    regular module that happens to re-export something is credited itself but
    is not traversed, keeping the closure to the barrel chain. Synthetic
    monorepo fixture — see the two-hop test above.
    """
    deep = _write(tmp_path, "src/deep.ts", "export const deep = 1;\n")
    helper = _write(tmp_path, "src/helper.ts", "export * from './deep';\n")
    barrel = _write(tmp_path, "src/index.ts", "export * from './helper';\n")

    result = ts_cov.resolve_barrel_reexports(barrel, {deep, helper, barrel})

    assert helper in result
    assert deep not in result


def test_commented_out_block_reexport_not_credited(tmp_path):
    """A re-export inside a multi-line block comment credits nothing.

    Regression: TS_REEXPORT_RE ran on raw content, so the quoted specifier in
    ``/*\\nexport { a } from './x'\\n*/`` falsely credited x.ts.
    """
    x = _write(tmp_path, "src/x.ts", "export const a = 1;\n")
    barrel = _write(
        tmp_path,
        "src/index.ts",
        "/*\nexport { a } from './x'\n*/\nexport const real = 1;\n",
    )

    result = ts_cov.resolve_barrel_reexports(barrel, {x, barrel})

    assert x not in result


def test_commented_out_indented_star_reexport_not_credited(tmp_path):
    """Indented ``export * from`` inside a block comment credits nothing."""
    x = _write(tmp_path, "src/x.ts", "export const a = 1;\n")
    barrel = _write(
        tmp_path,
        "src/index.ts",
        "/*\n  export * from './x'\n*/\nexport const real = 1;\n",
    )

    result = ts_cov.resolve_barrel_reexports(barrel, {x, barrel})

    assert x not in result


def test_real_export_after_line_comment_still_credited(tmp_path):
    """A `//` comment does not suppress the real re-export on the next line."""
    real = _write(tmp_path, "src/real.ts", "export const b = 2;\n")
    barrel = _write(
        tmp_path,
        "src/index.ts",
        "// export { a } from './x'\nexport * from './real';\n",
    )

    result = ts_cov.resolve_barrel_reexports(barrel, {real, barrel})

    assert real in result
