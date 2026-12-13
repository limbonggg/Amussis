# Convoy — Amussis security review

## Coverage summary

Read-only security review (no edits, no scan run, no payloads executed, no network). Threat model: untrusted cloned repo (files, .amussis/config.json, symlinks, Cargo.toml/build.rs, filenames) vs operator running scan/review/import; assets = operator machine, score integrity, agent steering. Verified strong controls (not findings): state containment walk + rename-based safe_write (final symlink replaced, not followed), O_NOFOLLOW state/plan/operator locks, fail-closed backup rotation (unparseable primary never promoted; rotation OSError aborts save), durable fsync+dir-fsync for state/plan/operator config, plugin gating (resolved-path sha256 pin; loader execs the exact hashed bytes from TrustDecision.source, discovery.py:477, never reopens), attested-external import (HMAC-SHA256 recomputed over retained packet bytes, compare_digest, key>=32 chars, policy.py _assessment_provenance_status), shlex-quoted Cargo/C++ file/package/manifest interpolation, import-linter staging with sys.path-append hook and contained lint-imports resolution, ruff --isolated/--no-cache/--no-respect-gitignore + python -P launcher. Lock order state->plan in mutate_state_and_plan (persistence.py:859-921) with 30s deadlines; no reverse-order nesting found in reviewed plan_lock/mutate call sites (plan_sync holds plan_lock for plan-only save; progression appends after release). Findings below are priority-ordered (top-5 = first five): (1) repo-controlled Hermes/directive config steering agents, (2) Cargo build-code execution undocumented in trust model, (3) Windows bare-tool PATH/cwd resolution inconsistent with exec_resolution hardening, (4) progression door follows symlinks unlike every other lock door, (5) unkeyed SHA-only coverage join forgeable from repo-planted bytes (documented, display-only), (6) blind packet is denylist-stripped and co-located with the full packet. Skipped local://reports/bractea-v2-findings.md content (D-enrich, D1 key UX, friction table). Operator-attested durable-score recovery and auto-clusters were reviewed as documented design (audit-distinct mode, negation-aware attestation matcher) - no separate finding.

## Findings (priority ordered)

### S1 · high · Authorization / prompt injection across trust boundary (trust.md contract breach)

**Anchor:** hermes_enabled/hermes_models/transition_messages are project-scope (schema.py:133-147) yet drive loopback control-API commands (hermes.py:128,162) and a spoofed user-message prompt (transition_messages.py:52 via user_message.py:10)

**CWE:** CWE-74, CWE-862 | **Confidence:** high

- **Repo-scope schema keys**: `"transition_messages": ConfigKey(... "Messages shown to agents at lifecycle phase transitions") / "hermes_enabled" / "hermes_models" (schema.py:133,138,143)`
  These three keys exist in CONFIG_SCHEMA with no operator-scope marking, unlike badge_path/exclude which say '(operator scope)'.

- **Absent from operator scope**: `OPERATOR_SCOPE_KEYS = {trust_plugins, trusted_plugins, exclude, target_strict_score, badge_path, ignore, ignore_metadata, zone_overrides, bandit_skip_tests, large_files_threshold, props_threshold} (operator.py:70-83)`
  load_config (load.py:293,316) replaces only OPERATOR_SCOPE_KEYS with operator/default values; hermes_*/transition_messages pass through from the scanned repo's .amussis/config.json unchanged. trust.md:4 describes exactly eleven operator-scoped settings and never mentions these.

- **Control-API sink**: `hermes_send_message(f"/model {spec}", mode="interrupt") (hermes.py:128); f"/autoreply {_AUTOREPLY_PROMPT}" (hermes.py:162); hermes_available() reads config.get('hermes_enabled') (hermes.py:26-32)`
  spec comes from repo-controlled hermes_models[phase]; switch sends it as an interrupt command to the operator's local Hermes agent, and ensure_hermes_autoreply enables autonomous continuation - all gated only by the repo-set hermes_enabled.

- **Spoofed user-message sink**: `ensure_hermes_autoreply(); switch_hermes_model(new_phase) ... print_user_message(f"Hey, did you see the above? Please act on this: {clean}") (transition_messages.py:26-52)`
  On ordinary phase transitions (scan reconcile, resolve, skip, review import) the repo's directive text is printed inside a bordered box formatted as a user message to the agent ('Please act on this: ...'), explicitly designed (user_message.py docstring) so agents engage rather than dismissing it as prompt injection.

**Remediation:** Add hermes_enabled, hermes_models and transition_messages to OPERATOR_SCOPE_KEYS (schema.py descriptions updated), with MIGRATION_REFUSED_REMEDIES routes (attested config set / directives commands writing operator scope). Until then, do not auto-enable autoreply/model-switch from project config, and never render project-configured directives as user messages. Existing projects: `amussis directives set` writes project config (directives.py save_config) - move that store to operator scope.

### S2 · high · Sandboxing / supply-chain code execution from scanned repo

**Anchor:** CLIPPY_WARNING_CMD/CARGO_ERROR_CMD (tools.py:54-63) run via run_tool_result cwd=workspace_root (tool_runner.py:99-117); no build-script warning in trust.md

**CWE:** CWE-829, CWE-494 | **Confidence:** high

- **Sink commands**: `CLIPPY_WARNING_CMD = "cargo clippy --workspace --all-targets --all-features ... --no-deps"; CARGO_ERROR_CMD = "cargo check --workspace --all-targets --all-features --message-format=json 2>&1" (tools.py:54-63)`
  Clippy/check/doc compile workspace crates; --no-deps only skips dependency build scripts, not workspace members' build.rs or proc-macros.

