"""Direct integration tests for scan workflow runtime + merge paths."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.review.importing.flags import (
    mark_manual_override_assessments_provisional,
)
from amussis.app.commands.scan.cmd import _print_expired_provisional_overrides
from amussis.app.commands.scan import workflow as scan_workflow_mod
from amussis.app.commands.scan.changed_since import ChangedSinceDiscoveryError
from amussis.app.commands.scan.workflow import (
    merge_scan_results,
    prepare_scan_runtime,
)
from amussis.app.commands.scan.workflow_reporting import (
    ScanRuntime,
    ScanStateContractError,
    _attested_excludes,
)
from amussis.base.discovery.file_paths import rel

from amussis.base.config import ConfigView, load_config
from amussis.base.exception_sets import CommandError, TargetOutsideProjectError
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._plan.policy.stale import current_unscored_ids
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine._scoring.policy.core import is_failure
from amussis.engine.plan_state import empty_plan, load_plan, save_plan
from amussis.languages._framework.frameworks.detection import (
    detect_ecosystem_frameworks,
)
from amussis.languages._framework.frameworks.specs.nextjs import _nextjs_info
from amussis.languages._framework.runtime_support.runtime import (
    LangRunOverrides,
    make_lang_run,
)
from amussis.languages.typescript import TypeScriptConfig


def test_prepare_scan_runtime_surfaces_changed_since_finder_failure(
    tmp_path, monkeypatch
):
    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = SimpleNamespace(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
        changed_since="HEAD",
    )
    monkeypatch.setattr(
        scan_workflow_mod,
        "resolve_changed_since_files",
        lambda *_args, **_kwargs: ("HEAD", frozenset({"foo.py"})),
    )
    monkeypatch.setattr(
        scan_workflow_mod,
        "resolve_lang",
        lambda _args: SimpleNamespace(name="python"),
    )

    def _boom(*_args, **_kwargs):
        raise ChangedSinceDiscoveryError(
            "File discovery failed while filtering python files for --changed-since: boom"
        )

    monkeypatch.setattr(
        scan_workflow_mod, "filter_supported_changed_files", _boom
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(CommandError, match="File discovery failed"):
            prepare_scan_runtime(args)


def test_prepare_scan_runtime_uses_real_runtime_and_resets_subjective(tmp_path):
    state = {
        "subjective_assessments": {
            "naming_quality": {
                "score": 97.0,
                "source": "manual_override",
                "provisional_override": True,
                "provisional_until_scan": 2,
            }
        }
    }
    config = {
        "zone_overrides": {"src/foo.py": "test"},
    }
    runtime = CommandRuntime(
        config=config,
        state=state,
        state_path=tmp_path / "state.json",
    )
    args = SimpleNamespace(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=True,
        skip_slow=False,
        profile=None,
    )

    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        scan_runtime = prepare_scan_runtime(args)

    assert scan_runtime.state_path == tmp_path / "state.json"
    assert scan_runtime.settings is runtime.settings
    assert scan_runtime.path == tmp_path
    assert scan_runtime.profile == "objective"
    assert scan_runtime.effective_include_slow is True
    assert scan_runtime.zone_overrides == {"src/foo.py": "test"}
    assert scan_runtime.reset_subjective_count >= 10
    naming = scan_runtime.state["subjective_assessments"]["naming_quality"]
    assert naming["score"] == 0.0
    assert naming["source"] == "scan_reset_subjective"
    assert naming["reset_by"] == "scan_reset_subjective"


def test_prepare_scan_runtime_applies_scan_timeout_env_deadline_once(
    tmp_path, monkeypatch
):
    import time

    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = SimpleNamespace(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )
    monkeypatch.setenv("AMUSSIS_SCAN_TIMEOUT_SECONDS", "42")
    ambient = RuntimeContext(project_root=tmp_path)
    child_args = SimpleNamespace(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
        _by_language_child=True,
    )
    with runtime_scope(ambient):
        prepare_scan_runtime(args)
        first_deadline = ambient.child_process_deadline
        assert first_deadline is not None
        assert 0 < first_deadline - time.monotonic() <= 42
        # By-language children share the sweep budget, never refresh it.
        prepare_scan_runtime(child_args)
        assert ambient.child_process_deadline == first_deadline
        # A fresh top-level scan resets from the env instead of
        # inheriting the previous scan's (possibly expired) deadline.
        prepare_scan_runtime(args)
        assert ambient.child_process_deadline is not None
        assert ambient.child_process_deadline != first_deadline
        assert 0 < ambient.child_process_deadline - time.monotonic() <= 42
        # Env removed: a fresh top-level scan clears the stale deadline.
        monkeypatch.delenv("AMUSSIS_SCAN_TIMEOUT_SECONDS")
        prepare_scan_runtime(args)
        assert ambient.child_process_deadline is None


def test_prepare_scan_runtime_rejects_invalid_scan_timeout_env(tmp_path, monkeypatch):
    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = SimpleNamespace(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )
    monkeypatch.setenv("AMUSSIS_SCAN_TIMEOUT_SECONDS", "forever")
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanStateContractError, match="AMUSSIS_SCAN_TIMEOUT_SECONDS"):
            prepare_scan_runtime(args)


def _consent_args(tmp_path, runtime, **overrides):
    fields = dict(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
        untrusted_project=True,
        allow_tool_execution=["reads_project_config"],
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def test_prepare_scan_runtime_establishes_untrusted_consent_once(tmp_path, monkeypatch):
    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    ambient = RuntimeContext(project_root=tmp_path)
    args = _consent_args(tmp_path, runtime)
    child_args = _consent_args(
        tmp_path, runtime,
        untrusted_project=False, allow_tool_execution=[],
        _by_language_child=True,
    )
    with runtime_scope(ambient):
        prepare_scan_runtime(args)
        assert ambient.untrusted_project is True
        assert ambient.allowed_tool_capabilities == frozenset({"reads_project_config"})
        # By-language children keep the top-level decision, never reset it.
        prepare_scan_runtime(child_args)
        assert ambient.untrusted_project is True
        assert ambient.allowed_tool_capabilities == frozenset({"reads_project_config"})
        # Operator env is a valid headless source on a fresh top-level scan.
        monkeypatch.setenv("AMUSSIS_UNTRUSTED_PROJECT", "1")
        monkeypatch.setenv("AMUSSIS_ALLOW_TOOL_EXECUTION", "network,cli")
        prepare_scan_runtime(
            _consent_args(tmp_path, runtime, untrusted_project=False,
                          allow_tool_execution=None)
        )
        assert ambient.untrusted_project is True
        assert ambient.allowed_tool_capabilities == frozenset({"network", "cli"})
        # Env gone and no flags: fresh top-level scan is established trusted.
        monkeypatch.delenv("AMUSSIS_UNTRUSTED_PROJECT")
        monkeypatch.delenv("AMUSSIS_ALLOW_TOOL_EXECUTION")
        prepare_scan_runtime(
            _consent_args(tmp_path, runtime, untrusted_project=False,
                          allow_tool_execution=None)
        )
        assert ambient.untrusted_project is False
        assert ambient.allowed_tool_capabilities == frozenset()


@pytest.mark.parametrize(
    "env,match",
    [
        ({"AMUSSIS_ALLOW_TOOL_EXECUTION": "bogus"}, "AMUSSIS_ALLOW_TOOL_EXECUTION"),
        ({"AMUSSIS_UNTRUSTED_PROJECT": "yes"}, "AMUSSIS_UNTRUSTED_PROJECT"),
    ],
)
def test_prepare_scan_runtime_rejects_invalid_consent_env(tmp_path, monkeypatch, env, match):
    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = _consent_args(tmp_path, runtime)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanStateContractError, match=match):
            prepare_scan_runtime(args)


def test_prepare_scan_runtime_rejects_unknown_cli_capability(tmp_path):
    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = _consent_args(tmp_path, runtime, allow_tool_execution=["bogus"])
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanStateContractError, match="bogus"):
            prepare_scan_runtime(args)


def test_repo_and_operator_config_files_cannot_grant_consent(tmp_path, monkeypatch):
    """Consent-shaped keys in project/operator config files are not sources."""
    project = tmp_path / "proj"
    (project / ".amussis").mkdir(parents=True)
    (project / "foo.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    granting = {
        "untrusted_project": True,
        "allow_tool_execution": ["cli", "network", "reads_project_config"],
        "AMUSSIS_UNTRUSTED_PROJECT": "1",
        "AMUSSIS_ALLOW_TOOL_EXECUTION": "cli",
    }
    (project / ".amussis" / "config.json").write_text(
        json.dumps(granting), encoding="utf-8"
    )
    operator_config = tmp_path / "operator" / "config.json"
    operator_config.parent.mkdir(parents=True)
    operator_config.write_text(json.dumps(granting), encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_config))
    monkeypatch.delenv("AMUSSIS_UNTRUSTED_PROJECT", raising=False)
    monkeypatch.delenv("AMUSSIS_ALLOW_TOOL_EXECUTION", raising=False)

    ambient = RuntimeContext(project_root=project)
    with runtime_scope(ambient):
        config = load_config(project / ".amussis" / "config.json")
        runtime = CommandRuntime(
            config=config, state={}, state_path=project / "state.json"
        )
        prepare_scan_runtime(
            _consent_args(project, runtime, untrusted_project=False,
                          allow_tool_execution=None)
        )
        assert ambient.untrusted_project is False
        assert ambient.allowed_tool_capabilities == frozenset()
        # Even with the operator's own --untrusted-project flag, the config
        # files grant nothing: allowed stays empty until CLI/env grants.
        prepare_scan_runtime(
            _consent_args(project, runtime, untrusted_project=True,
                          allow_tool_execution=None)
        )
        assert ambient.untrusted_project is True
        assert ambient.allowed_tool_capabilities == frozenset()


def test_flagless_namespace_never_revokes_established_consent(tmp_path):
    """A synthetic/internal namespace lacking the consent attributes must
    not reset an established untrusted decision mid-scan."""
    (tmp_path / "foo.py").write_text("def f():\n    return 1\n")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    ambient = RuntimeContext(project_root=tmp_path)
    with runtime_scope(ambient):
        prepare_scan_runtime(_consent_args(tmp_path, runtime))
        assert ambient.untrusted_project is True
        flagless = _consent_args(tmp_path, runtime)
        del flagless.untrusted_project
        del flagless.allow_tool_execution
        prepare_scan_runtime(flagless)
        assert ambient.untrusted_project is True
        assert ambient.allowed_tool_capabilities == frozenset({"reads_project_config"})


def test_prepare_scan_runtime_honors_numeric_string_large_files_threshold(
    tmp_path, monkeypatch
):
    """A saved operator JSON string ``"1200"`` must reach the detector threshold.

    ``large_files_threshold`` is operator-scoped, so the saved JSON here is
    the operator config, overlaid verbatim by ``load_config``. The language
    runtime used to accept the string via ``int()``; the typed config view
    must not silently degrade it to the schema default (0 = language
    default, 500 for Python) -- the scan must actually use 1200.
    """
    project = tmp_path / "proj"
    (project / ".amussis").mkdir(parents=True)
    (project / ".amussis" / "config.json").write_text("{}", encoding="utf-8")
    (project / "foo.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    operator_config = tmp_path / "operator" / "config.json"
    operator_config.parent.mkdir(parents=True)
    operator_config.write_text(
        json.dumps({"large_files_threshold": "1200"}), encoding="utf-8"
    )
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_config))

    with runtime_scope(RuntimeContext(project_root=project)):
        config = load_config(project / ".amussis" / "config.json")
        runtime = CommandRuntime(
            config=config, state={}, state_path=project / "state.json"
        )
        args = SimpleNamespace(
            path=str(project),
            runtime=runtime,
            lang=None,
            reset_subjective=False,
            skip_slow=False,
            profile=None,
        )
        scan_runtime = prepare_scan_runtime(args)

    assert scan_runtime.settings.large_files_threshold == 1200
    assert scan_runtime.lang is not None
    assert scan_runtime.lang.large_threshold == 1200


def test_prepare_scan_runtime_rejects_file_scan_path(tmp_path):
    scan_target = tmp_path / "src.rs"
    scan_target.write_text("fn main() {}\n", encoding="utf-8")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = SimpleNamespace(
        path=str(scan_target),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )

    try:
        prepare_scan_runtime(args)
    except ScanStateContractError as exc:
        assert "scan --path must point to an existing directory" in str(exc)
        assert str(scan_target) in str(exc)
    else:  # pragma: no cover - assertion branch
        raise AssertionError("expected file scan path to be rejected")


def test_prepare_scan_runtime_refuses_when_no_language_detects(tmp_path):
    """An empty directory must be refused, not scanned as some other language.

    The engine used to fall back to ``available_langs()[0]``, so this directory
    was scanned as ``bash``, found no files, and reported 0.0/100 from 20
    subjective placeholders.  Neither the false 100.0 nor the false 0.0 is a
    fact about the project: nothing in it was read.
    """
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = SimpleNamespace(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )

    try:
        with runtime_scope(RuntimeContext(project_root=tmp_path)):
            prepare_scan_runtime(args)
    except ScanStateContractError as exc:
        message = str(exc)
        assert "Could not detect a language" in message
        assert "Pass --lang" in message
        assert "before the subcommand" not in message
        assert "Available:" in message
    else:  # pragma: no cover - assertion branch
        raise AssertionError("expected an undetectable directory to be refused")

def _scan_args(path: Path, *, state: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        path=str(path),
        runtime=None,
        lang=None,
        state=state,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )


def test_scan_refuses_a_target_outside_the_project_root(tmp_path):
    """Scanning another tree must not be able to overwrite this one's state.

    ``--path`` changes what is scanned; ``state_path`` resolves
    ``get_project_root() / ".amussis"`` from the environment/CWD.  Left
    unguarded, scanning a clean sibling wrote *that* tree's 100.0 into the
    caller's state, replacing its real scores with a number computed from code
    it never measured.
    """
    project = tmp_path / "mine"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()

    args = _scan_args(other)
    with runtime_scope(RuntimeContext(project_root=project)):
        with pytest.raises(TargetOutsideProjectError) as excinfo:
            prepare_scan_runtime(args)

    message = str(excinfo.value)
    assert str(other.resolve()) in message
    assert str(project.resolve()) in message
    assert "cd " in message
    assert "AMUSSIS_ROOT=" in message
    assert "--state" in message


def test_scan_allows_a_subdirectory_of_the_project_root(tmp_path):
    """A subdirectory's findings belong to the enclosing project."""
    project = tmp_path / "mine"
    sub = project / "src"
    sub.mkdir(parents=True)
    (sub / "m.py").write_text("def f():\n    return 1\n")

    args = _scan_args(sub)
    args.runtime = CommandRuntime(
        config={}, state=state_mod.empty_state(), state_path=tmp_path / "state.json"
    )
    with runtime_scope(RuntimeContext(project_root=project)):
        runtime = prepare_scan_runtime(args)
    assert runtime.state_path == tmp_path / "state.json"


