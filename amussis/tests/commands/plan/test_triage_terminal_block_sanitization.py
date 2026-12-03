"""Terminal containment for triage prompt and dry-run block output."""

from __future__ import annotations

import argparse
import copy
import time
from pathlib import Path
from types import SimpleNamespace
import pytest


import amussis.app.commands.plan.triage.prompts.stage_prompts as stage_prompts_mod
import amussis.app.commands.plan.triage.workflow as workflow_mod
from amussis.app.cli_support.parser_groups_plan_impl_sections_triage_commit_scan import (
    _add_triage_subparser,
)

HOSTILE_BLOCK = (
    "heading\n"
    "\tindented\x1b[2J\x1b[31mFAKE\x07\x7f\x80\x9b\u202e\rTAIL\n"
    "footer"
)
CLEAN_BLOCK = "heading\n\tindented [2J [31mFAKE      TAIL\nfooter"
MACHINE_BLOCK = (
    "agent prompt\n"
    "\tledger review::src/\ue000.py::deadbeef\n"
    "cluster\x1b[2J\x1b[31mFAKE\x07\x7f\x80\x9b\u202e\rTAIL\n"
    "footer"
)
CLEAN_MACHINE_BLOCK = (
    "agent prompt\n"
    "\tledger review::src/ .py::deadbeef\n"
    "cluster [2J [31mFAKE      TAIL\n"
    "footer"
)


def _assert_clean_block_stdout(output: str) -> None:
    for control in ("\x1b", "\x07", "\x7f", "\x80", "\x9b", "\u202e", "\r"):
        assert control not in output
    assert all(character.isprintable() or character in "\n\t" for character in output)


def _triage_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="cmd")
    _add_triage_subparser(subcommands)
    return parser


class _Services:
    def __init__(
        self,
        plan: dict,
        triage_input: SimpleNamespace,
        prompt: str,
    ) -> None:
        self.plan = plan
        self.triage_input = triage_input
        self.prompt = prompt
        self.payload_input: SimpleNamespace | None = None

    def command_runtime(self, _args: argparse.Namespace) -> SimpleNamespace:
        return SimpleNamespace(state={"issues": {}})

    def load_plan(self) -> dict:
        return self.plan

    def collect_triage_input(self, _plan: dict, _state: dict) -> SimpleNamespace:
        return self.triage_input

    def build_triage_prompt(self, triage_input: SimpleNamespace) -> str:
        self.payload_input = triage_input
        return self.prompt


@pytest.mark.parametrize(
    ("preview", "expected"),
    [
        (False, MACHINE_BLOCK + "\n"),
        (True, CLEAN_MACHINE_BLOCK + "\n"),
    ],
)
def test_stage_prompt_modes_preserve_raw_data(
    tmp_path: Path, monkeypatch, capsys, preview: bool, expected: str
) -> None:
    plan = {
        "epic_triage_meta": {
            "triage_stages": {"observe": {"report": MACHINE_BLOCK}},
        }
    }
    original_plan = copy.deepcopy(plan)
    captured_prompts: list[dict] = []
    prompt_text = MACHINE_BLOCK

    def build_prompt(stage, _triage_input, prior_reports, **kwargs) -> str:
        captured_prompts.append(
            {
                "stage": stage,
                "prior_reports": prior_reports,
                "plan": kwargs["plan"],
                "result": prompt_text,
            }
        )
        return prompt_text

    monkeypatch.setattr(stage_prompts_mod, "build_stage_prompt", build_prompt)
    monkeypatch.setattr(stage_prompts_mod, "get_project_root", lambda: tmp_path)
    services = _Services(plan, SimpleNamespace(), MACHINE_BLOCK)
    args = argparse.Namespace(
        stage_prompt=None if preview else "reflect",
        stage_prompt_preview="reflect" if preview else None,
    )

    stage_prompts_mod.cmd_stage_prompt(args, services=services)

    output = capsys.readouterr().out
    assert output == expected
    if preview:
        _assert_clean_block_stdout(output)
    else:
        assert "\ue000" in output
        assert "review::src/\ue000.py::deadbeef" in output
        assert "\x1b[2J" in output
    assert captured_prompts[0]["stage"] == "reflect"
    assert captured_prompts[0]["prior_reports"]["observe"] == MACHINE_BLOCK
    assert captured_prompts[0]["result"] == MACHINE_BLOCK
    assert plan == original_plan

    canonical = "line one\n\tline two\nline three"
    prompt_text = canonical
    stage_prompts_mod.cmd_stage_prompt(args, services=services)
    assert capsys.readouterr().out == canonical + "\n"


