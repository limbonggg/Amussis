"""Regression tests for Ruby and Lua unused-import detection.

Both languages load modules with ``require``, and both have an idiomatic form
the detector previously could not see:

  ruby  the import query captured the method identifier instead of the call
        node, so ``captures["import"]`` was always None and the analyzer
        discarded every match — the phase was structurally dead.
  lua   the query captured the call but declared no binding hook, so
        ``local helper = require("helper")`` left ``helper`` in the searched
        text and the import matched its own declaration.

Luau is the reference sibling: it captures the whole call as ``@import`` and
supplies ``luau_import_binding``, and it caught both forms. These tests pin
the two fixed forms, the negatives that keep the detector from over-reporting,
and the shared contract every spec's ``import_query`` must satisfy.

Bringing the detector live also exposed two ways a *correct* query still
reports a used import as unused, so they are pinned here too: a module path
whose conventional constant differs in case from the path leaf
(``require "helper"`` → ``Helper``), and a body cut taken at byte offsets from
decoded text, which misaligns on any multi-byte character ahead of the import.
"""

from __future__ import annotations

import textwrap

import pytest

from amussis.languages._framework.treesitter import is_available

pytestmark = [
    pytest.mark.skipif(
        not is_available(), reason="tree-sitter-language-pack not installed"
    ),
    # The parse cache confines reads to the project root; the fixture tree is
    # that root here, exactly as it is for a real scan.
    pytest.mark.usefixtures("set_project_root"),
]


def _detect(tmp_path, spec, filename: str, contents: str):
    from amussis.languages._framework.treesitter.analysis.unused_imports import (
        detect_unused_imports,
    )

    module = tmp_path / filename
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text(textwrap.dedent(contents).lstrip(), encoding="utf-8")
    entries, _ = detect_unused_imports([str(module)], spec, scan_path=str(tmp_path))
    return entries


def _ruby(tmp_path, contents: str):
    from amussis.languages._framework.treesitter.specs.scripting import RUBY_SPEC

    return _detect(tmp_path, RUBY_SPEC, "main.rb", contents)


def _ruby_raw(tmp_path, data: bytes, filename: str = "main.rb"):
    """Ruby detection on exact bytes — for inputs a ``write_text`` call cannot
    express faithfully (a BOM, or a legacy encoding)."""
    from amussis.languages._framework.treesitter.analysis.unused_imports import (
        detect_unused_imports,
    )
    from amussis.languages._framework.treesitter.specs.scripting import RUBY_SPEC

    module = tmp_path / filename
    module.write_bytes(data)
    entries, _ = detect_unused_imports([str(module)], RUBY_SPEC, scan_path=str(tmp_path))
    return entries


def _lua(tmp_path, contents: str):
    from amussis.languages._framework.treesitter.specs.scripting import LUA_SPEC

    return _detect(tmp_path, LUA_SPEC, "main.lua", contents)


def _luau(tmp_path, contents: str):
    from amussis.languages._framework.treesitter.specs.scripting import LUAU_SPEC

    return _detect(tmp_path, LUAU_SPEC, "main.luau", contents)


# ── Ruby: the forms the dead query could never reach ──────────────────────


def test_ruby_bare_require_is_flagged(tmp_path):
    """`require "helper"` with no later reference — the phase was fully dead."""
    assert [(e["line"], e["name"]) for e in _ruby(tmp_path, """
        require "helper"

        def uses_nothing(x)
          x + 1
        end
        """)] == [(1, "helper")]


def test_ruby_require_relative_is_flagged(tmp_path):
    assert [(e["line"], e["name"]) for e in _ruby(tmp_path, """
        require_relative "helper"

        def uses_nothing(x)
          x + 1
        end
        """)] == [(1, "helper")]


def test_ruby_bound_require_reports_the_binding_not_the_path(tmp_path):
    """`HELPER = require("helper")` binds HELPER; that is the name at risk."""
    assert [(e["line"], e["name"]) for e in _ruby(tmp_path, """
        HELPER = require("helper")

        def uses_nothing(x)
          x + 1
        end
        """)] == [(1, "HELPER")]


