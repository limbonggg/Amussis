"""Tests for amussis.languages.typescript.fixers — all fixer modules.

Covers: __init__, common, imports, vars, logs, params, if_chain, useeffect.
"""

import textwrap

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
import amussis.languages.typescript.fixers as fixers_pkg
import amussis.languages.typescript.fixers.syntax_scan as syntax_scan
from amussis.languages.typescript.fixers import __all__
from amussis.languages.typescript.fixers.fixer_io import apply_fixer
from amussis.languages.typescript.fixers.if_chain import (
    fix_empty_if_chain,
)
from amussis.languages.typescript.fixers.imports import fix_unused_imports
from amussis.languages.typescript.fixers.initializer import (
    InitializerDisposition,
    as_expression_statement,
    classify_initializer,
)
from amussis.languages.typescript.fixers.logs import fix_debug_logs
from amussis.languages.typescript.fixers.params import (
    _is_param_context,
    fix_unused_params,
)
from amussis.languages.typescript.fixers.syntax_scan import (
    BracelessControlIndex,
    CodeMask,
    LITERAL_SENTINEL,
    collapse_blank_lines,
    extract_body_between_braces,
    find_balanced_end,
    is_braceless_control_body,
    mask_code,
    tokenize_code,
)
from amussis.languages.typescript.fixers.useeffect import fix_dead_useeffect
from amussis.languages.typescript.fixers.vars import fix_unused_vars


@pytest.fixture(autouse=True)
def _tmp_as_project_root(tmp_path):
    """Fixer entries name files under tmp_path; treat that tree as the root."""
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        yield tmp_path


class TestFixerInit:
    """Tests for the fixers __init__.py loader."""

    def test_all_exports_present(self):
        """__all__ lists all expected fixer functions."""
        expected = [
            "fix_debug_logs",
            "fix_unused_imports",
            "fix_unused_vars",
            "fix_unused_params",
            "fix_dead_useeffect",
            "fix_empty_if_chain",
        ]
        assert set(__all__) == set(expected)

    def test_every_export_resolves_to_the_same_function_as_its_submodule(self):
        """`from ...fixers import <name>` must yield the real submodule function.

        The package resolves fixers through a lazy `__getattr__` keyed by
        `_EXPORT_MODULES`; a name in `__all__` with a wrong or missing module
        path breaks the public import for consumers while the direct submodule
        imports above keep working. Identity (not callability) is what pins the
        mapping to the right function.
        """
        expected = {
            "fix_debug_logs": fix_debug_logs,
            "fix_unused_imports": fix_unused_imports,
            "fix_unused_vars": fix_unused_vars,
            "fix_unused_params": fix_unused_params,
            "fix_dead_useeffect": fix_dead_useeffect,
            "fix_empty_if_chain": fix_empty_if_chain,
        }

        for name in fixers_pkg.__all__:
            assert getattr(fixers_pkg, name) is expected[name]

    def test_unknown_attribute_raises_attribute_error(self):
        with pytest.raises(AttributeError):
            getattr(fixers_pkg, "fix_nonexistent_thing")


class TestCommonFindBalancedEnd:
    """Tests for find_balanced_end()."""

    def test_single_line_parens(self):
        """Balanced parens on a single line returns that line index."""
        lines = ["foo(bar)\n"]
        assert find_balanced_end(lines, 0, track="parens") == 0

    def test_multiline_parens(self):
        """Parens spanning multiple lines returns the closing line."""
        lines = ["foo(\n", "  bar,\n", "  baz\n", ")\n"]
        assert find_balanced_end(lines, 0, track="parens") == 3

    def test_braces_tracking(self):
        """Brace tracking returns line of closing brace."""
        lines = ["if (x) {\n", "  return 1;\n", "}\n"]
        assert find_balanced_end(lines, 0, track="braces") == 2

    def test_nested_braces(self):
        """Nested braces are properly tracked."""
        lines = ["function f() {\n", "  if (x) {\n", "    return 1;\n", "  }\n", "}\n"]
        assert find_balanced_end(lines, 0, track="braces") == 4

    def test_string_escaping(self):
        """Brackets inside string literals are ignored."""
        lines = ["foo('not a (' + bar)\n"]
        assert find_balanced_end(lines, 0, track="parens") == 0

    def test_comment_marker_inside_string_is_ignored(self):
        """Comment delimiters inside string literals do not hide later brackets."""
        lines = ["foo('/*', bar)\n"]
        assert find_balanced_end(lines, 0, track="parens") == 0

    def test_multiline_string_comment_marker_is_ignored(self):
        """Multiline calls can contain comment delimiters in string arguments."""
        lines = ["console.log(\n", "  '/*',\n", "  value\n", ")\n"]
        assert find_balanced_end(lines, 0, track="parens") == 3

    def test_line_comment_brackets_are_ignored(self):
        """Brackets inside line comments are ignored."""
        lines = ["console.log( // ))\n", "  value\n", ")\n"]
        assert find_balanced_end(lines, 0, track="parens") == 2

    def test_block_comment_braces_are_ignored(self):
        """Braces inside block comments are ignored."""
        lines = ["if (x) {\n", "  /* }} */\n", "  return 1;\n", "}\n"]
        assert find_balanced_end(lines, 0, track="braces") == 3

    def test_returns_none_when_unbalanced(self):
        """Returns None if braces never balance."""
        lines = ["foo(\n", "  bar\n"]
        assert find_balanced_end(lines, 0, track="parens") is None


class TestCommonExtractBody:
    """Tests for extract_body_between_braces()."""

    def test_simple_body(self):
        """Extracts content between first { and matching }."""
        text = "function f() { return 1; }"
        body = extract_body_between_braces(text)
        assert body.strip() == "return 1;"

    def test_search_after(self):
        """search_after skips to content after the marker."""
        text = "const f = () => { return 42; }"
        body = extract_body_between_braces(text, search_after="=>")
        assert body.strip() == "return 42;"

    def test_nested_braces(self):
        """Nested braces are handled correctly."""
        text = "function f() { if (x) { return 1; } return 2; }"
        body = extract_body_between_braces(text)
        assert "if (x)" in body
        assert "return 2;" in body

    def test_comments_do_not_end_body(self):
        """Braces inside comments do not terminate body extraction."""
        text = "const f = () => { /* } */ return 42; }"
        body = extract_body_between_braces(text, search_after="=>")
        assert body is not None
        assert "return 42;" in body

    def test_comment_marker_inside_string_does_not_hide_body_end(self):
        """Comment delimiters inside strings do not hide later body braces."""
        text = 'const f = () => { return "/*"; }'
        body = extract_body_between_braces(text, search_after="=>")
        assert body is not None
        assert 'return "/*";' in body

    def test_no_braces_returns_none(self):
        """Returns None if no braces are present."""
        assert extract_body_between_braces("no braces here") is None

    def test_search_after_not_found_returns_none(self):
        """Returns None if search_after marker not found."""
        assert extract_body_between_braces("no marker", search_after="=>") is None


class TestCommonCollapseBlankLines:
    """Tests for collapse_blank_lines()."""

    def test_removes_indices(self):
        """Lines at specified indices are removed."""
        lines = ["a\n", "b\n", "c\n"]
        result = collapse_blank_lines(lines, removed_indices={1})
        assert result == ["a\n", "c\n"]

    def test_collapses_double_blanks(self):
        """Consecutive blank lines are collapsed to one."""
        lines = ["a\n", "\n", "\n", "b\n"]
        result = collapse_blank_lines(lines)
        assert result == ["a\n", "\n", "b\n"]

    def test_no_indices_still_collapses(self):
        """Even without removed_indices, double blanks are collapsed."""
        lines = ["x\n", "\n", "\n", "\n", "y\n"]
        result = collapse_blank_lines(lines)
        assert result == ["x\n", "\n", "y\n"]