def test_scan_allows_an_outside_target_when_state_is_named(tmp_path):
    """An explicit --state is the caller taking responsibility for the file."""
    project = tmp_path / "mine"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    (other / "m.py").write_text("def f():\n    return 1\n")

    explicit = tmp_path / "explicit-state.json"
    args = _scan_args(other, state=str(explicit))
    args.runtime = CommandRuntime(
        config={}, state=state_mod.empty_state(), state_path=explicit
    )
    with runtime_scope(RuntimeContext(project_root=project)):
        runtime = prepare_scan_runtime(args)
    assert runtime.state_path == explicit


def test_outside_refusal_compares_resolved_paths(tmp_path):
    """``./sub/..`` is the root; ``../other`` is outside, however it is spelled."""
    project = tmp_path / "mine"
    (project / "sub").mkdir(parents=True)
    (project / "m.py").write_text("def f():\n    return 1\n")
    other = tmp_path / "other"
    other.mkdir()

    args = _scan_args(project / "sub" / "..")
    args.runtime = CommandRuntime(
        config={}, state=state_mod.empty_state(), state_path=tmp_path / "state.json"
    )
    with runtime_scope(RuntimeContext(project_root=project)):
        prepare_scan_runtime(args)

    with runtime_scope(RuntimeContext(project_root=project)):
        with pytest.raises(TargetOutsideProjectError):
            prepare_scan_runtime(_scan_args(project / ".." / "other"))


