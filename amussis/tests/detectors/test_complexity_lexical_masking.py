"""Lexical masking regressions for complexity signal counting."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

from amussis.engine.detectors.base import ComplexitySignal
from amussis.engine.detectors.complexity import _analysis_views, detect_complexity


def _detect(
    tmp_path: Path,
    filename: str,
    content: str,
    signals: list[ComplexitySignal],
    *,
    threshold: int = 1,
    min_loc: int = 1,
) -> list[dict]:
    filepath = tmp_path / filename
    filepath.write_text(textwrap.dedent(content), encoding="utf-8")
    entries, total = detect_complexity(
        tmp_path,
        signals,
        lambda _path: [str(filepath)],
        threshold=threshold,
        min_loc=min_loc,
    )
    assert total == 1
    return entries


def test_python_comments_docstrings_and_strings_do_not_count(tmp_path: Path) -> None:
    """Branch keywords in comments, docstrings, and literals are ignored."""
    content = '''\
        # if elif else for while
        """docstring
        if elif else for while
        """
        \'\'\'
        for while if
        \'\'\'
        text = "if elif else for while"
        other = 'for while if'
        x = 1
    '''
    signal = ComplexitySignal(
        name="branch_tokens",
        pattern=r"\b(?:if|elif|else|for|while)\b",
        weight=1,
        threshold=0,
    )

    entries = _detect(tmp_path, "clean.py", content, [signal])

    assert entries == []


def test_c_style_masking_keeps_real_control_flow(tmp_path: Path) -> None:
    """Block comments and strings are masked while real branches still count."""
    content = '''\
        /*
        if (a) { for (;;) { while (b) {} } }
        */
        // if else for while
        const a = "if (x) { while (y) {} }";
        const b = `for (;;) { if (z) {} }`;
        export function walk(xs) {
          if (xs) { return 1; }
          if (xs.length > 2) { return 2; }
          for (const x of xs) { if (x) { break; } }
          return 0;
        }
    '''
    signal = ComplexitySignal(
        name="branch_tokens",
        pattern=r"\b(?:if|for|while)\b",
        weight=1,
        threshold=0,
    )

    entries = _detect(tmp_path, "walk.ts", content, [signal])

    assert len(entries) == 1
    assert entries[0]["score"] == 4
    assert entries[0]["signal_measurements"] == [{"name": "branch_tokens", "count": 4}]


def test_todo_signal_still_matches_comments_not_strings(tmp_path: Path) -> None:
    """Comment-targeted marker signals keep comments but ignore string text."""
    content = '''\
        // TODO first
        // FIXME second
        const a = "// TODO not a comment";
        const b = '// FIXME also not a comment';
        const c = `// HACK template text`;
        const value = 1;
    '''
    signal = ComplexitySignal(
        name="TODOs",
        pattern=r"(?m)//\s*(?:TODO|FIXME|HACK|XXX)",
        weight=2,
        threshold=0,
    )

    entries = _detect(tmp_path, "tasks.js", content, [signal])

    assert len(entries) == 1
    assert entries[0]["score"] == 4
    assert entries[0]["signal_measurements"] == [{"name": "TODOs", "count": 2}]


def test_dart_import_regex_sees_delimiters_but_not_string_bodies(
    tmp_path: Path,
) -> None:
    """String masking preserves quote delimiters needed by import patterns."""
    content = '''\
        import 'dart:async';
        import 'package:flutter/material.dart';
        /* import 'fake_comment.dart'; */
        const text = """
        import 'fake_doc.dart';
        """;
        void main() {}
    '''
    signal = ComplexitySignal(
        name="imports",
        pattern=r"(?m)^\s*import\s+['\"]",
        weight=1,
        threshold=0,
    )

    entries = _detect(tmp_path, "main.dart", content, [signal])

    assert len(entries) == 1
    assert entries[0]["signal_measurements"] == [{"name": "imports", "count": 2}]


def test_multiline_template_and_raw_strings_do_not_count(tmp_path: Path) -> None:
    """Multiline backtick literals are masked like single-line strings."""
    signal = ComplexitySignal(
        name="branch_tokens",
        pattern=r"\b(?:if|for|while)\b",
        weight=1,
        threshold=0,
    )
    ts_content = '''\
        const template = `
        if (a) { for (;;) { while (b) {} } }
        `;
        export function walk(ok) {
          if (ok) { return 1; }
          return 0;
        }
    '''
    go_content = '''\
        const raw = `prose
        if x {
        for y {}
        }
        `
        func walk(ok bool) {
            if ok {
                return
            }
        }
    '''

    ts_entries = _detect(tmp_path, "template.ts", ts_content, [signal])
    go_entries = _detect(tmp_path, "raw.go", go_content, [signal])

    assert len(ts_entries) == 1
    assert ts_entries[0]["signal_measurements"] == [
        {"name": "branch_tokens", "count": 1}
    ]
    assert len(go_entries) == 1
    assert go_entries[0]["signal_measurements"] == [
        {"name": "branch_tokens", "count": 1}
    ]


def test_template_interpolation_remains_visible_code(tmp_path: Path) -> None:
    """Executable template expressions still contribute branch complexity."""
    content = '''\
        const template = `
        ${(() => { if (ready) { return 1; } return 0; })()}
        literal if for while
        `;
    '''
    signal = ComplexitySignal(
        name="branch_tokens",
        pattern=r"\b(?:if|for|while)\b",
        weight=1,
        threshold=0,
    )

    entries = _detect(tmp_path, "interp.ts", content, [signal])

    assert len(entries) == 1
    assert entries[0]["signal_measurements"] == [
        {"name": "branch_tokens", "count": 1}
    ]


def test_python_fstring_hash_and_escaped_newline_masking(tmp_path: Path) -> None:
    """F-string format specs and continued strings do not hide later branches."""
    content = '''\
        def render(value, ready):
            label = f"{value:#x}"
            text = "a\\
        if not a branch"
            if ready:
                return label
    '''
    signal = ComplexitySignal(
        name="branch_tokens",
        pattern=r"\bif\b",
        weight=1,
        threshold=0,
    )

    entries = _detect(tmp_path, "formatting.py", content, [signal])

    assert len(entries) == 1
    assert entries[0]["signal_measurements"] == [
        {"name": "branch_tokens", "count": 1}
    ]


def test_compute_signal_receives_masked_content(tmp_path: Path) -> None:
    """Compute signals must not inspect keywords in comments or strings."""
    content = '''\
        # if in comment
        """if in docstring"""
        text = "if in string"
        if ready:
            value = 1
    '''

    def count_branches(source: str, lines: list[str]) -> tuple[int, str]:
        count = len(re.findall(r"\bif\b", source))
        assert len(lines) == len(source.splitlines())
        return count, f"{count} branches"

    signal = ComplexitySignal(
        name="branches",
        compute=count_branches,
        weight=1,
        threshold=0,
    )

    entries = _detect(tmp_path, "compute.py", content, [signal])

    assert len(entries) == 1
    assert entries[0]["score"] == 1


def test_masking_preserves_offsets_and_line_counts() -> None:
    """Every lexical view keeps the source's length and line structure."""
    samples = [
        (
            "a.py",
            'x = "# not comment"  # if\n"""doc if"""\nif x:\n    pass\n',
        ),
        (
            "a.ts",
            'const s = "/* not comment */"; // if\n/* if */\nconst t = `x // y`;\n',
        ),
        (
            "a.go",
            '/* if */\nconst raw = `if`\nif ok {}\n',
        ),
        (
            "b.ts",
            "const t = `\nif (a) {}\n`;\n",
        ),
        (
            "b.go",
            "const raw = `\nif x {}\n`\n",
        ),
        (
            "a.html",
            '<!-- if -->\n<div>if</div>\n',
        ),
        (
            "a.rs",
            "fn f<'a>(x: &'a str) {\n    // if\n    if true {}\n}\n",
        ),
    ]

    for filename, content in samples:
        comment_view, code_view = _analysis_views(content, filename)
        expected_lines = len(content.splitlines())
        for view in (comment_view, code_view):
            assert len(view) == len(content)
            assert len(view.splitlines()) == expected_lines
        assert len(comment_view.splitlines()) == expected_lines
        assert len(code_view.splitlines()) == expected_lines