class TestMaskCode:
    """Tests for mask_code() lexical masking."""

    def test_masks_regex_literal_and_consumes_flags(self):
        """A regex literal and its flags become one sentinel token."""
        masked = mask_code("const re = /ab+c/gi;\nconst ratio = 1 / 2;\n")
        assert isinstance(masked, CodeMask)
        assert masked.text == (
            f"const re = {LITERAL_SENTINEL};\n"
            "const ratio = 1 / 2;\n"
        )

    def test_reports_lexical_flags(self):
        """Open comments, tagged templates and interpolations are reported."""
        masked = mask_code(
            "const msg = tag`hi ${name}`;\nconst open = /* pending"
        )
        assert isinstance(masked, CodeMask)
        assert masked.open_block_comment is True
        assert masked.tagged_template is True
        assert masked.template_interpolation is True

    def test_preserves_division_operator(self):
        """Division slashes are not mistaken for regex literals."""
        assert mask_code("total / count").text == "total / count"
        assert mask_code("(a + b) / 2").text == "(a + b) / 2"

    def test_sentinel_cannot_collide_with_source_identifier(self):
        """The mask sentinel is not a valid identifier and leaves _lit alone."""
        assert LITERAL_SENTINEL == "\x00lit"
        assert not LITERAL_SENTINEL.isidentifier()
        assert mask_code("_lit").text == "_lit"

    def test_multiline_literal_keeps_sentinel_on_each_line(self):
        """Continuation lines of a multiline literal still carry code."""
        text = "const t = `one\ntwo\nthree`;\nnext();\n"
        masked_lines = mask_code(text).text.splitlines(keepends=True)
        assert len(masked_lines) == len(text.splitlines(keepends=True))
        assert all(LITERAL_SENTINEL in line for line in masked_lines[:3])

    def test_preserves_splitline_separators_for_line_alignment(self):
        """Masking preserves every separator str.splitlines recognizes."""
        text = "const a = 'x\vy';\n// note\u2028tail\n"
        original_lines = text.splitlines(keepends=True)
        masked_lines = mask_code(text).text.splitlines(keepends=True)
        assert len(masked_lines) == len(original_lines)
        assert "\x0b" in masked_lines[0]
        assert "\u2028" in masked_lines[2]
        assert masked_lines[3] == "tail\n"

    def test_masks_nested_templates_and_regex_in_interpolation(self):
        """Nested substitutions and regex literals stay inside one token."""
        nested = "const a = `outer ${`inner ${value}`}`;\n"
        assert mask_code(nested).text == f"const a = {LITERAL_SENTINEL};\n"
        regex = "if (`${/\\{/.test(value)}`)\nnext();\n"
        masked = mask_code(regex)
        assert masked.template_interpolation is True
        assert masked.text == f"if ({LITERAL_SENTINEL})\nnext();\n"

    def test_unclosed_quote_does_not_mask_following_lines(self):
        """A JSX apostrophe only drops its opener, not later code lines."""
        text = "const el = <p>Don't</p>\nif (ready)\nnext();\n"
        masked = mask_code(text).text
        assert "if (ready)" in masked
        assert "next();" in masked

    def test_cr_only_line_comment_ends_at_carriage_return(self):
        """Line comments stop at CR as well as LF."""
        assert mask_code("// note\rx").text.endswith("x")
        tokens = tokenize_code("// note\rx")
        assert [token.text for token in tokens] == ["x"]


class TestIsBracelessControlBody:
    """Tests for is_braceless_control_body()."""

    @pytest.mark.parametrize(
        ("lines", "index"),
        [
            pytest.param(
                ["for (let i = 0;\n", "  i < 3;\n", "  i++)\n", "  body();\n"],
                3,
                id="multiline-for-semicolons",
            ),
            pytest.param(
                ["if /* c */ (ready)\n", "  body();\n"],
                1,
                id="comment-between-keyword-and-paren",
            ),
            pytest.param(
                ["if // note\n", "(ready)\n", "  body();\n"],
                2,
                id="line-comment-between-keyword-and-paren",
            ),
            pytest.param(
                ["if\n", "(ready)\n", "  body();\n"],
                2,
                id="newline-between-keyword-and-paren",
            ),
            pytest.param(
                ["setup(); if (ready)\n", "  body();\n"],
                1,
                id="same-line-prefix",
            ),
            pytest.param(
                ["outer: for (let i = 0; i < 3; i++)\n", "  body();\n"],
                1,
                id="label-prefix",
            ),
            pytest.param(
                ["if (\n", "  /a*/.test(input)\n", ")\n", "  body();\n"],
                3,
                id="regex-line-in-condition",
            ),
            pytest.param(
                ["if (`text ;\n", "`)\n", "  body();\n"],
                2,
                id="template-semicolon",
            ),
            pytest.param(
                ["if (`text {\n", "`)\n", "  body();\n"],
                2,
                id="template-brace",
            ),
            pytest.param(
                ["if (`text }\n", "`)\n", "  body();\n"],
                2,
                id="template-close-brace",
            ),
            pytest.param(
                ["/*\n", "note\n", "*/ if (ready)\n", "  body();\n"],
                3,
                id="comment-tail-before-header",
            ),
            pytest.param(
                ["if (`a${`)`}` === value)\n", "  body();\n"],
                1,
                id="nested-template-with-parens",
            ),
            pytest.param(
                [
                    'const quote = "a\\"b";\n',
                    'if (quote === "a\\"b")\n',
                    "  body();\n",
                ],
                2,
                id="escaped-quotes-in-string-and-condition",
            ),
            pytest.param(
                ["if (ready)\n", "  // comment\n", "  /* c */\n", "  body();\n"],
                3,
                id="comments-between-header-and-body",
            ),
        ],
    )
    def test_detects_braceless_control_headers(self, lines, index):
        assert is_braceless_control_body(lines, index) is True

    @pytest.mark.parametrize(
        ("lines", "index"),
        [
            pytest.param(
                ["doWork(\n", "  value\n", ")\n", "body();\n"],
                3,
                id="multiline-call",
            ),
            pytest.param(
                ["if (ready) doWork();\n", "body();\n"],
                1,
                id="statement-body-consumed",
            ),
            pytest.param(
                ["if (ready);\n", "body();\n"],
                1,
                id="empty-statement-body",
            ),
            pytest.param(
                ["do {\n", "} while (ready)\n", "body();\n"],
                2,
                id="do-while-tail",
            ),
            pytest.param(
                ["obj.if(ready)\n", "body();\n"],
                1,
                id="member-call-named-if",
            ),
        ],
    )
    def test_rejects_closed_statements(self, lines, index):
        assert is_braceless_control_body(lines, index) is False

    @pytest.mark.parametrize(
        ("lines", "index"),
        [
            pytest.param(
                ["do work(); while (ready)\n", "  body();\n"],
                1,
                id="single-line-do-while-tail",
            ),
            pytest.param(
                ["do\n", "  work();\n", "while (ready)\n", "  body();\n"],
                3,
                id="multiline-do-while-tail",
            ),
        ],
    )
    def test_rejects_do_while_tails_as_braceless_while_body(self, lines, index):
        assert is_braceless_control_body(lines, index) is False

    @pytest.mark.parametrize(
        ("lines", "index"),
        [
            pytest.param(
                ["setup(); while (ready)\n", "  body();\n"],
                1,
                id="after-semicolon-statement",
            ),
            pytest.param(
                ["obj.do(); while (ready)\n", "  body();\n"],
                1,
                id="after-member-call-named-do",
            ),
        ],
    )
    def test_detects_while_headers_after_earlier_statements(self, lines, index):
        assert is_braceless_control_body(lines, index) is True

    def test_detects_while_body_after_braceless_do_while_tail(self):
        """A previous do-while tail must not hide the next while's body."""
        lines = ["do work()\n", "while (a);\n", "while (b)\n", "  log();\n"]
        assert is_braceless_control_body(lines, 3) is True
        assert BracelessControlIndex(lines).is_braceless(3) is True

    def test_jsx_do_text_does_not_make_while_header_a_tail(self):
        """JSX text named do is not a do keyword before a while header."""
        lines = [
            "const el = <p>do</p>;\n",
            "while (ready)\n",
            "  body();\n",
        ]
        assert is_braceless_control_body(lines, 2) is True

    def test_index_tokenizes_once_for_non_crossing_queries(self, monkeypatch):
        lines = [
            "const ready = true;\n",
            "if (ready)\n",
            "  body();\n",
            "do work(); while (ready)\n",
            "setup(); while (ready)\n",
            "  next();\n",
            "after();\n",
        ]
        indices = [1, 2, 3, 4, 5, 6]
        expected = {
            idx: is_braceless_control_body(lines, idx) for idx in indices
        }
        original_tokenize = syntax_scan.tokenize_code
        calls = 0

        def counting_tokenize(*args, **kwargs):
            nonlocal calls
            calls += 1
            return original_tokenize(*args, **kwargs)

        monkeypatch.setattr(syntax_scan, "tokenize_code", counting_tokenize)
        index = BracelessControlIndex(lines)
        for idx in indices:
            assert index.is_braceless(idx) is expected[idx]
        assert calls == 1

    def test_index_falls_back_across_multiline_template_boundary(self, monkeypatch):
        lines = [
            "const label = `first\n",
            "second`;\n",
            "if (ready)\n",
            "  body();\n",
        ]
        expected = {
            candidate: is_braceless_control_body(lines, candidate)
            for candidate in (1, 3)
        }
        original_tokenize = syntax_scan.tokenize_code
        calls = 0

        def counting_tokenize(*args, **kwargs):
            nonlocal calls
            calls += 1
            return original_tokenize(*args, **kwargs)

        monkeypatch.setattr(syntax_scan, "tokenize_code", counting_tokenize)
        index = BracelessControlIndex(lines)
        assert index.is_braceless(3) is expected[3]
        assert calls == 1
        assert index.is_braceless(1) is expected[1]
        assert calls == 2


