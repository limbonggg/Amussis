# TS security detector packet — 4 verified findings from dogfood review

Worktree fresh off local main HEAD (commit 1114346), branch fix/ts-auth-detector. ABSOLUTE paths. Report to local/reports/ts-security-completion.md. NO PUSH.

File under change: `amussis/languages/typescript/detectors/security/file_checks.py` (plus its tests).

## Finding 1 — first-handler-only auth check (verified)
`_extract_handler_body` extracts only the FIRST serve()/exported handler body; `_handler_has_auth_check` checks only that body. A file with two exported handlers where the second lacks auth is not flagged. Fix: extract EVERY handler body (all serve/handler matches); the missing-auth finding fires when ANY handler body lacks enforcement. Keep one entry per file (the existing finding shape), evidence should name the unchecked handler count/offset if cheap.

## Finding 2 — uncorrelated fallback (verified)
`_has_auth_enforcement` fallback = AUTH_LOOKUP_TOKEN_RE AND `if (!anyIdentifier)` AND denial anywhere — three independent body-wide searches. Fix: correlate. Extract the identifier(s) bound by the auth-lookup assignment (e.g. `const { data: user } = await getUser(...)`, `const session = await getServerSession(...)`) and require the negated branch to reference THAT identifier (e.g. `if (!session`, `if (!user`, `session == null`). Keep the strict `_AUTH_CHECK_RE` fast path.

## Finding 3 — unmasked non-code search (verified)
Handler extraction counts braces on raw source; auth enforcement searches raw text. The module already has `_mask_typescript_non_code` (used by the JSON.parse check). Fix: mask before brace counting and before auth searches, preserving offsets.

## Finding 4 — RLS name-blind window (verified)
The CREATE VIEW check clears a view when ANY `security_invoker=true` appears in the window up to the next CREATE VIEW/EOF. Fix: parse the view name from `CREATE VIEW <name>` and bind the invoker clause to that name — either inside that view's own definition (up to its terminating `;` or the next CREATE VIEW) or in an ALTER VIEW naming the same view. An ALTER VIEW for a DIFFERENT view must not clear it.

## Pins (each must fail on pre-fix code, pass post)
- two-handler file: second handler unauthenticated -> flagged (pre: cleared).
- correlated fallback: auth lookup + unrelated negated branch + unrelated 403 -> NOT cleared (pre: cleared). And a genuinely correlated `if (!session) return 401` -> cleared.
- commented-out `// requireAuth()` or quoted string containing the token -> NOT cleared (pre: cleared via unmasked search).
- RLS: two views, first secured + second unsecured -> second flagged (pre: cleared); ALTER VIEW naming a different view does not clear.
Keep all existing tests in `amussis/tests/lang/typescript/` and `amussis/tests/detectors/` green (search for file_checks tests first).

## Acceptance
lint, typecheck, arch, filesize (this module is not grandfathered — keep it ≤500 lines or split), TS + security detector suites, broad sweep (PIL exempt). Report exact test names + fail-pre evidence.