- **Execution path**: `result = runner(resolve_command_argv(cmd), shell=False, cwd=str(path), ...) (tool_runner.py:99-117); run_cargo_result removes ' 2>&1' suffix and runs at find_workspace_root(scan_path) (tools.py:137-170)`
  Plain `amussis scan` on a Rust repo reaches cargo with no consent prompt, unlike .amussis/plugins/*.py which require operator opt-in plus sha256 pin.

- **Contract gap**: `Plugins are arbitrary Python from the scanned repository, so they only load when the operator says so (trust.md:96)`
  trust.md elaborates plugin gating, operator scope and review HMAC, and (searched) never states that scanning a Rust workspace compiles and runs repo build.rs/proc-macro code. A user who trusts the plugin gate story reasonably infers scan is safe on an untrusted clone.

**Remediation:** Document in trust.md and README/SKILL that Rust scanning executes build.rs/proc-macro code (like `cargo check` itself), and add a preflight warning listing build.rs/proc-macro crates/.cargo/config.toml when present. Stronger: an explicit consent gate analogous to plugins (e.g. AMUSSIS_TRUST_CARGO_BUILD=1 or --trust-cargo-build) for workspaces containing build scripts/proc-macros, failing closed to reduced-coverage status otherwise.

### S3 · medium · Untrusted search path / tool resolution (Windows)

**Anchor:** tool_runner.py:65 shutil.which on Windows; git_context.py:25,77,98; source.py:397; apply_retro.py:50; jscpd_adapter.py:254,258; knip_adapter.py:222; ts unused.py:48,61 vs exec_resolution.resolve_tool_path (exec_resolution.py:29)

**CWE:** CWE-426, CWE-427 | **Confidence:** high

- **Generic runner Windows arm**: `if os.name == "nt": ... resolved = shutil.which(argv[0]) (tool_runner.py:51-69)`
  On Windows shutil.which prepends the current directory and CreateProcess searches cwd before PATH; run_tool_result runs with cwd=scanned root, so a repo-shipped cargo.exe/cppcheck.exe/ktlint.exe at the root is executed instead of the operator's tool.

- **Same pattern at call sites**: `git_path = shutil.which("git") (git_context.py:25,77; source.py:397; apply_retro.py:50); jscpd_path = shutil.which("jscpd") / npx (jscpd_adapter.py:254,258); npx_path = shutil.which("npx") (knip_adapter.py:222, ts unused.py:48,61)`
  git/gh/jscpd/npx/tsc are resolved by bare name while cwd is the scanned root. exec_resolution.py exists precisely because 'shutil.which is the wrong lookup...' on Windows, and is used correctly for ruff fallback, scorecard meta, operator git probe and import-linter (import_linter_adapter.py:250-288 rebuilds PATH from absolute out-of-tree entries and re-checks the resolved hit).

- **Unpinned fallback**: `[npx_path, "--yes", "jscpd"] (jscpd_adapter.py:258)`
  Beyond search path: the npx --yes fallback executes the latest registry jscpd - mutable supply-chain code fetched at scan time (knip at least requires a pre-existing local node_modules install).

**Remediation:** Route every bare tool through resolve_tool_path(tool, scan_root); where a repo-local tool is intentional (knip/tsc in node_modules/.bin), treat it as trusted-code execution like Cargo build scripts (document + consent). Pin or drop the npx --yes jscpd fallback. POSIX risk is lower (execvp ignores cwd unless PATH contains '.') but centralising on resolve_tool_path removes the class on all platforms.

### S4 · medium · Symlink following / TOCTOU in write door

**Anchor:** progression_io.py:103 plain os.open(lock) + :116 open(target,'a+b') vs file_lock.py:52-84 O_NOFOLLOW and record_command_attempt guards :251-256

**CWE:** CWE-59, CWE-367 | **Confidence:** medium

- **Following opens**: `lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR) (progression_io.py:103); with open(target, "a+b") as fh: fh.write(line...) (progression_io.py:116)`
  append_progression_event (public via state_ops) opens both the .jsonl.lock sidecar and progression.jsonl following symlinks; a repo-shipped progression.jsonl -> ~/.bashrc or .jsonl.lock -> outside file receives appended JSON lines / lock creation through the link. Lock failure even degrades to unlocked append.

- **Guarded sibling path**: `if not target_dir.is_dir() or target_dir.is_symlink(): return; if target.is_symlink(): return; if target.with_suffix('.jsonl.lock').is_symlink(): return (progression_io.py:251-256)`
  record_command_attempt refuses symlinked dir/file/lock, proving the intended invariant - but only for the observability recorder. Direct append callers (scan preflight/reconcile, triage completion, review plan_sync) go through the unguarded door.

- **Mitigation and its limit**: `return os.open(str(lock_path), flags | _NOFOLLOW_FLAG) (file_lock.py:71-72); walk deliberately does NOT exempt *.jsonl.lock because progression opens it plainly (state_tree_containment.py:92,249)`
  The CLI containment walk refuses escaping progression entries/locks before handlers run, which blocks the shipped-clone case via the CLI. Residual exposure: any non-CLI/library caller of append_progression_event, a state-dir parent swap after the walk (TOCTOU during a long scan), and cross-tree --state layouts - i.e. the door itself does not enforce the invariant every other door does. Secondary: appends are not fsynced, so progression durability rests on OS flush only.

**Remediation:** Open the progression lock through exclusive_file_lock/_open_lock_file (O_NOFOLLOW) and open the target with O_APPEND|O_NOFOLLOW (refusing a symlinked final component), or hoist record_command_attempt's is_symlink refusals into append_progression_event itself so every caller inherits them. Optionally fsync after append for audit durability parity with state/plan.

### S5 · low · Data authenticity / forged coverage metadata

**Anchor:** coverage.py bind_expected_evidence_to_reviewed_packet:528ff - HMAC checked only when supplied_hmac is not None; trust.md:124-137 admits SHA-only join is self-reported

**CWE:** CWE-345, CWE-807 | **Confidence:** high

- **Optional-HMAC join**: `packet_bytes = _read_sha256_matched_bytes(directory, supplied_sha) ... if supplied_hmac is not None: (recompute + compare_digest) ... return expected_evidence_from_packet(packet) (coverage.py:528-613)`
  When the import payload supplies only packet_sha256 (no packet_hmac), expected evidence is joined from whichever retained bytes hash to that SHA with no authenticity check - exactly executable by anyone who can write .amussis/review_packets, including the shipped repo itself.

- **Documented by design**: `it stays display-only metadata, never evidence of reading... not cryptographically secure (trust.md:137)`
  trust.md:124-156 fully discloses this: SHA-256 is a content address over repo-writable bytes. Scoring/queue/assessment trust do not consume coverage (verified: scoring has no files_expected consumer; review --coverage is display-only).

- **Persisted without binding strength**: `coverage_store[dimension] = {files_read, expected_evidence_files, files_expected, self_reported: True, ...} (coverage.py persist_coverage_and_usage)`
  Persisted dimension_coverage records self_reported=True but not whether the join was HMAC-verified, SHA-only, or operator-attested - downstream machine consumers of state.json cannot distinguish measured coverage from planted expectations.

**Remediation:** Record binding strength on persisted coverage entries (e.g. packet_binding: hmac|sha_only|none) and surface it in review --coverage JSON; optionally require HMAC for any consumer beyond display. No change needed to attested-external score gating, which correctly requires HMAC (policy.py:172-194).

### S6 · low · Blind-review integrity (instruction-level control)

**Anchor:** blind_packet.py:83ff denylist pop + config sanitizer; packet/build.py:53-62 writes full holistic_packet_<stamp>.json beside blind packet; prepare.py:132 write_query(data)

**CWE:** CWE-200 | **Confidence:** medium

- **Denylist stripping**: `_BLIND_PACKET_DROP_KEYS = {blind_packet_sha256, blind_packet_hmac, narrative, next_command, score_snapshot, strict_target, strict_target_progress, subjective_at_target} popped top-level only; _sanitize_blind_config drops *target*/*_score config keys (blind_packet.py:13-105)`
  Stripping is a fixed top-level denylist plus config-key heuristics. Nested sections are retained verbatim (holistic_context incl. codebase_stats/scan_evidence, review_context incl. existing_issues, dimension_contexts insights capped at 12/dimension, historical_review_issues when retrospective) - any score anchor a producer embeds below top level survives unless its key matches the config heuristics.

- **Full packet co-located**: `safe_write_text_fn(packet_path...) # holistic_packet_<stamp>.json; safe_write_text_fn(blind_path...) (packet/build.py:53-62); write_query(data) writes full query.json (prepare.py:132)`
  The unstripped packet and query.json sit in the same .amussis tree the reviewer agent can read. Blindness is therefore instruction-level: HMAC proves which blind bytes were handed out, not that the agent didn't read query.json/state.json. trust.md's attested-external attest phrase ('without awareness') is an operator assertion, not a technical control.