def test_ruby_nested_module_path_reports_the_leaf(tmp_path):
    assert [(e["name"],) for e in _ruby(tmp_path, """
        require "models/user"

        def uses_nothing(x)
          x + 1
        end
        """)] == [("user",)]


def test_ruby_single_quoted_require_is_flagged(tmp_path):
    """The query must not depend on the quote character."""
    assert [(e["name"],) for e in _ruby(tmp_path, """
        require 'helper'

        def uses_nothing(x)
          x + 1
        end
        """)] == [("helper",)]


def test_ruby_require_inside_a_method_body_is_flagged(tmp_path):
    """A require is an import wherever it sits, not only at the top level."""
    assert [(e["line"], e["name"]) for e in _ruby(tmp_path, """
        def load
          require "inner"
          1
        end
        """)] == [(2, "inner")]


def test_ruby_one_of_two_requires_is_flagged(tmp_path):
    """Per-import granularity: the used require must not mask the dead one."""
    assert [(e["line"], e["name"]) for e in _ruby(tmp_path, """
        require "used_mod"
        require "dead_mod"

        used_mod.go
        """)] == [(2, "dead_mod")]


# ── Ruby: the negatives that keep it honest ───────────────────────────────


def test_ruby_require_consumed_via_camelized_constant_is_not_flagged(tmp_path):
    """`require "helper"` loads a file that defines ``Helper`` — the path name
    ``helper`` never reappears, so a single case-sensitive search reported this
    as unused. The regression the newly-live detector introduced."""
    assert _ruby(tmp_path, """
        require "helper"

        Helper.help(1)
        """) == []


def test_ruby_require_consumed_via_snake_call_is_not_flagged(tmp_path):
    assert _ruby(tmp_path, """
        require "helper"

        helper(1)
        """) == []


def test_ruby_multi_word_module_camelize_is_not_flagged(tmp_path):
    """`require "user_profile"` loads a file defining ``UserProfile``."""
    assert _ruby(tmp_path, """
        require "user_profile"

        UserProfile.new
        """) == []


def test_ruby_multi_word_module_without_its_constant_is_flagged(tmp_path):
    """The variant search must not suppress the finding when neither spelling
    appears — reported under the path name it was derived from."""
    assert [(e["name"],) for e in _ruby(tmp_path, """
        require "user_profile"

        def uses_nothing(x)
          x
        end
        """)] == [("user_profile",)]


def test_ruby_explicit_binding_is_never_rescued_by_a_path_variant(tmp_path):
    """The variant hook is for path-derived names only.

    ``HELPER = require("helper")`` binds ``HELPER`` exactly; a lowercase
    ``helper`` call in the body is a *different* identifier and must not mark
    the binding used. Widening variants to bound names would silently suppress
    a genuine finding.
    """
    assert [(e["name"],) for e in _ruby(tmp_path, """
        HELPER = require("helper")

        helper(1)
        """)] == [("HELPER",)]


def test_ruby_already_capitalised_leaf_used_is_not_flagged(tmp_path):
    """A path whose leaf is already the constant gains no second spelling."""
    assert _ruby(tmp_path, """
        require "Helper"

        Helper.go
        """) == []


def test_ruby_already_capitalised_leaf_unused_is_flagged(tmp_path):
    assert [(e["name"],) for e in _ruby(tmp_path, """
        require "Helper"

        def uses_nothing(x)
          x
        end
        """)] == [("Helper",)]


def test_ruby_hyphenated_path_gains_no_unrepresentable_variant(tmp_path):
    """`require "foo-bar"` camelises to `Foo-bar`, which the hyphen makes
    unrepresentable as a Ruby identifier. Searching it is not merely useless: a
    file that happens to contain that text in a string or comment would have
    its dead require silently suppressed."""
    from amussis.languages._framework.treesitter.analysis.import_bindings import (
        ruby_import_name_variants,
    )

    assert ruby_import_name_variants("foo-bar") == ["foo-bar"]
    assert ruby_import_name_variants("open-uri") == ["open-uri"]
    assert ruby_import_name_variants("a.b") == ["a.b"]
    assert [e["name"] for e in _ruby(tmp_path, '''
        require "foo-bar"

        MSG = "see Foo-bar for details"
        ''')] == ["foo-bar"]


