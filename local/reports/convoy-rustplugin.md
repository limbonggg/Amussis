# Convoy review — Amussis Rust plugin (`amussis/languages/rust/`)

Lens: senior Rust toolchain engineer. Method: source audit of all plugin
modules + live reproducers in `/tmp` against cargo/rustc/clippy 1.100.1
(no scan run against any repo; `/home/viclatez/Project/bractea-amussis-v2`
untouched). Prior validated findings in
`local://reports/bractea-v2-findings.md` were read first and are not
duplicated except where this lens adds mechanism-level evidence
(ScanQual-D2 below is the one deliberate overlap — see §2).

Headline: the transport layer (JSON envelope parsing, partial-output
retention, timeout honesty, workspace-lint dedup/reattribution, wave-4
rustdoc consolidation) is genuinely well-built and unusually well-pinned
by tests. The remaining defects cluster in three places: (1) diagnostic
*identity* — who owns a diagnostic and what its work-item id is;
(2) *forced lint policy* overriding project intent; (3) regex-layer
Rust parsing (extractor fallback, policy detectors, coverage heuristics)
silently diverging from compiler semantics. Items are ordered by
severity within each section, not by likelihood of being already known.

---

## 1. Work-item identity collisions: same-line diagnostics collapse (HIGH)

**Where:** `phases.py:241-252` (`_make_rust_tool_phase`), fed by
`tools_messages.py:314-323`.

Every non-workspace-lint entry gets issue name
`{detector}::{line}`; `make_issue` builds the id as
`{detector}::{file}::{name}` (`engine/contracts/issues.py:88`). Column,
lint code, and message text are **not** in the id. Only the two
workspace-dedup lints (`cargo_common_metadata`,
`multiple_crate_versions`) received per-fact entry ids in the c207e8e
clippy-mechanics fix; ordinary diagnostics were left line-keyed.

**Reproduced** (parser entries → `make_issue`, synthetic cargo JSON):
three diagnostics on `src/lib.rs:10` — `clippy::doc_markdown` col 3,
`clippy::needless_return` col 20, `clippy::doc_markdown` col 9 with
different text — produce **one unique id of three**:
`clippy_warning::src/lib.rs::clippy_warning::10`. The parser correctly
keeps all three as distinct entries (its dedup key at
`tools_messages.py:300-306` includes column+code+rendered), and the
phase even publishes `potentials = {clippy_warning: 3}`, but the stored
inventory collapses to one item, last-write-wins on detail/message.

**Scenario:** a file with two pedantic hits on one long line (common:
`doc_markdown` + `missing_panics_doc` on a pub fn signature line;
`unused_self` + `must_use_candidate` likewise) scans as one finding;
fixing the visible one and rescanning sees the other "reappear" as a
reopen. Score denominators (potentials) and open-item counts diverge.

**Fix direction:** stable entry id for *all* tool entries, e.g.
`{code}@{line}:{column}` (+ short digest of message text when column
absent), mirroring the workspace-fact slug already at
`tools_messages.py:51-78`. The slug machinery exists; the gap is that
only two lints use it. (Precedent elsewhere in-tree: the cxx cppcheck
phase already composes `line + md5(message)[:8]`,
`cxx/phases.py:223`.) Pin: two same-line different-lint diagnostics →
two ids (extend `test_clippy_phase_keeps_workspace_facts_as_distinct_items`
pattern in `tests/test_phases.py:134`).

Blast radius beyond Rust (verified in source, for the framework
owner): the identical line-only fallback lives in the shared tool
phase factory — `generic_parts/tool_factories.py:105`
(`entry.get("id") or f"{smell_id}::{entry['line']}"`, used via
`make_tool_phase` by go/cxx/rust/kotlin phases) with the same
construction mirrored in `_issue_name` (`tool_factories.py:246`) and
consumed by the ktlint fixer (`kotlin/fixers.py:148`). Fixing only
the Rust parser leaves every other language on the shared factory
with the same collision. The durable fix is in the factory (compose
line+code/column+message-digest when no entry id is supplied), with
the Rust workspace-lint path as the existence proof.

Related identity gap (LOW): rustc warnings arriving via the clippy
phase (`dead_code`, `unused_imports`, …) have no `detail.kind` (kind is
only set for `clippy::` codes, `tools_messages.py:165-168`), so
auto-clustering (`engine/_plan/cluster_strategy.py:50-59`) puts all of
them in one subtype-less `detector::clippy_warning` cluster mixed with
any future kind-less clippy entries. Per-code kind for rustc codes
would fix both clustering and `show` grouping.

## 2. ScanQual-D2 verified: one compiler error = up to three scored issues, conditionally (HIGH)

**Where:** `tools.py:54-63` (three commands), `tools_messages.py:338-402`
(three parsers over one shared `_parse_cargo_messages`),
`phases.py:258-286` (three detector phases), registry
`base/registry/catalog_entries.py:271-295`.

**Verified live** in `/tmp/rustprobe` (`pub fn f() -> UndefinedType`):
the single `E0425` is returned by `run_cargo_result(CLIPPY…)`,
`run_cargo_result(CHECK…)`, **and** `run_rustdoc_result` — three
entries, three detectors, for that error class. Precision on when the
third copy exists (all verified against cargo/clippy/rustdoc 1.100.1,
`/tmp/rustprobeD2`):

- **Unconditional double-count:** a body-only error
  (`pub fn f() -> usize { undefined_name }`) is emitted identically by
  `cargo check` and `cargo clippy` → `cargo_error` + `clippy_warning`.
  `cargo doc` emits **zero** compiler-messages for it (rustdoc does not
  typecheck bodies; the run succeeds, modulo doc warnings).
- **Conditional third copy:** a signature-level error
  (`pub fn f() -> UndefinedType`) fails the rustdoc build before
  rustdoc proper runs, and `cargo doc` emits the same `error E0425`
  compiler-message → third copy as a `rustdoc_warning` item whose
  summary is a compiler error, not a doc problem. So "triple" is exact
  for errors surfacing in rustdoc-processed positions (public
  signatures/macros — the surface rustdoc exists for) and "double"
  otherwise. ScanQual-D2's name is right for the worst case; the
  unconditional floor is 2×.

Mechanism:

- `parse_clippy_messages` allows `warning|error` with **no code-namespace
  filter**, so rustc errors (and rustc warnings) ride the clippy phase.
- `parse_cargo_errors` allows `error` — same rustc errors, second copy.
- `parse_rustdoc_messages` allows `warning|error` — rustdoc-build
  failures ride the rustdoc phase as items (see above). Note the
  phase still fails *honestly* without them: entries==[] with rc!=0 →
  `tool_failed_unparsed_output` reduced coverage — the parser dropping
  spanless errors is not what saves honesty there.
