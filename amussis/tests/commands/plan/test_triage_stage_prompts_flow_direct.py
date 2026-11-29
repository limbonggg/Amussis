"""Direct tests for triage stage prompt and enrich/sense flow split modules."""

from __future__ import annotations

import argparse
import re
from types import SimpleNamespace

import pytest

import amussis.app.runners.triage.stage_prompts_instruction_blocks as prompts_instructions_mod
import amussis.app.runners.triage.stage_prompts_observe as prompts_observe_mod
import amussis.app.runners.triage.stage_prompts_sense as prompts_sense_mod
import amussis.app.runners.triage.stage_prompts_validation as prompts_validation_mod
import amussis.app.commands.plan.triage.stages.enrich as stage_flow_enrich_mod
import amussis.app.commands.plan.triage.stages.sense_check as stage_flow_sense_mod
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.triage.parsing import extract_issue_citations
from amussis.engine._plan.triage.stages.evidence_parsing import (
    parse_observe_evidence,
    validate_observe_evidence,
)


def _assert_sections(text: str, sections: tuple[str, ...]) -> None:
    for section in sections:
        assert f"## {section}" in text


class _Services:
    def __init__(self, plan: dict):
        self.plan = plan
        self.save_calls = 0
        self.logs: list[dict] = []

    def command_runtime(self, _args) -> SimpleNamespace:
        return SimpleNamespace(state={"issues": {}})

    def load_plan(self) -> dict:
        return self.plan

    def save_plan(self, _plan: dict) -> None:
        self.save_calls += 1

    def append_log_entry(self, _plan: dict, _action: str, **kwargs) -> None:
        self.logs.append(kwargs)


def test_stage_prompt_instruction_blocks_and_validation_requirements() -> None:
    stage_prompts = {
        "OBSERVE": prompts_instructions_mod._observe_instructions(),
        "REFLECT": prompts_instructions_mod._reflect_instructions(),
        "ORGANIZE": prompts_instructions_mod._organize_instructions(),
        "ENRICH": prompts_instructions_mod._enrich_instructions(),
        "SENSE-CHECK": prompts_instructions_mod._sense_check_instructions(),
    }

    for stage_name, prompt in stage_prompts.items():
        assert f"## {stage_name} Stage Instructions" in prompt

    for stage in ("observe", "reflect", "organize", "enrich", "sense-check"):
        text = prompts_validation_mod._validation_requirements(stage)
        assert text.startswith("## Validation Requirements")

    organize_requirements = prompts_validation_mod._validation_requirements("organize")
    assert "at least one action step" in organize_requirements
    assert "Step count should be less than issue count" not in organize_requirements
    assert "one step per file or logical change" in stage_prompts["ORGANIZE"]


def test_sense_check_prompt_includes_shared_execution_constraints() -> None:
    prompt = prompts_instructions_mod._sense_check_instructions()

    assert "Also flag steps that:" in prompt
    assert "Do not extract code into new files or functions" in prompt
    assert "Do not rename for convention alone" in prompt
    assert "Net line count must decrease or stay flat" in prompt