def test_ruby_hyphenated_stdlib_still_maps_through_the_table(tmp_path):
    """Declining the junk variant must not lose the real spelling — `open-uri`
    patches ``OpenURI``, which the convention table supplies."""
    assert _ruby(tmp_path, """
        require "open-uri"

        URI.open("https://example.test")
        """) == []
    assert [e["name"] for e in _ruby(tmp_path, """
        require "open-uri"

        def uses_nothing(x)
          x
        end
        """)] == ["open-uri"]


def test_ruby_bom_prefixed_file_keeps_the_body_cut_aligned(tmp_path):
    """A UTF-8 BOM is three bytes but decodes to one character, so slicing the
    *decoded* text at tree-sitter's byte offsets dropped the two characters
    after the import — `Helper` lost its `He` and the require looked unused."""
    assert _ruby_raw(tmp_path, '\ufeffrequire "helper"\nHelper.go\n'.encode()) == []
    # The fix must not become "skip BOM files": a genuinely unused require in a
    # BOM-prefixed file is still reported.
    assert [e["name"] for e in _ruby_raw(tmp_path, (
        '\ufeffrequire "dead_mod"\ndef uses_nothing(x)\n  x\nend\n').encode()
    )] == ["dead_mod"]


def test_ruby_multibyte_text_before_an_import_keeps_the_cut_aligned(tmp_path):
    """Any multi-byte character ahead of the import shifts every byte offset,
    not only a BOM — accented comments are ordinary source."""
    assert _ruby(tmp_path, """
        # café 🎉

        require "helper"

        Helper.go
        """) == []


def test_ruby_dynamic_require_is_not_flagged(tmp_path):
    """`require "mods/#{name}"` picks the module at runtime; the literal prefix
    `mods` is not a module anyone references, so reporting it is a guaranteed
    false "unused"."""
    assert _ruby(tmp_path, """
        require "mods/#{name}"

        def uses_nothing(x)
          x
        end
        """) == []


def test_ruby_interpolation_node_is_what_the_guard_matches():
    """The dynamic-require guard keys on the node type name, so a grammar bump
    that renames it would turn the guard into a silent no-op and bring the false
    positive back. This pins the observed shape: a dynamic path has an
    ``interpolation`` DESCENDANT (nested inside the string, not a direct child of
    the call), a static path has none."""
    from amussis.languages._framework.treesitter.analysis.extractors import _get_parser

    parser, _language = _get_parser("ruby")

    def node_types(source: bytes) -> set[str]:
        tree = parser.parse(source)
        found: set[str] = set()

        def walk(node) -> None:
            found.add(node.type)
            for child in node.children:
                walk(child)

        walk(tree.root_node)
        return found

    dynamic = node_types(b'require "mods/#{name}"\n')
    assert "interpolation" in dynamic, sorted(dynamic)
    assert "interpolation" not in node_types(b'require "helper"\n')


def test_ruby_bound_dynamic_require_is_still_checked(tmp_path):
    """A binding is a real identifier whatever the path resolved to, so the
    dynamic path must not exempt the assignment from the unused check."""
    assert [e["name"] for e in _ruby(tmp_path, """
        X = require "mods/#{name}"

        def uses_nothing(y)
          y
        end
        """)] == ["X"]


def test_ruby_used_binding_is_not_flagged(tmp_path):
    assert _ruby(tmp_path, """
        HELPER = require("helper")

        HELPER.help(1)
        """) == []


def test_ruby_plain_string_call_is_not_an_import(tmp_path):
    """An unconstrained query would report `puts "..."` as an unused import."""
    assert _ruby(tmp_path, """
        puts "not an import"

        def uses_nothing(x)
          x + 1
        end
        """) == []


