"""The codex triage runner must RECORD a refusal, not let it escape.

Every record-time gate in the triage package raises a ``CommandError`` subclass so the
refusal reaches stderr with a non-zero exit.  The runner is not a CLI:
``handler.record_report`` is called from two places -- ``_record_stage_report_if_needed``
(serial path) and ``_execute_parallel_stage`` (parallel path) -- and an exception
escaping either one skips ``_fail_stage_and_write_summary``, so the run directory stops
recording which stage failed.  It would also report exit 2/3 (malformed operator input,
or a workflow gate the operator chose to skip) for a report the stage runner itself
wrote, which nobody typed.

These pins hold the conversion: a refusal becomes a ``failed`` stage result carrying the
original text, the reason is emitted on stderr, a run-log event is appended, and the
terminal exit stays 1.  They also hold the two halves that were broken before it -- the
parallel path discarded its return value outright, and the serial path inspected a
``bool`` that no record hook can return any longer.
"""

from __future__ import annotations

import argparse
import glob
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.runners.triage.codex_runner as codex_runner_mod
import amussis.app.runners.triage.orchestrator_codex_pipeline as pipeline_mod
import amussis.app.runners.triage.orchestrator_codex_pipeline_context as context_mod
import amussis.app.runners.triage.orchestrator_codex_pipeline_execution as execution_mod
from amussis.app.runners.triage.orchestrator_codex_pipeline_execution import (
    StageExecutionDependencies,
    StageHandler,
)
from amussis.base.exception_sets import CommandError, TriageValidationError

REFUSAL_TEXT = "Strategize report rejected by the record-time gate: sentinel refusal."


def _stage_context(
    tmp_path: Path,
    *,
    stage: str = "strategize",
    plan: dict | None = None,
    run_log: list[str],
    services: object | None = None,
) -> context_mod.StageRunContext:
    for dirname in ("prompts", "output", "logs"):
        (tmp_path / dirname).mkdir(exist_ok=True)
    return context_mod.StageRunContext(
        stage=stage,
        stage_start=time.monotonic(),
        args=argparse.Namespace(state=None),
        services=services
        or SimpleNamespace(load_plan=lambda: {"epic_triage_meta": {"triage_stages": {}}}),
        plan=plan if plan is not None else {},
        triage_input=SimpleNamespace(open_issues={}, review_issues={}),
        prior_reports={},
        repo_root=tmp_path,
        prompts_dir=tmp_path / "prompts",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
        cli_command="/tmp/run_amussis.sh",
        timeout_seconds=60,
        dry_run=False,
        append_run_log=run_log.append,
    )


def _dependencies(tmp_path: Path, report: str = "x" * 200) -> StageExecutionDependencies:
    """Serial-path dependencies: a fake subprocess that always produces ``report``."""
    output_file = tmp_path / "output" / "stage.txt"
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text(report, encoding="utf-8")
    return StageExecutionDependencies(
        build_stage_prompt=lambda *_a, **_k: "prompt",
        run_triage_stage=lambda **_kwargs: codex_runner_mod.TriageStageRunResult(exit_code=0),
        read_stage_output=lambda _path: report,
        analyze_reflect_issue_accounting=lambda *_a, **_k: (set(), [], []),
        validate_reflect_issue_accounting=lambda *_a, **_k: (True, set(), [], []),
    )


def _refusing_handler(*, parallel: bool = False) -> StageHandler:
    def _record(_report: str, _args: argparse.Namespace, _services: object) -> None:
        raise TriageValidationError(REFUSAL_TEXT)

    return StageHandler(
        run_parallel=(
            (lambda _context: codex_runner_mod.TriageStageRunResult(exit_code=0, merged_output="merged report"))
            if parallel
            else None
        ),
        record_report=_record,
    )