def _seed_scan_entry(state, tmp_path, *, scan_count: int) -> None:
    """Record prior scans in the v5 per-language scan-metadata entry."""
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": rel(str(tmp_path)),
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_count": scan_count,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }


def test_merge_scan_results_persists_state_and_reconciles_plan(tmp_path):
    state_path = tmp_path / "state.json"
    plan_path = tmp_path / "plan.json"
    stale_id = "structural::src/legacy.py::legacy_large_file"

    plan = empty_plan()
    plan["queue_order"] = [stale_id]
    save_plan(plan, plan_path)

    state = state_mod.empty_state()
    _seed_scan_entry(state, tmp_path, scan_count=1)
    state["strict_score"] = 82.5
    state["overall_score"] = 84.0
    state["objective_score"] = 86.0
    state["verified_strict_score"] = 82.5

    runtime = ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_path,
        state=state,
        path=tmp_path,
        config={
            "ignore": [],
            "needs_rescan": False,
            "holistic_max_age_days": 30,
        },
        settings=ConfigView.from_mapping(
            {
                "ignore": [],
                "needs_rescan": False,
                "holistic_max_age_days": 30,
            }
        ),
        lang=None,
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )

    issues = [
        state_mod.make_issue(
            "structural",
            "src/new_module.py",
            "new_large_file",
            tier=2,
            confidence="high",
            summary="Large module should be split",
            detail={"loc": 260},
        )
    ]

    merge = merge_scan_results(
        runtime,
        issues,
        potentials={"structural": 1},
        codebase_metrics={"total_files": 1},
    )

    assert merge.prev_strict == 82.5
    assert merge.diff.get("new", 0) >= 1

    persisted = state_mod.load_state(state_path)
    assert scan_path_of(persisted) == rel(str(tmp_path))
    assert issues[0]["id"] in persisted["issues"]

    plan_after = load_plan(plan_path)
    assert stale_id not in plan_after.get("queue_order", [])
    assert stale_id in plan_after.get("superseded", {})
    # supersession drains the queue (the stale id was the only entry):
    # the post-structural verdict crosses the boundary in the same scan,
    # so plan-start seeding fires here from the reconciled state scores
    plan_start = plan_after.get("plan_start_scores") or {}
    assert isinstance(plan_start.get("strict"), float)