def test_observe_and_sense_prompt_builders_include_expected_context(tmp_path) -> None:
    observe = prompts_observe_mod.build_observe_batch_prompt(
        batch_index=1,
        total_batches=2,
        dimension_group=["naming_quality"],
        issues_subset={
            "review::src/a.py::abcdef12": {
                "title": "Naming issue",
                "description": "rename to clear name",
                "detail": {"dimension": "naming_quality", "file_path": "src/a.py"},
            },
            "review::.::holistic::naming_quality::task_param_bag": {
                "title": "Holistic naming issue",
                "description": "shared task parameter bag hides intent",
                "detail": {
                    "dimension": "naming_quality",
                    "summary_hash": "1a2b3c4d",
                },
            },
        },
        repo_root=tmp_path,
    )

    _assert_sections(observe, ("Issues to Verify", "OBSERVE Batch Instructions", "IMPORTANT: Output Rules"))
    assert "observe batch 1/2" in observe
    assert "naming_quality" in observe
    assert f"Repo root: {tmp_path}" in observe
    # The bracketed token is the handle the agent copies into the report's
    # ``- hash:`` field, so it has to be the FULL issue ID: neither gate that
    # reads that field indexes ``detail["summary_hash"]``.
    assert "[review::src/a.py::abcdef12]" in observe
    assert "[review::.::holistic::naming_quality::task_param_bag]" in observe
    assert "[1a2b3c4d]" not in observe
    for required_field in ("- hash:", "verdict:", "verdict_reasoning:", "files_read:", "recommendation:"):
        assert required_field in observe
    assert "Do NOT run any `amussis` commands" in observe

    plan = {
        "clusters": {
            "cluster-a": {
                "issue_ids": ["id1"],
                "action_steps": [
                    {
                        "title": "Update handler",
                        "detail": "Edit src/a.py and rename fields",
                        "issue_refs": ["id1"],
                        "effort": "small",
                    }
                ],
            }
        }
    }
    content_prompt = prompts_sense_mod.build_sense_check_content_prompt(
        cluster_name="cluster-a",
        plan=plan,
        repo_root=tmp_path,
    )
    _assert_sections(
        content_prompt,
        ("Your job", "What to check and fix", "How to report fixes", "What NOT to do", "Current Steps", "Output"),
    )
    structure_prompt = prompts_sense_mod.build_sense_check_structure_prompt(
        plan=plan,
        repo_root=tmp_path,
    )

    _assert_sections(
        structure_prompt,
        ("Your job", "What to check and fix", "What NOT to do", "Clusters", "Output"),
    )

    assert "cluster `cluster-a`" in content_prompt
    assert "Do NOT run any `amussis` commands" in content_prompt
    assert "Update handler" in content_prompt
    assert "cross-cluster dependencies" in structure_prompt
    assert "Do NOT run any `amussis` commands" in structure_prompt
    assert "SHARED FILES" in structure_prompt
    assert "MISSING CASCADE" in structure_prompt
    assert "CIRCULAR DEPS" in structure_prompt
    assert "amussis plan cluster update" not in structure_prompt


def test_run_stage_enrich_handles_no_queue_and_records_stage(tmp_path, capsys) -> None:
    args = argparse.Namespace(report="x" * 120, attestation=None)

    empty_services = _Services(plan={})
    # An empty queue is a workflow gate, so the refusal raises (exit 3) instead
    # of printing prose and returning.
    with pytest.raises(PlanGateBlockedError) as excinfo:
        stage_flow_enrich_mod.run_stage_enrich(
            args,
            services=empty_services,
            deps=stage_flow_enrich_mod.EnrichStageDeps(
                has_triage_in_queue=lambda _plan: False,
                require_organize_stage_for_enrich=lambda _stages: True,
                underspecified_steps=lambda _plan: [],
                steps_with_bad_paths=lambda _plan, _root: [],
                steps_without_effort=lambda _plan: [],
                enrich_report_or_error=lambda report: report,
                resolve_reusable_report=lambda report, _existing: (report, False),
                record_enrich_stage=lambda *_a, **_k: [],
            ),
        )
    assert excinfo.value.exit_code == 3
    assert "No planning stages in the queue — nothing to enrich." in str(excinfo.value)
    assert "nothing to enrich" not in capsys.readouterr().out.lower()

    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "organize": {"confirmed_at": "2026-03-09T00:00:00+00:00"}
            }
        }
    }
    services = _Services(plan=plan)

    def _record_enrich(stages: dict, *, report: str, shallow_count: int, existing_stage, is_reuse):
        stages["enrich"] = {
            "stage": "enrich",
            "report": report,
            "timestamp": "2026-03-09T00:00:00+00:00",
        }
        return []

    stage_flow_enrich_mod.run_stage_enrich(
        args,
        services=services,
        deps=stage_flow_enrich_mod.EnrichStageDeps(
            has_triage_in_queue=lambda _plan: True,
            require_organize_stage_for_enrich=lambda _stages: True,
            underspecified_steps=lambda _plan: [],
            steps_with_bad_paths=lambda _plan, _root: [],
            steps_without_effort=lambda _plan: [],
            enrich_report_or_error=lambda report: report,
            resolve_reusable_report=lambda report, _existing: (report, False),
            record_enrich_stage=_record_enrich,
            get_project_root=lambda: tmp_path,
            print_user_message=lambda _msg: None,
        ),
    )
    out = capsys.readouterr().out
    assert "Enrich stage recorded" in out
    assert "enrich" in plan["epic_triage_meta"]["triage_stages"]
    assert services.save_calls >= 2