- No cross-detector dedup exists or should be added at this layer:
  detectors are independent phases with per-detector issue-id
  namespacing and per-detector coverage/potential bookkeeping. The
  disjoint-at-warning-level part is only lint namespaced codes
  (`clippy::`/`rustdoc::`); rustc E-codes and denied-rust-lint errors
  (verified: `[lints.rust] dead_code="deny"` error lands in **both**
  clippy and check entries) are the overlap.

Scoring impact is worse than a 3× count in one pool: `cargo_error` and
`clippy_warning` score in **Code quality**, `rustdoc_warning` in
**Test health** (`catalog_entries.py:274,283,292`). One broken public
signature taxes two dimensions. Add the pre-existing tier split —
`tool_phase_check` passes `tier=3` (`phases.py:276`) while the registry
meta says `tier=2` (`catalog_entries.py:287`); the issue carries 3, the
catalog 2, so any tier-keyed reporting disagrees with stored items
(LOW, but it is precisely this detector that is miscounted).

Adjacent scoping hole in the same commands: **`scope_cargo_command`
runs `--workspace` for non-package subdirs**
(`tools.py:101-107`): when `find_manifest_dir(scan_path)` returns
None (scan of a directory with no enclosing `Cargo.toml` — e.g. a
top-level `tools/` folder in a workspace whose root manifest is a
sibling, or any subdir of a monorepo root above the member dir)
the command is returned unchanged, so clippy/check run
`--workspace` from the workspace-root cwd while the parser then
drops every out-of-scan_root span (`tools_messages.py:254-255`).
Result: a full-workspace tool run whose findings all filter away
reads as a clean zero for the scanned subdir, instead of a scoped
run or an honest "no enclosing package" error. (When a manifest
*is* found above the scan path this doesn't fire — `find_manifest_dir`
walks ancestors — so the hole is specifically the no-enclosing-
manifest case, plus the equal-to-root case where whole-workspace
selection is intended.) Same shape as §7.1: the selection logic
silently widens scope, and the parser filter converts the widening
into false-clean rather than noise. Prefer: no enclosing manifest
→ tool phase reports reduced coverage ("no enclosing Cargo.toml"),
mirroring the rustdoc no-library-packages skip honesty.

Note the same partition failure at warning level: a project-denied
rustc lint (`dead_code` denied via `[lints.rust]`) emits level=error
and lands in both clippy and cargo_error detectors. And the
deliberate-adjacent double-count: `todo!()` fires clippy::todo
(forced, below), the `todo_macro` smell (`detectors/smells_catalog.py:37-41`),
and the structural complexity TODO signal (`phases.py:136-140`) — three
detectors, one fact, three different mechanisms.

**Fix direction — partition by code namespace, not cross-phase dedup.**
Cross-phase dedup would couple three independently-timed phases and
their coverage/potential bookkeeping. The clean cut:

- `cargo_error`: rustc diagnostics (code not `clippy::*`/`rustdoc::*`),
  warning+error — it becomes the single home for rustc output. (Today
  it drops rustc *warnings*, which is why they ride clippy mislabeled
  as `clippy_warning`.)
- `clippy_warning`: `clippy::*` only, warning+error (denied clippy
  lints stay).
- `rustdoc_warning`: `rustdoc::*` only. Compiler errors during
  `cargo doc` still drive the phase's `tool_failed` status and the
  `failed_package_ids` attribution (already computed independently in
  `parse_rustdoc_messages_with_failures`, `tools_messages.py:405-428`),
  but stop minting `rustdoc_warning` *items* for non-doc errors.
  (Related precision: `broken_intra_doc_links` is default-warn —
  verified it fires with no `RUSTDOCFLAGS` at all — so the
  consolidated run's appended `-W rustdoc::broken_intra_doc_links`
  is partly redundant but harmless; it does guarantee the lint
  against projects that allow it in `[lints.rust]`, which is the
  §3 intent problem in miniature. The similarly-appended
  `private_intra_doc_links` is allow-by-default upstream, and
  `missing_crate_level_docs` likewise, so those two `-W`s are the
  load-bearing ones.)

Partial-finding retention on failure (a pinned, tested behavior —
`tests/test_native_scope.py:75-131`) survives: clippy warnings emitted
before a compile error still parse and still surface.

## 3. Forced pedantic/cargo/restriction lints override project `[lints]` intent (HIGH)

**Where:** `tools.py:54-59` —
`-- -W clippy::pedantic -W clippy::cargo -W clippy::unwrap_used
-W clippy::expect_used -W clippy::panic -W clippy::todo
-W clippy::unimplemented`.

**Verified live:** a fixture with
`[lints.clippy] pedantic="warn", doc_markdown="allow"` emits **no**
`doc_markdown` under plain `cargo clippy`, and **does** emit it once
`-W clippy::pedantic` is appended (Amussis args come last and win).
In-source `#![allow(clippy::doc_markdown)]` *is* respected (verified) —
so the override bites exactly the modern, recommended configuration
surface (`[workspace.lints]` / `[lints]` tables), not old-style inner
attributes. `lint_groups_priority` itself appears as a diagnostic in
such configs [INFERENCE: it fired in both runs above].

Consequences:

1. **False-positive generator by design:** projects that triaged
   pedantic noise into `[lints] allow` entries get those exact lints
   re-reported as T2 findings. This is the largest single source of
   the bractea mechanical tail [INFERENCE from scan arithmetic:
   scan-1 Code quality = 668 items; named non-clippy policy/smell/
   structural detectors account for ~175; remainder ≈450–500 is
   clippy-phase output, the bulk of it pedantic-group lints that are
   allow-by-default upstream].
2. **Restriction lints** (`unwrap_used`, `expect_used`, `panic`) are
   off-by-default upstream precisely because most codebases want them
   test-only. Amussis honors that partially (test-zone + inline
   `cfg(test)` exemptions), but see §4 for the holes.
