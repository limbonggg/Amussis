# Reference-pattern analysis for Amussis - steering, context, state, verification

STATUS NOT WRITTEN: read-only session, no write tool. Re-verified absent this turn: /home/viclatez/Project/Amussis/local/reports/research-reference-patterns.md not found. Parent must persist this text verbatim to that path and verify non-empty.

Method: list_projects, index_status all ready 2026-12-10 snapshot (blaze 386572 nodes, hermes 483656, codex 171571, oh-my-pi 178592, kimi 63610, minimax 65853, freehand 14031), get_architecture, BM25 search_graph per theme, trace_path and get_code_snippet on load-bearing mechanisms. Test-dominated first pages re-confirmed with name_pattern plus file_pattern excluding tests: hermes ContextCompressor agent/context_compressor.py:2048-5099, minimax LocalTurnPermissionGate local-turn-permission-gate.ts:249-807, codex run_guardian_review_session review_session_setup.rs:413-448, make_room_for_token_budget window.rs:90-144. Amussis baseline home-viclatez-Project-Amussis 31548 nodes, empty_plan engine/_plan/schema/__init__.py:43-65 fan-in 458, empty_state engine/_state/schema.py:136-157 fan-in 348, cmd_plan_resolve app/commands/plan/override/resolve_cmd.py:76-89.

## Q1 Steering surfaces

Pattern: declarative surface plus executable gate; Amussis has only the declarative layer.
codex: skills loader codex-rs/ext/skills/src/loader/environment.rs, selection codex-rs/skills/src/selection.rs, AGENTS.md codex-rs/core/src/agents_md.rs; gate hooks permission_request.rs, guardian review.rs:333-353, hooks block MCP tools hooks_mcp.rs:1033-1100; MCP catalog veto codex-mcp/src/catalog.rs:135-139, source order mcp_tool_exposure_test.rs:430-508.
hermes: skills/ optional-skills/, tools/skills_tool.py:250-256, curator.py:293-471 CURATOR_REVIEW_PROMPT; gate approval plugin hooks before aux-LLM decision test_approval_plugin_hooks.py:210-212, hook crash isolation :133-137; transports/hermes_tools_mcp_server.py, tools/mcp/policy.py:85-86.
oh-my-pi: capability/skill.ts:63, capability/hook.ts:32, host_tool.rs:78-81 skill reads; gate acp-permission-gate.ts:48-99 getPermissionIntent, :102-141 locations, :25-45 destructive intent; setExtensionMCPTool agent-session.ts:8906-8908, scheduleToolRegistration sdk.ts:6179-6270.
kimi: marketplace capability-marketplace.ts:74-76, CapabilityService capabilityService.ts:39-259; gate registry.ts validating :54-56, starting :57-73, permitting :74-76, beforeExecute :77-79, afterExecute :80-91.
minimax: capability-owned-skills, plugin system; gate LocalTurnPermissionGate.beforeToolCall local-turn-permission-gate.ts:257-320, plugin-hook-tool-lifecycle.ts:652-932 rewrite :1024-1035; PluginMcpRuntime.runtimeTool mcp/runtime.ts:510-585.
freehand: session.py:949-963 trust/set_trust; gate copilot_bridge.py:57-64 check_policy, test_copilot.py:561-577 policy change; ACP isolated test_acp.py:183-214.
blaze: harness/src/skills.rs:70-72; daemon.rs:621-690 start_agent supervision not tool hooks.
Adoptable: keep SKILL.md, add veto layer - pre-tool permission to allow/deny with message, enforced in engine/plan_ops.py state_ops.py, declared in docs/SKILL.md and app/skill_docs.py; copy kimi stage names for scan triage import score in plan_triage.py intelligence/review; catalog veto precedence for base/registry; label advisory vs enforced rules in SKILL.md per hermes hook-crash test.

## Q2 Context curation