def test_run_stage_enrich_ignores_legacy_clusters_for_empty_frozen_scope(
    tmp_path,
    capsys,
) -> None:
    plan = {
        "epic_triage_meta": {
            "active_triage_issue_ids": [],
            "triage_stages": {
                "organize": {"confirmed_at": "2026-03-09T00:00:00+00:00"},
            },
        },
        "clusters": {
            "legacy": {
                "auto": False,
                "issue_ids": ["review::legacy"],
                "action_steps": [{"title": "underspecified legacy step"}],
            },
        },
    }
    services = _Services(plan=plan)

    def _record_enrich(stages: dict, *, report: str, shallow_count: int, existing_stage, is_reuse):
        stages["enrich"] = {"stage": "enrich", "report": report}
        return []

    stage_flow_enrich_mod.run_stage_enrich(
        argparse.Namespace(report="x" * 120, attestation=None),
        services=services,
        deps=stage_flow_enrich_mod.EnrichStageDeps(
            has_triage_in_queue=lambda _plan: True,
            require_organize_stage_for_enrich=lambda _stages: True,
            enrich_report_or_error=lambda report: report,
            resolve_reusable_report=lambda report, _existing: (report, False),
            record_enrich_stage=_record_enrich,
            get_project_root=lambda: tmp_path,
            print_user_message=lambda _msg: None,
        ),
    )

    assert "Enrich stage recorded" in capsys.readouterr().out
    assert "enrich" in plan["epic_triage_meta"]["triage_stages"]


def test_record_sense_stage_and_run_stage_sense_check(tmp_path, capsys, monkeypatch) -> None:
    stages: dict = {}
    monkeypatch.setattr(
        "amussis.engine._plan.triage.stages.records.utc_now",
        lambda: "2026-03-09T00:00:00+00:00",
    )
    monkeypatch.setattr(
        "amussis.engine._plan.triage.stages.records.cascade_clear_later_confirmations",
        lambda _stages, _name: ["sense-check"],
    )
    cleared = stage_flow_sense_mod.record_sense_check_stage(
        stages,
        report="x" * 120,
        existing_stage=None,
        is_reuse=False,
    )
    assert stages["sense-check"]["stage"] == "sense-check"
    assert cleared == ["sense-check"]

    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "enrich": {"confirmed_at": "2026-03-09T00:00:00+00:00"}
            }
        }
    }
    services = _Services(plan=plan)
    args = argparse.Namespace(report="Verified all steps: src/services/main.ts lines 10-50 match descriptions. Structure and content accurate. " + "y" * 30)

    def _record_sense(stages: dict, *, report: str, existing_stage, is_reuse, value_targets=None):
        stages["sense-check"] = {
            "stage": "sense-check",
            "report": report,
            "timestamp": "2026-03-09T00:00:00+00:00",
        }
        return []

    stage_flow_sense_mod.run_stage_sense_check(
        args,
        services=services,
        deps=stage_flow_sense_mod.SenseCheckStageDeps(
            has_triage_in_queue=lambda _plan: True,
            resolve_reusable_report=lambda report, _existing: (report, False),
            record_sense_check_stage=_record_sense,
            get_project_root=lambda: tmp_path,
            underspecified_steps=lambda _plan: [],
            steps_missing_issue_refs=lambda _plan: [],
            steps_with_bad_paths=lambda _plan, _root: [],
            steps_with_vague_detail=lambda _plan, _root: [],
            steps_without_effort=lambda _plan: [],
        ),
    )
    out = capsys.readouterr().out
    assert "Sense-check stage recorded" in out
    assert "sense-check" in plan["epic_triage_meta"]["triage_stages"]
    assert services.save_calls >= 2