class TestCommonApplyFixer:
    """Tests for apply_fixer() template."""

    def test_applies_transform_and_writes(self, tmp_path):
        """apply_fixer writes transformed content atomically."""
        ts_file = tmp_path / "test.ts"
        ts_file.write_text("line_a\nline_b\nline_c\n")

        entries = [{"file": str(ts_file), "target": "line_b"}]

        def transform(lines, file_entries):
            new_lines = [line for line in lines if "line_b" not in line]
            return new_lines, ["line_b"]

        results = apply_fixer(entries, transform, dry_run=False)
        assert len(results) == 1
        assert results[0]["removed"] == ["line_b"]
        assert results[0]["lines_removed"] == 1
        assert "line_b" not in ts_file.read_text()

    def test_dry_run_does_not_write(self, tmp_path):
        """apply_fixer with dry_run=True does not modify the file."""
        ts_file = tmp_path / "test.ts"
        original = "line_a\nline_b\nline_c\n"
        ts_file.write_text(original)

        entries = [{"file": str(ts_file), "target": "line_b"}]

        def transform(lines, file_entries):
            new_lines = [line for line in lines if "line_b" not in line]
            return new_lines, ["line_b"]

        results = apply_fixer(entries, transform, dry_run=True)
        assert len(results) == 1
        assert ts_file.read_text() == original

    def test_no_change_no_result(self, tmp_path):
        """If transform returns the same content, no result is produced."""
        ts_file = tmp_path / "test.ts"
        ts_file.write_text("line_a\nline_b\n")

        entries = [{"file": str(ts_file)}]

        def transform(lines, file_entries):
            return lines, []

        results = apply_fixer(entries, transform, dry_run=False)
        assert results == []

    def test_atomic_write_no_tmp_left(self, tmp_path):
        """After apply_fixer, no .tmp files remain."""
        ts_file = tmp_path / "test.ts"
        ts_file.write_text("a\nb\nc\n")

        entries = [{"file": str(ts_file)}]

        def transform(lines, file_entries):
            return [line for line in lines if "b" not in line], ["b"]

        apply_fixer(entries, transform, dry_run=False)
        tmp_files = list(tmp_path.glob("*.tmp"))
        assert tmp_files == []


