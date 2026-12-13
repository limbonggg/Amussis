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
    assert _names(entries)[0].count("::") == 2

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
    assert _names(entries)[0].count("::") == 2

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

    import hashlib

    digest = hashlib.sha256(lines[0].encode()).hexdigest()[:16]
    assert _names(entries) == [
        f"security::json_parse_unguarded::{digest}::1",
        f"security::json_parse_unguarded::{digest}::2",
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

def _edge_entries(content: str) -> list[dict[str, object]]:
    return file_checks_mod._file_level_security_issues(
        filepath="/src/functions/handler.ts",
        normalized_path="/src/functions/handler.ts",
        lines=content.splitlines(),
        content=content,
    )


def _kinds(entries: list[dict[str, object]]) -> list[object]:
    return [entry["detail"]["kind"] for entry in entries]


def test_second_handler_without_auth_is_flagged() -> None:
    """Auth on the first exported handler must not vouch for the second."""
    content = (
        "export async function GET(req: Request) {\n"
        "  requireAuth(req);\n"
        "  return new Response('ok');\n"
        "}\n"
        "export async function POST(req: Request) {\n"
        "  return new Response('ok');\n"
        "}\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_every_handler_with_auth_is_not_flagged() -> None:
    content = (
        "export async function GET(req: Request) {\n"
        "  requireAuth(req);\n"
        "  return new Response('ok');\n"
        "}\n"
        "export async function POST(req: Request) {\n"
        "  requireAuth(req);\n"
        "  return new Response('ok');\n"
        "}\n"
    )

    assert _edge_entries(content) == []


def test_uncorrelated_negated_branch_does_not_clear_handler() -> None:
    """A lookup plus an unrelated negated branch is not enforcement."""
    content = (
        "Deno.serve(async (req) => {\n"
        "  const session = await getServerSession(req);\n"
        "  if (!cache) return new Response('forbidden', { status: 403 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_correlated_negated_branch_clears_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const session = await getServerSession(req);\n"
        "  if (!session) return new Response('unauthorized', { status: 401 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _edge_entries(content) == []


def test_lookup_token_in_comment_or_string_does_not_clear_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  // const session = await getServerSession(req);\n"
        '  const note = "getServerSession";\n'
        "  if (!session) return new Response('unauthorized', { status: 401 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_guard_token_in_comment_or_string_does_not_clear_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  // requireAuth(req);\n"
        '  return new Response("requireAuth is planned");\n'
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_brace_in_string_does_not_truncate_handler_body() -> None:
    """A brace inside a literal must not end the extracted body early."""
    content = (
        "Deno.serve(async (req) => {\n"
        '  const marker = "}";\n'
        "  requireAuth(req);\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _edge_entries(content) == []


def test_first_view_secured_does_not_clear_second_view() -> None:
    content = (
        "CREATE VIEW safe_view WITH (security_invoker = true) AS SELECT 1;\n"
        "CREATE VIEW unsafe_view AS SELECT 2;\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [2]


def test_alter_for_other_view_does_not_clear_unsafe_view() -> None:
    """An ALTER VIEW naming a different view must not vouch for this one."""
    content = (
        "CREATE VIEW unsafe_view AS SELECT 1;\n"
        "ALTER VIEW other_view SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_alter_naming_first_view_clears_it_not_the_second() -> None:
    content = (
        "CREATE VIEW first_view AS SELECT 1;\n"
        "CREATE VIEW second_view AS SELECT 2;\n"
        "ALTER VIEW first_view SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [2]

def test_destructured_auth_lookup_clears_correlated_branch() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const { data: user } = await getUser(req);\n"
        "  if (!user) return new Response('unauthorized', { status: 401 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _edge_entries(content) == []


def test_destructured_auth_lookup_uncorrelated_branch_still_flagged() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const { data: user } = await getUser(req);\n"
        "  if (!cache) return new Response('forbidden', { status: 403 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_alter_view_on_other_schema_does_not_clear_view() -> None:
    content = (
        "CREATE VIEW public.v AS SELECT 1;\n"
        "ALTER VIEW other.v SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_alter_view_on_same_schema_clears_view() -> None:
    content = (
        "CREATE VIEW public.v AS SELECT 1;\n"
        "ALTER VIEW public.v SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert entries == []

def test_earlier_await_binding_does_not_vouch_for_lookup_branch() -> None:
    """The negated branch must guard the lookup's own binding, not an earlier await."""
    content = (
        "Deno.serve(async (req) => {\n"
        "  const session = await redis.get(k);\n"
        "  const profile = await auth.getUser(req);\n"
        "  if (!session) return new Response('forbidden', { status: 403 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_lookup_own_binding_clears_correlated_branch() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const session = await redis.get(k);\n"
        "  const profile = await auth.getUser(req);\n"
        "  if (!profile) return new Response('forbidden', { status: 403 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _edge_entries(content) == []


def test_alter_view_on_different_three_part_name_does_not_clear() -> None:
    content = (
        "CREATE VIEW a.b.v AS SELECT 1;\n"
        "ALTER VIEW x.b.v SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_alter_view_on_same_three_part_name_clears() -> None:
    content = (
        "CREATE VIEW a.b.v AS SELECT 1;\n"
        "ALTER VIEW a.b.v SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert entries == []

def test_alter_view_for_sibling_three_part_name_does_not_clear() -> None:
    content = (
        "CREATE VIEW a.b.v AS SELECT 1;\n"
        "ALTER VIEW a.b.w SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_alter_view_for_sibling_five_part_name_does_not_clear() -> None:
    content = (
        "CREATE VIEW db.schema.a.b.v AS SELECT 1;\n"
        "ALTER VIEW db.schema.a.b.w SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_alter_view_for_quoted_sibling_name_does_not_clear() -> None:
    content = (
        'CREATE VIEW "a"."b"."v" AS SELECT 1;\n'
        "ALTER VIEW a.b.w SET (security_invoker = true);\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [1]


def test_alter_view_for_same_quoted_name_clears() -> None:
    content = (
        'CREATE VIEW "a"."b"."v" AS SELECT 1;\n'
        'ALTER VIEW "a"."b"."v" SET (security_invoker = true);\n'
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert entries == []

def test_throw_denial_in_correlated_branch_clears_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const session = await getServerSession(req);\n"
        '  if (!session) throw new Error("unauthorized");\n'
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _edge_entries(content) == []


def test_throw_without_correlated_branch_still_flagged() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const session = await getServerSession(req);\n"
        '  throw new Error("unauthorized");\n'
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_nested_arrow_auth_does_not_clear_outer_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const helper = () => { requireAuth(req); };\n"
        "  helper();\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_nested_function_auth_does_not_clear_outer_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  function helper() { requireAuth(req); }\n"
        "  helper();\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_outer_handler_own_auth_clears_despite_nested_helper() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  requireAuth(req);\n"
        "  const helper = () => { return 1; };\n"
        "  return new Response(helper());\n"
        "});\n"
    )

    assert _edge_entries(content) == []

def test_nested_method_auth_does_not_clear_outer_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const api = { check() { requireAuth(req); } };\n"
        "  api.check();\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_nested_getter_auth_does_not_clear_outer_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const api = { get check() { requireAuth(req); } };\n"
        "  return new Response(api.check);\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_class_method_auth_does_not_clear_outer_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  class Api { check() { requireAuth(req); } }\n"
        "  new Api().check();\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]

def test_auth_inside_if_block_clears_handler() -> None:
    """A control-flow block is the handler's own scope, not a nested helper."""
    content = (
        "Deno.serve(async (req) => {\n"
        "  if (req) { requireAuth(req); }\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _edge_entries(content) == []


def test_quoted_name_method_auth_does_not_clear_outer_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        '  const api = { "check it"() { requireAuth(req); } };\n'
        '  api["check it"]();\n'
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]

def test_rls_line_numbers_survive_preceding_comments() -> None:
    content = (
        "/* migration note\n"
        "   spanning lines */\n"
        "CREATE VIEW first_unsafe AS SELECT 1;\n"
        "-- TODO: secure the next one\n"
        "CREATE VIEW second_unsafe AS SELECT 2;\n"
    )
    entries: list[dict[str, object]] = []

    file_checks_mod._check_rls_bypass(
        "db/schema.sql", content, content.splitlines(), entries
    )

    assert [entry["detail"]["line"] for entry in entries] == [3, 5]


def test_expression_body_serve_handler_with_auth_is_not_flagged() -> None:
    content = "Deno.serve(async (req) => requireAuth(req) && new Response('ok'))\n"

    assert _edge_entries(content) == []


def test_expression_body_serve_handler_without_auth_is_flagged() -> None:
    content = "Deno.serve(async (req) => new Response('ok'))\n"

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_default_parameter_braces_do_not_truncate_handler_body() -> None:
    content = (
        "export async function GET(req = {}) {\n"
        "  requireAuth(req);\n"
        "  return new Response('ok');\n"
        "}\n"
    )

    assert _edge_entries(content) == []


def test_typed_default_parameter_handler_without_auth_is_flagged() -> None:
    content = (
        "export async function GET(req: Request = {}) {\n"
        "  return new Response('ok');\n"
        "}\n"
    )

    assert _kinds(_edge_entries(content)) == ["edge_function_missing_auth"]


def test_multiline_braceless_denial_clears_handler() -> None:
    content = (
        "Deno.serve(async (req) => {\n"
        "  const session = await getServerSession(req);\n"
        "  if (!session) return new Response(\n"
        "    'x', { status: 401 });\n"
        "  return new Response('ok');\n"
        "});\n"
    )

    assert _edge_entries(content) == []