Pattern: budget by kind, protect a class, prune superseded, externalize oversized.
codex guardian-context window.rs:90-144 snippet-verified per-kind budgets protected pools halving eviction reject-dont-evict; token_budget_context.rs:31-87; context_window.rs:56-133.
oh-my-pi pruning.ts:537-666 pruneToolOutputs trace 22 callees collectSupersededResults :368-412, tool-protection.ts:53-83 snippet-verified matchers, skill reads protected.
minimax mcp-tool-result-history-externalizer.ts:49-109 snippet-verified byte threshold artifact reference fallback log; provider-budget.ts:19-66 resolveCompactionTokenBudget.
hermes ContextCompressor context_compressor.py:2048-5099 tail_token_budget :2143-2144, prompt_builder.py:1053-1064 dynamic caps inside-project only, build_memory_guidance :198-236, prompt-cache lifecycle test_compaction.py:66-76.
kimi contextOps.ts:68-107 summaries, resumeStateFromSummary session.ts:954-963, unsettled tracking prompt.ts:152-164.
freehand failure-safe: test_compaction.py:162-189 keeps context on failed summary, :206-215 concurrent edit wins, test_runtime.py:272-350 invalid JSON keeps previous.
blaze no context budget found graph-scoped negative daemon.rs:97-354.
Adoptable for packets (current sha/HMAC binding test_import_evidence_coverage.py:630-646, :1087-1146): kind budgets plus protected class rejected-with-degrade never evicted in intelligence/review assembly; supersede-then-blank notices in engine/_work_queue; externalize oversized blobs with originalBytes fallback log in state_io.py _state; failure-keeps-context invariant extend packet-survives-deletion :1108-1122 to rebuilds; spend-once cache semantics for summarization.

## Q3 Persistent state machines

codex rollout append-only mod.rs:5841-5849 persist_rollout_items plus SQLite thread-store update_thread_metadata.rs:1018-1165, queue resume ext/queue/service.rs:647-656 on_thread_resume.
hermes SQLite workers executions.py:253-255 session_lifecycle, classifier test_session_lifecycle_status.py:62-184, cron scheduler.py:1347-1368 drain_delivery_queue, persistence_assembly hotspot 1069.
oh-my-pi session-persistence.ts:257-273 prepare/persist, :83-130 image externalize, :224-255 encrypted compaction, session-publisher.ts:686-717 settle before resume, robomp crash-budget test_queue_shutdown.py:141-204.
kimi goal-queue-store.ts:40-195 mutation lock restore move, cronService.ts:443-587, tower timers sandbox.ts:205-225 pause/resume.
minimax importer.ts:387-427 materializeSession, history-checkpoint.ts:16-67 transactional, legacy-migration-store.ts:100-323 warnings.
freehand session.py:295-318 atomic settings, control.py:564-593 unqueue trace-verified, :879-899 revert_files, test_hardening.py:421-440 interrupted save.
blaze blaze-machine lib.rs:780-865 CompiledMachine.workflow, task_frame.rs:102-104, daemon.rs:97-132.
Vs Amussis empty_plan :43-65 fan-in 458, empty_state :136-157 fan-in 348: adopt append-log plus sidecar in _state state_score_snapshot.py; lifecycle classifier in plan_triage.py tests/plan; resume settlement plus crash budget in _work_queue work_queue_cases.py; atomic-write invariant in state_io.py state_ops.py; migration-as-materialization in _state migrations.

## Q4 Verification loops

codex guardian review_session_setup.rs:413-448 with retry review.rs:333-353; MCP reviewer gate test_review_regressions.py:769-1030 rejects omitted cases duplicate baselines inconsistent totals newly failing, reports fixed known failures.
hermes background_review.py:915-922 fork isolation usage interrupt scope finalization opt-out test_background_review.py:226-267 :897-898; cron completion verification; kanban empty completion exemption :63-69.
oh-my-pi acp-permission-gate.ts:25-99; robomp impl gate test_host_tools.py:2032-2239 rejects unauthorized classification.
kimi tower statusReader.ts:87-231 TowerStatusGate, sandbox.ts:169-445 budget timers.
minimax LocalTurnPermissionGate :257-655, side-session-approval.ts:32-42.
freehand test_ci.py:127-139 result gate parity, snapshots.py:524-533 restore no partial.
blaze attested.rs:2983-3046 six oracle tests catches skipped checks, gate.rs:272-305 check_workflow.
Adoptable: completeness totals gate in intelligence/review import extending degradation :578-604; hermes fork checklist as acceptance criteria in tests/commands/review e2e; blaze oracle tests systematizing :699-714; freehand parity for dev/expected_skips.toml collection_baseline.toml; oh-my-pi destructive-tier gating in state_api.py plan_ops.py; kimi budget timers in _work_queue execution.

## Conclusions

1 Universal stack declarative plus executable gate plus budgeted substrate; Amussis gate absent is top gap. 2 Context by kind never uniform truncation. 3 Boring state: append-only plus sidecar classifier atomic resume-settled. 4 Verification verifies itself; systematize existing degradation tests. 5 Blaze outlier value oracle style; FreeHand closest cousin cheapest hardening ports. Limits: 2026-12-10 snapshot watch disabled, BM25 heads gte totals, absences scoped, run check_index_coverage before external absence claims.