class TestFixUnusedImports:
    """Tests for fix_unused_imports()."""

    def test_remove_entire_import(self, tmp_path):
        """An entirely unused import statement is removed."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            import { unused } from './utils';
            import { used } from './helpers';

            console.log(used);
        """)
        )
        entries = [
            {"file": str(ts_file), "name": "unused", "line": 1, "category": "imports"},
        ]
        result = fix_unused_imports(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "unused" not in content
        assert "used" in content

    def test_remove_symbol_from_multi_import(self, tmp_path):
        """One symbol is removed from a multi-symbol import, others kept."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            import { alpha, beta, gamma } from './lib';

            console.log(alpha, gamma);
        """)
        )
        entries = [
            {"file": str(ts_file), "name": "beta", "line": 1, "category": "imports"},
        ]
        _ = fix_unused_imports(entries, dry_run=False)
        content = ts_file.read_text()
        assert "beta" not in content
        assert "alpha" in content
        assert "gamma" in content

    def test_remove_entire_import_marker(self, tmp_path):
        """(entire import) marker removes the whole import statement."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            import React from 'react';
            import { useState } from 'react';

            useState();
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "name": "(entire import)",
                "line": 1,
                "category": "imports",
            },
        ]
        _ = fix_unused_imports(entries, dry_run=False)
        content = ts_file.read_text()
        assert "import React" not in content
        assert "useState" in content

    def test_filters_non_import_entries(self, tmp_path):
        """Entries with category != 'imports' are ignored."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text("import { x } from './x';\n")
        entries = [
            {"file": str(ts_file), "name": "x", "line": 1, "category": "vars"},
        ]
        result = fix_unused_imports(entries, dry_run=False)
        assert result.entries == []

    def test_dry_run(self, tmp_path):
        """dry_run=True reports changes without writing."""
        ts_file = tmp_path / "app.ts"
        original = "import { unused } from './utils';\n\nconsole.log('hi');\n"
        ts_file.write_text(original)
        entries = [
            {"file": str(ts_file), "name": "unused", "line": 1, "category": "imports"},
        ]
        result = fix_unused_imports(entries, dry_run=True)
        assert len(result.entries) == 1
        assert ts_file.read_text() == original

    def test_removes_alias_by_local_name_with_inline_comment(self, tmp_path):
        """Unused alias bindings are removed even when import has a trailing comment."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            "import { foo as bar, baz } from './m'; // keep\nconsole.log(baz)\n"
        )
        entries = [
            {"file": str(ts_file), "name": "bar", "line": 1, "category": "imports"},
        ]

        result = fix_unused_imports(entries, dry_run=False)
        content = ts_file.read_text()

        assert len(result.entries) == 1
        assert result.entries[0]["removed"] == ["bar"]
        assert "foo as bar" not in content
        assert "{ baz }" in content
        assert "// keep" in content

    def test_removes_type_prefixed_named_member(self, tmp_path):
        """`type Foo` members in named imports are removable by the `Foo` symbol."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            "import { type Request, randomUUID } from 'crypto';\n"
            "console.log(randomUUID())\n"
        )
        entries = [
            {"file": str(ts_file), "name": "Request", "line": 1, "category": "imports"},
        ]

        result = fix_unused_imports(entries, dry_run=False)
        content = ts_file.read_text()

        assert len(result.entries) == 1
        assert result.entries[0]["removed"] == ["Request"]
        assert "type Request" not in content
        assert "randomUUID" in content

    def test_removes_namespace_import_by_alias(self, tmp_path):
        """Namespace imports are removable when tsc reports the alias as unused."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text("import * as utils from './utils';\nconsole.log('x')\n")
        entries = [
            {"file": str(ts_file), "name": "utils", "line": 1, "category": "imports"},
        ]

        result = fix_unused_imports(entries, dry_run=False)
        content = ts_file.read_text()

        assert len(result.entries) == 1
        assert result.entries[0]["removed"] == ["utils"]
        assert "import * as utils" not in content


class TestFixUnusedVars:
    """Tests for fix_unused_vars()."""

    def test_remove_multiline_destructuring_member(self, tmp_path):
        """A member on its own line in a multi-line destructuring is removed."""
        ts_file = tmp_path / "comp.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const {
              alpha,
              beta,
              gamma,
            } = props;
            console.log(alpha, gamma);
        """)
        )
        entries = [{"file": str(ts_file), "name": "beta", "line": 3}]
        result = fix_unused_vars(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "beta" not in content
        assert "alpha" in content
        assert "gamma" in content

    def test_keeps_declaration_when_block_comment_continues_past_line(self, tmp_path):
        """A trailing open block comment must not orphan the rest of the comment."""
        ts_file = tmp_path / "comment.ts"
        original = textwrap.dedent("""\
            const unused = 1; /*
             * comment
             */
            next();
        """)
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original

    def test_keeps_comment_glued_tagged_template(self, tmp_path):
        """A comment between a tag and its template still makes it a call."""
        ts_file = tmp_path / "tagged_comment.ts"
        original = "const unused = tag/*keep*/`hello`;\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original

    def test_rewrite_emits_leading_semicolon_for_asi(self, tmp_path):
        """A bare statement must not continue the previous no-semicolon line."""
        ts_file = tmp_path / "asi.ts"
        ts_file.write_text(
            "const base = load\n"
            "const x = (makeClient)();\n"
        )
        entries = [{"file": str(ts_file), "name": "x", "line": 2}]
        fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == "const base = load\n;(makeClient)();\n"

    def test_remove_inline_destructuring_member(self, tmp_path):
        """A member in a single-line destructuring is removed."""
        ts_file = tmp_path / "comp.ts"
        ts_file.write_text("const { a, unused, b } = obj;\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "unused" not in content
        assert "a" in content
        assert "b" in content

    def test_refuses_inline_removal_when_default_has_commas(self, tmp_path):
        """A default value containing commas is refused, not mangled.

        The inline member split is comma-naive: a call default like
        ``fallback(x, y)`` would shatter into members and the line
        would be rewritten as invalid syntax.
        """
        ts_file = tmp_path / "default.ts"
        ts_file.write_text(
            "const { a, unused = fallback(x, y), b } = obj;\n"
        )
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=False)
        content = ts_file.read_text()
        assert content.splitlines()[0] == (
            "const { a, unused = fallback(x, y), b } = obj;"
        )

    def test_skip_rest_element(self, tmp_path):
        """Destructuring with ...rest is skipped (removing a member changes rest)."""
        ts_file = tmp_path / "comp.ts"
        ts_file.write_text("const { a, unused, ...rest } = obj;\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert result.entries == []
        assert result.skip_reasons.get("rest_element", 0) > 0

    def test_remove_standalone_var(self, tmp_path):
        """A standalone const assignment is removed entirely."""
        ts_file = tmp_path / "comp.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const unused = 42;
            const used = 1;
            console.log(used);
        """)
        )
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "unused" not in content
        assert "used" in content

    def test_rewrites_standalone_var_with_call(self, tmp_path):
        """An unused var whose initializer is a call keeps the call.

        Deleting the declaration would delete the ``track()`` call's side
        effect with it.
        """
        ts_file = tmp_path / "call.ts"
        ts_file.write_text("const unused = track();\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=False)
        content = ts_file.read_text()
        assert "track();" in content
        assert "const unused" not in content

    def test_rewrites_indented_standalone_var_with_call(self, tmp_path):
        """Indentation survives when a side-effecting initializer is rewritten."""
        ts_file = tmp_path / "indented_call.ts"
        ts_file.write_text(
            "function run() {\n"
            "  const unused = track();\n"
            "  return 1;\n"
            "}\n"
        )
        entries = [{"file": str(ts_file), "name": "unused", "line": 2}]
        fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == (
            "function run() {\n"
            "  ;track();\n"
            "  return 1;\n"
            "}\n"
        )

    def test_keeps_standalone_var_sharing_line_with_sibling_statement(self, tmp_path):
        """A sibling statement on the declaration line must keep its binding."""
        ts_file = tmp_path / "sibling.ts"
        original = "const unused = track(); render(unused);\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    @pytest.mark.parametrize(
        "header", ["if (ready)", "while (ready)", "else", "do", "} else"]
    )
    @pytest.mark.parametrize("initializer", ["track()", "42"])
    def test_keeps_standalone_var_that_is_braceless_control_body(
        self, tmp_path, header, initializer
    ):
        """Removing or rewriting a braceless body changes control flow."""
        ts_file = tmp_path / "braceless.ts"
        original = f"{header}\n  var unused = {initializer};\nafter();\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 2}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_keeps_standalone_var_with_await(self, tmp_path):
        """Awaiting is a side effect: the declaration must survive."""
        ts_file = tmp_path / "await.ts"
        ts_file.write_text("const unused = await pending;\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert "await pending" in ts_file.read_text()
        assert result.skip_reasons == {"standalone_var_kept": 1}

    def test_keeps_standalone_var_with_update(self, tmp_path):
        """A ``++`` update mutates state: the declaration must survive."""
        ts_file = tmp_path / "update.ts"
        ts_file.write_text("const unused = counter++;\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=False)
        assert "counter++" in ts_file.read_text()

    @pytest.mark.parametrize("comment", ["  // note", "  /* note */"])
    @pytest.mark.parametrize("initializer", ["track()", "42"])
    def test_keeps_standalone_var_braceless_body_behind_comment(
        self, tmp_path, comment, initializer
    ):
        """Comment-only lines do not detach a braceless control body."""
        ts_file = tmp_path / "braceless_comment.ts"
        original = (
            "if (ready)\n"
            f"{comment}\n"
            f"  var unused = {initializer};\n"
            "after();\n"
        )
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 3}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    @pytest.mark.parametrize(
        "header",
        [
            pytest.param("for (let i = 0;\n  i < 3;\n  i++)\n", id="multiline-for"),
            pytest.param("if /* c */ (ready)\n", id="comment-before-paren"),
            pytest.param("if\n(ready)\n", id="newline-before-paren"),
            pytest.param("setup(); if (ready)\n", id="same-line-prefix"),
            pytest.param("outer: for (let i = 0; i < 3; i++)\n", id="label-prefix"),
            pytest.param("if (\n  /a*/.test(input)\n)\n", id="regex-condition"),
            pytest.param("if (`text ;\n`)\n", id="template-semicolon"),
            pytest.param("if (`text {\n`)\n", id="template-brace"),
            pytest.param("if (`text }\n`)\n", id="template-close-brace"),
            pytest.param("/*\nnote\n*/ if (ready)\n", id="comment-tail-header"),
            pytest.param(
                'const quote = "a\\"b";\nif (quote === "a\\"b")\n',
                id="escaped-quotes",
            ),
        ],
    )
    def test_keeps_standalone_var_braceless_header_forms(self, tmp_path, header):
        """Multiline, commented, prefixed and literal-bearing headers guard vars."""
        ts_file = tmp_path / "header_forms.ts"
        body_line = header.count("\n") + 1
        original = f"{header}  var unused = track();\nafter();\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": body_line}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_removes_var_after_multiline_call_closing_paren(self, tmp_path):
        """A call closing in ``)`` is not a braceless control header."""
        ts_file = tmp_path / "call_tail.ts"
        ts_file.write_text("doWork(\n  value\n)\nconst unused = 1;\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 4}]
        fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == "doWork(\n  value\n)\n"

    def test_keeps_standalone_var_braceless_multiline_header(self, tmp_path):
        """A multiline control header still guards its braceless body."""
        ts_file = tmp_path / "multiline_header.ts"
        original = (
            "if (\n"
            "  ready &&\n"
            "  enabled\n"
            ")\n"
            "  // note\n"
            "  var unused = track();\n"
            "after();\n"
        )
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 6}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_keeps_standalone_var_braceless_header_with_regex_condition(
        self, tmp_path
    ):
        """Regex parens and quotes must not hide a control header."""
        ts_file = tmp_path / "regex_header.ts"
        original = (
            "const re = /['\"]/;\n"
            "if (/\\)/.test(input))\n"
            "  var unused = track();\n"
            "after();\n"
        )
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 3}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_keeps_standalone_var_braceless_header_after_jsx_apostrophe(
        self, tmp_path
    ):
        """An earlier JSX apostrophe must not swallow the header line."""
        ts_file = tmp_path / "tsx_header.ts"
        original = (
            "const el = <p>don't</p>;\n"
            "if (ready)\n"
            "  var unused = track();\n"
            "after();\n"
        )
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 3}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_keeps_standalone_var_with_getter(self, tmp_path):
        """A member read may run a getter: the declaration must survive."""
        ts_file = tmp_path / "getter.ts"
        ts_file.write_text("const unused = store.value;\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=False)
        assert "store.value" in ts_file.read_text()

    def test_keeps_standalone_var_with_bare_identifier(self, tmp_path):
        """A bare identifier read may hit a global getter or throw; keep it."""
        ts_file = tmp_path / "bare_identifier.ts"
        original = "const unused = zz;\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.skip_reasons == {"standalone_var_kept": 1}

    def test_keeps_standalone_var_initialized_from_identifier_named_lit(
        self, tmp_path
    ):
        """The mask sentinel cannot collide with the source identifier _lit."""
        ts_file = tmp_path / "sentinel_collision.ts"
        original = "const unused = _lit;\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.skip_reasons == {"standalone_var_kept": 1}

    def test_keeps_standalone_var_with_tagged_template(self, tmp_path):
        """A tagged template is a call: the declaration must survive."""
        ts_file = tmp_path / "tagged.ts"
        ts_file.write_text("const unused = tag`hello`;\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=False)
        assert "tag`hello`" in ts_file.read_text()

    @pytest.mark.parametrize(
        "initializer",
        [
            pytest.param("1.5.toString", id="numeric-member"),
            pytest.param("1.5.foo", id="numeric-getter-member"),
            pytest.param("42..foo", id="double-dot-member"),
            pytest.param("tag`hi`", id="tagged-template"),
        ],
    )
    def test_keeps_standalone_var_with_member_access_or_tagged_template(
        self, tmp_path, initializer
    ):
        """Numeric member access and tagged templates are not pure literals."""
        ts_file = tmp_path / "numeric_side_effect.ts"
        original = f"const unused = {initializer};\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    @pytest.mark.parametrize("initializer", ["42", "1.5", "1e3", "0xff", "1_000n"])
    def test_removes_standalone_var_with_numeric_literal(self, tmp_path, initializer):
        """Pure numeric literals remain safe to remove."""
        ts_file = tmp_path / "numeric_literal.ts"
        ts_file.write_text(f"const unused = {initializer};\nkeep();\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == "keep();\n"
        assert result.entries

    @pytest.mark.parametrize("initializer", ["1 / 2", "/re/g"])
    def test_removes_standalone_var_with_pure_division_or_regex(
        self, tmp_path, initializer
    ):
        """Literal-only division and regex literals are safe to remove."""
        ts_file = tmp_path / "pure_division_regex.ts"
        ts_file.write_text(f"const unused = {initializer};\nkeep();\n")
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == "keep();\n"
        assert result.entries

    def test_dry_run(self, tmp_path):
        """dry_run=True does not modify files."""
        ts_file = tmp_path / "comp.ts"
        original = "const { a, unused } = obj;\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        fix_unused_vars(entries, dry_run=True)
        assert ts_file.read_text() == original

    def test_keeps_unused_arrow_initializer_with_call(self, tmp_path):
        """An arrow expression cannot be rewritten into a bare statement."""
        ts_file = tmp_path / "arrow.ts"
        original = "const unused = () => track();\nkeep();\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "name": "unused", "line": 1}]
        result = fix_unused_vars(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.skip_reasons == {"standalone_var_kept": 1}


class TestClassifyInitializer:
    """Tests for classify_initializer()."""

    def test_refuses_declaration_sharing_line_with_sibling_statement(self):
        """A `;` after the initializer means another statement shares the line."""
        assert (
            classify_initializer("load(); render(x);")
            is InitializerDisposition.KEEP
        )
        assert (
            classify_initializer("'a'; render(x);")
            is InitializerDisposition.KEEP
        )

    def test_comment_does_not_join_tokens(self):
        """A comment separates tokens: await/*x*/pending stays awaited."""
        assert (
            classify_initializer(" await/*x*/pending;")
            is InitializerDisposition.KEEP
        )

    def test_block_comment_continuing_past_line_is_kept(self):
        """An unclosed block comment means the declaration line is not whole."""
        assert classify_initializer("1; /*") is InitializerDisposition.KEEP

    def test_comment_glued_tagged_template_is_kept(self):
        """A tagged template is a call even with a comment before the backtick."""
        assert (
            classify_initializer("tag/*keep*/`hello`;")
            is InitializerDisposition.KEEP
        )

    def test_bare_identifier_is_kept(self):
        """Reading a global identifier may invoke a getter or throw."""
        assert classify_initializer(" zz;") is InitializerDisposition.KEEP
        assert classify_initializer(" SOME_CONST;") is InitializerDisposition.KEEP

    def test_literal_is_removable(self):
        """Literals are provably side-effect free."""
        assert classify_initializer(" 42;") is InitializerDisposition.REMOVABLE
        assert classify_initializer(" 'text';") is InitializerDisposition.REMOVABLE
        assert classify_initializer(" true;") is InitializerDisposition.REMOVABLE

    @pytest.mark.parametrize(
        "initializer",
        [
            " 42;",
            " 1.5;",
            " 1e3;",
            " 0xff;",
            " 0b1010;",
            " 0o17;",
            " 1_000n;",
            " 42.;",
            " .5;",
        ],
    )
    def test_numeric_literals_are_removable(self, initializer):
        """Every anchored numeric literal form is a pure expression."""
        assert classify_initializer(initializer) is InitializerDisposition.REMOVABLE

    @pytest.mark.parametrize(
        ("initializer", "expected"),
        [
            (" 1.5.toString;", InitializerDisposition.KEEP),
            (" 1.5.foo;", InitializerDisposition.KEEP),
            (" 42..foo;", InitializerDisposition.KEEP),
            (" tag`hi`;", InitializerDisposition.KEEP),
            (" 1.5.toString();", InitializerDisposition.REWRITE_AS_STATEMENT),
            (" 1.5.toFixed();", InitializerDisposition.REWRITE_AS_STATEMENT),
            (" 42..foo();", InitializerDisposition.REWRITE_AS_STATEMENT),
        ],
    )
    def test_numeric_member_access_and_tagged_templates_are_not_removable(
        self, initializer, expected
    ):
        """Member accesses and tagged templates are not pure literals."""
        assert classify_initializer(initializer) is expected

    def test_source_identifier_does_not_collide_with_mask_sentinel(self):
        """A source identifier named _lit is not the mask sentinel."""
        assert classify_initializer(" _lit;") is InitializerDisposition.KEEP
        assert classify_initializer("_lit;") is InitializerDisposition.KEEP

    def test_numeric_division_is_removable(self):
        """Division of numeric literals has no observable side effect."""
        assert classify_initializer(" 1 / 2;") is InitializerDisposition.REMOVABLE

    def test_regex_literal_is_removable(self):
        """A regex literal evaluates to an object without running user code."""
        assert classify_initializer(" /re/g;") is InitializerDisposition.REMOVABLE

    @pytest.mark.parametrize(
        "initializer",
        [" 1 / obj;", " obj / 1;", " a / b;"],
    )
    def test_division_with_identifier_operand_is_kept(self, initializer):
        """Division can invoke coercion hooks, so any identifier keeps it."""
        assert classify_initializer(initializer) is InitializerDisposition.KEEP

    def test_call_with_numeric_division_is_rewritten_as_statement(self):
        """A call keeps its side effect even when its argument divides."""
        assert (
            classify_initializer(" track(1 / 2);")
            is InitializerDisposition.REWRITE_AS_STATEMENT
        )

    @pytest.mark.parametrize(
        "initializer",
        [" 1n / 2n;", " 1n / 2;", " 1 / 0n;", " 1n / 0n;"],
    )
    def test_bigint_division_is_kept(self, initializer):
        """BigInt division can throw on mixed operands or a zero divisor."""
        assert classify_initializer(initializer) is InitializerDisposition.KEEP

    @pytest.mark.parametrize(
        "initializer",
        [" await pending;", " store.value;", " tag`hi`;"],
    )
    def test_await_member_and_tagged_template_are_kept(self, initializer):
        """Existing non-removable categories still keep their declarations."""
        assert classify_initializer(initializer) is InitializerDisposition.KEEP

    @pytest.mark.parametrize(
        "initializer",
        [" () => track();", " value => value.read();"],
    )
    def test_arrow_initializer_is_kept(self, initializer):
        """Rewriting an arrow initializer as a statement is invalid syntax."""
        assert classify_initializer(initializer) is InitializerDisposition.KEEP


class TestAsExpressionStatement:
    """Tests for as_expression_statement()."""

    def test_preserves_indentation_and_crlf_with_leading_semicolon(self):
        """A rewritten indented CRLF declaration becomes an indented statement."""
        line = "  const unused = track();\r\n"
        assert (
            as_expression_statement(line, line.index("=") + 1)
            == "  ;track();\r\n"
        )

    def test_preserves_unindented_statement_with_lf_ending(self):
        """An unindented declaration keeps its line ending."""
        line = "const unused = track();\n"
        assert as_expression_statement(line, line.index("=") + 1) == ";track();\n"


class TestFixDebugLogs:
    """Tests for fix_debug_logs()."""

    def test_remove_single_log(self, tmp_path):
        """A single tagged console.log is removed."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            function foo() {
              console.log('[DEBUG] test');
              return 1;
            }
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG] test');",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "console.log" not in content
        assert "return 1;" in content

    def test_refuses_log_whose_arguments_carry_side_effects(self, tmp_path):
        """A nested call in the removed statement is refused, not deleted.

        Deleting the whole ``console.log(...)`` statement would delete
        the ``track()`` call's side effect with it — data damage.
        """
        ts_file = tmp_path / "side_effect.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const total = compute();
            console.log('[DEBUG]', track(total));
            export function run() { return total; }
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', track(total));",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "track(total)" in content
        assert "console.log" in content

    def test_refuses_log_removal_that_would_join_asi_hazard(self, tmp_path, capsys):
        """Removing a log must not let a bracketed line join prior code."""
        ts_file = tmp_path / "asi_join.ts"
        original = (
            "setup()\n"
            "console.log('[DEBUG]', x);\n"
            "[1, 2].forEach(f)\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []
        assert "Warn" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "following",
        [
            "&& bar()\n",
            "|| bar()\n",
            "?? bar()\n",
            ".bar()\n",
            "?.bar()\n",
            "* 2\n",
            "% 2\n",
            "< 2\n",
            "> 2\n",
            "= 2\n",
            "? bar() : baz()\n",
            ": baz()\n",
            ", other\n",
            "in obj\n",
            "instanceof Foo\n",
        ],
    )
    def test_refuses_log_removal_before_continuation_operator(
        self, tmp_path, capsys, following
    ):
        """A continuation operator on the next line must keep the log."""
        ts_file = tmp_path / "asi_operator.ts"
        original = (
            "setup()\n"
            "console.log('[DEBUG]', x);\n"
            + following
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []
        assert "Warn" in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("original", "expected"),
        [
            pytest.param(
                "setup();\n"
                "console.log('[DEBUG]', x);\n"
                "[1, 2].forEach(f)\n",
                "setup();\n"
                "[1, 2].forEach(f)\n",
                id="semicolon-before-log",
            ),
            pytest.param(
                "if (ready) {\n"
                "  console.log('[DEBUG]', x);\n"
                "  [1, 2].forEach(f);\n"
                "}\n",
                "if (ready) {\n"
                "  [1, 2].forEach(f);\n"
                "}\n",
                id="open-brace-before-log",
            ),
            pytest.param(
                "if (ready) { setup(); }\n"
                "console.log('[DEBUG]', x);\n"
                "[1, 2].forEach(f);\n",
                "if (ready) { setup(); }\n"
                "[1, 2].forEach(f);\n",
                id="close-brace-before-log",
            ),
        ],
    )
    def test_removes_log_when_previous_line_terminates_statement(
        self, tmp_path, original, expected
    ):
        """Terminated previous lines cannot join a following hazard line."""
        ts_file = tmp_path / "asi_safe_previous.ts"
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == expected

    def test_removes_log_when_next_line_starts_with_identifier(self, tmp_path):
        """An identifier cannot continue the previous call expression."""
        ts_file = tmp_path / "asi_safe_next.ts"
        ts_file.write_text(
            "setup()\n"
            "console.log('[DEBUG]', x);\n"
            "next()\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == "setup()\nnext()\n"

    def test_refuses_log_removal_when_asi_hazard_follows_blank_line(
        self, tmp_path, capsys
    ):
        """Blank lines do not stop a bracketed line joining prior code."""
        ts_file = tmp_path / "asi_blank_line.ts"
        original = (
            "setup()\n"
            "console.log('[DEBUG]', x);\n"
            "\n"
            "[1, 2].forEach(f)\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []
        assert "Warn" in capsys.readouterr().err

    def test_removes_log_after_orphaned_debug_comment_when_prior_code_safe(
        self, tmp_path
    ):
        """Orphaned debug comments do not mask a safe preceding statement."""
        ts_file = tmp_path / "orphan_asi.ts"
        ts_file.write_text(
            "setup();\n"
            "// DEBUG: temp\n"
            "console.log('[DEBUG]', x);\n"
            "[1, 2].forEach(f)\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == "setup();\n[1, 2].forEach(f)\n"

    def test_adjacent_log_removals_keep_one_before_asi_hazard(self, tmp_path):
        """Only one adjacent log is removed so the hazard line stays separate."""
        ts_file = tmp_path / "adjacent_logs.ts"
        ts_file.write_text(
            "setup()\n"
            "console.log('[DEBUG]', x);\n"
            "console.log('[DEBUG]', y);\n"
            "[1, 2].forEach(f)\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            },
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', y);",
            },
        ]
        result = fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert content == (
            "setup()\n"
            "console.log('[DEBUG]', y);\n"
            "[1, 2].forEach(f)\n"
        )
        assert result.entries

    @pytest.mark.parametrize(
        "header", ["if (ready)", "else if (ready)", "while (ready)"]
    )
    def test_refuses_log_that_is_a_braceless_control_body(self, tmp_path, header):
        """A log that is the body of a braceless control header is refused.

        Deleting it would re-bind the next statement under the header,
        silently changing control flow.
        """
        ts_file = tmp_path / "braceless.ts"
        ts_file.write_text(
            textwrap.dedent(f"""\
            const ready = true;
            {header}
              console.log('[DEBUG]', total);
            bar();
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', total);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "console.log" in content
        assert content.splitlines().count("bar();") == 1

    def test_remove_multiline_log(self, tmp_path):
        """A multi-line console.log call is fully removed."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            function foo() {
              console.log(
                '[DEBUG] multi',
                someVar
              );
              return 1;
            }
        """)
        )
        entries = [
            {"file": str(ts_file), "line": 2, "tag": "DEBUG", "content": "console.log("}
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "console.log" not in content
        assert "return 1;" in content

    def test_remove_multiline_log_with_comment_marker_string(self, tmp_path):
        """Comment delimiters in log strings do not stop multiline log removal."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            function foo() {
              console.log(
                '[DEBUG] /* marker',
                someVar
              );
              return 1;
            }
        """)
        )
        entries = [
            {"file": str(ts_file), "line": 2, "tag": "DEBUG", "content": "console.log("}
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "console.log" not in content
        assert "return 1;" in content

    def test_rewrites_dead_log_var_with_call(self, tmp_path):
        """Removing the log keeps the call in a dead declaration's initializer."""
        ts_file = tmp_path / "dead_call.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const msg = track();
            console.log('[DEBUG]', msg);
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "track();" in content
        assert "const msg" not in content

    def test_keeps_dead_log_var_sharing_line_with_sibling_statement(self, tmp_path):
        """A sibling statement on the declaration line must keep its binding."""
        ts_file = tmp_path / "dead_sibling.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const msg = load(); render(msg);
            console.log('[DEBUG]', msg);
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "const msg = load(); render(msg);" in content
        assert "console.log" not in content

    @pytest.mark.parametrize(
        ("header", "initializer"),
        [("if (ready)", "track()"), ("else", "42"), ("do", "track()")],
    )
    def test_keeps_dead_log_var_that_is_braceless_control_body(
        self, tmp_path, header, initializer
    ):
        """A dead variable that is a braceless body keeps its declaration."""
        ts_file = tmp_path / "dead_braceless.ts"
        ts_file.write_text(
            f"{header}\n"
            f"  var msg = {initializer};\n"
            "console.log('[DEBUG]', msg);\n"
            "after();\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert f"  var msg = {initializer};" in content
        assert "console.log" not in content

    def test_keeps_dead_log_var_with_comment_glued_await(self, tmp_path):
        """Comment-separated await keeps the declaration intact."""
        ts_file = tmp_path / "dead_await_comment.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const msg = await/*keep*/pending;
            console.log('[DEBUG]', msg);
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "const msg = await/*keep*/pending;" in content
        assert "console.log" not in content

    def test_rewrite_emits_leading_semicolon_for_asi(self, tmp_path):
        """A rewritten dead-var call must not continue the previous line."""
        ts_file = tmp_path / "asi_log.ts"
        ts_file.write_text(
            "const base = load\n"
            "const msg = track();\n"
            "console.log('[DEBUG]', msg);\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == "const base = load\n;track();\n"

    def test_keeps_dead_log_var_with_await(self, tmp_path):
        """An awaited initializer is a side effect and must survive."""
        ts_file = tmp_path / "dead_await.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const msg = await pending;
            console.log('[DEBUG]', msg);
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert "await pending" in ts_file.read_text()

    def test_keeps_dead_log_var_with_update(self, tmp_path):
        """A ``++`` initializer mutates state and must survive."""
        ts_file = tmp_path / "dead_update.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const msg = seq++;
            console.log('[DEBUG]', msg);
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert "seq++" in ts_file.read_text()

    def test_keeps_dead_log_var_with_getter(self, tmp_path):
        """A member read may run a getter and must survive."""
        ts_file = tmp_path / "dead_getter.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const msg = store.value;
            console.log('[DEBUG]', msg);
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert "store.value" in ts_file.read_text()

    def test_keeps_dead_log_var_with_bare_identifier(self, tmp_path):
        """A bare identifier initializer may trigger a getter or throw."""
        ts_file = tmp_path / "dead_bare_identifier.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const msg = zz;
            console.log('[DEBUG]', msg);
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == "const msg = zz;\n"

    @pytest.mark.parametrize(
        "header",
        [
            pytest.param("for (let i = 0;\n  i < 3;\n  i++)\n", id="multiline-for"),
            pytest.param("if /* c */ (ready)\n", id="comment-before-paren"),
            pytest.param("if\n(ready)\n", id="newline-before-paren"),
            pytest.param("setup(); if (ready)\n", id="same-line-prefix"),
            pytest.param("if (\n  /a*/.test(input)\n)\n", id="regex-condition"),
            pytest.param("if (`text ;\n`)\n", id="template-semicolon"),
            pytest.param("if (`text {\n`)\n", id="template-brace"),
            pytest.param("if (`text }\n`)\n", id="template-close-brace"),
            pytest.param("/*\nnote\n*/ if (ready)\n", id="comment-tail-header"),
            pytest.param(
                'const quote = "a\\"b";\nif (quote === "a\\"b")\n',
                id="escaped-quotes",
            ),
        ],
    )
    def test_refuses_log_braceless_header_forms(self, tmp_path, header):
        """Deleting a log body would re-bind the following statement."""
        ts_file = tmp_path / "log_header_forms.ts"
        log_line = header.count("\n") + 1
        original = f"{header}  console.log('[DEBUG]', input);\nafter();\n"
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": log_line,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', input);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    @pytest.mark.parametrize(
        "header",
        [
            pytest.param("for (let i = 0;\n  i < 3;\n  i++)\n", id="multiline-for"),
            pytest.param("if /* c */ (ready)\n", id="comment-before-paren"),
            pytest.param("if\n(ready)\n", id="newline-before-paren"),
            pytest.param("setup(); if (ready)\n", id="same-line-prefix"),
            pytest.param("if (\n  /a*/.test(input)\n)\n", id="regex-condition"),
            pytest.param("if (`text ;\n`)\n", id="template-semicolon"),
            pytest.param("if (`text {\n`)\n", id="template-brace"),
            pytest.param("if (`text }\n`)\n", id="template-close-brace"),
            pytest.param("/*\nnote\n*/ if (ready)\n", id="comment-tail-header"),
            pytest.param(
                'const quote = "a\\"b";\nif (quote === "a\\"b")\n',
                id="escaped-quotes",
            ),
        ],
    )
    def test_keeps_dead_log_var_braceless_header_forms(self, tmp_path, header):
        """The guarded dead-var declaration must not be rewritten or deleted."""
        ts_file = tmp_path / "dead_header_forms.ts"
        log_line = header.count("\n") + 2
        ts_file.write_text(
            f"{header}  var msg = track();\n"
            "console.log('[DEBUG]', msg);\n"
            "after();\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": log_line,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == (
            f"{header}  var msg = track();\nafter();\n"
        )

    @pytest.mark.parametrize(
        "initializer",
        [
            pytest.param("1.5.toString", id="numeric-member"),
            pytest.param("42..foo", id="double-dot-member"),
            pytest.param("tag`hi`", id="tagged-template"),
        ],
    )
    def test_keeps_dead_log_var_with_numeric_member_or_tagged_template(
        self, tmp_path, initializer
    ):
        """A dead log var whose initializer is not a pure literal survives."""
        ts_file = tmp_path / "dead_numeric_side_effect.ts"
        ts_file.write_text(
            f"const msg = {initializer};\nconsole.log('[DEBUG]', msg);\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == f"const msg = {initializer};\n"

    @pytest.mark.parametrize("initializer", ["42", "1.5", "0xff", "1_000n"])
    def test_removes_dead_log_var_with_numeric_literal(self, tmp_path, initializer):
        """Pure numeric dead log vars are still removed after the log."""
        ts_file = tmp_path / "dead_numeric_literal.ts"
        ts_file.write_text(
            f"const msg = {initializer};\n"
            "keep();\n"
            "console.log('[DEBUG]', msg);\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == "keep();\n"

    def test_keeps_dead_log_var_braceless_body_behind_comment(self, tmp_path):
        """A comment line between header and body must not detach the body."""
        ts_file = tmp_path / "dead_braceless_comment.ts"
        ts_file.write_text(
            "if (ready)\n"
            "  // note\n"
            "  var msg = track();\n"
            "console.log('[DEBUG]', msg);\n"
            "after();\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 4,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "  var msg = track();" in content
        assert "console.log" not in content

    def test_keeps_dead_log_var_braceless_header_with_regex_condition(
        self, tmp_path
    ):
        """Regex parens inside an if condition keep the dead var guarded."""
        ts_file = tmp_path / "dead_regex_header.ts"
        ts_file.write_text(
            "if (/\\)/.test(input))\n"
            "  var msg = track();\n"
            "console.log('[DEBUG]', msg);\n"
            "after();\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "  var msg = track();" in content
        assert "console.log" not in content

    def test_keeps_dead_log_var_braceless_header_after_regex_quote(
        self, tmp_path
    ):
        """An earlier regex quote must not swallow a later control header."""
        ts_file = tmp_path / "dead_regex_quote.ts"
        ts_file.write_text(
            "const re = /['\"]/;\n"
            "if (ready)\n"
            "  var msg = track();\n"
            "console.log('[DEBUG]', msg);\n"
            "after();\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 4,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', msg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "  var msg = track();" in content
        assert "console.log" not in content

    @pytest.mark.parametrize("comment", ["  // note", "  /* note */"])
    def test_refuses_log_that_is_braceless_body_behind_comment(
        self, tmp_path, comment
    ):
        """A comment between control header and log does not detach the log."""
        ts_file = tmp_path / "braceless_comment_log.ts"
        original = (
            "const ready = true;\n"
            "if (ready)\n"
            f"{comment}\n"
            "  console.log('[DEBUG]', total);\n"
            "bar();\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 4,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', total);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original

    def test_removes_orphaned_debug_comment(self, tmp_path):
        """A preceding // DEBUG comment is removed along with the log."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            function foo() {
              // DEBUG: temporary logging
              console.log('[DEBUG] test');
              return 1;
            }
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG] test');",
            }
        ]
        _ = fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "DEBUG" not in content

    def test_keeps_logger_wrapper_arrow_methods(self, tmp_path):
        """Logger object arrow-method wrappers around console.log are preserved."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const log = {
              info: (msg: string) => console.log('[APP] ' + msg),
              warn: (msg: string) => console.log('[APP] ' + msg),
              error: (msg: string) => console.error('[APP] ' + msg),
            };
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "APP",
                "content": "info: (msg: string) => console.log('[APP] ' + msg),",
            },
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "APP",
                "content": "warn: (msg: string) => console.log('[APP] ' + msg),",
            },
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert result.entries == []
        content = ts_file.read_text()
        assert "info:" in content
        assert "warn:" in content
        assert "error:" in content

    def test_keeps_logger_wrapper_method_bodies(self, tmp_path):
        """Logger object methods that contain console.log are preserved."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            const log = {
              info(msg: string) {
                console.log('[APP] ' + msg);
              },
            };
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "APP",
                "content": "console.log('[APP] ' + msg);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert result.entries == []
        content = ts_file.read_text()
        assert "info(msg: string)" in content
        assert "console.log('[APP] '" in content

    def test_dry_run(self, tmp_path):
        """dry_run=True reports changes without writing."""
        ts_file = tmp_path / "app.ts"
        original = "console.log('[DEBUG] x');\nreturn 1;\n"
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 1,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG] x');",
            }
        ]
        result = fix_debug_logs(entries, dry_run=True)
        assert len(result.entries) == 1
        assert ts_file.read_text() == original

    def test_zero_line_number_skipped(self, tmp_path):
        """An entry with line=0 is skipped without corrupting the file."""
        ts_file = tmp_path / "app.ts"
        original = "function foo() {\n  return 1;\n}\n"
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 0,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG] oops');",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert result.entries == []
        assert ts_file.read_text() == original

    def test_result_metadata(self, tmp_path):
        """Result dict contains expected keys: file, tags, lines_removed, log_count."""
        ts_file = tmp_path / "app.ts"
        ts_file.write_text("console.log('[TRACE] hi');\nkeep me;\n")
        entries = [
            {
                "file": str(ts_file),
                "line": 1,
                "tag": "TRACE",
                "content": "console.log('[TRACE] hi');",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert len(result.entries) == 1
        r = result.entries[0]
        assert "tags" in r
        assert "TRACE" in r["tags"]
        assert "lines_removed" in r
        assert "log_count" in r

    def test_preserves_if_else_chain_after_debug_log_removal(self, tmp_path):
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            function process(data) {
              if (data.debug) {
                console.log('[DEBUG] processing data', data);
              }
              else {
                processData(data);
              }
            }
            """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG] processing data', data);",
            }
        ]

        fix_debug_logs(entries, dry_run=False)

        content = ts_file.read_text()
        assert "console.log" not in content
        assert "if (data.debug)" in content
        assert "else {" in content
        assert "processData(data);" in content

    def test_preserves_else_if_chain_after_debug_log_removal(self, tmp_path):
        ts_file = tmp_path / "app.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            function process(data) {
              if (data.debug) {
                console.log('[DEBUG] processing data', data);
              }
              else if (data.trace) {
                console.log('[TRACE] data', data);
              }
              else {
                processData(data);
              }
            }
            """)
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 3,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG] processing data', data);",
            },
            {
                "file": str(ts_file),
                "line": 6,
                "tag": "TRACE",
                "content": "console.log('[TRACE] data', data);",
            },
        ]

        fix_debug_logs(entries, dry_run=False)

        content = ts_file.read_text()
        assert "console.log" not in content
        assert "if (data.debug)" in content
        assert "else if (data.trace)" in content
        assert "else {" in content

    def test_refuses_log_removal_after_object_literal_brace(self, tmp_path, capsys):
        """A closing object brace does not terminate the statement."""
        ts_file = tmp_path / "object_brace.ts"
        original = (
            "const opts = { retries: 3 }\n"
            "console.log('[DEBUG]', opts)\n"
            "[1, 2].forEach(f)\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', opts)",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []
        assert "Warn" in capsys.readouterr().err

    def test_refuses_log_removal_when_previous_comment_fakes_terminator(
        self, tmp_path
    ):
        """A trailing comment ending in a semicolon is not a terminator."""
        ts_file = tmp_path / "comment_suffix.ts"
        original = (
            "setup() // done;\n"
            "console.log('[DEBUG]', x);\n"
            "[1, 2].forEach(f)\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_refuses_embedded_log_statement(self, tmp_path, capsys):
        """A log call inside a larger statement must not erase that statement."""
        ts_file = tmp_path / "embedded_log.ts"
        original = (
            "function f() { return [console.log('[DEBUG]', x)]; }\n"
            "keep();\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 1,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x)",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []
        assert "Warn" in capsys.readouterr().err

    def test_refuses_multiline_log_nested_inside_call(self, tmp_path):
        """A log argument inside a multiline call is not a standalone statement."""
        ts_file = tmp_path / "nested_log.ts"
        original = (
            "const result = foo(\n"
            "  console.log('[DEBUG]', x),\n"
            "  other,\n"
            ");\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x),",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_refuses_log_that_continues_previous_expression(self, tmp_path):
        """A log following a continuation operator is not standalone."""
        ts_file = tmp_path / "continuation_log.ts"
        original = (
            "const x = cond &&\n"
            "  console.log('[DEBUG]', x);\n"
            "use(x);\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []

    def test_keeps_dead_log_variable_that_would_join_asi_hazard(self, tmp_path):
        """Dead declaration removal must not join Map() with a bracket line."""
        ts_file = tmp_path / "dead_asi.ts"
        ts_file.write_text(
            "const cache = new Map()\n"
            "const dbg = 'x';\n"
            "[1].forEach((n) => cache.set(n, n));\n"
            "console.log(dbg);\n"
        )
        entries = [
            {
                "file": str(ts_file),
                "line": 4,
                "tag": "DEBUG",
                "content": "console.log(dbg);",
            }
        ]
        fix_debug_logs(entries, dry_run=False)
        content = ts_file.read_text()
        assert "console.log" not in content
        assert content == (
            "const cache = new Map()\n"
            "const dbg = 'x';\n"
            "[1].forEach((n) => cache.set(n, n));\n"
        )

    def test_refuses_log_removal_as_arrow_concise_body(self, tmp_path, capsys):
        """An arrow concise body must keep its following log expression."""
        ts_file = tmp_path / "arrow_body.ts"
        original = (
            "const emit = (x: number) =>\n"
            "console.log('[DEBUG]', x);\n"
        )
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "line": 2,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', x);",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []
        assert "Warn" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "original",
        [
            (
                "const obj = {\n"
                "  key:\n"
                "  console.log('[DEBUG]', value)\n"
                "};\n"
            ),
            (
                "const x = cond ?\n"
                "  a :\n"
                "  console.log('[DEBUG]', a);\n"
            ),
            (
                "outer:\n"
                "console.log('[DEBUG]', x);\n"
            ),
        ],
    )
    def test_refuses_log_after_trailing_colon(self, tmp_path, capsys, original):
        """A log after a colon continuation is not a standalone statement."""
        ts_file = tmp_path / "colon_log.ts"
        ts_file.write_text(original)
        line = next(
            number
            for number, text in enumerate(original.splitlines(), start=1)
            if "console.log" in text
        )
        entries = [
            {
                "file": str(ts_file),
                "line": line,
                "tag": "DEBUG",
                "content": "console.log('[DEBUG]', value)",
            }
        ]
        result = fix_debug_logs(entries, dry_run=False)
        assert ts_file.read_text() == original
        assert result.entries == []
        assert "Warn" in capsys.readouterr().err


class TestIsParamContext:
    """Tests for _is_param_context()."""

    def test_function_param_context(self):
        """Line inside a function param list is recognized."""
        lines = ["function foo(\n", "  a: string,\n", "  b: number\n", ") {\n"]
        assert _is_param_context(lines, 1) is True

    def test_not_param_context(self):
        """Line not inside any param list returns False."""
        lines = ["const x = 1;\n", "const y = 2;\n"]
        assert _is_param_context(lines, 1) is False

    def test_catch_param_context(self):
        """Line inside a catch() param list is recognized."""
        lines = ["} catch(\n", "  error\n", ") {\n"]
        assert _is_param_context(lines, 1) is True


class TestFixUnusedParams:
    """Tests for fix_unused_params()."""

    def test_prefix_unused_param(self, tmp_path):
        """Unused function param is prefixed with _."""
        ts_file = tmp_path / "handler.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            function handler(event: Event, context: Context) {
              return context.done();
            }
        """)
        )
        entries = [
            {
                "file": str(ts_file),
                "name": "event",
                "line": 1,
                "col": 18,
                "category": "vars",
            },
        ]
        result = fix_unused_params(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "_event" in content
        assert "context" in content

    def test_skip_already_prefixed(self, tmp_path):
        """Params already starting with _ are not double-prefixed."""
        ts_file = tmp_path / "handler.ts"
        ts_file.write_text("function handler(_event: Event) { }\n")
        entries = [
            {
                "file": str(ts_file),
                "name": "_event",
                "line": 1,
                "col": 18,
                "category": "vars",
            },
        ]
        result = fix_unused_params(entries, dry_run=False)
        assert result.entries == []

    def test_dry_run(self, tmp_path):
        """dry_run=True does not modify the file."""
        ts_file = tmp_path / "handler.ts"
        original = "function handler(event: Event) { }\n"
        ts_file.write_text(original)
        entries = [
            {
                "file": str(ts_file),
                "name": "event",
                "line": 1,
                "col": 18,
                "category": "vars",
            },
        ]
        _ = fix_unused_params(entries, dry_run=True)
        assert ts_file.read_text() == original
