"""Issue IDs for security checks that can match one line more than once.

A security entry is named ``security::<check>::<path>::<line>``, so two matches
of one rule on a single source line produced one issue ID and the issue store
kept only the last: two unguarded ``JSON.parse()`` calls on a line, or two
``CREATE VIEW`` statements on a line, reported one issue instead of two.

The suffix is applied only where a line is ambiguous -- a single match keeps
its unsuffixed ID so existing suppressions do not churn.
"""

from __future__ import annotations

import amussis.languages.typescript.detectors.security.file_checks as file_checks_mod

def _names(entries: list[dict[str, object]]) -> list[str]:
    return [str(entry["name"]) for entry in entries]

def test_two_json_parse_calls_on_one_line_get_distinct_ids() -> None:
    lines = ["const a = JSON.parse(first); const b = JSON.parse(second);"]
    entries: list[dict[str, object]] = []

    file_checks_mod._check_json_parse_unguarded("src/parse.ts", lines, entries)

    assert len(entries) == 2
    assert len(set(_names(entries))) == 2

def test_three_json_parse_calls_on_one_line_get_three_ids() -> None:
    lines = ["JSON.parse(a); JSON.parse(b); JSON.parse(c);"]
    entries: list[dict[str, object]] = []

    file_checks_mod._check_json_parse_unguarded("src/parse.ts", lines, entries)

    assert len(entries) == 3
    assert len(set(_names(entries))) == 3

def test_single_json_parse_keeps_the_unsuffixed_id() -> None:
    lines = ["const data = JSON.parse(raw);"]
    entries: list[dict[str, object]] = []

    file_checks_mod._check_json_parse_unguarded("src/parse.ts", lines, entries)

    assert len(entries) == 1
    # ``security::<check>::<path>::<line>``: three separators, no occurrence.
    assert _names(entries)[0].count("::") == 3

def test_two_create_views_on_one_line_get_distinct_ids() -> None:
    content = "CREATE VIEW first_view AS SELECT 1; CREATE VIEW second_view AS SELECT 2;\n"
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert len(entries) == 2
    assert len(set(_names(entries))) == 2

def test_single_create_view_keeps_the_unsuffixed_id() -> None:
    content = "CREATE VIEW only_view AS SELECT 1;\n"
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert len(entries) == 1
    assert _names(entries)[0].count("::") == 3

def test_later_views_invoker_does_not_vouch_for_an_earlier_view() -> None:
    content = (
        "CREATE VIEW unsafe_view AS\n"
        "SELECT * FROM users;\n"
        "CREATE VIEW safe_view WITH (security_invoker = true) AS\n"
        "SELECT * FROM accounts;\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]

def test_the_discriminator_is_the_ordinal_not_the_character_offset() -> None:
    """An offset shifts when the line is edited; an ordinal does not."""
    lines = ["JSON.parse(first); JSON.parse(second);"]
    entries: list[dict[str, object]] = []

    file_checks_mod._check_json_parse_unguarded("src/parse.ts", lines, entries)

    assert _names(entries) == [
        "security::json_parse_unguarded::src/parse.ts::1::1",
        "security::json_parse_unguarded::src/parse.ts::1::2",
    ]


def test_a_commented_out_invoker_fix_does_not_vouch_for_the_view() -> None:
    """A ``--`` comment is not a clause, so it cannot make a bypass look fixed."""
    content = (
        "CREATE VIEW unsafe_view AS\n"
        "SELECT * FROM users; -- TODO: enable security_invoker = true later\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_a_block_commented_invoker_fix_does_not_vouch_for_the_view() -> None:
    content = (
        "CREATE VIEW unsafe_view AS\n"
        "/* security_invoker = true */\n"
        "SELECT * FROM users;\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_a_real_invoker_clause_still_counts_after_comment_stripping() -> None:
    """The clean direction must survive the comment stripper."""
    content = (
        "CREATE VIEW safe_view\n"
        "WITH (security_invoker = true) -- apply the caller's RLS\n"
        "AS SELECT * FROM users;\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert entries == []