def test_stage_prompt_parser_accepts_both_modes_and_rejects_simultaneous_use(
    capsys,
) -> None:
    parser = _triage_parser()
    stages = ["strategize", "observe", "reflect", "organize", "enrich", "sense-check"]
    for stage in stages:
        raw = parser.parse_args(["triage", "--stage-prompt", stage])
        assert raw.stage_prompt == stage
        assert getattr(raw, "stage_prompt_preview", None) is None

        preview = parser.parse_args(["triage", "--stage-prompt-preview", stage])
        assert getattr(preview, "stage_prompt", None) is None
        assert getattr(preview, "stage_prompt_preview", None) == stage

    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(
            ["triage", "--stage-prompt", "reflect", "--stage-prompt-preview", "reflect"]
        )
    assert excinfo.value.code == 2

    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["triage", "--help"])
    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    assert "--stage-prompt" in help_text
    assert "--stage-prompt-preview" in help_text


def test_workflow_routes_stage_prompt_preview(monkeypatch) -> None:
    args = argparse.Namespace(
        show_requirements=False,
        report=None,
        report_file=None,
        stage_prompt=None,
        stage_prompt_preview="reflect",
    )
    services = _Services(
        {"epic_triage_meta": {"triage_stages": {}}}, SimpleNamespace(), MACHINE_BLOCK
    )
    prompted: list[argparse.Namespace] = []
    monkeypatch.setattr(
        workflow_mod,
        "cmd_stage_prompt",
        lambda captured_args, **_kwargs: prompted.append(captured_args),
    )
    monkeypatch.setattr(
        workflow_mod,
        "cmd_triage_dashboard",
        lambda *_args, **_kwargs: pytest.fail("preview fell through to dashboard"),
    )

    workflow_mod.run_triage_workflow(
        args,
        services=services,
        require_issue_inventory_fn=lambda _state: None,
    )

    assert prompted == [args]


def test_dry_run_stdout_sanitizes_block_without_mutating_raw_payload(
    capsys,
) -> None:
    plan = {"epic_triage_meta": {"triage_stages": {}}}
    original_plan = copy.deepcopy(plan)
    triage_input = SimpleNamespace(
        existing_clusters=[{"name": "cluster\x1b[2J"}],
        new_since_last=[],
        resolved_since_last=[],
        review_issues={},
        raw_payload=HOSTILE_BLOCK,
    )
    services = _Services(plan, triage_input, HOSTILE_BLOCK)

    workflow_mod._run_dry_run(services=services, state={"issues": {}})

    output = capsys.readouterr().out
    _assert_clean_block_stdout(output)
    assert output.endswith(CLEAN_BLOCK + "\n")
    assert services.payload_input is triage_input
    assert services.prompt == HOSTILE_BLOCK
    assert triage_input.raw_payload == HOSTILE_BLOCK
    assert plan == original_plan


def test_raw_report_file_remains_byte_identical(tmp_path: Path) -> None:
    report_file = tmp_path / "report.txt"
    raw_report = HOSTILE_BLOCK.replace("\r", "")
    original_bytes = raw_report.encode("utf-8")
    report_file.write_bytes(original_bytes)

    assert workflow_mod._read_report_file(str(report_file)) == raw_report
    assert report_file.read_bytes() == original_bytes