def test_framework_runtime_cache_stays_out_of_persisted_review_cache(tmp_path: Path):
    state_path = tmp_path / "state.json"
    (tmp_path / "package.json").write_text(
        '{"dependencies":{"next":"15.0.0"},"scripts":{"build":"next build"}}\n'
    )
    (tmp_path / "next.config.ts").write_text("export default {};\n")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.tsx").write_text("export default function Page() { return null; }\n")

    state = state_mod.empty_state()
    review_cache: dict[str, object] = {}
    state["review_cache"] = review_cache
    lang = make_lang_run(
        TypeScriptConfig(),
        overrides=LangRunOverrides(review_cache=review_cache),
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        detection = detect_ecosystem_frameworks(tmp_path, lang, "node")
        info = _nextjs_info(tmp_path, lang)
        state_mod.save_state(state, state_path)

    assert "nextjs" in detection.present
    assert info.package_root == tmp_path
    assert state["review_cache"] == {}
    assert any(key.startswith("frameworks.ecosystem.present:node:") for key in lang.runtime_cache)
    assert any(key.startswith("framework.nextjs.info:") for key in lang.runtime_cache)

    persisted = state_mod.load_state(state_path)
    assert persisted.get("review_cache", {}) == {}

def test_merge_scan_results_expires_provisional_manual_overrides(tmp_path):
    """A manual override promised to reset "on the next scan" must reset there.

    ``review import`` stamps ``provisional_until_scan`` and warns that the
    score will reset on the next scan. Nothing read the field, so an untrusted
    manual score survived every later scan and kept feeding the scorecard.
    """
    state_path = tmp_path / "state.json"
    state = state_mod.empty_state()
    _seed_scan_entry(state, tmp_path, scan_count=4)
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 97.0,
            "source": "manual_override",
            "assessed_at": "2026-01-01T00:00:00+00:00",
            "provisional_override": True,
            "provisional_until_scan": 5,
        },
        "high_level_elegance": {
            "score": 88.0,
            "source": "manual_override",
            "assessed_at": "2026-01-01T00:00:00+00:00",
            "provisional_override": True,
            "provisional_until_scan": 9,
        },
    }

    runtime = ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_path,
        state=state,
        path=tmp_path,
        config={
            "ignore": [],
            "needs_rescan": False,
            "holistic_max_age_days": 30,
        },
        settings=ConfigView.from_mapping(
            {
                "ignore": [],
                "needs_rescan": False,
                "holistic_max_age_days": 30,
            }
        ),
        lang=None,
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )

    merge_scan_results(runtime, [], potentials={}, codebase_metrics=None)

    assessments = state_mod.load_state(state_path)["subjective_assessments"]

    expired = assessments["naming_quality"]
    assert expired["placeholder"] is True
    assert expired["score"] == 0.0
    assert expired["source"] == "scan_reset_subjective"
    assert expired["reset_by"] == "scan_reset_subjective"
    assert "provisional_override" not in expired
    assert "provisional_until_scan" not in expired

    pending = assessments["high_level_elegance"]
    assert pending["score"] == 88.0
    assert pending["source"] == "manual_override"
    assert pending["provisional_until_scan"] == 9
    assert pending["provisional_override"] is True


def _expiry_runtime(state_path: Path, tmp_path: Path, state: dict) -> ScanRuntime:
    return ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_path,
        state=state,
        path=tmp_path,
        config={
            "ignore": [],
            "needs_rescan": False,
            "holistic_max_age_days": 30,
        },
        settings=ConfigView.from_mapping(
            {
                "ignore": [],
                "needs_rescan": False,
                "holistic_max_age_days": 30,
            }
        ),
        lang=None,
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )


def test_expired_override_stops_counting_when_the_scan_measures_nothing(tmp_path):
    """Expiry must retract the published measurement, not only the payload.

    ``_expire_provisional_overrides`` rewrote the assessment to a placeholder,
    but the previous scan's ``dimension_scores`` entry still reported 97.0.
    When this scan reports no detector denominator the scoring layer abstains
    and keeps the prior breakdown, so the retracted override kept feeding the
    headline *and* masked the reset: ``current_unscored_ids`` takes a real score
    from either source, so the dimension never returned to the review queue.
    """
    state_path = tmp_path / "state.json"
    state = state_mod.empty_state()
    _seed_scan_entry(state, tmp_path, scan_count=4)
    state["scan_history"] = [
        {"lang": "python", "new": 0, "auto_resolved": 0, "reopened": 0}
    ]
    state["lang_capabilities"] = {
        "python": {"fixers": [], "typecheck_cmd": None}
    }
    state["potentials"] = {"python": {}}

    judgment = {
        "strengths": ["parser and renderer name things the same way"],
        "dimension_character": "naming is deliberate and consistent",
        "score_rationale": "attested emergency override while the review was blocked",
    }
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 97.0,
            "source": "holistic",
            "assessed_at": "2026-01-01T00:00:00+00:00",
            "judgment": judgment,
        },
        "design_coherence": {
            "score": 70.0,
            "source": "holistic",
            "assessed_at": "2026-01-01T00:00:00+00:00",
        },
    }
    marked = mark_manual_override_assessments_provisional(
        state, assessment_keys={"naming_quality"}
    )
    assert marked == 1
    # Stamp is scan_count + 2, so the follow-up scan (index 5)
    # survives and expiry executes at the second scan after import.
    assert state["subjective_assessments"]["naming_quality"]["provisional_until_scan"] == 6

    state["dimension_scores"] = {
        "Naming quality": {
            "score": 97.0,
            "strict_score": 97.0,
            "verified_strict_score": 97.0,
            "checks": 1,
            "failing": 0,
            "issues": 0,
            "detectors": {
                "subjective_assessment": {
                    "score": 97.0,
                    "dimension_key": "naming_quality",
                    "placeholder": False,
                }
            },
        },
        "Design coherence": {
            "score": 70.0,
            "strict_score": 70.0,
            "verified_strict_score": 70.0,
            "checks": 1,
            "failing": 0,
            "issues": 0,
            "detectors": {
                "subjective_assessment": {
                    "score": 70.0,
                    "dimension_key": "design_coherence",
                    "placeholder": False,
                }
            },
        },
    }
    state["overall_score"] = 83.5
    state["strict_score"] = 83.5
    state["verified_strict_score"] = 83.5
    # Drive expiry at the second scan after import (scan_count 5 -> index
    # 6 reaches the stamp); the follow-up scan at index 5 would survive.
    state["scan_metadata"]["python"]["scan_count"] = 5

    runtime = _expiry_runtime(state_path, tmp_path, state)
    merge_scan_results(
        runtime,
        [],
        potentials={},
        codebase_metrics=None,
    )
    assert runtime.expired_provisional_keys == ["naming_quality"]

    loaded = state_mod.load_state(state_path)
    assessments = loaded["subjective_assessments"]

    expired = assessments["naming_quality"]
    assert expired["placeholder"] is True
    assert expired["score"] == 0.0
    assert expired["reset_by"] == "scan_reset_subjective"
    assert expired["judgment"] == judgment
    assert "subjective::naming_quality" in current_unscored_ids(loaded)

    assert "Naming quality" not in loaded["dimension_scores"]
    assert loaded["overall_score"] == 70.0

    measured = assessments["design_coherence"]
    assert measured["score"] == 70.0
    assert "placeholder" not in measured
    assert "reset_by" not in measured
    assert loaded["dimension_scores"]["Design coherence"]["score"] == 70.0


def test_expired_override_drops_out_of_a_scored_scan_too(tmp_path):
    """The scored path keeps the two assessments distinct as well."""
    state_path = tmp_path / "state.json"
    state = state_mod.empty_state()
    _seed_scan_entry(state, tmp_path, scan_count=4)
    state["scan_history"] = [
        {"lang": "python", "new": 0, "auto_resolved": 0, "reopened": 0}
    ]
    state["lang_capabilities"] = {
        "python": {"fixers": [], "typecheck_cmd": None}
    }
    state["potentials"] = {"python": {"unused": 20}}
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 97.0,
            "source": "manual_override",
            "assessed_at": "2026-01-01T00:00:00+00:00",
            "provisional_override": True,
            "provisional_until_scan": 5,
        },
        "design_coherence": {
            "score": 70.0,
            "source": "holistic",
            "assessed_at": "2026-01-01T00:00:00+00:00",
        },
    }

    merge_scan_results(
        _expiry_runtime(state_path, tmp_path, state),
        [],
        potentials={},
        codebase_metrics=None,
    )

    loaded = state_mod.load_state(state_path)
    dims = loaded["dimension_scores"]

    assert dims["Naming quality"]["score"] == 0.0
    assert (
        dims["Naming quality"]["detectors"]["subjective_assessment"]["placeholder"]
        is True
    )
    assert dims["Design coherence"]["score"] == 70.0
    unscored = current_unscored_ids(loaded)
    assert "subjective::naming_quality" in unscored
    assert "subjective::design_coherence" not in unscored


def _subjective_row(
    dimension_key: str,
    score: float,
    *,
    placeholder: bool = False,
    weight: float | None = None,
) -> dict:
    meta = {
        "score": score,
        "dimension_key": dimension_key,
        "placeholder": placeholder,
    }
    if weight is not None:
        meta["configured_weight"] = weight
    return {
        "score": score,
        "strict_score": score,
        "verified_strict_score": score,
        "checks": 1,
        "failing": 0,
        "issues": 0,
        "detectors": {"subjective_assessment": meta},
    }