def test_ruby_stdlib_constant_counts_as_a_use(tmp_path):
    """`require "json"` defines JSON, never a lowercase `json` reference."""
    assert _ruby(tmp_path, """
        require "json"

        JSON.parse("{}")
        """) == []


def test_ruby_stdlib_without_its_constant_is_still_flagged(tmp_path):
    """The convention table must not suppress the finding outright."""
    assert [(e["name"],) for e in _ruby(tmp_path, """
        require "json"

        def uses_nothing(x)
          x + 1
        end
        """)] == [("json",)]


def test_ruby_namespaced_stdlib_constant_counts_as_a_use(tmp_path):
    assert _ruby(tmp_path, """
        require "net/http"

        Net::HTTP.get(URI("http://x"))
        """) == []


def test_ruby_open_uri_maps_to_uri_open(tmp_path):
    """The file name and the constant it patches do not camelise together."""
    assert _ruby(tmp_path, """
        require "open-uri"

        URI.open("http://x")
        """) == []


def test_ruby_ivar_assignment_falls_back_to_the_path(tmp_path):
    """`@x = require "mod"` binds a name `\\b@x\\b` can never match, so the
    module path is the only searchable name."""
    assert [(e["name"],) for e in _ruby(tmp_path, """
        @x = require "mod"

        def uses_nothing(y)
          y
        end
        """)] == [("mod",)]


def test_ruby_require_whose_value_an_expression_consumes_is_checked(tmp_path):
    """`require` returns true/false, so an expression position still leaves the
    module itself unreferenced."""
    assert [(e["name"],) for e in _ruby(tmp_path, """
        foo(require "arg")
        """)] == [("arg",)]


# ── Lua: the idiomatic binding form ───────────────────────────────────────


def test_lua_local_binding_is_flagged(tmp_path):
    """`local helper = require(...)` — the form lua was blind to."""
    assert [(e["line"], e["name"]) for e in _lua(tmp_path, """
        local helper = require("lib.helper")

        function uses_nothing(x)
          return x + 1
        end
        """)] == [(1, "helper")]


def test_lua_relative_binding_is_flagged(tmp_path):
    assert [(e["name"],) for e in _lua(tmp_path, """
        local helper = require("./helper")

        function uses_nothing(x)
          return x + 1
        end
        """)] == [("helper",)]


def test_lua_bare_require_still_is_flagged(tmp_path):
    """The form lua already caught must survive the binding hook."""
    assert [(e["name"],) for e in _lua(tmp_path, """
        require("lib.helper")

        function uses_nothing(x)
          return x + 1
        end
        """)] == [("helper",)]


def test_lua_plain_reassignment_is_flagged(tmp_path):
    """`h = require(...)` binds without `local`."""
    assert [(e["name"],) for e in _lua(tmp_path, """
        h = require("lib.h")

        return 1
        """)] == [("h",)]


def test_lua_require_in_a_block_is_flagged(tmp_path):
    assert [(e["name"],) for e in _lua(tmp_path, """
        if c then
          require("lib.ifmod")
        end
        """)] == [("ifmod",)]


def test_lua_multi_assignment_pairs_each_binding(tmp_path):
    """`local a, b = require("x"), require("y")` checks each name at its own
    position, so only the unreferenced one is reported."""
    assert [(e["name"],) for e in _lua(tmp_path, """
        local a, b = require("lib.x"), require("lib.y")

        a.use()
        """)] == [("b",)]


def test_lua_used_binding_is_not_flagged(tmp_path):
    assert _lua(tmp_path, """
        local helper = require("lib.helper")

        helper.run()
        """) == []


def test_lua_dotted_path_use_is_not_flagged(tmp_path):
    assert _lua(tmp_path, """
        local json = require("libs.json")

        json.encode({})
        """) == []


def test_lua_underscore_binding_is_not_flagged(tmp_path):
    """A leading underscore is the deliberate-unreferenced annotation."""
    assert _lua(tmp_path, """
        local _helper = require("lib.helper")

        return 1
        """) == []


def test_lua_require_in_a_table_constructor_is_not_flagged(tmp_path):
    """Its value is consumed by the table, so nothing binds it."""
    assert _lua(tmp_path, """
        local t = { require("lib.a") }

        return t
        """) == []


