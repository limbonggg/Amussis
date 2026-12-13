# TS security detector fixes — completion report

Branch: `fix/ts-auth-detector` (local only, not pushed).
Files: `amussis/languages/typescript/detectors/security/file_checks.py`
(418 lines) plus sibling `auth_scope.py` (226 lines) holding the auth
scope helpers and the shared mask/brace primitives; both under the
500-line limit, neither grandfathered. The split keeps the packet's
size gate: `_blank_nested_function_bodies`, `_branch_window`,
`_auth_lookup_bindings`, `_has_auth_enforcement`, and
`_mask_typescript_non_code` live in `auth_scope.py` (one-way import from
`file_checks.py`); `file_checks.py` keeps extraction/classify,
JSON.parse, and RLS.
Also touched: stale RLS coverage note in
`amussis/languages/typescript/__init__.py` (`phase_sql_security` docstring).

## Finding 1 — every handler checked
`_extract_handler_bodies` collects all `serve()` / exported-handler bodies
(previously only the first). Extraction is parameter-list aware: the body
starts after the closing `)` of the parameter list, so a `= {}` default
does not masquerade as the body, and an expression-body arrow
(`serve(async (req) => requireAuth(req) && …)`) yields its expression text. `_classify_handler_bodies` splits entrypoint
offsets into checked/unchecked; `_file_level_security_issues` still emits one
`edge_function_missing_auth` entry per file, with the summary naming the
unchecked count and entrypoint offset(s).

## Finding 2 — correlated fallback
`_has_auth_enforcement` keeps the strict `_AUTH_CHECK_RE` fast path. The
fallback now extracts the identifier(s) bound by the nearest `= await`
assignment preceding each auth-lookup token (`_auth_lookup_bindings`), with no
statement boundary (`;`/`{`/`}`) between binding and token, and requires a
negated (`if (!x)`) or null-comparison branch on that same identifier plus a
denial inside that branch's consequent (`_branch_window`, scanned to
the terminating `;` at brace depth 0 so multi-line braceless denials are
seen whole): a status/redirect/`throw` denial there clears the handler. Destructured bindings
(`const { data: user } = await getUser(...)`) resolve to their aliases.

## Finding 2b — nested-scope attribution
`_blank_nested_function_bodies` (in `auth_scope.py`) blanks bodies of nested
functions, arrows (block and expression forms), and method/getter/setter or
class shorthand before the enforcement search, preserving offsets. Auth
inside a nested helper no longer clears the outer handler; the handler's own
scope (its body slice, already cut to the outer braces) is searched instead.

## Finding 3 — masked non-code
Entrypoint detection, brace counting (via `_matching_brace` on masked text),
and all auth searches run on `_mask_typescript_non_code` output, which
preserves offsets. Comments and string/template literals can no longer carry
auth tokens, and braces inside literals no longer truncate a handler body.

## Finding 4 — name-bound RLS vouch
`_check_rls_bypass` blanks SQL comments newline-preservingly (offsets
still index the original, so CREATE VIEW line numbers and issue IDs do
not drift after multi-line comments), parses each view name, and
clears a view only when `security_invoker = true` appears in its own CREATE
VIEW statement (to the terminating `;` or next CREATE VIEW) or in an
`ALTER VIEW` naming the same view. `_view_name_key` joins all dotted segments
(lowercased, unquoted) and `_VIEW_NAME_RE` captures every dotted segment
(plain or double-quoted), so `public.v` ≠ `other.v`, `a.b.v` ≠ `x.b.v`,
and `a.b.v` ≠ `a.b.w`.

## Pins (fail-pre / pass-post)
File: `amussis/languages/typescript/tests/test_ts_security_issue_ids.py`

Packet pins (7 failed pre-fix, all pass post-fix):
- `test_second_handler_without_auth_is_flagged` (pre: cleared)
- `test_uncorrelated_negated_branch_does_not_clear_handler` (pre: cleared)
- `test_lookup_token_in_comment_or_string_does_not_clear_handler` (pre: cleared)
- `test_guard_token_in_comment_or_string_does_not_clear_handler` (pre: cleared)
- `test_brace_in_string_does_not_truncate_handler_body` (pre: flagged)
- `test_alter_for_other_view_does_not_clear_unsafe_view` (pre: cleared)
- `test_alter_naming_first_view_clears_it_not_the_second` (pre: flagged line 1)

Clean-direction guards (pass pre and post):
- `test_every_handler_with_auth_is_not_flagged`
- `test_correlated_negated_branch_clears_handler`
- `test_first_view_secured_does_not_clear_second_view`