def _expiring_state(
    tmp_path: Path,
    *,
    dimension_scores: dict,
    assessments: dict,
) -> tuple[Path, dict]:
    """A scanned state whose next scan reports no detector denominator."""
    state_path = tmp_path / "state.json"
    state = state_mod.empty_state()
    _seed_scan_entry(state, tmp_path, scan_count=4)
    state["scan_history"] = [
        {"lang": "python", "new": 0, "auto_resolved": 0, "reopened": 0}
    ]
    state["lang_capabilities"] = {
        "python": {"fixers": [], "typecheck_cmd": None}
    }
    state["potentials"] = {"python": {}}
    state["subjective_assessments"] = dict(assessments)
    state["dimension_scores"] = dict(dimension_scores)
    state["overall_score"] = 83.5
    state["strict_score"] = 83.5
    state["verified_strict_score"] = 83.5
    return state_path, state


def _expired_override_payload(score: float = 97.0) -> dict:
    state = state_mod.empty_state()
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": score,
            "source": "holistic",
            "assessed_at": "2026-01-01T00:00:00+00:00",
        }
    }
    assert (
        mark_manual_override_assessments_provisional(
            state, assessment_keys={"naming_quality"}
        )
        == 1
    )
    return state["subjective_assessments"]["naming_quality"]


def test_expired_override_published_alone_does_not_keep_its_headline(tmp_path):
    """The retracted dimension must not survive as the only published row.

    Dropping it cannot be followed by an aggregate: over an empty or
    placeholder-only breakdown that claims 100, the fabricated clean this
    abstain branch exists to avoid. The headline stays a carried value and the
    dimension is reported unscored instead.
    """
    state_path, state = _expiring_state(
        tmp_path,
        dimension_scores={"Naming quality": _subjective_row("naming_quality", 97.0)},
        assessments={"naming_quality": _expired_override_payload()},
    )

    merge_scan_results(
        _expiry_runtime(state_path, tmp_path, state),
        [],
        potentials={},
        codebase_metrics=None,
    )

    loaded = state_mod.load_state(state_path)
    assert loaded["dimension_scores"] == {}
    assert "subjective::naming_quality" in current_unscored_ids(loaded)
    assert loaded["overall_score"] != 100.0
    assert loaded["overall_score"] == 83.5


def test_expired_override_leaves_the_never_reviewed_dimensions_queued(tmp_path):
    """A row with no assessment payload is unmeasured evidence, not a retraction.

    Every scan writes one placeholder row per scorecard dimension it has no
    assessment for, and the review queue reads those rows to know what still
    needs review. They must survive the expiry, and re-aggregating over them
    would publish a fabricated 100.
    """
    placeholders = {
        f"Unreviewed dimension {index}": _subjective_row(
            f"unreviewed_{index}", 0.0, placeholder=True, weight=0.0
        )
        for index in range(5)
    }
    state_path, state = _expiring_state(
        tmp_path,
        dimension_scores={
            "Naming quality": _subjective_row("naming_quality", 97.0),
            **placeholders,
        },
        assessments={"naming_quality": _expired_override_payload()},
    )

    merge_scan_results(
        _expiry_runtime(state_path, tmp_path, state),
        [],
        potentials={},
        codebase_metrics=None,
    )

    loaded = state_mod.load_state(state_path)
    assert "Naming quality" not in loaded["dimension_scores"]
    assert set(loaded["dimension_scores"]) == set(placeholders)
    assert loaded["overall_score"] == 83.5
    assert "subjective::unreviewed_0" in current_unscored_ids(loaded)


def test_a_measured_dimension_is_not_deleted_by_the_objective_carry(tmp_path):
    """A scan that measures nothing still reports the measurement it still holds.

    ``_carry_prior_mechanical_dimensions`` publishes carried mechanical rows and
    replaces the breakdown, so a genuinely measured subjective dimension used to
    vanish from both the breakdown and the headline whenever any detector had a
    prior row. Losing a real measurement is the same false signal as publishing
    a retracted one.
    """
    mechanical = {
        "score": 80.0,
        "strict_score": 80.0,
        "verified_strict_score": 80.0,
        "checks": 10,
        "failing": 2,
        "issues": 2,
        "detectors": {
            "unused": {"potential": 10, "pass_rate": 0.8, "failing": 2}
        },
    }
    state_path, state = _expiring_state(
        tmp_path,
        dimension_scores={
            "Naming quality": _subjective_row("naming_quality", 97.0),
            "Code quality": mechanical,
            "Design coherence": _subjective_row(
                "design_coherence", 70.0, weight=10.0
            ),
        },
        assessments={
            "naming_quality": _expired_override_payload(),
            "design_coherence": {
                "score": 70.0,
                "source": "holistic",
                "assessed_at": "2026-01-01T00:00:00+00:00",
            },
        },
    )

    merge_scan_results(
        _expiry_runtime(state_path, tmp_path, state),
        [],
        potentials={},
        codebase_metrics=None,
    )

    loaded = state_mod.load_state(state_path)
    dimensions = loaded["dimension_scores"]
    assert set(dimensions) == {"Code quality", "Design coherence"}
    assert dimensions["Code quality"]["status"] == "carried_forward"
    assert dimensions["Design coherence"]["score"] == 70.0
    assert 70.0 <= loaded["overall_score"] < 80.0


def test_expired_override_report_names_the_dimensions(tmp_path, capsys):
    """The import promised a reset; the scan must say it happened.

    A silent fallback to a placeholder looks exactly like a regression in the
    diff summary, and telling them apart meant digging through the import
    output.  The expiry ran inside the merge and its result was discarded, so
    nothing printed.
    """
    state_path = tmp_path / "state.json"
    _, state = _expiring_state(
        tmp_path,
        dimension_scores={},
        assessments={"naming_quality": _expired_override_payload()},
    )
    runtime = _expiry_runtime(state_path, tmp_path, state)
    merge_scan_results(runtime, [], potentials={}, codebase_metrics=None)
    assert runtime.expired_provisional_keys == ["naming_quality"]
    capsys.readouterr()

    _print_expired_provisional_overrides(runtime)
    out = capsys.readouterr().out
    assert "Provisional override expired" in out
    assert "Naming quality" in out
    assert "naming_quality" not in out

    runtime.expired_provisional_keys = []
    _print_expired_provisional_overrides(runtime)
    assert capsys.readouterr().out == ""