3. **cargo group** on a private workspace is mostly noise by upstream
   design intent (`multiple_crate_versions` is already special-cased;
   `cargo_common_metadata` demands publishing metadata from private
   crates — the plugin's own `is_publishable_package` logic in
   `support_manifest.py:70-94` knows better, but the clippy command
   doesn't consult it).

**Is per-lint clustering the right answer to this noise? No — it is
necessary but not sufficient, and treating it as sufficient is how the
tail became permanent.** Clustering (per-lint `detail.kind` →
`auto::clippy_warning::<lint>`, `cluster_strategy.py:51-53`) fixed the
*grouping* failure (one mega-cluster → per-lint clusters, c207e8e) and
that was a real fix. But clustering is a display/work-queue device: it
does not change (a) score denominators — every pedantic hit still sits
in the Code-quality pool dragging the strict score; (b) queue volume —
40 auto-clusters of backlog that, per
`bractea-v2-findings.md`, has never been promotion-tested end-to-end;
(c) signal ratio for the human triaging — a lint the project already
allowed in `[lints]` reappears as "T2, medium confidence, fix me".

**Recommendation (opinionated):** stop forcing groups wholesale.
Run clippy with the project's own lint configuration as the baseline
(no `-W` injections), plus the *default-warn* set clippy already emits.
If a pedantic/restriction signal is wanted, make it an explicit,
inventoried opt-in (e.g. `AMUSSIS_CLIPPY_EXTRA_LINTS` or a
backlog-only tier) rather than the scored default. Concretely:

- Default command: drop `-W clippy::pedantic -W clippy::cargo` and the
  three restriction `-W`s. Keep JSON/`--no-deps`/`--all-targets`.
- If the product wants pedantic *visibility* (a legitimate review
  aid), emit those as a separate detector (e.g. `clippy_pedantic`,
  tier 4/backlog, excluded from the objective score pool) — visible in
  `show`, absent from denominators. That preserves the bractea
  experience (mechanical tail existed and was triaged in batches)
  without letting opt-in style lints tax the strict score.
- Minimum viable step if the above is too much: keep forcing, but
  *respect* `[lints]` by appending `-A` for lints the workspace table
  sets to allow — i.e. parse `[lints.clippy]`/`[workspace.lints.clippy]`
  and re-assert specific lint levels after the group flags. This
  respects explicit project intent while keeping coverage. Halfway
  measure; the pool problem remains.

Evidence for "noise dominates": CHANGELOG (c207e8e entry) records
453→280 clippy findings on an 84-file workspace *after* dedup fixes —
280 findings on 84 files is still ~3.3/file, and that count was
presented as improved. On a 68k-LOC workspace the same rate produces
the observed ~500-item tail. No scored detector where 3+ items/file is
the *good* outcome is measuring defects; it is measuring style deltas
against a lint set the project never adopted.

## 4. Test-zone restriction-lint exemption has holes (MEDIUM)

**Where:** `tools_messages.py:26-32` (exempt set),
`86-98` (`_is_test_zone_file` via `support_zones.py:14-22`),
`257-263` + `tools_cfg_parser.py` (inline `cfg(test)` skip, clippy only).

- **Benches/examples/fuzz unwraps still report.** `benches/` and
  `examples/` classify as SCRIPT, not TEST (`support_zones.py:20`), so
  `clippy::panic`/`expect_used` in a criterion harness — where panic is
  the contract — becomes a production T2 finding. Reproduced:
  `benches/b.rs` panic entry passes through. Same for
  `examples/` demo `unwrap()` chains and fuzz targets (which
  conventionally `unwrap` harness inputs). Fix: exempt restriction
  lints in TEST **and** SCRIPT zones, or better in any non-PRODUCTION
  zone (the severity rationale is production-only).
- **In-source `#[cfg(test)]` helper *functions* (not modules) in
  production files:** the inline skip only handles `#[cfg(test)] mod`
  ranges (`tools_cfg_parser.py:12-40`). A `#[cfg(test)] fn helper()`
  with `unwrap()` inside `src/lib.rs` reports. Also
  `#[cfg(any(test, feature="x"))] mod` correctly does **not** skip
  (pinned by test) — production-reachable code must report; that part
  is right.
- The exemption is clippy-parser-only. Rustdoc/cargo phases don't
  apply the inline skip — currently harmless (they don't carry these
  codes), but it becomes load-bearing if §2's partition is *not*
  adopted. Note for whoever implements §2.
- Exempt set is exactly 3 lints. `clippy::todo`/`unimplemented` in
  tests (placeholder test bodies are idiomatic) still report — minor,
  same fix.

## 5. Dedup key fragility and parser brittleness (MEDIUM)

**Where:** `tools_messages.py:299-309` (dedup key),
`264` (code extraction), `208-212` (primary-span pick),
`243-249` (spanless drop).

1. **Dedup keys on full `rendered` text** — the very field the
   workspace-lint path (correctly) refuses to key on because "the same
   fact renders with different boilerplate tails per emitting target"
   (`tools_messages.py:277-288`). Reproduced: identical diagnostic
   (same file/line/col/code/message) whose rendered differs only by a
   trailing `= note:` line is **not** deduped → duplicate items for
   the lib + lib-test double compilation under `--all-targets`.
   lib/test renderings usually match, which is why tests pass, but
   any target-dependent help text (suggestion availability differs
   under `cfg(test)`) splits the fact. Fix: key on
   `(file, line, col, code, message.message)` — the structured fields,
   like the workspace path does.
2. **One malformed diagnostic nukes the phase.** `code` is accessed as
   `(message.get("code") or {}).get("code")` (`:264`); if a future/
   third-party `cargo` emits `code` as a bare string this raises
   `AttributeError`, which `run_tool_result` converts to
   `parser_exception` with **zero** entries — all good diagnostics in
   the same run are discarded (reproduced). Cargo's format is stable,
   so likelihood is low; cost asymmetry says guard with `isinstance`.
3. **Spanless diagnostics silently dropped** (`:243-245`): crate-level
   errors without spans (manifest/linker/build-script failures)
   produce no entry. The phase still reports honestly *as a phase*
   (non-zero exit + no entries → `tool_failed_unparsed_output`,
   reduced coverage), so this is not a false-clean bug — but the
   *reason* is lost: `cargo_error` shows reduced coverage with a
   generic message instead of "build script failed: …". A single
   manifest-attributed pseudo-entry (or at least first-spanless-error
   text in the failure message) would make reduced coverage actionable.
4. **No-primary-span fallback attributes to `spans[0]`** (`:208-212`),
   which is a *secondary* span by construction when no span is marked
   primary. Reproduced: two secondary spans → entry attributed to the
   first secondary's file/line. Real rustc diagnostics virtually
   always mark a primary, so impact is narrow, but when it fires it
   files the finding in the wrong file with a straight face. Prefer
   dropping (with the §5.3 treatment) over guessing.
5. **Primary span with empty `file_name`** wins the pick and the whole
   diagnostic drops even if a secondary span names a real file
   (reproduced). Merge 4+5: pick the first span (primary preferred)
   *with a usable file+line*.

## 6. Cargo invocation policy: `--all-features` phantom errors (MEDIUM)

**Where:** `tools.py:54-63` (both commands `--all-targets
--all-features`).

Verified: a crate with mutually exclusive features
(`#[cfg(all(feature="a",feature="b"))] pub fn broken(){ undefined_xyz }`)
is clean under default features and produces a `cargo_error` E0425
(×3 detectors, per §2) under Amussis's `--all-features`. `--all-features`
unions every feature; real crates with alternative-runtime features
(tokio/async-std), backend-selection features, or `#[cfg]`-gated
dependency-specific code paths fail union builds that no supported
configuration exhibits. The finding is technically true ("some feature
combination doesn't compile") and practically false ("the crate
doesn't compile") — and it is scored as a top-tier compile error.

Fix direction: `--all-features` is the right default for *coverage*
intent, but union-only failures should be recognizable as such.
Cheapest honest version: when `--all-features` fails, the phase
already keeps partial entries — add a second-chance default-features
run only to *classify* (entries that vanish without `--all-features`
get a `feature-union-only` detail flag / lower tier), not to suppress.
Simpler alternative used by peer tools: default-features check as the
scored `cargo_error`, `--all-features` clippy as coverage. Either way,
today's behavior manufactures T-highest-tier findings from
configurations nobody ships. `[INFERENCE]` on prevalence in the wild;
the mechanism is verified.

Adjacent: `CARGO_ERROR_CMD` lacks `--no-deps` while clippy has it
(`tools.py:55,62`) — `cargo check` re-lints nothing but *does* fully
check dependency code paths whose errors then filter out by scan-root
scope, turning a dependency build failure into an opaque reduced-
coverage clippy+check+rustdoc triple failure. Acceptable honesty-wise;
worth a comment at the command definition.

## 7. Rustdoc wave-4 consolidation: sound, with three scope edges (MEDIUM/LOW)

The consolidation itself (`tools.py:385-477,480-553`, commit 38aacac)
is well-reasoned: whole-workspace → one `cargo doc --workspace
--keep-going`; subset scopes keep the per-package loop precisely so
out-of-scope packages are "neither documented nor blamed" — and the
`packages == all_packages` gate (`:528`) is the correct guard, since
`scope_cargo_command` cannot scope `cargo doc` to a subdirectory
containing all members without also documenting out-of-subdir members.
Failure attribution via error-level `package_id` → metadata names
(`:414-419`, `tools_messages.py:405-428`) survives the single-run
merge, and parser meta now flows through the unparsed-output branch
(`tool_runner.py:210-212`). Phase budget exhaustion degrades to
`tool_timeout` with entries-so-far in both paths (pinned by
`test_scan_scope.py:232-282`). This section is mostly affirmation;
the edges:

1. **(MEDIUM) Ancestor-package inclusion bug in subset scoping.**
   `_extract_workspace_rustdoc_packages` (`tools.py:224-228`) includes
   a package when `package_root.is_relative_to(scan_root)` **or**
   `scan_root.is_relative_to(package_root)`. The second disjunct exists
   for scans *inside* a package (`ws/a/src` → package `ws/a`). But it
   also fires for a scan of a *nested member's* directory:
   scan `ws/outer/inner/` (inner is its own workspace member) includes
   package `ws/outer` because the scan root is relative to it.
   Reproduced against `_extract_workspace_rustdoc_packages` directly:
   `scan=/ws/other/src` returns `['other', 'rootpkg']` — the root
   package leaks into a member scan. Effect: whole-workspace gate
   (`packages == all_packages`) can spuriously pass on member scans of
   root-package workspaces → consolidated `cargo doc --workspace`
   documents siblings, parser filters entries by scan root (findings
   clean) but a *sibling's* rustdoc failure still flips the phase to
   `tool_failed` and prefixes the message with the sibling's name —
   exactly the out-of-scope blame the subset loop exists to prevent.
   Fix: include-by-containment (`package_root ⊆ scan_root`) and
   include-by-ancestry only when `scan_root` is inside the package
   *and* no nearer package contains it (nearest-manifest ownership,
   mirroring `find_manifest_dir`).
2. **(LOW) Consolidated timeout ignores `AMUSSIS_RUST_TOOL_TIMEOUT`.**
   Default budget is `max(tool_timeout, 600)` (`:368`); an operator who
   lowered the per-tool timeout to 30s still gets a 600s consolidated
   `cargo doc`. The per-package loop honors `tool_timeout`
   (`min(tool_timeout, remaining)`, `:463`), metadata honors neither
   (fixed 120s cap, `:514` — documented in the rust README, itself
   now stale, §11). Inconsistent knob semantics; at minimum document,
   better: consolidated timeout = `min(remaining, tool_timeout)` when
   the operator explicitly set the env var.
3. **(LOW) First-failure-only attribution.** `:415-419` breaks after
   the first failing package; with `--keep-going` there may be
   several. Entries carry per-file truth, so this is message quality
   only — name all failing packages or count them.
4. **(LOW) `_filter_existing_rustdoc_entries(result.entries, scan_path)`
   (`:411,465`)** passes the *scan* path as the join root. Correct
   today only because parser entries are scan-relative; if a future
   parser change emits workspace-relative files the filter silently
   drops everything (entries whose joined path doesn't exist).
   The consolidated whole-workspace case works because scan root ==
   workspace root there. Fragile coupling — join against
   `find_workspace_root(scan_path)` and store workspace-relative, or
   assert the invariant. Note the filter also *hides* parser
   misattribution (wrong-file entries vanish instead of surfacing as
   phantom findings) — a feature for scoring, a smell for debugging.

`_LIB_TARGET_KINDS` includes `proc-macro` (`:93`): correct to include
(proc-macro crates have lib targets rustdoc can process;
verified `cargo doc` handles them). Multi-lib-target packages (lib +
custom `crate-type` rlib/cdylib targets) collapse to one package doc
run — `cargo doc --lib` documents the primary lib target; findings in
secondary crate-type targets' root files are missed. Rare; note only.

## 8. Workspace-lint reattribution edges (LOW)

**Where:** `tools_messages.py:178-206,275-298`.

The mechanism (dedup by `(code, message-text)`, slug per fact,
reattribute to owning manifest, per-fact entry id) is correct and
well-tested (`tests/test_tools.py:949-1074`). Edges:

1. **Member scans permanently lose `multiple_crate_versions`.**
   Reattribution targets the root manifest; the
   `attributed.is_relative_to(scan_root)` check (`:295`) then drops it
   on any member/subdir scan, even when cargo emitted it on the
   scanned member's own target (reproduced). The fact concerns the
   member's dependency graph; dropping it silently on the most common
   scoped-scan shape is a coverage hole. Options: attribute to the
   scanned member's manifest on member scans, or keep workspace-root
   attribution but exempt workspace facts from the scan-root filter
   (store root-relative — `make_issue` already normalizes to project
   root, `issues.py:87`, so out-of-scan-root files are representable).
2. **Unknown-package fallback misattributes to the envelope manifest.**
   If `cargo_common_metadata` names a package absent from the
   package index (excluded member, renamed `[lib]`, index built from
   a different root), `_workspace_lint_file` falls through to the
   *emitting* package's `manifest_path` — an arbitrary checked target
   (reproduced: fact about `renamed-pkg` filed on `b/Cargo.toml`).
   Wrong-file attribution is worse than the span attribution it
   replaced. Prefer dropping to the original span (still wrong-ish
   but at least the emitting target) or to the root manifest.
3. The scan-root filter runs on the *original* span before
   reattribution (`:254-255` before `:291-298`): a workspace fact
   first emitted on an out-of-scope target is dropped, but a later
   emission on an in-scope target still lands (seen-set only records
   post-filter facts) — behavior is fine, but the ordering means
   (1)'s loss is total on member scans regardless of emission span.
4. **Fact slugs omit the package name — ids stay unique, grouping
   conflates.** `_workspace_fact_slug` (`:61-64`) returns the bare
   field (`description`) for `cargo_common_metadata`. Verified
   end-to-end: packages `a` and `b` both missing `description` mint
   identical entry ids (`clippy::cargo_common_metadata::description`)
   on *different* files — the full issue ids remain unique only
   because the file is a separate id component
   (`clippy_warning::a/Cargo.toml::…` vs `…::b/Cargo.toml::…`), so
   there is **no** id collision. The real consequence is downstream
   grouping: per-lint/per-fact clustering and any slug-keyed
   aggregation treat two packages' distinct facts as one kind.
   Include the normalized package name in the slug
   (`<pkg>::<field>`) for symmetry with the
   `multiple_crate_versions` slug, which embeds the dependency.
5. **`_WORKSPACE_DEDUP_LINTS` covers 2 of the forced cargo-group
   lints.** `-W clippy::cargo` enables ~10 lints
   (`tools.py:54-59`); only `cargo_common_metadata` and
   `multiple_crate_versions` get the (code, message-text) dedup +
   reattribution. Live probe (`/tmp/rustprobeGrp`, two-member ws,
   `-W clippy::cargo`): each metadata fact was emitted 4× (once per
   checked target: lib+test × 2 members) and correctly collapsed by
   the dedup path — but any other cargo-group lint whose fact does
   not live on the emitting target's span (e.g.
   `wildcard_dependencies` per-target re-emission) reaches the
   generic dedup instead, whose key includes the full `rendered`
   text (§5.1) and therefore only collapses byte-identical
   re-emissions. If §3's de-forcing of the cargo
   group lands, this shrinks to whatever projects enable themselves;
   until then, extend `_WORKSPACE_DEDUP_LINTS` to the cargo-group
   set or key generic dedup on structured fields (§5.1) so per-target
   re-emission collapses for all codes.

## 9. Regex-layer Rust parsing diverges from the compiler (MEDIUM)

The plugin has three regex Rust readers: the extractor fallback
(`extractors.py`), the policy-detector block readers
(`detectors/_shared.py`), and text scanners (`support_text.py`,
`test_coverage.py`, `detectors/cargo_policy.py`). Scoping precision
for items 1–3: `RustConfig` registers `extractors.extract_functions`
(`__init__.py:154`), which prefers tree-sitter
(`extractors.py:188-211`); the regex bugs below therefore bite
(a) no-extras installs (tree-sitter unavailable — the configuration
in this review environment, and the default for anyone who didn't
install the extras), and (b) any file/shape where the TS extractor
returns the fallback. Severity is conditional on install shape, but
the downstream consumers are duplicative: `body_hash` feeds
duplicate detection and boilerplate clustering, params feed
signature analysis — a corrupted body span poisons hashes, not just
param lists. Items 4–6 (policy-detector block readers) are
unconditional: no tree-sitter path exists for them. Reproduced
divergences:

1. **Lifetime apostrophes corrupt body spans (extractor).**
   `_find_body_start`/`_find_matching_brace` (`extractors.py:58-131`)
   treat `'` as a char-literal opener unconditionally. A body
   containing `&'static str` followed later by a char literal swallows
   braces between the two quotes: reproduced function body extending
   **through the next function** (`fn with_lifetime_in_body` body
   included `fn apostrophe_in_comment`'s opening). Duplicate-detection
   hashes, LOC, and signature extraction all consume this body
   (`shared_phases_cache.py:95-98`), so one `&'static` poisons two
   functions' duplicate/signature data. The codebase already has a
   correct char-literal recognizer (`support_text.py:263-300`,
   `_char_literal_end`, lifetime-aware) and a second one in
   `tools_cfg_parser.py:331-348`; the extractor uses neither.
2. **Params split naively on commas** (`extractors.py:41-55`):
   `y: (i32, i32)` yields a phantom param `i32` (reproduced);
   fn-pointer params truncate at the first `)` in the decl regex
   (`[^)]*`, `:37`) — `f: fn(i32) -> i32` parses body-start search
   from mid-signature (body still found by luck via paren-depth
   tracking, params wrong). Signature-variance and duplicate
   param-count comparisons inherit this.
3. **One/two-line functions are dropped entirely**
   (`len(normalized.splitlines()) < 3`, `:154-155`) — by design for
   duplicate detection, but `extract_functions` also feeds signature
   analysis; short accessors (the most signature-sensitive code in
   Rust) are invisible there. Document or split the contracts.
4. **Policy-detector block readers don't mask strings/comments.**
   `_iter_public_functions`/`_iter_public_types`
   (`detectors/_shared.py:86-152`) regex-match raw content;
   `_find_block_start` skips strings when hunting `{`, but the
   *match itself* fires inside raw strings/comments at line starts:
   reproduced `pub fn fake()` inside an `r#"..."#` literal and
   `pub struct Fake` likewise become detector blocks (future-proofing
   / thread-safety / error-boundary candidates). Impact bounded by
   `(?m)^\s*pub` anchoring and real code rarely embeds bare
   `pub fn` at column 0 in strings — but generated-code constants and
   embedded test fixtures are exactly where this happens.
   `detect_import_hygiene` got this right (masked-text offsets,
   `detectors/api.py:280-306`, with the sibling-segment regression
   tests); the block readers should reuse that pattern.
5. **Multi-line attributes break detector suppression checks.**
   `_preceding_metadata` (`_shared.py:275-291`) is line-based: a
   multi-line `#[cfg(...)]`/`#[allow(...)]` whose continuation lines
   don't start with `#[` terminates collection early, so
   `non_exhaustive`/`repr(C)`/python-binding detection misses attrs
   on the first line. Related substring checks are brittle:
   `"repr(c)"` (`api.py:408,423`) misses `#[repr(C, packed)]` and
   `#[repr( C )]`; `_looks_like_ffi_surface` same. These feed
   false positives in future-proofing (see §10).
6. **`_iter_public_types` regex** (`_shared.py:19-21`) matches only
   `pub struct|enum` at line start — misses `pub(crate)` types
   (arguably correct for API-shape purposes), generic-param bodies
   with `where` clauses whose `{` is found but body-slice includes
   trailing where-text (harmless), and structs with body on the
   *same line as a trailing comment containing `{`* (block-start
   skips comments — handled). Acceptable; listed for completeness.

None of these need a parser rewrite: (1) is a one-helper reuse,
(4) is a masking pass the codebase already owns, (5) needs a
delimiter-aware attribute walker (also already owned,
`tools_cfg_parser.py:100-133`).

## 10. Policy-detector false-positive generators (MEDIUM)

These are the plugin's *own* detectors (not clippy), all regex-phrased
judgments scored as findings. Ranked by observed volume on the live
bractea scan (scan1/scan2 reports):

1. **`rust_future_proofing` — 96→103 findings, the largest policy
   detector.** (`detectors/api.py:156-206`). Flags every pub struct
   with ≥2 pub fields lacking `#[non_exhaustive]` and every enum with
   ≥5 variants, tier 3, in *publishable* packages only. The
   publishable gate is thoughtful (`support_manifest.py:70-94`,
   workspace-inheritance aware), but: (a) `#[non_exhaustive]` on a
   struct forces downstream exhaustive-match breakage *today* for a
   hypothetical tomorrow — for libraries with <1.0 stability
   expectations or internal-but-published crates this is churn, not
   defect; at 100+ findings/workspace it is a backlog generator, not
   a signal. (b) FP via §9.5 attr parsing. (c) Enum variant counting
   (`api.py:340`) misses a final comma-less variant (undercount at
   the ≥5 threshold boundary) and counts `#[cfg]`-gated variants
   identically. Recommendation: tier 4 / backlog-only, or gate to
   packages with a published version + docs.rs presence. At minimum,
   do not let a low-confidence style preference outnumber real
   detectors 10:1.
2. **`rust_error_boundary` panic-path rule is too narrow to mean what
   it says, and too broad where it fires.** (`api.py:398-402`): flags
   `panic!/todo!/unimplemented!` and `.lock()/.read()/.write().unwrap()`
   in pub fn bodies — but *not* plain `.unwrap()` on Option/Result.
   A pub fn that `unwrap()`s a parse result (the common real hazard)
   passes; one that unwraps a `Mutex` lock (nearly always infallible
   by mutex poisoning convention unless a thread panicked while
   holding it — worth flagging, fair) fires. The rule as written
   measures "lock unwrap" while claiming "panic-style control flow"
   (summary text, `api.py:147`). Either widen to all unwrap/expect in
   pub bodies (and accept the volume) or rename/re-scope to lock
   poisoning. [INFERENCE on intent; the text/behavior mismatch is
   factual.]
3. **`rust_thread_safety` corpus is workspace-relative-naive.**
   (`api.py:369-371`): `_is_test_content` checks
   `rel(path).startswith("tests/")` — member-crate integration tests
   live at `crates/x/tests/…` and don't match; they're only caught if
   the same file contains `#[test]`/`#[cfg(test)]` text. A
   `tests/common/mod.rs` assertion helper without those markers is
   invisible to the corpus → `thread_contract` FP. Combined with the
   whole-corpus regex (`api.py:435-443`, DOTALL name…Send proximity —
   a doc comment mentioning the type and "Send" within arbitrary
   distance suppresses), this detector is simultaneously FP- and
   FN-prone. Low volume observed (0 on bractea scan1) — latent.
4. **`detect_feature_hygiene` credits a dead code path and misses
   string masking.** (`detectors/cargo_policy.py:339-358`):
   `"workspace.dependencies"` in the section list is passed to
   `_optional_dependency_features`, which does `data.get(name)` on a
   dotted key against a nested dict — always `None` (reproduced:
   workspace optional dep `foo` not credited). Impact bounded (member
   must also declare the feature), but it's dead code claiming to
   handle workspace inheritance — the exact feature this plugin
   elsewhere handles carefully. Top-level `dev-dependencies` optional
   deps likewise uncredited. And `_FEATURE_REF_RE` (`:239`) runs on
   comment-stripped-but-not-string-masked text: reproduced FP from a
   raw-string constant containing `cfg(feature = "ghost2")` →
   tier-2 **high-confidence** "declare this feature" finding, with an
   autofixer that would happily insert `ghost2 = []` into Cargo.toml.
   Autofix-amplified FPs are the worst kind.
5. **`detect_async_locking` std-guard rule** (`detectors/safety.py:24-87`)
   is genuinely good (brace-depth + drop-before-await analysis,
   `:353-406`) — the best detector in the plugin. Residual FP:
   `_STD_GUARD_ACQUIRE_RE` requires `let x = ….lock()…;` shape; guards
   acquired via `match`/`if let` arms escape (FN), and `tracing` spans
   etc. irrelevant. The `blocking_lock` arm (`:70-86`) fires on *any*
   `.lock()` in an async fn in a file that merely *imports* std Mutex
   somewhere (file-level `_uses_std_sync_locks`) — a file with an
   unused/legacy import + one short-lived lock in async code gets a
   tier-3 finding. Acceptable noise; note only.
6. **Smell/clippy overlap** (see §2): `todo!`/`unimplemented!` smells
   duplicate forced clippy lints. If §3's de-forcing happens, keep
   the smells (they're the cheaper, always-on version) and drop the
   clippy forcing — currently both fire.

## 11. Test-coverage attribution bugs (MEDIUM)

**Where:** `test_coverage.py`, `support_resolve.py`, `support_text.py`,
`support_modules.py`.

1. **Owner-boundary promotion over-credits crate-root siblings.**
   `promote_owner_covered_files` (`test_coverage.py:78-146`) has two
   paths: descendant-of-directly-tested-owner (path-based, correct)
   and declared-sibling path (`:126-136`): any file whose *declaring
   parent* also declares a directly-tested file is promoted. The
   docstring says "Only descendants of a directly tested
   **non-crate-root** module are promoted" (`:89-91`), and the
   path-based path excludes `lib.rs`/`main.rs` owners (`:104-105`) —
   but the declared-sibling path has **no crate-root exclusion**.
   Reproduced: `lib.rs` declares `mod a; mod b; mod c;`, `a` directly
   tested → `b` promoted to covered. On a typical crate (lib.rs
   declares 20–50 top modules) one tested module promotes *every*
   sibling the root declares → coverage inflation at exactly the
   scale where the metric matters. The pinning test
   (`test_declared_siblings_share_their_tested_rust_owner`,
   `tests/test_test_coverage.py:64-92`) deliberately promotes
   `#[path]` siblings under `main.rs` — a real pattern (bin+path mods)
   that the implementation generalizes too far. Fix: apply the
   crate-root exclusion to the declared path too, or scope declared
   promotion to `#[path]`-declared siblings (the motivating case)
   rather than plain `mod` siblings. This is likely the single
   largest coverage-honesty bug in the plugin. `[INFERENCE]` on live
   bractea impact magnitude (its Test health read 98–99% across both
   scans, which is *consistent* with over-promotion but also with a
   genuinely well-tested codebase — 877→893 tests were observed
   passing live, so bractea may simply be well covered; the mechanism
   is verified regardless).
2. **`TEST_FUNCTION_RE` misses every non-plain test attribute.**
   (`test_coverage.py:53`): `r"(?m)^\s*#\s*\[\s*test\s*\]"` matches
   only bare `#[test]`. `#[tokio::test]`, `#[async_std::test]`,
   `#[test_case(...)]`, `#[rstest]`, `#[cfg_attr(test, test)]` all
   count as **zero test functions** (reproduced). Downstream
   (`engine/detectors/test_coverage/mapping/analysis.py:64,90-94`):
   file classifies `no_tests` → placeholder/gap findings on fully
   tested async code. tokio::test is the *dominant* async test
   attribute in the Rust ecosystem; this is not an edge case.
   Fix: `\[\s*(?:[\w:]+::)?test(?:\s*\(|\s*\])` plus `test_case`/`rstest`
   prefixes — or count `fn` items under any such attribute block.
3. **`has_inline_tests` is unmasked** (`test_coverage.py:56-58,149-151`):
   matches `#[cfg(test)]`/`#[test]` inside comments (reproduced:
   `// #[test]` → True) and string literals. A production file with a
   commented-out test or a doc-snippet string credits itself as
   self-tested. (Contrast `has_testable_logic`, which strips
   comments.) Also returns False for `#[cfg(any(test, …))] mod` —
   correct-ish (feature-gated tests may not run), but then the module's
   tests, when the feature *is* on, never credit the owner file.
4. **`is_runtime_entrypoint` string false-positive**
   (`test_coverage.py:154-162`): any file whose normalized body
   contains `fn main(` — including trait declarations
   (`trait T { fn main(&self); }`, reproduced → True) and string
   literals (comments are stripped, strings are not) — is exempted
   from no-tests classification. Path checks (`src/main.rs`,
   `src/bin/`, `build.rs`) are correct; the content fallback is too
   loose. Require `fn main(` at item position with no `;`-terminated
   trait context — or drop the content fallback (path-based entrypoint
   detection covers real Rust entrypoints; `fn main` in an oddly-named
   file is rare).
5. **`_expand_use_tree` corrupts braced use-trees containing aliases.**
   (`support_text.py:323-352`): the `as` split (`:328-329`) runs
   *before* brace expansion, so `use foo::{bar as baz, qux};` →
   `['foo::{bar']` (reproduced). Braced alias imports
   (`use serde::{Serialize as _}`-style, `use std::io::{Read as _}`)
   silently fail resolution → dep-graph edge missing, test→source
   mapping miss. Common enough pattern; fix is to split aliases
   per-item inside the brace recursion.
6. **`resolve_use_spec` crate-root fallback over-credits lib.rs.**
   (`support_resolve.py:250-256`, default `allow_crate_root_fallback=True`
   from `test_coverage.resolve_import_spec`): an unresolvable
   `use mycrate::nonexistent::deep` falls back to `src/lib.rs`.
   For coverage mapping this credits the barrel file for any
   own-crate import typo/unresolved re-export. Mitigated downstream
   by barrel expansion, but combined with §11.1 it widens the
   promotion blast radius. The dep-graph caller already passes
   `allow_crate_root_fallback=False` (`detectors/deps.py:324`); the
   coverage caller should justify True or match it.
7. **`has_testable_logic` misses type-alias/const-only files**
   (`test_coverage.py:59-62`): `_LOGIC_RE` requires
   `fn|struct|enum|trait|impl`. A module of `pub type` aliases +
   consts with real invariants (newtype wrappers are usually structs —
   covered) is classified logic-free. Low impact; noted.
   Conversely any `pub struct` (even a zero-field marker) counts as
   testable logic. Both directions are heuristic-fine; §11.1–11.3 are
   the material ones.
8. **`resolve_mod_declaration` falls back past an explicit `#[path]`.**
   (`support_resolve.py:39-51`): if the `#[path]` target isn't in the
   production set (generated/excluded), it credits the conventional
   `foo.rs`/`foo/mod.rs` sibling instead — a *different file* than the
   compiler reads (verified `#[path]` resolution is parent-relative
   and the code's first candidate is right; the fallback is the bug).
   Narrow but wrong-file attribution is the failure mode this plugin
   elsewhere works hard to avoid.

Also verified sound (no action): `#[path]` parent-relative resolution
itself; workspace/`workspace=true`/renamed-path dependency alias
resolution incl. target-specific dep tables (`support_modules.py:231-272`
— `target.'cfg(…)'.dependencies` *are* walked for aliases, though not
for feature crediting, §10.4); `describe_rust_file` bin/test/example
bucket contexts; stat-fingerprinted TOML/workspace caches
(`support_manifest.py:103-242` — self-invalidating, honestly
documented residual).

## 12. Phase-budget & timeout coherence (LOW)

Wave-4's budget design is right (§7 affirmation). Remaining incoherence
is knob semantics across the three cargo invocations:

- `AMUSSIS_RUST_TOOL_TIMEOUT` (default 120s) bounds clippy/check
  invocations and per-package rustdoc, but **not** consolidated rustdoc
  (budget-floored at 600s) and **not** cargo metadata (fixed 120s,
  `tools.py:514`). An operator tuning one knob plausibly expects it to
  bound all Rust native invocations; the rust README even says the
  override "affects only Rust native invocations" and metadata
  "retains its 120-second timeout" — but the 600s floor for
  consolidated doc is undocumented user-facing behavior (only the
  CHANGELOG mentions the budget env var; the plugin README's rustdoc
  section still describes the pre-wave-4 per-package loop, §13).
- Budget exhaustion in the subset loop is checked *between* packages
  (`tools.py:445-457`); a single package's `cargo rustdoc` is bounded
  by `min(tool_timeout, remaining)` — good. In the consolidated path
  the single invocation gets the whole remaining budget in one
  `subprocess.run(timeout=…)`; on expiry, partial output is parsed and
  kept (`tools.py:176-181`) — good, honest reduced coverage.
- Metadata timeout expiry returns `tool_timeout` with `str(exc)` as
  message (`:276-287`) — less actionable than the phase-budget
  messages elsewhere. Cosmetic.

## 13. Documentation drift inside the plugin (LOW)

- `amussis/languages/rust/README.md` "Tool-backed phases" describes
  rustdoc as "once per selected library package with `cargo rustdoc`"
  and timeouts as "Each Rust native invocation defaults to 120
  seconds" — both pre-wave-4. The consolidated `cargo doc` form and
  `AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS` are absent. README is the
  file an operator reads to tune timeouts; stale here actively
  misdirects (§12).
- `phases.py:276` tier=3 vs registry tier=2 for `cargo_error` (§2) —
  one of them is documentation lying to the other layer.
- `test_coverage.py:89-91` docstring ("non-crate-root") vs §11.1
  behavior — the docstring states the intended invariant the code
  violates on one path.

## 14. What was verified sound (no action — checked, working)

- **Envelope parsing core:** non-JSON noise lines, `reason` filtering,
  primary-span preference (when present), code/summary prefixing,
  span-text/snippet/suggestion extraction (`_help_suggestion` strips
  boilerplate help correctly), `code: null` handling.
- **Partial diagnostics on failure/timeout** retained with honest
  `tool_failed`/`tool_timeout` status at both phase and `detect`
  command layers (the latter refuses with exit 1 — `commands.py:179-215`,
  pinned by `test_native_scope.py:111-131`). Clean-zero potentials and
  failed-run no-potential bookkeeping (`phases.py:230-240`) are correct
  and well-pinned.
- **Workspace-lint dedup/reattribution mechanism** and per-fact slugs
  (modulo §8 edges). The `(code, message-text)` dedup insight is right.
- **Inline `cfg(test)` module-range parser** (`tools_cfg_parser.py`):
  string/comment/lifetime/raw-ident aware, `all(test,…)` vs
  `any(test,…)` vs `not(test)` semantics correct and pinned by an
  unusually thorough test battery (`tests/test_tools.py:58-603`).
  This is the best-tested regex component in the plugin.
- **`scope_cargo_command` member scoping** for clippy/check: correct
  `--manifest-path` substitution, space-safe quoting, tested.
- **Import-hygiene masking** (`detectors/api.py:280-306`): offset-stable
  comment+string masking; fixer rewrites only confirmed leading
  tokens. Exemplary.
- **Cargo-features fixer ownership guards**
  (`detectors/cargo_policy.py:121-216`, `_fixers.py:407-467`):
  refuses virtual roots/unparseable/non-owning manifests; multiline-
  string-aware `[features]` location. (Detector FP in §10.4 feeds it
  bad input; the fixer faithfully guards the mutation itself.)
- **Async-locking detector** logic (§10.5) and **drop-safety**;
  **manifest caches** with stat fingerprints (§11, sound list).

---

## Assessment: per-lint clustering vs default-excluding noisy lints

Per-lint clustering solved the problem it was aimed at (one
mega-cluster → actionable per-lint work queues, c207e8e) and should be
kept — it is now load-bearing infrastructure (`detail.kind` →
`cluster_strategy.py` grouping). But the convoy question is whether
clustering is *the* answer to pedantic noise. It is not, for three
structural reasons:

1. **Clustering doesn't reach the score.** Findings in auto-clusters
   still count in detector pools. A workspace that never adopted
   pedantic pays for it in strict score every scan, forever, cluster
   or no cluster. The bractea loop's strict score was dragged by
   exactly this tail while the *measured* blind-review improvement
   (74.5→81.5) came from judgment dimensions — the mechanical tail
   and the quality signal are decoupled, but the score conflates them.
2. **Clustering doesn't reach the queue.** Auto-clusters sit in
   `review` backlog (40 clusters live on bractea) with, per prior
   findings, no end-to-end promotion test. Per-lint clusters of noise
   lints are still noise; they just file neatly.
3. **Forcing creates the `[lints]`-override bug (§3)** which
   clustering cannot fix — the project said "allow", the tool insists.

Default-excluding pedantic/cargo/restriction groups from the *scored*
set, with an opt-in backlog detector for visibility, keeps every
benefit clustering provided (per-lint grouping applies unchanged to
the backlog detector) while fixing the pool and intent problems. The
280-findings-on-84-files datapoint says the forced set's marginal
information over clippy defaults is mostly style delta. Ship the
partition (§2), de-force the groups (§3), keep clustering. If product
wants pedantic *findings* by default somewhere, the backlog detector
is that somewhere — scanned, clustered per lint, zero score weight.

One counter-consideration, stated honestly: de-forcing reduces the
mechanical tail that made bractea's triage-by-cluster workflow look
productive, and some forced restriction hits (`unwrap_used` in pub
API paths) are real defects defaults miss. The backlog-detector
design preserves those as *visible* items; they merely stop taxing
the strict score until a human promotes the cluster. That trade —
honest denominators over inflated finding counts — is the right one
for a scoring product.

---

## Prioritized top-5

1. **[HIGH] Partition diagnostics by namespace (§2).** One compiler
   error currently mints up to three scored issues across two score
   dimensions. clippy phase → `clippy::*` only; cargo_error → rustc
   diagnostics (incl. warnings, today mislabeled via clippy); rustdoc
   phase → `rustdoc::*` only (compiler errors keep driving
   `tool_failed` + package attribution, stop minting doc items).
   Also fixes ScanQual-D2 at the mechanism level rather than by
   dedup glue. Files: `tools_messages.py:338-402`, `phases.py:258-286`.
2. **[HIGH] Stable per-diagnostic work-item ids (§1).** Include
   code+column (or message digest) in entry ids for *all* tool
   diagnostics, not just the two workspace lints. Today two lints on
   one line collapse to one stored item while potentials claim two.
   Files: `tools_messages.py:314-323`, `phases.py:245`.
3. **[HIGH] Stop forcing pedantic/cargo/restriction groups over
   project `[lints]` (§3).** Verified override of explicit allows.
   Default to project/default lint configuration for the scored
   detector; offer forced groups via a zero-weight backlog detector.
   Per-lint clustering stays, but stops being asked to absorb a
   policy problem. Files: `tools.py:54-59`, registry meta for any new
   detector.
4. **[MEDIUM] Fix coverage attribution: `TEST_FUNCTION_RE` async
   attributes + owner-promotion crate-root leak (§11.1–11.2).**
   `#[tokio::test]` files currently read as zero-test files;
   lib.rs-declared siblings all promote from one tested module.
   Both silently corrupt Test health in opposite directions.
   Files: `test_coverage.py:53,78-146`.
5. **[MEDIUM] Rustdoc subset-scope ancestor leak (§7.1).** Member
   scans of root-package workspaces can select the ancestor package,
   pass the consolidation gate, and blame siblings for failures.
   Tighten `_extract_workspace_rustdoc_packages` containment to
   nearest-manifest ownership. File: `tools.py:210-244`.

Close behind: lifetime-corrupt extractor fallback (§9.1 — one helper
reuse, high value where tree-sitter extras are absent), benches/
examples restriction-lint exemption (§4), rendered-key dedup (§5.1),
`--all-features` union-only classification (§6), and the
`_expand_use_tree` alias corruption (§11.5).

*Method note:* reproductions were run in `/tmp` scratch crates with
the installed clippy 0.1.100 and by importing plugin parsers against
synthetic cargo JSON; no `amussis scan` was run against any repository.
Live-prevalence claims for bractea are marked `[INFERENCE]` where they
rest on scan-report arithmetic rather than direct measurement.