Hardening pins (added after review probes):
- `test_destructured_auth_lookup_clears_correlated_branch` (failed pre-fix)
- `test_destructured_auth_lookup_uncorrelated_branch_still_flagged`
- `test_alter_view_on_other_schema_does_not_clear_view` (failed pre-fix)
- `test_alter_view_on_same_schema_clears_view`
- `test_earlier_await_binding_does_not_vouch_for_lookup_branch` (failed pre-fix)
- `test_lookup_own_binding_clears_correlated_branch` (failed pre-fix)
- `test_alter_view_on_different_three_part_name_does_not_clear`
- `test_alter_view_on_same_three_part_name_clears`
- `test_alter_view_for_sibling_three_part_name_does_not_clear` (failed pre-fix)
- `test_alter_view_for_sibling_five_part_name_does_not_clear` (failed pre-fix)
- `test_alter_view_for_quoted_sibling_name_does_not_clear`
- `test_alter_view_for_same_quoted_name_clears`
- `test_throw_denial_in_correlated_branch_clears_handler` (failed pre-fix)
- `test_throw_without_correlated_branch_still_flagged`
- `test_nested_arrow_auth_does_not_clear_outer_handler` (failed pre-fix)
- `test_nested_function_auth_does_not_clear_outer_handler` (failed pre-fix)
- `test_outer_handler_own_auth_clears_despite_nested_helper`
- `test_nested_method_auth_does_not_clear_outer_handler` (failed pre-fix)
- `test_nested_getter_auth_does_not_clear_outer_handler` (failed pre-fix)
- `test_class_method_auth_does_not_clear_outer_handler` (failed pre-fix)
- `test_auth_inside_if_block_clears_handler` (failed pre-fix)
- `test_quoted_name_method_auth_does_not_clear_outer_handler` (failed pre-fix)
- `test_rls_line_numbers_survive_preceding_comments` (failed pre-fix: [1, 3] vs [3, 5])
- `test_expression_body_serve_handler_with_auth_is_not_flagged` (failed pre-fix)
- `test_expression_body_serve_handler_without_auth_is_flagged`
- `test_default_parameter_braces_do_not_truncate_handler_body` (failed pre-fix)
- `test_typed_default_parameter_handler_without_auth_is_flagged`
- `test_multiline_braceless_denial_clears_handler` (failed pre-fix)

Probe evidence (post-fix): decoy `session=await redis.get` +
`profile=await auth.getUser` + `if (!session)…403` → bindings `['profile']`,
enforced False; genuine `if (!profile)` → enforced True; keys
`a.b.v → a:b:v`, `x.b.v → x:b:v`; sibling `a.b.v`/`a.b.w` and
`db.schema.a.b.v`/`db.schema.a.b.w` ALTERs now flag line 1.

## Gates
- `make lint` — pass
- `make typecheck` — pass (629 files)
- `make arch` — pass (3 contracts kept)
- `pytest tools/arch/` + TS/security suites — pass
- Broad sweep (`make tests`) — 13693 passed, 20 skipped; sole failure is
  `TestScorecardRendering::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
  (PIL/font, pre-existing environmental, exempt per assignment).
  One transient `test_git_churn` failure appeared in an earlier sweep run
  under parallel load and passes in isolation and on re-run.
- Committed locally on `fix/ts-auth-detector`; not pushed. Tree history:
  `4205b66` main fix, `fa36dc6` nested-scope/cycle follow-up, plus a final
  follow-up fixing RLS line drift (newline-preserving SQL comment blanking),
  parameter-list-aware handler extraction (expression bodies and `= {}`
  defaults), and depth-aware multi-line branch windows.

## Residual limits
- Auth binding window is 240 chars back from the lookup token with a
  statement-boundary guard; exotic multi-line assignments beyond that window
  degrade to "flagged" (revealing direction).
- SQL: a `security_invoker = true` string literal inside a view body still
  counts as the clause; a CREATE VIEW with no parseable name is flagged.
- Nested-scope blanking covers function declarations, arrows
  (block/expression), and method/getter/setter/class shorthand matched by
  `_METHOD_BODY_RE` on raw source (quoted names included); control-flow
  keywords (`if`/`for`/`while`/`switch`/`catch`/`with`) are explicitly
  excluded so their blocks remain the handler's own scope. Exotic
  computed-name or generator methods degrade to searching the full body
  (the pre-fix behavior) rather than blanking unrelated code.