def test_lua_require_as_a_call_argument_is_not_flagged(tmp_path):
    assert _lua(tmp_path, """
        foo(require("lib.arg"))
        """) == []


def test_lua_returned_require_is_not_flagged(tmp_path):
    assert _lua(tmp_path, """
        return require("lib.ret")
        """) == []


def test_lua_print_message_is_not_an_import(tmp_path):
    """An unconstrained query reports every string-valued call as an import."""
    assert _lua(tmp_path, """
        print("hello")

        function f(x)
          return x
        end
        """) == []


def test_lua_assert_message_is_not_an_import(tmp_path):
    assert _lua(tmp_path, """
        local ok = check(x)
        assert(ok, "value must be set")
        """) == []


# ── Luau: the reference sibling, unchanged ────────────────────────────────


def test_luau_binding_form_is_still_caught(tmp_path):
    assert [(e["name"],) for e in _luau(tmp_path, """
        local helper = require("lib.helper")

        function uses_nothing(x): number
          return x + 1
        end
        """)] == [("helper",)]


def test_luau_string_call_is_not_an_import(tmp_path):
    assert _luau(tmp_path, """
        print("hello")
        """) == []


# ── The capture contract defect G broke ───────────────────────────────────


def test_every_import_query_captures_the_import_node():
    """The analyzer discards a match with no ``@import`` capture.

    Ruby was the one spec in the registry that declared an ``import_query``
    without capturing the import node, which made its unused-import phase
    structurally dead while ``capabilities.py`` still advertised import
    analysis. This walks the whole registry so a second spec cannot fall
    through the same way.
    """
    from amussis.languages._framework.treesitter import get_spec, list_specs

    dead = []
    for name in list_specs():
        spec = get_spec(name)
        if spec is None or not spec.import_query:
            continue
        if "@import" not in spec.import_query:
            dead.append(name)
    assert dead == [], f"import_query without an @import capture: {dead}"


def test_ruby_and_lua_declare_import_bindings():
    """Both load modules into a name the path heuristic cannot derive."""
    from amussis.languages._framework.treesitter.specs.scripting import (
        LUA_SPEC,
        RUBY_SPEC,
    )

    assert RUBY_SPEC.import_binding is not None
    assert LUA_SPEC.import_binding is not None


def test_import_name_variants_hook_is_opt_in_per_spec():
    """The multi-spelling search is a deliberate exception, not a default.

    ``import_name_variants`` widens the "is this name used?" test, so a spec that
    sets it can only ever *lose* findings — never gain them. Every other spec's
    tests pin the exact single-name search, so widening the hook onto one of them
    would silently suppress real unused imports there. This pins the set to the
    one language whose load convention translates case.
    """
    from amussis.languages._framework.treesitter import get_spec, list_specs

    widened = []
    for name in list_specs():
        spec = get_spec(name)
        if spec is None:
            continue
        if getattr(spec, "import_name_variants", None) is not None:
            widened.append(name)
    assert widened == ["ruby"], (
        f"import_name_variants is set for {widened}; it suppresses findings, so "
        "each new spec needs its own boundary tests"
    )


def test_ruby_import_analysis_capability_claim_holds(tmp_path):
    """`capabilities.py` advertises "import analysis" from the dep graph alone;
    the unused-import half must actually report for the claim to be true."""
    from amussis.languages import get_lang
    from amussis.languages._framework.generic_support.capabilities import (
        capability_report,
    )

    for lang in ("ruby", "lua"):
        cfg = get_lang(lang)
        present, _missing = capability_report(cfg)
        assert any("import analysis" in p for p in present), lang
        entries = (
            _ruby(tmp_path / lang, """
                require "helper"

                def uses_nothing(x)
                  x + 1
                end
                """)
            if lang == "ruby"
            else _lua(tmp_path / lang, """
                local helper = require("lib.helper")

                function uses_nothing(x)
                  return x + 1
                end
                """)
        )
        assert entries, f"{lang} advertises import analysis but reports nothing"