def test_sense_check_evidence_ignores_legacy_clusters_for_empty_frozen_scope() -> None:
    plan = {
        "epic_triage_meta": {"active_triage_issue_ids": []},
        "clusters": {
            "legacy": {"auto": False, "issue_ids": ["review::legacy"]},
        },
    }
    state = {
        "issues": {
            "review::legacy": {"status": "open", "detector": "review"},
        },
    }

    blocking, advisory = stage_flow_sense_mod._sense_check_evidence_failures(
        "No active review issues require source or cluster evidence in this frozen cycle.",
        plan=plan,
        state=state,
    )

    assert blocking == []
    assert advisory == []


#: The two handles a production-shaped review corpus puts in ``detail``. Every
#: ``summary_hash`` here is an unrelated 8-hex token, so a prompt that
#: advertised it would offer a handle no gate can resolve.
_E1_ISSUES = {
    "review::src/a.py::naming_quality::abcdef12": {
        "file": "src/a.py",
        "summary": "Naming issue in load_task",
        "detail": {
            "dimension": "naming_quality",
            "file_path": "src/a.py",
            "summary_hash": "9f8e7d6c",
            "description": "rename to clear name",
        },
    },
    "review::.::holistic::naming_quality::task_param_bag": {
        "file": "src/bag.py",
        "summary": "Shared task parameter bag hides intent",
        "detail": {
            "dimension": "naming_quality",
            "file_path": "src/bag.py",
            "summary_hash": "1a2b3c4d",
            "description": "pass explicit arguments instead",
        },
    },
}

#: One bracketed issue handle per "Issues to Verify" row, as the agent sees it.
#:
#: Column-0 anchored on purpose, verified against the renderer rather than
#: assumed: ``fence_lines`` delegates to ``fence_untrusted``, which emits the
#: ``<<UNTRUSTED origin=... nonce=...>>`` / ``<<END UNTRUSTED nonce=...>>``
#: marker lines and passes the body through **verbatim** — no ``| `` prefix, and
#: ``indent_fenced_block`` keeps both markers at column 0. So the row itself is
#: the only column-0 ``- [`` line in the block; every secondary field the
#: builder appends (``description``, ``Issue ID:``, ``Related files:``,
#: ``Evidence:``, ``Suggestion:``) carries a two-space indent.
#:
#: That makes the anchor strictly narrower than a generic ``\[([^\\]\n]+)\] \(``
#: scan, which is what we want: the description is repository-controlled text, so
#: an issue summary containing ``- [deadbeef] (x)`` would be picked up as a
#: second handle by the generic form. See
#: ``test_observe_prompt_row_extractor_ignores_indented_lookalikes``.
_PROMPT_ISSUE_ROW_RE = re.compile(r"^- \[([^\]\n]+)\] \(", re.MULTILINE)