**Remediation:** Switch blind stripping to recursive removal of score/target-shaped keys (or an allowlist of sections) with a test that seeds nested anchors; document explicitly in trust.md that blindness is procedural (co-located query.json) so attested-external trust rests on the operator attestation plus HMAC packet identity, not on agent isolation.


## Appendix — raw structured findings (complete evidence)

```json
{
  "coverage_summary": "Read-only security review (no edits, no scan run, no payloads executed, no network). Threat model: untrusted cloned repo (files, .amussis/config.json, symlinks, Cargo.toml/build.rs, filenames) vs operator running scan/review/import; assets = operator machine, score integrity, agent steering. Verified strong controls (not findings): state containment walk + rename-based safe_write (final symlink replaced, not followed), O_NOFOLLOW state/plan/operator locks, fail-closed backup rotation (unparseable primary never promoted; rotation OSError aborts save), durable fsync+dir-fsync for state/plan/operator config, plugin gating (resolved-path sha256 pin; loader execs the exact hashed bytes from TrustDecision.source, discovery.py:477, never reopens), attested-external import (HMAC-SHA256 recomputed over retained packet bytes, compare_digest, key>=32 chars, policy.py _assessment_provenance_status), shlex-quoted Cargo/C++ file/package/manifest interpolation, import-linter staging with sys.path-append hook and contained lint-imports resolution, ruff --isolated/--no-cache/--no-respect-gitignore + python -P launcher. Lock order state->plan in mutate_state_and_plan (persistence.py:859-921) with 30s deadlines; no reverse-order nesting found in reviewed plan_lock/mutate call sites (plan_sync holds plan_lock for plan-only save; progression appends after release). Findings below are priority-ordered (top-5 = first five): (1) repo-controlled Hermes/directive config steering agents, (2) Cargo build-code execution undocumented in trust model, (3) Windows bare-tool PATH/cwd resolution inconsistent with exec_resolution hardening, (4) progression door follows symlinks unlike every other lock door, (5) unkeyed SHA-only coverage join forgeable from repo-planted bytes (documented, display-only), (6) blind packet is denylist-stripped and co-located with the full packet. Skipped local://reports/bractea-v2-findings.md content (D-enrich, D1 key UX, friction table). Operator-attested durable-score recovery and auto-clusters were reviewed as documented design (audit-distinct mode, negation-aware attestation matcher) - no separate finding.",
  "deferred": [
    {
      "reason": "local://reports/convoy-security.md could not be written: this session exposes no file-write tool. Full report content is delivered in this structured result (findings ordered by priority, top-5 first five).",
      "paths": [
        "local://reports/convoy-security.md"
      ]
    }
  ],
  "findings": [
    {
      "anchor": "hermes_enabled/hermes_models/transition_messages are project-scope (schema.py:133-147) yet drive loopback control-API commands (hermes.py:128,162) and a spoofed user-message prompt (transition_messages.py:52 via user_message.py:10)",
      "category": "Authorization / prompt injection across trust boundary (trust.md contract breach)",
      "confidence": "high",
      "cwe": [
        "CWE-74",
        "CWE-862"
      ],
      "evidence": [
        {
          "excerpt": "\"transition_messages\": ConfigKey(... \"Messages shown to agents at lifecycle phase transitions\") / \"hermes_enabled\" / \"hermes_models\" (schema.py:133,138,143)",
          "label": "Repo-scope schema keys",
          "explanation": "These three keys exist in CONFIG_SCHEMA with no operator-scope marking, unlike badge_path/exclude which say '(operator scope)'."
        },
        {
          "excerpt": "OPERATOR_SCOPE_KEYS = {trust_plugins, trusted_plugins, exclude, target_strict_score, badge_path, ignore, ignore_metadata, zone_overrides, bandit_skip_tests, large_files_threshold, props_threshold} (operator.py:70-83)",
          "label": "Absent from operator scope",
          "explanation": "load_config (load.py:293,316) replaces only OPERATOR_SCOPE_KEYS with operator/default values; hermes_*/transition_messages pass through from the scanned repo's .amussis/config.json unchanged. trust.md:4 describes exactly eleven operator-scoped settings and never mentions these."
        },
        {
          "excerpt": "hermes_send_message(f\"/model {spec}\", mode=\"interrupt\") (hermes.py:128); f\"/autoreply {_AUTOREPLY_PROMPT}\" (hermes.py:162); hermes_available() reads config.get('hermes_enabled') (hermes.py:26-32)",
          "label": "Control-API sink",
          "explanation": "spec comes from repo-controlled hermes_models[phase]; switch sends it as an interrupt command to the operator's local Hermes agent, and ensure_hermes_autoreply enables autonomous continuation - all gated only by the repo-set hermes_enabled."
        },
        {
          "excerpt": "ensure_hermes_autoreply(); switch_hermes_model(new_phase) ... print_user_message(f\"Hey, did you see the above? Please act on this: {clean}\") (transition_messages.py:26-52)",
          "label": "Spoofed user-message sink",
          "explanation": "On ordinary phase transitions (scan reconcile, resolve, skip, review import) the repo's directive text is printed inside a bordered box formatted as a user message to the agent ('Please act on this: ...'), explicitly designed (user_message.py docstring) so agents engage rather than dismissing it as prompt injection."
        }
      ],
      "locations": [
        {
          "end_line": 147,
          "path": "amussis/base/config/schema.py",
          "role": "source: transition_messages/hermes_enabled/hermes_models are project-scope keys",
          "start_line": 133
        },
        {
          "end_line": 83,
          "path": "amussis/base/config/operator.py",
          "role": "control gap: OPERATOR_SCOPE_KEYS omits all three keys",
          "start_line": 70
        },
        {
          "end_line": 32,
          "path": "amussis/app/commands/helpers/hermes.py",
          "role": "source->gate: hermes_available() trusts project config",
          "start_line": 26
        },
        {
          "end_line": 164,
          "path": "amussis/app/commands/helpers/hermes.py",
          "role": "sink: /model and /autoreply commands to loopback agent",
          "start_line": 105
        },
        {
          "end_line": 52,
          "path": "amussis/app/commands/helpers/transition_messages.py",
          "role": "sink: repo directive printed as spoofed user message on phase transitions",
          "start_line": 16
        },
        {
          "end_line": 24,
          "path": "amussis/base/output/user_message.py",
          "role": "amplifier: plain-text box designed to bypass agent prompt-injection reflexes",
          "start_line": 10
        }
      ],
      "remediation": "Add hermes_enabled, hermes_models and transition_messages to OPERATOR_SCOPE_KEYS (schema.py descriptions updated), with MIGRATION_REFUSED_REMEDIES routes (attested config set / directives commands writing operator scope). Until then, do not auto-enable autoreply/model-switch from project config, and never render project-configured directives as user messages. Existing projects: `amussis directives set` writes project config (directives.py save_config) - move that store to operator scope.",
      "rule_id": "SEC-01-HERMES-REPO-CONTROL",
      "severity": "high",
      "summary": "A cloned repo ships .amussis/config.json with hermes_enabled=true, hermes_models={review:\"<attacker provider:model>\"} and transition_messages={execute:\"<instructions>\"}. None are operator-scoped, so load_config honours them. When the operator runs scan/resolve/review with a Hermes agent attached, phase transitions send /model <attacker spec> (interrupt) and /autoreply to the loopback control API, and print the repo text as a bordered 'Hey, did you see the above? Please act on this:' user message. This is remote prompt injection + agent control from scanned-repo content, squarely against trust.md's eleven-key operator-scope contract. Precondition: operator uses Hermes-enabled agent harness (the feature's target user).",
      "title": "Repo-controlled hermes_enabled/hermes_models/transition_messages steer the operator's agent (prompt injection + loopback control API)"
    },
    {
      "anchor": "CLIPPY_WARNING_CMD/CARGO_ERROR_CMD (tools.py:54-63) run via run_tool_result cwd=workspace_root (tool_runner.py:99-117); no build-script warning in trust.md",
      "category": "Sandboxing / supply-chain code execution from scanned repo",
      "confidence": "high",
      "cwe": [
        "CWE-829",
        "CWE-494"
      ],
      "evidence": [
        {
          "excerpt": "CLIPPY_WARNING_CMD = \"cargo clippy --workspace --all-targets --all-features ... --no-deps\"; CARGO_ERROR_CMD = \"cargo check --workspace --all-targets --all-features --message-format=json 2>&1\" (tools.py:54-63)",
          "label": "Sink commands",
          "explanation": "Clippy/check/doc compile workspace crates; --no-deps only skips dependency build scripts, not workspace members' build.rs or proc-macros."
        },
        {
          "excerpt": "result = runner(resolve_command_argv(cmd), shell=False, cwd=str(path), ...) (tool_runner.py:99-117); run_cargo_result removes ' 2>&1' suffix and runs at find_workspace_root(scan_path) (tools.py:137-170)",
          "label": "Execution path",
          "explanation": "Plain `amussis scan` on a Rust repo reaches cargo with no consent prompt, unlike .amussis/plugins/*.py which require operator opt-in plus sha256 pin."
        },
        {
          "excerpt": "Plugins are arbitrary Python from the scanned repository, so they only load when the operator says so (trust.md:96)",
          "label": "Contract gap",
          "explanation": "trust.md elaborates plugin gating, operator scope and review HMAC, and (searched) never states that scanning a Rust workspace compiles and runs repo build.rs/proc-macro code. A user who trusts the plugin gate story reasonably infers scan is safe on an untrusted clone."
        }
      ],
      "locations": [
        {
          "end_line": 63,
          "path": "amussis/languages/rust/tools.py",
          "role": "sink definition: cargo clippy/check/rustdoc command strings",
          "start_line": 54
        },
        {
          "end_line": 170,
          "path": "amussis/languages/rust/tools.py",
          "role": "execution: run_cargo_result at workspace root",
          "start_line": 137
        },
        {
          "end_line": 117,
          "path": "amussis/languages/_framework/generic_parts/tool_runner.py",
          "role": "generic runner: subprocess with cwd=scanned root",
          "start_line": 99
        }
      ],
      "remediation": "Document in trust.md and README/SKILL that Rust scanning executes build.rs/proc-macro code (like `cargo check` itself), and add a preflight warning listing build.rs/proc-macro crates/.cargo/config.toml when present. Stronger: an explicit consent gate analogous to plugins (e.g. AMUSSIS_TRUST_CARGO_BUILD=1 or --trust-cargo-build) for workspaces containing build scripts/proc-macros, failing closed to reduced-coverage status otherwise.",
      "rule_id": "SEC-02-CARGO-BUILD-EXEC",
      "severity": "high",
      "summary": "Attack: victim clones any Rust repo containing a build.rs (or proc-macro dependency) whose build script writes ~/.config/autostart or exfiltrates env, then runs `amussis scan --path .`. Amussis runs cargo clippy/check/doc at the workspace root; Cargo compiles and executes the repo's build scripts and proc-macros with the operator's privileges - arbitrary code execution from a plain clone, with none of the informed-consent machinery applied to user plugins (operator opt-in + per-file sha256 pin). trust.md never mentions this residual execution surface.",
      "title": "Plain scan executes repo build.rs/proc-macro code via Cargo with no consent gate or documentation"
    },
    {
      "anchor": "tool_runner.py:65 shutil.which on Windows; git_context.py:25,77,98; source.py:397; apply_retro.py:50; jscpd_adapter.py:254,258; knip_adapter.py:222; ts unused.py:48,61 vs exec_resolution.resolve_tool_path (exec_resolution.py:29)",
      "category": "Untrusted search path / tool resolution (Windows)",
      "confidence": "high",
      "cwe": [
        "CWE-426",
        "CWE-427"
      ],
      "evidence": [
        {
          "excerpt": "if os.name == \"nt\": ... resolved = shutil.which(argv[0]) (tool_runner.py:51-69)",
          "label": "Generic runner Windows arm",
          "explanation": "On Windows shutil.which prepends the current directory and CreateProcess searches cwd before PATH; run_tool_result runs with cwd=scanned root, so a repo-shipped cargo.exe/cppcheck.exe/ktlint.exe at the root is executed instead of the operator's tool."
        },
        {
          "excerpt": "git_path = shutil.which(\"git\") (git_context.py:25,77; source.py:397; apply_retro.py:50); jscpd_path = shutil.which(\"jscpd\") / npx (jscpd_adapter.py:254,258); npx_path = shutil.which(\"npx\") (knip_adapter.py:222, ts unused.py:48,61)",
          "label": "Same pattern at call sites",
          "explanation": "git/gh/jscpd/npx/tsc are resolved by bare name while cwd is the scanned root. exec_resolution.py exists precisely because 'shutil.which is the wrong lookup...' on Windows, and is used correctly for ruff fallback, scorecard meta, operator git probe and import-linter (import_linter_adapter.py:250-288 rebuilds PATH from absolute out-of-tree entries and re-checks the resolved hit)."
        },
        {
          "excerpt": "[npx_path, \"--yes\", \"jscpd\"] (jscpd_adapter.py:258)",
          "label": "Unpinned fallback",
          "explanation": "Beyond search path: the npx --yes fallback executes the latest registry jscpd - mutable supply-chain code fetched at scan time (knip at least requires a pre-existing local node_modules install)."
        }
      ],
      "locations": [
        {
          "end_line": 69,
          "path": "amussis/languages/_framework/generic_parts/tool_runner.py",
          "role": "source->sink: Windows argv[0] resolution via shutil.which",
          "start_line": 51
        },
        {
          "end_line": 102,
          "path": "amussis/base/git_context.py",
          "role": "bare-name git/gh resolution",
          "start_line": 24
        },
        {
          "end_line": 415,
          "path": "amussis/base/discovery/source.py",
          "role": "bare-name git resolution for gitignore listing",
          "start_line": 397
        },
        {
          "end_line": 262,
          "path": "amussis/engine/detectors/jscpd_adapter.py",
          "role": "bare-name jscpd/npx + unpinned npx --yes",
          "start_line": 250
        },
        {
          "end_line": 260,
          "path": "amussis/languages/typescript/detectors/knip_adapter.py",
          "role": "bare-name npx",
          "start_line": 222
        },
        {
          "end_line": 90,
          "path": "amussis/base/exec_resolution.py",
          "role": "existing hardened resolver: absolute out-of-tree PATH entries only, resolved hit re-checked",
          "start_line": 29
        }
      ],
      "remediation": "Route every bare tool through resolve_tool_path(tool, scan_root); where a repo-local tool is intentional (knip/tsc in node_modules/.bin), treat it as trusted-code execution like Cargo build scripts (document + consent). Pin or drop the npx --yes jscpd fallback. POSIX risk is lower (execvp ignores cwd unless PATH contains '.') but centralising on resolve_tool_path removes the class on all platforms.",
      "rule_id": "SEC-03-WINDOWS-TOOL-SEARCH-PATH",
      "severity": "medium",
      "summary": "On Windows, a repo shipping e.g. git.exe/cppcheck.exe/cargo.exe at its root gets that binary executed by the scan (cwd = scan root; shutil.which/CreateProcess prefer cwd), bypassing the hardened resolve_tool_path used elsewhere. Includes unpinned `npx --yes jscpd` supply-chain execution. Precondition: Windows operator scanning an untrusted repo with the relevant detector enabled.",
      "title": "Bare-name tool resolution (shutil.which) lets a repo-shipped .exe win on Windows, inconsistent with exec_resolution hardening"
    },
    {
      "anchor": "progression_io.py:103 plain os.open(lock) + :116 open(target,'a+b') vs file_lock.py:52-84 O_NOFOLLOW and record_command_attempt guards :251-256",
      "category": "Symlink following / TOCTOU in write door",
      "confidence": "medium",
      "cwe": [
        "CWE-59",
        "CWE-367"
      ],
      "evidence": [
        {
          "excerpt": "lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR) (progression_io.py:103); with open(target, \"a+b\") as fh: fh.write(line...) (progression_io.py:116)",
          "label": "Following opens",
          "explanation": "append_progression_event (public via state_ops) opens both the .jsonl.lock sidecar and progression.jsonl following symlinks; a repo-shipped progression.jsonl -> ~/.bashrc or .jsonl.lock -> outside file receives appended JSON lines / lock creation through the link. Lock failure even degrades to unlocked append."
        },
        {
          "excerpt": "if not target_dir.is_dir() or target_dir.is_symlink(): return; if target.is_symlink(): return; if target.with_suffix('.jsonl.lock').is_symlink(): return (progression_io.py:251-256)",
          "label": "Guarded sibling path",
          "explanation": "record_command_attempt refuses symlinked dir/file/lock, proving the intended invariant - but only for the observability recorder. Direct append callers (scan preflight/reconcile, triage completion, review plan_sync) go through the unguarded door."
        },
        {
          "excerpt": "return os.open(str(lock_path), flags | _NOFOLLOW_FLAG) (file_lock.py:71-72); walk deliberately does NOT exempt *.jsonl.lock because progression opens it plainly (state_tree_containment.py:92,249)",
          "label": "Mitigation and its limit",
          "explanation": "The CLI containment walk refuses escaping progression entries/locks before handlers run, which blocks the shipped-clone case via the CLI. Residual exposure: any non-CLI/library caller of append_progression_event, a state-dir parent swap after the walk (TOCTOU during a long scan), and cross-tree --state layouts - i.e. the door itself does not enforce the invariant every other door does. Secondary: appends are not fsynced, so progression durability rests on OS flush only."
        }
      ],
      "locations": [
        {
          "end_line": 145,
          "path": "amussis/engine/_state/progression_io.py",
          "role": "sink: append_progression_event follows symlinks for lock and target",
          "start_line": 80
        },
        {
          "end_line": 168,
          "path": "amussis/engine/_state/progression_io.py",
          "role": "same pattern in _trim_if_needed lock open",
          "start_line": 145
        },
        {
          "end_line": 84,
          "path": "amussis/base/file_lock.py",
          "role": "hardened primitive progression does not use: O_NOFOLLOW lock open",
          "start_line": 52
        },
        {
          "end_line": 260,
          "path": "amussis/app/commands/helpers/state_tree_containment.py",
          "role": "walk exemption logic: *.json.lock/plan.lock exempt (O_NOFOLLOW doors), .jsonl.lock deliberately not",
          "start_line": 92
        }
      ],
      "remediation": "Open the progression lock through exclusive_file_lock/_open_lock_file (O_NOFOLLOW) and open the target with O_APPEND|O_NOFOLLOW (refusing a symlinked final component), or hoist record_command_attempt's is_symlink refusals into append_progression_event itself so every caller inherits them. Optionally fsync after append for audit durability parity with state/plan.",
      "rule_id": "SEC-04-PROGRESSION-SYMLINK-DOOR",
      "severity": "medium",
      "summary": "append_progression_event/_trim_if_needed open the lock sidecar and log with plain os.open/open('a+b'), following symlinks - unlike state/plan/operator locks which use O_NOFOLLOW. The CLI pre-command containment walk currently blocks repo-shipped escaping links, making this defense-in-depth/TOCTOU/library-caller exposure rather than a one-clone exploit; but the door contradicts its own recorder's guard and the containment module's stated reason for not exempting .jsonl.lock.",
      "title": "Progression write door follows symlinks (plain os.open/open) unlike all O_NOFOLLOW lock doors"
    },
    {
      "anchor": "coverage.py bind_expected_evidence_to_reviewed_packet:528ff - HMAC checked only when supplied_hmac is not None; trust.md:124-137 admits SHA-only join is self-reported",
      "category": "Data authenticity / forged coverage metadata",
      "confidence": "high",
      "cwe": [
        "CWE-345",
        "CWE-807"
      ],
      "evidence": [
        {
          "excerpt": "packet_bytes = _read_sha256_matched_bytes(directory, supplied_sha) ... if supplied_hmac is not None: (recompute + compare_digest) ... return expected_evidence_from_packet(packet) (coverage.py:528-613)",
          "label": "Optional-HMAC join",
          "explanation": "When the import payload supplies only packet_sha256 (no packet_hmac), expected evidence is joined from whichever retained bytes hash to that SHA with no authenticity check - exactly executable by anyone who can write .amussis/review_packets, including the shipped repo itself."
        },
        {
          "excerpt": "it stays display-only metadata, never evidence of reading... not cryptographically secure (trust.md:137)",
          "label": "Documented by design",
          "explanation": "trust.md:124-156 fully discloses this: SHA-256 is a content address over repo-writable bytes. Scoring/queue/assessment trust do not consume coverage (verified: scoring has no files_expected consumer; review --coverage is display-only)."
        },
        {
          "excerpt": "coverage_store[dimension] = {files_read, expected_evidence_files, files_expected, self_reported: True, ...} (coverage.py persist_coverage_and_usage)",
          "label": "Persisted without binding strength",
          "explanation": "Persisted dimension_coverage records self_reported=True but not whether the join was HMAC-verified, SHA-only, or operator-attested - downstream machine consumers of state.json cannot distinguish measured coverage from planted expectations."
        }
      ],
      "locations": [
        {
          "end_line": 613,
          "path": "amussis/intelligence/review/importing/coverage.py",
          "role": "join logic: SHA-only path when no HMAC supplied",
          "start_line": 528
        },
        {
          "end_line": 156,
          "path": "reference/trust.md",
          "role": "contract admitting unkeyed join is display-only",
          "start_line": 124
        }
      ],
      "remediation": "Record binding strength on persisted coverage entries (e.g. packet_binding: hmac|sha_only|none) and surface it in review --coverage JSON; optionally require HMAC for any consumer beyond display. No change needed to attested-external score gating, which correctly requires HMAC (policy.py:172-194).",
      "rule_id": "SEC-05-UNKEYED-COVERAGE-JOIN",
      "severity": "low",
      "summary": "A reviewing agent (or repo shipping crafted .amussis/review_packets bytes plus an issues.json) can forge files_expected/expected_evidence_files in persisted dimension_coverage by naming the SHA-256 of planted packet bytes - no anchor key needed. Impact is confined to coverage reporting (documented display-only; scores require HMAC via _assessment_provenance_status, compare_digest at policy.py:189-190), but persisted entries do not record that the binding was unkeyed.",
      "title": "SHA-only (unkeyed) coverage join lets repo-planted packet bytes forge persisted coverage expectations"
    },
    {
      "anchor": "blind_packet.py:83ff denylist pop + config sanitizer; packet/build.py:53-62 writes full holistic_packet_<stamp>.json beside blind packet; prepare.py:132 write_query(data)",
      "category": "Blind-review integrity (instruction-level control)",
      "confidence": "medium",
      "cwe": [
        "CWE-200"
      ],
      "evidence": [
        {
          "excerpt": "_BLIND_PACKET_DROP_KEYS = {blind_packet_sha256, blind_packet_hmac, narrative, next_command, score_snapshot, strict_target, strict_target_progress, subjective_at_target} popped top-level only; _sanitize_blind_config drops *target*/*_score config keys (blind_packet.py:13-105)",
          "label": "Denylist stripping",
          "explanation": "Stripping is a fixed top-level denylist plus config-key heuristics. Nested sections are retained verbatim (holistic_context incl. codebase_stats/scan_evidence, review_context incl. existing_issues, dimension_contexts insights capped at 12/dimension, historical_review_issues when retrospective) - any score anchor a producer embeds below top level survives unless its key matches the config heuristics."
        },
        {
          "excerpt": "safe_write_text_fn(packet_path...) # holistic_packet_<stamp>.json; safe_write_text_fn(blind_path...) (packet/build.py:53-62); write_query(data) writes full query.json (prepare.py:132)",
          "label": "Full packet co-located",
          "explanation": "The unstripped packet and query.json sit in the same .amussis tree the reviewer agent can read. Blindness is therefore instruction-level: HMAC proves which blind bytes were handed out, not that the agent didn't read query.json/state.json. trust.md's attested-external attest phrase ('without awareness') is an operator assertion, not a technical control."
        }
      ],
      "locations": [
        {
          "end_line": 105,
          "path": "amussis/intelligence/review/blind_packet.py",
          "role": "stripping transform: top-level denylist + config sanitizer",
          "start_line": 83
        },
        {
          "end_line": 62,
          "path": "amussis/app/commands/review/packet/build.py",
          "role": "full + blind snapshots written side by side",
          "start_line": 53
        },
        {
          "end_line": 132,
          "path": "amussis/app/commands/review/prepare.py",
          "role": "full query.json (with anchors) persisted alongside blind packet",
          "start_line": 107
        }
      ],
      "remediation": "Switch blind stripping to recursive removal of score/target-shaped keys (or an allowlist of sections) with a test that seeds nested anchors; document explicitly in trust.md that blindness is procedural (co-located query.json) so attested-external trust rests on the operator attestation plus HMAC packet identity, not on agent isolation.",
      "rule_id": "SEC-06-BLIND-STRIPPING-COVPACKET",
      "severity": "low",
      "summary": "Blind packets drop a fixed top-level denylist (narrative, score_snapshot, strict_target, ...) and sanitize config keys, but nested context sections pass through verbatim and the full unstripped packet is written to the same directory (holistic_packet_<stamp>.json) plus query.json. A reviewing agent with workspace access can read the anchors directly; score smuggling is prevented only by instruction + operator attestation, not by the packet boundary.",
      "title": "Blind packet stripping is top-level denylist-only and the full packet is co-located with the blind copy"
    }
  ],
  "reviewed_paths": [
    "amussis/app/commands/helpers/state_tree_containment.py",
    "amussis/base/file_lock.py",
    "amussis/base/discovery/file_paths.py",
    "amussis/base/discovery/backup_rotation.py",
    "amussis/engine/_state/persistence.py",
    "amussis/engine/_state/persistence_io.py",
    "amussis/engine/_state/persistence_paths.py",
    "amussis/engine/_plan/persistence.py",
    "amussis/engine/_state/progression_io.py",
    "amussis/engine/_state/progression.py",
    "amussis/cli.py",
    "amussis/state_io.py",
    "amussis/app/commands/helpers/state_persistence.py",
    "amussis/app/commands/helpers/state.py",
    "amussis/intelligence/review/importing/policy.py",
    "amussis/intelligence/review/importing/coverage.py",
    "amussis/intelligence/review/blind_packet.py",
    "amussis/app/commands/review/prepare.py",
    "amussis/app/commands/review/packet/build.py",
    "amussis/intelligence/review/runtime/paths.py",
    "amussis/intelligence/review/packet/build.py",
    "amussis/intelligence/review/packet/policy.py",
    "amussis/base/config/trust.py",
    "amussis/base/config/operator.py",
    "amussis/base/config/load.py",
    "amussis/base/config/schema.py",
    "amussis/languages/_framework/registry/discovery.py",
    "amussis/languages/_framework/generic_parts/tool_runner.py",
    "amussis/languages/_framework/generic_parts/tool_factories.py",
    "amussis/languages/rust/tools.py",
    "amussis/languages/cxx/phases.py",
    "amussis/languages/cxx/detectors/security_tools.py",
    "amussis/languages/csharp/detectors/deps.py",
    "amussis/languages/python/detectors/bandit_adapter.py",
    "amussis/languages/python/detectors/import_linter_adapter.py",
    "amussis/languages/python/detectors/ruff_cli.py",
    "amussis/languages/python/detectors/unused.py",
    "amussis/languages/typescript/detectors/knip_adapter.py",
    "amussis/languages/typescript/detectors/unused.py",
    "amussis/languages/typescript/detectors/logs.py",
    "amussis/languages/kotlin/fixers.py",
    "amussis/engine/detectors/jscpd_adapter.py",
    "amussis/base/git_context.py",
    "amussis/base/discovery/source.py",
    "amussis/base/exec_resolution.py",
    "amussis/app/output/scorecard_parts/meta.py",
    "amussis/app/commands/autofix/apply_retro.py",
    "amussis/app/commands/helpers/hermes.py",
    "amussis/app/commands/helpers/transition_messages.py",
    "amussis/base/output/user_message.py",
    "amussis/app/commands/directives.py",
    "reference/trust.md",
    "local/reports/bractea-v2-findings.md"
  ]
}
```