def _stranded_billing_state(tmp_path: Path) -> tuple[Path, dict, str]:
    """A persisted state whose only work item sits on a real billing file."""
    ledger = tmp_path / "billing" / "ledger.py"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("VALUE = 1\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    state = state_mod.empty_state()
    issue = state_mod.make_issue(
        "smells",
        "billing/ledger.py",
        "long_method",
        tier=3,
        confidence="medium",
        summary="Billing ledger carries the debt",
        detail={"lines": 40},
    )
    state["work_items"][issue["id"]] = issue
    state_mod.save_state(state, state_path)
    return state_path, state, issue["id"]


def test_operator_config_exclude_stamps_the_verified_excluded_kind(tmp_path):
    state_path, state, issue_id = _stranded_billing_state(tmp_path)
    runtime = _expiry_runtime(state_path, tmp_path, state)
    runtime.config["exclude"] = ["billing/*"]
    runtime.settings = ConfigView.from_mapping(runtime.config)

    with runtime_scope(
        RuntimeContext(project_root=tmp_path, exclusions=("billing/*",))
    ):
        merge_scan_results(runtime, [], potentials={"smells": 1}, codebase_metrics=None)

    rec = state_mod.load_state(state_path)["work_items"][issue_id]
    assert rec["status"] == "auto_resolved"
    assert rec["resolution_kind"] == "excluded"
    assert not is_failure(rec, "strict")


def test_scan_time_exclude_strands_the_record_as_scan_excluded(tmp_path):
    state_path, state, issue_id = _stranded_billing_state(tmp_path)
    runtime = _expiry_runtime(state_path, tmp_path, state)

    with runtime_scope(
        RuntimeContext(project_root=tmp_path, exclusions=("billing/*",))
    ):
        merge_scan_results(runtime, [], potentials={"smells": 1}, codebase_metrics=None)

    rec = state_mod.load_state(state_path)["work_items"][issue_id]
    assert rec["status"] == "auto_resolved"
    assert rec["resolution_kind"] == "scan_excluded"
    assert is_failure(rec, "strict") is True


def test_operator_attestation_later_promotes_the_stranded_record(tmp_path):
    """The docs promise: stranded records stop failing strict once attested.

    A record stranded by a scan-time ``--exclude`` stays ``scan_excluded``
    (strict still charges it) until the operator records the same pattern
    with ``amussis exclude``; the merge that sees the attested pattern
    promotes the kind to the verified ``excluded`` without reopening the
    record or counting it as newly resolved.
    """
    state_path, state, issue_id = _stranded_billing_state(tmp_path)
    runtime = _expiry_runtime(state_path, tmp_path, state)

    with runtime_scope(
        RuntimeContext(project_root=tmp_path, exclusions=("billing/*",))
    ):
        merge_scan_results(runtime, [], potentials={"smells": 1}, codebase_metrics=None)

    stranded = state_mod.load_state(state_path)["work_items"][issue_id]
    assert stranded["resolution_kind"] == "scan_excluded"
    assert is_failure(stranded, "strict") is True
    stranded_resolved_at = stranded["resolved_at"]
    assert stranded["status"] == "auto_resolved"

    runtime.config["exclude"] = ["billing/*"]
    runtime.settings = ConfigView.from_mapping(runtime.config)
    with runtime_scope(
        RuntimeContext(project_root=tmp_path, exclusions=("billing/*",))
    ):
        merge_scan_results(runtime, [], potentials={"smells": 1}, codebase_metrics=None)

    rec = state_mod.load_state(state_path)["work_items"][issue_id]
    assert rec["status"] == "auto_resolved"
    assert rec["resolution_kind"] == "excluded"
    assert rec["resolved_at"] == stranded_resolved_at
    assert rec["note"] == "Auto-resolved: file excluded from scan scope"
    assert is_failure(rec, "strict") is False


def test_legacy_scalar_config_exclude_grants_no_exemption(tmp_path):
    state_path, state, issue_id = _stranded_billing_state(tmp_path)
    runtime = _expiry_runtime(state_path, tmp_path, state)
    runtime.config["exclude"] = "billing/*"
    runtime.settings = ConfigView.from_mapping(runtime.config)

    with runtime_scope(
        RuntimeContext(project_root=tmp_path, exclusions=("billing/*",))
    ):
        merge_scan_results(runtime, [], potentials={"smells": 1}, codebase_metrics=None)

    rec = state_mod.load_state(state_path)["work_items"][issue_id]
    assert rec["resolution_kind"] == "scan_excluded"
    assert is_failure(rec, "strict") is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ()),
        ("billing/*", ()),
        (["billing/*", "", None, 7], ("billing/*",)),
        (("vendor/*",), ("vendor/*",)),
        ({"pattern": "billing/*"}, ()),
    ],
)
def test_attested_excludes_normalizes_legacy_config(raw, expected):
    config = ConfigView.from_mapping({} if raw is None else {"exclude": raw})
    assert _attested_excludes(config) == expected


def _write_python_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    (project / "src" / "app.py").write_text(
        '"""Fixture module."""\n'
        "import math\n"
        "\n"
        "\n"
        "def compute(value):\n"
        "    return eval(str(value))\n",
        encoding="utf-8",
    )
    return project