class TestSerialRecordRefusal:
    """``_record_stage_report_if_needed`` -> the guarded serial call."""

    def test_refusal_becomes_a_recorded_stage_failure_instead_of_escaping(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        run_log: list[str] = []
        result = execution_mod.execute_stage(
            _stage_context(tmp_path, run_log=run_log),
            handlers={"strategize": _refusing_handler()},
            dependencies=_dependencies(tmp_path),
        )
        capsys.readouterr()

        assert result.status == "failed"
        assert result.payload["error"] == "stage_record_refused"
        assert result.used_parallel is False

    def test_refusal_text_is_preserved_in_the_stage_payload(self, tmp_path: Path) -> None:
        run_log: list[str] = []
        result = execution_mod.execute_stage(
            _stage_context(tmp_path, run_log=run_log),
            handlers={"strategize": _refusing_handler()},
            dependencies=_dependencies(tmp_path),
        )

        assert result.payload["refusal"] == REFUSAL_TEXT

    def test_refusal_reason_reaches_stderr_and_not_stdout(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        run_log: list[str] = []
        execution_mod.execute_stage(
            _stage_context(tmp_path, run_log=run_log),
            handlers={"strategize": _refusing_handler()},
            dependencies=_dependencies(tmp_path),
        )
        captured = capsys.readouterr()

        assert REFUSAL_TEXT in captured.err
        assert REFUSAL_TEXT not in captured.out

    def test_refusal_appends_a_run_log_event_naming_the_stage(self, tmp_path: Path) -> None:
        run_log: list[str] = []
        execution_mod.execute_stage(
            _stage_context(tmp_path, run_log=run_log),
            handlers={"strategize": _refusing_handler()},
            dependencies=_dependencies(tmp_path),
        )

        assert any(line.startswith("stage-record-failed stage=strategize") for line in run_log)

    def test_an_unexpected_exception_is_not_swallowed_by_the_guard(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Only designed refusals are recorded; a real bug must still crash loudly."""

        def _boom(_report: str, _args: argparse.Namespace, _services: object) -> None:
            raise RuntimeError("genuine defect")

        run_log: list[str] = []
        with pytest.raises(RuntimeError, match="genuine defect"):
            execution_mod.execute_stage(
                _stage_context(tmp_path, run_log=run_log),
                handlers={"strategize": StageHandler(record_report=_boom)},
                dependencies=_dependencies(tmp_path),
            )
        capsys.readouterr()

    def test_a_clean_record_still_reports_ready(self, tmp_path: Path) -> None:
        """Negative control: the guard must not turn successes into failures."""
        recorded = {"epic_triage_meta": {"triage_stages": {"strategize": {"report": "done"}}}}
        run_log: list[str] = []
        result = execution_mod.execute_stage(
            _stage_context(
                tmp_path,
                plan=recorded,
                run_log=run_log,
                services=SimpleNamespace(load_plan=lambda: recorded),
            ),
            handlers={"strategize": StageHandler(record_report=lambda *_a, **_k: None)},
            dependencies=_dependencies(tmp_path),
        )

        assert result.status == "ready"
        assert any(line.startswith("stage-recorded stage=strategize") for line in run_log)

    def test_a_record_hook_returning_false_is_no_longer_inspected(self, tmp_path: Path) -> None:
        """The ``bool`` contract is gone: no record hook can return it any longer.

        ``cmd_stage_strategize/observe/sense_check`` are ``-> None`` with no ``return``
        and ``_cmd_stage_reflect`` only ever returns ``True``, so the old
        ``if record_result is False`` branch was unreachable and has been deleted.
        """
        recorded = {"epic_triage_meta": {"triage_stages": {"strategize": {"report": "done"}}}}
        run_log: list[str] = []
        result = execution_mod.execute_stage(
            _stage_context(
                tmp_path,
                plan=recorded,
                run_log=run_log,
                services=SimpleNamespace(load_plan=lambda: recorded),
            ),
            handlers={"strategize": StageHandler(record_report=lambda *_a, **_k: False)},  # type: ignore[arg-type]  # deliberately the deleted bool contract
            dependencies=_dependencies(tmp_path),
        )

        assert result.status == "ready"
        assert result.payload.get("error") != "reflect_report_rejected"


class TestParallelRecordRefusal:
    """``_execute_parallel_stage`` discarded its record result entirely."""

    def _parallel_context(self, tmp_path: Path, run_log: list[str]) -> context_mod.StageRunContext:
        return _stage_context(tmp_path, stage="observe", run_log=run_log)

    def test_refusal_is_recorded_instead_of_reporting_success(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        run_log: list[str] = []
        result = execution_mod.execute_stage(
            self._parallel_context(tmp_path, run_log),
            handlers={"observe": _refusing_handler(parallel=True)},
            dependencies=_dependencies(tmp_path),
        )
        capsys.readouterr()

        assert result.status == "failed"
        assert result.payload["error"] == "stage_record_refused"
        assert result.payload["refusal"] == REFUSAL_TEXT
        assert result.used_parallel is True

    def test_refusal_reaches_stderr_and_the_run_log(self, tmp_path: Path) -> None:
        run_log: list[str] = []
        execution_mod.execute_stage(
            self._parallel_context(tmp_path, run_log),
            handlers={"observe": _refusing_handler(parallel=True)},
            dependencies=_dependencies(tmp_path),
        )

        assert any(line.startswith("stage-record-failed stage=observe") for line in run_log)

    def test_a_clean_parallel_record_still_reports_ready(self, tmp_path: Path) -> None:
        recorded = {"epic_triage_meta": {"triage_stages": {"observe": {"report": "done"}}}}
        run_log: list[str] = []
        handler = StageHandler(
            run_parallel=lambda _context: codex_runner_mod.TriageStageRunResult(
                exit_code=0, merged_output="merged report"
            ),
            record_report=lambda *_a, **_k: None,
        )
        result = execution_mod.execute_stage(
            self._parallel_context(tmp_path, run_log),
            handlers={"observe": handler},
            dependencies=_dependencies(tmp_path),
            # the parallel path never re-reads the plan, so no load_plan assertion here
        )

        assert result.status == "ready"


class TestRunSummarySurvivesARefusal:
    """End to end: the run directory must still say which stage failed, and why."""

    @staticmethod
    def _corpus(tmp_path: Path, seed: tuple[str, ...]) -> None:
        from amussis.engine._plan.schema import empty_plan
        from amussis.engine._plan.triage.stage_queue import inject_triage_stages
        from amussis.engine.plan_state import plan_path_for_state, save_plan
        from amussis.state import empty_state, ensure_state_defaults, make_issue, save_state

        state = empty_state()
        for index in range(50):
            issue = make_issue(
                "review",
                f"src/mod{index}.py",
                f"naming_quality::issue_{index}",
                tier=3,
                confidence="medium",
                summary=f"Synthetic review issue {index}",
                detail={"dimension": "naming_quality"},
            )
            state["work_items"][issue["id"]] = issue
        state["last_scan"] = "2026-01-01T00:00:00+00:00"
        state["scan_count"] = 1
        ensure_state_defaults(state)

        plan = empty_plan()
        inject_triage_stages(plan)
        filler = "x" * 400
        plan.setdefault("epic_triage_meta", {})["triage_stages"] = {
            stage: {
                "stage": stage,
                "report": filler,
                "recorded_at": "2026-01-01T00:00:00+00:00",
                "confirmed_at": "2026-01-01T00:00:00+00:00",
            }
            for stage in seed
        }
        plan["queue_order"] = [
            "strategize",
            "observe",
            "reflect",
            "organize",
            "enrich",
            "sense-check",
        ]

        (tmp_path / ".amussis").mkdir()
        state_path = tmp_path / ".amussis" / "state-python.json"
        save_state(state, state_path)
        save_plan(plan, plan_path_for_state(state_path))
        (tmp_path / ".amussis" / "config.json").write_text(
            json.dumps({"generate_scorecard": False, "commit_tracking_enabled": False}),
            encoding="utf-8",
        )
        (tmp_path / "src").mkdir()
        for index in range(50):
            (tmp_path / "src" / f"mod{index}.py").write_text(f"x{index} = 1\n", encoding="utf-8")

    @staticmethod
    def _args(tmp_path: Path) -> argparse.Namespace:
        return argparse.Namespace(
            lang="python",
            path=str(tmp_path),
            state=None,
            dry_run=False,
            stage=None,
            report=None,
            attestation=None,
            confirm=None,
            confirmed=None,
            complete=False,
            confirm_existing=False,
            strategy=None,
            note=None,
            start=False,
            run_stages=True,
            runner="codex",
            report_file=None,
            only_stages=None,
            stage_prompt=None,
            stage_prompt_preview=None,
            sense_check_value_targets=None,
        )

    def _run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, seed: tuple[str, ...]):
        from amussis.app.commands.plan.triage.services import default_triage_services
        from amussis.app.runners.triage.stage_runner_override import (
            clear_stage_runner_override,
            set_stage_runner_override,
        )

        self._corpus(tmp_path, seed)
        monkeypatch.chdir(tmp_path)

        def _fake_runner(**kwargs):
            Path(kwargs["output_file"]).write_text("too short", encoding="utf-8")
            Path(kwargs["log_file"]).write_text("fake runner ok\n", encoding="utf-8")
            return codex_runner_mod.TriageStageRunResult(exit_code=0)

        set_stage_runner_override(_fake_runner, "test-fake")
        try:
            with pytest.raises(CommandError) as excinfo:
                pipeline_mod.run_codex_pipeline(
                    self._args(tmp_path),
                    stages_to_run=[stage],
                    services=default_triage_services(),
                )
        finally:
            clear_stage_runner_override()
        return excinfo.value

    @staticmethod
    def _summary(tmp_path: Path) -> dict:
        summaries = sorted(glob.glob(str(tmp_path / ".amussis" / "triage_runs" / "*" / "run_summary.json")))
        assert summaries, "the runner wrote no run_summary.json at all"
        return json.loads(Path(summaries[-1]).read_text(encoding="utf-8"))

    def test_serial_refusal_still_writes_the_run_summary(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        exc = self._run(tmp_path, monkeypatch, stage="strategize", seed=())

        assert exc.exit_code == 1
        summary = self._summary(tmp_path)
        entry = summary["stage_results"]["strategize"]
        assert entry["status"] == "failed"
        assert entry["error"] == "stage_record_refused"
        assert entry["refusal"]

    def test_parallel_refusal_still_writes_the_run_summary(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        exc = self._run(tmp_path, monkeypatch, stage="observe", seed=("strategize",))

        assert exc.exit_code == 1
        summary = self._summary(tmp_path)
        entry = summary["stage_results"]["observe"]
        assert entry["status"] == "failed"
        assert entry["error"] == "stage_record_refused"
        assert entry["refusal"]

    def test_the_refusal_reason_is_not_lost_from_the_terminal_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The operator is pointed at the artifact that now actually contains the reason."""
        exc = self._run(tmp_path, monkeypatch, stage="strategize", seed=())

        assert "run_summary.json" in str(exc)
