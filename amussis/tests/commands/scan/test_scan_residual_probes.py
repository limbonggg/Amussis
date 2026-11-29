"""Consumer-visible contracts for scan refusals and deferred failures.

Each test pins one contract:
  - ``--lang-opt`` is refused before the queue preflight can write an artifact.
  - A disabled badge is reported as skipped, never as a failure.
  - A deferred badge failure reaches the caller as a value, so the caller can
    finish its essential work before re-raising it.
  - One language's post-scan badge failure must not skip the remaining
    languages; a usage error still aborts the sweep.
  - ``save_plan`` reports an uncreatable directory on the user-facing channel.
  - ``--lang bogus`` lists the available names once, not twice.
  - ``--force-rescan`` does not claim the reconciliation is skipped.

The disabled-badge test also documents why no escalation branch is reachable:
every badge-disable route makes ``get_badge_config`` return ``(None, True)`` so
``emit_scorecard_badge`` answers ``ok=True`` and the escalation early-returns.
``_missing_scorecard_result`` -- the only branch that could report a failure for
a disabled badge -- is unreachable because ``amussis.app.output.scorecard``
imports without PIL (PIL is deferred to render time), so
``load_optional_scorecard_module`` never returns ``None`` on a base install.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import amussis.app.commands.scan.cmd as scan_cmd_mod
import amussis.app.commands.scan.preflight as scan_preflight_mod
from amussis.app.commands.scan.cmd import cmd_scan
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan


# ---------------------------------------------------------------------------
# --lang-opt refusal precedes the preflight write
# ---------------------------------------------------------------------------


def test_lang_opt_is_refused_before_preflight_writes(monkeypatch, tmp_path):
    """A live cycle makes the preflight append a progression event.

    The event is the artifact: a refused invocation must leave no trace, so the
    ``--lang-opt`` refusal has to happen before ``scan_queue_preflight`` runs.
    """
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    write = MagicMock()
    monkeypatch.setattr(scan_preflight_mod, "_log_preflight", write)
    monkeypatch.setattr(
        scan_preflight_mod,
        "resolve_plan_load_status",
        lambda: SimpleNamespace(
            plan={"plan_start_scores": {"strict": 80.0}},
            degraded=False,
            error_kind=None,
        ),
    )
    monkeypatch.setattr(
        scan_preflight_mod,
        "plan_aware_queue_breakdown",
        lambda *_args, **_kwargs: QueueBreakdown(queue_total=0, workflow=0),
    )

    args = SimpleNamespace(
        path=".", state=None, lang="python", lang_opt=["not_a_real_option=1"]
    )

    with pytest.raises(CommandError) as excinfo:
        cmd_scan(args)

    assert excinfo.value.exit_code == 2
    write.assert_not_called()
    assert not (tmp_path / ".amussis").exists()


# ---------------------------------------------------------------------------
# a disabled badge is skipped, never failed
# ---------------------------------------------------------------------------


def test_disabled_badge_is_skipped_not_failed(monkeypatch):
    """Every disable route yields ``ok=True``, so a disabled badge is skipped.

    ``get_badge_config`` returns ``(None, True)`` for ``--no-badge``,
    ``generate_scorecard: false`` and ``AMUSSIS_NO_BADGE``, so
    ``emit_scorecard_badge`` answers ``ok=True, status="skipped"`` and
    ``enforce_explicit_badge_request`` early-returns.  The only branch that
    could report a failure for a disabled badge is ``_missing_scorecard_result``,
    which is unreachable: ``amussis.app.output.scorecard`` imports without PIL
    (PIL is deferred to render time), so ``load_optional_scorecard_module``
    never returns ``None`` on a base install.
    """
    from amussis.app.commands.helpers.dynamic_loaders import (
        load_optional_scorecard_module,
    )
    from amussis.app.commands.scan.artifacts import emit_scorecard_badge

    assert load_optional_scorecard_module() is not None

    cases = [
        (SimpleNamespace(badge_path="out.png", no_badge=True), {}, {}),
        (
            SimpleNamespace(badge_path="out.png", no_badge=False),
            {"generate_scorecard": False},
            {},
        ),
        (
            SimpleNamespace(badge_path=None, no_badge=False),
            {},
            {"AMUSSIS_NO_BADGE": "true", "AMUSSIS_BADGE_PATH": "out.png"},
        ),
    ]
    for args, config, env in cases:
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        _path, result = emit_scorecard_badge(args, config, {})
        assert result is not None and result.ok is True, (args, config, env)
        for key in env:
            monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# a deferred badge failure reaches the caller as a value
# ---------------------------------------------------------------------------


def test_do_import_returns_a_deferred_badge_failure(monkeypatch, tmp_path):
    """``do_import`` returns the pending error so callers finish their work.

    The import itself succeeded, so the badge failure comes back as a value for
    the caller to re-raise after its own essential work.
    """
    import json

    from amussis.app.commands.review.importing import cmd as import_cmd_mod
    from amussis.app.commands.review.importing.flags import ReviewImportConfig
    from amussis.base.output.contract import OutputResult

    state = {
        "issues": {},
        "dimension_scores": {
            "Code quality": {"checks": 1, "detectors": {"smells": {"potential": 1}}}
        },
        "last_scan": "2026-01-01T00:00:00Z",
    }
    payload = tmp_path / "review.json"
    payload.write_text(
        json.dumps(
            {
                "issues": [],
                "assessments": {"naming_quality": 90.0},
                "dimension_notes": {"naming_quality": {"evidence": ["x"]}},
            }
        )
    )

    class _Commit:
        diff: dict = {}
        provisional_count: int = 0

    monkeypatch.setattr(
        import_cmd_mod, "_protected_review_issue_ids_for_import", lambda _sf: set()
    )
    monkeypatch.setattr(
        import_cmd_mod, "_guard_pending_import_scores_match", lambda **_k: None
    )
    monkeypatch.setattr(
        import_cmd_mod, "_persist_import_state", lambda **_k: _Commit()
    )
    monkeypatch.setattr(
        import_cmd_mod, "report_review_import_outcome", lambda **_k: None
    )
    monkeypatch.setattr(
        import_cmd_mod, "_has_refreshable_scorecard_context", lambda _s: True
    )
    monkeypatch.setattr(
        import_cmd_mod,
        "emit_scorecard_badge",
        lambda *_a, **_k: (
            None,
            OutputResult(
                ok=False,
                status="error",
                message="boom",
                error_kind="badge_generation_error",
            ),
        ),
    )
    monkeypatch.setenv("AMUSSIS_BADGE_PATH", "badge.png")

    pending = import_cmd_mod.do_import(
        str(payload),
        state,
        SimpleNamespace(name="python"),
        tmp_path / "state.json",
        import_config=ReviewImportConfig(trusted_assessment_source=True),
    )

    assert isinstance(pending, CommandError)
    assert pending.exit_code == EXIT_FAILURE
    assert "boom" in pending.message


def test_batch_finalize_completes_before_a_deferred_badge_failure():
    """The batch path logs success and scans before re-raising the badge error."""
    from amussis.app.commands.review.batch.execution_results import (
        import_and_finalize,
    )

    logs: list[str] = []
    followup = MagicMock(return_value=0)
    pending = CommandError("badge boom (error_kind: badge_generation_error)")

    with pytest.raises(CommandError) as excinfo:
        import_and_finalize(
            do_import_fn=lambda *_args, **_kwargs: pending,
            run_followup_scan_fn=followup,
            merged_path=Path("merged.json"),
            state={},
            lang=SimpleNamespace(name="python"),
            state_file=Path("state.json"),
            config={},
            allow_partial=False,
            successful_indexes=[0],
            failure_set=set(),
            append_run_log=logs.append,
            args=SimpleNamespace(scan_after_import=True, path="src", state=None),
        )

    assert excinfo.value is pending
    assert any("run-finished" in line for line in logs)
    followup.assert_called_once()


# ---------------------------------------------------------------------------
# the by-language sweep survives one language's badge failure
# ---------------------------------------------------------------------------


def test_by_language_continues_after_a_badge_failure(monkeypatch, tmp_path):
    calls: list[str] = []

    def _fake_cmd_scan(args):
        calls.append(args.lang)
        if args.lang == "python":
            # What ``enforce_explicit_badge_request`` raises today.
            raise CommandError("badge boom (error_kind: badge_generation_error)")

    monkeypatch.setattr(
        scan_cmd_mod, "detect_present_languages", lambda _path: ["python", "rust"]
    )
    monkeypatch.setattr(scan_cmd_mod, "cmd_scan", _fake_cmd_scan)

    with pytest.raises(CommandError) as excinfo:
        scan_cmd_mod._cmd_scan_by_language(
            SimpleNamespace(path=str(tmp_path), by_language=True)
        )

    assert calls == ["python", "rust"]
    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "badge boom" in str(excinfo.value)


def test_by_language_still_aborts_on_a_refusal(monkeypatch, tmp_path):
    """A usage error is about the invocation, not one language: it must abort."""
    from amussis.base.exception_sets import UsageError

    calls: list[str] = []

    def _fake_cmd_scan(args):
        calls.append(args.lang)
        raise UsageError("bad flag")

    monkeypatch.setattr(
        scan_cmd_mod, "detect_present_languages", lambda _path: ["python", "rust"]
    )
    monkeypatch.setattr(scan_cmd_mod, "cmd_scan", _fake_cmd_scan)

    with pytest.raises(UsageError):
        scan_cmd_mod._cmd_scan_by_language(
            SimpleNamespace(path=str(tmp_path), by_language=True)
        )

    assert calls == ["python"]


# ---------------------------------------------------------------------------
# save_plan surfaces an uncreatable directory
# ---------------------------------------------------------------------------


def test_save_plan_reports_an_uncreatable_directory(tmp_path, capsys):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    with pytest.raises(OSError):
        save_plan(empty_plan(), blocker / "plan.json")

    err = capsys.readouterr().err
    assert "Could not save plan" in err


# ---------------------------------------------------------------------------
# the available-name list is printed once
# ---------------------------------------------------------------------------


def test_unknown_lang_lists_available_names_once(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CommandError) as excinfo:
        cmd_scan(SimpleNamespace(path=".", state=None, lang="bogus"))

    assert excinfo.value.exit_code == 2
    message = excinfo.value.message
    assert "Unknown language: 'bogus'" in message
    assert message.count("bash") == 1


# ---------------------------------------------------------------------------
# --force-rescan does not claim the reconciliation is skipped
# ---------------------------------------------------------------------------


def test_force_rescan_message_does_not_claim_reconciliation_is_skipped(capsys):
    args = SimpleNamespace(
        profile=None,
        force_rescan=True,
        attest="I understand this is not the intended workflow",
    )

    scan_preflight_mod.scan_queue_preflight(args)

    out = capsys.readouterr().out
    assert "bypassing queue completion check" in out
    assert "will be skipped" not in out
    assert "still runs" in out