def _run_cli_scan(project: Path, monkeypatch, *extra: str) -> dict:
    from amussis import cli

    monkeypatch.chdir(project)
    monkeypatch.setattr(
        "sys.argv",
        [
            "amussis",
            "scan",
            "--lang",
            "python",
            "--path",
            ".",
            "--state",
            ".amussis/state.json",
            "--skip-slow",
            "--no-badge",
            *extra,
        ],
    )
    with runtime_scope(RuntimeContext(project_root=project)):
        cli.main()
    return json.loads((project / ".amussis" / "state.json").read_text(encoding="utf-8"))


def test_fresh_default_cli_scan_is_objective_and_serves_mechanical_work(
    tmp_path, monkeypatch
):
    from amussis.engine._work_queue.snapshot import build_queue_snapshot
    from amussis.engine.contracts.state_reads import scan_profile_of

    project = _write_python_project(tmp_path)
    raw_state = _run_cli_scan(project, monkeypatch)

    assert scan_profile_of(raw_state, "python") == "objective"
    potentials = raw_state["potentials"]["python"]
    assert "smells" in potentials
    assert "subjective_review" not in potentials

    with runtime_scope(RuntimeContext(project_root=project)):
        state = state_mod.load_state(project / ".amussis" / "state.json")
        plan = load_plan(project / ".amussis" / "plan.json")
    assert scan_profile_of(state, "python") == "objective"
    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase != "review_initial"
    assert snapshot.subjective_initial_count == 0
    assert any(
        str(item.get("id", "")).startswith("smells::")
        for item in snapshot.execution_items
    )
    presented = [
        *snapshot.execution_items,
        *snapshot.all_initial_review_items,
        *snapshot.all_postflight_assessment_items,
    ]
    assert all(item["detector"] != "subjective_review" for item in presented)


def test_first_scan_prints_no_delta_against_a_fabricated_zero(
    tmp_path, monkeypatch, capsys
):
    """Kills: the first scan showing (+100.0) against the seeded 0 baseline."""
    project = _write_python_project(tmp_path)
    _run_cli_scan(project, monkeypatch)

    out = capsys.readouterr().out
    score_line = next(line for line in out.splitlines() if "Scores:" in line)
    assert "(+" not in score_line, score_line


def test_fresh_cli_scan_with_full_profile_keeps_review_synthesis(
    tmp_path, monkeypatch
):
    from amussis.engine._work_queue.synthetic import build_subjective_items
    from amussis.engine.contracts.state_reads import scan_profile_of

    project = _write_python_project(tmp_path)
    raw_state = _run_cli_scan(project, monkeypatch, "--profile", "full")

    assert scan_profile_of(raw_state, "python") == "full"
    assert "subjective_review" in raw_state["potentials"]["python"]
    items = build_subjective_items(raw_state, raw_state.get("work_items") or {})
    assert items
    assert all(item["detector"] == "subjective_review" for item in items)

def test_prepare_scan_runtime_resets_the_import_resolver_caches(tmp_path) -> None:
    """A scan boundary re-reads go.mod and JVM roots: both caches are process-wide.

    ``read_go_module_path`` and ``discover_jvm_source_roots`` are lru_caches,
    so a long-lived process that scans a changed tree would keep answering
    with the previous scan's module path and source roots unless the boundary
    clears them.
    """
    from amussis.languages._framework.treesitter.imports import resolver_cache

    go_mod = tmp_path / "module" / "go.mod"
    go_mod.parent.mkdir()
    go_mod.write_text("module example.com/one\n", encoding="utf-8")
    java_root = tmp_path / "module" / "src" / "main" / "java"
    java_root.mkdir(parents=True)

    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/one"
    assert set(resolver_cache.discover_jvm_source_roots(str(tmp_path))) == {
        str(java_root)
    }

    go_mod.write_text("module example.com/two\n", encoding="utf-8")
    kotlin_root = tmp_path / "feature" / "src" / "main" / "kotlin"
    kotlin_root.mkdir(parents=True)
    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/one"
    assert set(resolver_cache.discover_jvm_source_roots(str(tmp_path))) == {
        str(java_root)
    }

    (tmp_path / "foo.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    runtime = CommandRuntime(config={}, state={}, state_path=tmp_path / "state.json")
    args = SimpleNamespace(
        path=str(tmp_path),
        runtime=runtime,
        lang=None,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        prepare_scan_runtime(args)

    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/two"
    assert set(resolver_cache.discover_jvm_source_roots(str(tmp_path))) == {
        str(java_root),
        str(kotlin_root),
    }


def test_reset_script_import_caches_clears_global_resolver_cache(tmp_path) -> None:
    """The script-cache reset seam owns the global Go/JVM resolver caches too."""
    from amussis.languages._framework.treesitter.imports import (
        resolver_cache,
        resolvers_scripts,
    )

    go_mod = tmp_path / "module" / "go.mod"
    go_mod.parent.mkdir()
    go_mod.write_text("module example.com/one\n", encoding="utf-8")
    java_root = tmp_path / "module" / "src" / "main" / "java"
    java_root.mkdir(parents=True)
    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/one"
    assert set(resolver_cache.discover_jvm_source_roots(str(tmp_path))) == {
        str(java_root)
    }

    go_mod.write_text("module example.com/two\n", encoding="utf-8")
    kotlin_root = tmp_path / "feature" / "src" / "main" / "kotlin"
    kotlin_root.mkdir(parents=True)
    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/one"

    resolvers_scripts.reset_script_import_caches(str(tmp_path))
    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/two"
    assert set(resolver_cache.discover_jvm_source_roots(str(tmp_path))) == {
        str(java_root),
        str(kotlin_root),
    }

    go_mod.write_text("module example.com/three\n", encoding="utf-8")
    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/two"

    resolvers_scripts.reset_script_import_caches()
    assert resolver_cache.read_go_module_path(str(go_mod)) == "example.com/three"
