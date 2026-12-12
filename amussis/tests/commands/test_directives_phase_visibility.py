"""Every phase ``directives set`` accepts must be rendered by ``directives show``.

Regression coverage for W65-U6: ``set`` used to accept phases that ``show``
never rendered, so the "N directive(s) configured." count could exceed the
displayed entries. The accepted set, the rendered set and the count now all
derive from one table in ``amussis.app.commands.directives``.
"""

from __future__ import annotations

import argparse
import re

import pytest

from amussis.app.commands import directives as mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.base.exception_sets import EXIT_USAGE, CommandError

PHASES = sorted(mod._PHASE_NAMES)

def _args(action: str, config: dict, **kwargs) -> argparse.Namespace:
    return argparse.Namespace(
        directives_action=action,
        runtime=CommandRuntime(config=config, state={}, state_path=None),
        **kwargs,
    )

@pytest.fixture()
def _no_save(monkeypatch):
    """Keep ``set``/``unset`` from writing the real user config.

    ``directives set``/``unset`` write operator scope (NW-3), so the seam is
    the operator mutate door, not ``save_config``. Applying the mutator to an
    in-memory document exercises the real set/unset logic without touching
    disk; the runtime copy is updated in place, which is what ``show`` reads.
    """
    def _fake_mutate(mutator):
        mutator({})
    monkeypatch.setattr(mod, "mutate_operator_config", _fake_mutate)
    monkeypatch.setattr(mod, "load_operator_config", lambda: {
        "transition_messages": {phase: f"directive for {phase}" for phase in PHASES}
    })

def test_accepted_phases_cover_every_lifecycle_display_phase() -> None:
    """The table must track the engine's display phases plus the postflight catch-all."""
    from amussis.engine._plan.lifecycle import constants as lifecycle

    engine_phases = {getattr(lifecycle, name) for name in lifecycle.__all__}
    assert set(PHASES) == engine_phases | {"postflight"}

@pytest.mark.parametrize("phase", PHASES)
def test_every_accepted_phase_is_rendered_after_set(phase, _no_save, capsys):
    config: dict = {}
    mod.cmd_directives(_args("set", config, phase=phase, message=f"directive for {phase}"))
    capsys.readouterr()

    mod.cmd_directives(_args("show", config))
    out = capsys.readouterr().out

    assert f"Directive: directive for {phase}" in out
    assert re.search(rf"^ {{2}}\* {re.escape(phase)}\b", out, re.MULTILINE)
    assert "1 directive configured." in out

def test_count_equals_number_of_displayed_directives(_no_save, capsys):
    config: dict = {}
    for phase in PHASES:
        mod.cmd_directives(_args("set", config, phase=phase, message=f"directive for {phase}"))
    capsys.readouterr()

    mod.cmd_directives(_args("show", config))
    out = capsys.readouterr().out

    configured = re.findall(r"^ {2}\* (\S+)", out, re.MULTILINE)
    match = re.search(r"^ {2}(\d+) directives? configured\.", out, re.MULTILINE)
    assert match, out
    assert int(match.group(1)) == len(PHASES)
    assert sorted(configured) == PHASES

def test_unknown_phase_is_rejected_with_usage_exit(_no_save):
    config: dict = {}
    with pytest.raises(CommandError) as set_error:
        mod.cmd_directives(_args("set", config, phase="nonsense", message="x"))
    assert set_error.value.exit_code == EXIT_USAGE
    assert "unknown phase 'nonsense'" in str(set_error.value)
    assert "valid phases:" in str(set_error.value)
    for phase in PHASES:
        assert phase in str(set_error.value)

    with pytest.raises(CommandError) as unset_error:
        mod.cmd_directives(_args("unset", config, phase="nonsense"))
    assert unset_error.value.exit_code == EXIT_USAGE

def test_unrecognized_configured_key_is_never_counted(capsys):
    config = {
        "transition_messages": {
            "legacy_phase": "dead directive",
            "execute": "live directive",
        }
    }
    mod.cmd_directives(_args("show", config))
    out = capsys.readouterr().out

    assert "Directive: live directive" in out
    assert "dead directive" not in out
    assert "1 directive configured." in out
    assert "legacy_phase" in out

def test_empty_config_reports_no_directives(capsys):
    mod.cmd_directives(_args("show", {"transition_messages": {}}))
    out = capsys.readouterr().out
    assert "No directives configured." in out
    assert "0 directive" not in out