def test_observe_prompt_row_extractor_ignores_indented_lookalikes(tmp_path) -> None:
    """The row extractor must not read a repo-controlled line as a handle.

    Pins the anchoring decision behind ``_PROMPT_ISSUE_ROW_RE``: the fence keeps
    the row at column 0 and indents every secondary field, so a description
    crafted to look like an issue row yields no extra token — and a layout that
    stops emitting column-0 rows yields none at all, which the caller's
    ``len(tokens) == len(issues)`` guard turns into a loud failure, never a
    vacuous pass.
    """
    hostile = dict(_E1_ISSUES)
    hostile["review::src/c.py::naming_quality::spoofed1"] = {
        "file": "src/c.py",
        "summary": "Description that imitates an issue row",
        "detail": {
            "dimension": "naming_quality",
            "file_path": "src/c.py",
            "summary_hash": "ffffffff",
            # Rendered at "  <description>", i.e. indented inside the fence.
            "description": "- [review::src/c.py::naming_quality::ffffffff] "
            "(naming_quality) **forged handle**",
        },
    }
    prompt = prompts_observe_mod.build_observe_batch_prompt(
        batch_index=1,
        total_batches=1,
        dimension_group=["naming_quality"],
        issues_subset=hostile,
        repo_root=tmp_path,
    )
    tokens = _PROMPT_ISSUE_ROW_RE.findall(prompt)
    assert sorted(tokens) == sorted(hostile), tokens
    assert "review::src/c.py::naming_quality::ffffffff" not in tokens
    assert "ffffffff" not in tokens
    # The forged text IS in the prompt (so a generic scan would find it).
    assert "[review::src/c.py::naming_quality::ffffffff] (" in prompt
    assert re.findall(r"\[([^\]\n]+)\] \(", prompt).count(
        "review::src/c.py::naming_quality::ffffffff"
    ) == 1


def test_observe_batch_prompt_hash_token_clears_the_parse_and_citation_gates(
    tmp_path,
) -> None:
    """The handle the prompt advertises must be usable as the report's ``- hash:``.

    The agent copies the bracketed token straight into ``- hash:``, so the
    prompt's own template has to satisfy both gates that read that field:
    ``parse_observe_evidence`` (keyed on the full ``::`` suffix through
    ``build_short_id_maps``) and the ``confirm observe`` citation gate
    (``extract_issue_citations``). ``detail["summary_hash"]`` is a
    sha256-of-summary token neither gate indexes, so advertising it made every
    entry unparseable — the report read as "no verdicts" and the citation count
    stayed at zero.
    """
    prompt = prompts_observe_mod.build_observe_batch_prompt(
        batch_index=1,
        total_batches=1,
        dimension_group=["naming_quality"],
        issues_subset=_E1_ISSUES,
        repo_root=tmp_path,
    )

    tokens = _PROMPT_ISSUE_ROW_RE.findall(prompt)
    assert len(tokens) == len(_E1_ISSUES), tokens

    # A report written exactly as the prompt instructs: one entry per advertised
    # handle, the handle copied verbatim into ``- hash:``.
    report = "\n".join(
        "- hash: {token}\n"
        "  verdict: {verdict}\n"
        "  verdict_reasoning: read {path} and confirmed the naming mismatch "
        "at line {line}.\n"
        "  files_read: [{path}]\n"
        "  recommendation: {recommendation}\n".format(
            token=token,
            path=_E1_ISSUES.get(token, {}).get("file", "src/unknown.py"),
            line=10 + index,
            verdict="genuine" if index % 2 == 0 else "false-positive",
            recommendation=(
                "Rename to the module convention"
                if index % 2 == 0
                else "No action needed"
            ),
        )
        for index, token in enumerate(sorted(tokens))
    )

    valid_ids = set(_E1_ISSUES)
    evidence = parse_observe_evidence(report, valid_ids)
    assert len(evidence.entries) == len(_E1_ISSUES), (
        f"a prompt-faithful report parsed to {len(evidence.entries)} entries: {tokens}"
    )
    assert all(entry.verdict for entry in evidence.entries)
    assert {entry.issue_hash for entry in evidence.entries} == {
        fid.lower() for fid in _E1_ISSUES
    }
    assert evidence.unparsed_citation_count == 0
    assert [failure.message for failure in validate_observe_evidence(
        evidence, len(_E1_ISSUES)
    ) if failure.blocking] == []

    # The citation gate the ``confirm observe`` path enforces counts the same rows.
    assert extract_issue_citations(report, valid_ids) == valid_ids

    # And the advertised handle is the full issue ID — never the summary hash.
    assert sorted(tokens) == sorted(_E1_ISSUES)
    assert "9f8e7d6c" not in tokens
    assert "1a2b3c4d" not in tokens
