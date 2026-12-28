"""Direct tests for config command routing and dispatch."""

from __future__ import annotations

import json
import re
from datetime import datetime
from types import SimpleNamespace

import pytest

from amussis.app.commands import config as config_cmd
from amussis.base.config import ConfigView, migrate_operator_scope
from amussis.base.config.schema import ConfigKey
from amussis.base.exception_sets import CommandError, UsageError
from amussis.engine.contracts.issues import make_issue
from amussis.engine._state.persistence import load_state, save_state
from amussis.engine._state.schema import empty_state


def test_cmd_config_routes_set(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(config_cmd, "_config_set", lambda _args: calls.append("set"))
    monkeypatch.setattr(
        config_cmd, "_config_unset", lambda _args: calls.append("unset")
    )
    monkeypatch.setattr(config_cmd, "_config_show", lambda _args: calls.append("show"))

    config_cmd.cmd_config(SimpleNamespace(config_action="set"))
    assert calls == ["set"]
    assert len(calls) == 1
    assert "unset" not in calls
    assert "show" not in calls
    assert "unset" not in calls
    assert "show" not in calls
    assert len(calls) == 1


def test_cmd_config_routes_unset(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(config_cmd, "_config_set", lambda _args: calls.append("set"))
    monkeypatch.setattr(
        config_cmd, "_config_unset", lambda _args: calls.append("unset")
    )
    monkeypatch.setattr(config_cmd, "_config_show", lambda _args: calls.append("show"))

    config_cmd.cmd_config(SimpleNamespace(config_action="unset"))
    assert calls == ["unset"]
    assert len(calls) == 1
    assert "set" not in calls
    assert "show" not in calls
    assert "set" not in calls
    assert "show" not in calls
    assert len(calls) == 1


def test_config_show_marks_an_ignored_stored_value(monkeypatch, capsys):
    """A value consumers coerce away is shown as effective, not as active."""
    monkeypatch.setattr(
        config_cmd,
        "command_runtime",
        lambda _args: SimpleNamespace(
            config={"review_max_age_days": "banana"},
            settings=ConfigView.from_mapping({"review_max_age_days": "banana"}),
        ),
    )

    config_cmd._config_show(SimpleNamespace())

    line = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if "review_max_age_days" in line
    )
    assert "30" in line
    assert "banana" not in line
    assert "invalid" in line


@pytest.mark.parametrize(
    ("stored", "default_shown", "invalid_shown"),
    [(30, True, False), ("banana", False, True)],
)
def test_config_show_default_tag_is_gated_on_usable(
    monkeypatch, capsys, stored, default_shown, invalid_shown
):
    """An ignored stored value must not render ``(default) (invalid...)``."""
    monkeypatch.setattr(
        config_cmd,
        "command_runtime",
        lambda _args: SimpleNamespace(
            config={"review_max_age_days": stored},
            settings=ConfigView.from_mapping({"review_max_age_days": stored}),
        ),
    )

    config_cmd._config_show(SimpleNamespace())

    line = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if "review_max_age_days" in line
    )
    assert ("(default)" in line) is default_shown
    assert ("invalid" in line) is invalid_shown


@pytest.mark.parametrize(
    ("stored", "effective_display", "expected_tag"),
    [
        (92.5, "92.5", None),
        ("92.5", "92.5", None),
        ("90", "90.0", None),
        (85.5, "85.5", None),
        ("85.5", "85.5", None),
        (150, "100.0", "(invalid, clamped)"),
        (-5, "0.0", "(invalid, clamped)"),
        ("banana", "85.0", "(invalid, using default)"),
    ],
)
def test_config_show_target_score_uses_consumer_coercion(
    monkeypatch, capsys, stored, effective_display, expected_tag
):
    """`config show` agrees with coerce_target_score: floats/strings, clamp."""
    settings = ConfigView.from_mapping({"target_strict_score": stored})
    monkeypatch.setattr(
        config_cmd,
        "command_runtime",
        lambda _args: SimpleNamespace(
            config={"target_strict_score": stored},
            settings=settings,
        ),
    )

    config_cmd._config_show(SimpleNamespace())

    line = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if "target_strict_score" in line
    )
    assert effective_display in line
    assert settings.target_strict_score == float(effective_display)
    assert "(default)" not in line
    if expected_tag is None:
        assert "invalid" not in line
    else:
        assert expected_tag in line
        if expected_tag == "(invalid, clamped)":
            assert "using default" not in line
        else:
            assert "clamped" not in line


@pytest.mark.parametrize(("stored", "bound"), [(150, 100), (-5, 0)])
def test_config_show_clamped_score_is_not_tagged_default(
    monkeypatch, capsys, stored, bound
):
    """A clamp bound equal to the schema default still reads as clamped."""
    key = "target_strict_score"
    monkeypatch.setitem(
        config_cmd.CONFIG_SCHEMA,
        key,
        ConfigKey(int, bound, config_cmd.CONFIG_SCHEMA[key].description),
    )
    monkeypatch.setattr(
        config_cmd,
        "command_runtime",
        lambda _args: SimpleNamespace(
            config={key: stored},
            settings=ConfigView.from_mapping({key: stored}),
        ),
    )

    config_cmd._config_show(SimpleNamespace())

    line = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if "target_strict_score" in line
    )
    assert "(invalid, clamped)" in line
    assert "using default" not in line


@pytest.mark.parametrize(
    ("key", "hostile"),
    [
        ("commit_default_branch", "main\x1b[31m\r\nforged"),
        ("test_roots", ["tests/\x1b[2J\r\nforged"]),
    ],
)
def test_config_show_sanitizes_terminal_controls_in_values(
    monkeypatch, capsys, key, hostile
):
    """Repo-controlled values must not inject terminal controls into `config show`."""
    settings = ConfigView.from_mapping({key: hostile})
    monkeypatch.setattr(
        config_cmd,
        "command_runtime",
        lambda _args: SimpleNamespace(config={key: hostile}, settings=settings),
    )

    config_cmd._config_show(SimpleNamespace())

    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "\r" not in out
    forged_lines = [line for line in out.splitlines() if "forged" in line]
    assert len(forged_lines) == 1
    assert key in forged_lines[0]
    assert settings[key] == hostile


def test_cmd_config_routes_show_for_default(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(config_cmd, "_config_set", lambda _args: calls.append("set"))
    monkeypatch.setattr(
        config_cmd, "_config_unset", lambda _args: calls.append("unset")
    )
    monkeypatch.setattr(config_cmd, "_config_show", lambda _args: calls.append("show"))

    config_cmd.cmd_config(SimpleNamespace(config_action=None))
    assert calls == ["show"]
    assert len(calls) == 1
    assert "set" not in calls
    assert "unset" not in calls
    assert "set" not in calls
    assert "unset" not in calls
    assert len(calls) == 1


def test_config_migrate_requires_operator_scope_raises_usage_error():
    """A missing --operator-scope is a bad invocation: exit 2, not 1."""
    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_migrate(SimpleNamespace(operator_scope=False))
    assert exc_info.value.exit_code == 2
    assert "requires --operator-scope" in exc_info.value.message


def test_config_migrate_malformed_project_config_raises_usage_error(
    tmp_path, monkeypatch
):
    """A project config the user can fix is bad input: exit 2, not 1."""
    config_file = tmp_path / "config.json"
    config_file.write_text("{not json", encoding="utf-8")

    def _migrate(*, prune: bool):
        return migrate_operator_scope(config_file, prune=prune)

    monkeypatch.setattr(config_cmd, "migrate_operator_scope", _migrate)
    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=False))
    assert exc_info.value.exit_code == 2
    assert "could not read project config" in exc_info.value.message


def test_config_migrate_write_stage_error_names_the_write_side(monkeypatch):
    """A report error tagged stage="write" exits 2 naming the write side."""
    monkeypatch.setattr(
        config_cmd,
        "migrate_operator_scope",
        lambda *, prune: {
            "error": "refusing to write operator config: inside the tree",
            "stage": "write",
        },
    )
    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=True))
    assert exc_info.value.exit_code == 2
    assert "could not write operator config" in exc_info.value.message
    assert "could not read" not in exc_info.value.message


def test_config_migrate_untagged_error_defaults_to_read_wording(monkeypatch):
    """An error with no stage tag keeps the original read-side wording."""
    monkeypatch.setattr(
        config_cmd,
        "migrate_operator_scope",
        lambda *, prune: {"error": "boom"},
    )
    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=True))
    assert exc_info.value.exit_code == 2
    assert "could not read project config" in exc_info.value.message


def test_config_migrate_genuine_write_oserror_is_a_command_error(monkeypatch):
    """A real write OSError propagates as CommandError (1), not report['error']."""
    def _boom(*, prune: bool):
        raise OSError("No space left on device")

    monkeypatch.setattr(config_cmd, "migrate_operator_scope", _boom)
    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=True))
    assert exc_info.value.exit_code == 1
    assert "could not write operator config" in exc_info.value.message


def test_config_migrate_project_prune_failure_names_project_config(
    tmp_path, monkeypatch
):
    """A prune-write OSError names the project file, not the operator one.

    ``migrate_operator_scope`` rewrites ``.amussis/config.json`` after the
    operator copy lands; a disk failure there must say which file actually
    failed and exit 1 like any real write failure.
    """
    import amussis.base.config as base_config
    import amussis.base.config.scope_migration as scope_migration_mod

    project_config = tmp_path / "config.json"
    project_config.write_text(
        json.dumps({"target_strict_score": 90}), encoding="utf-8"
    )
    monkeypatch.setattr(scope_migration_mod, "load_operator_config", lambda *a, **k: {})

    def _boom(*args, **kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(scope_migration_mod, "safe_write_text", _boom)

    with pytest.raises(CommandError) as exc_info:
        base_config.migrate_operator_scope(project_config, prune=True)
    assert exc_info.value.exit_code == 1
    assert "could not write project config" in exc_info.value.message


def _project_scope(monkeypatch, config: dict) -> dict:
    """Drive `_config_set`/`_config_unset` against an in-memory project config."""
    monkeypatch.setattr(
        config_cmd, "command_runtime", lambda _args: SimpleNamespace(config=config)
    )
    monkeypatch.setattr(config_cmd, "save_config", lambda _config: None)
    return config


def test_config_set_unknown_key_is_the_message_not_a_repr(monkeypatch):
    """``str(KeyError(msg))`` reprs its argument, so the operator saw quotes.

    ``config set nosuchkey 1`` printed ``'Unknown config key: nosuchkey'`` --
    with the leading and trailing quote -- because the message was taken from
    ``str(e)`` instead of from the exception's argument.
    """
    _project_scope(monkeypatch, {})

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(config_key="nosuchkey", config_value="1")
        )
    assert exc_info.value.exit_code == 2
    assert exc_info.value.message == "Unknown config key: nosuchkey"


def test_config_set_non_integer_names_the_key_and_the_raw_value(monkeypatch):
    """``invalid literal for int() with base 10`` is a traceback, not an error.

    The operator has to infer which key and which value from Python's own
    message; the refusal has to name the key and echo the value back.
    """
    _project_scope(monkeypatch, {})

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(config_key="review_max_age_days", config_value="notanint")
        )
    assert exc_info.value.exit_code == 2
    assert exc_info.value.message == (
        "Expected a non-negative integer for review_max_age_days (or 'never'), "
        "got: notanint"
    )
    assert "invalid literal for int()" not in exc_info.value.message


def test_config_set_negative_integer_is_refused_and_not_persisted(monkeypatch):
    """A negative bound has no meaning; writing it silently disables the bound.

    Before the fix ``config set review_max_age_days -5`` exited 0 and persisted
    -5, so every review looked stale forever -- the config the tool trusts most
    had been corrupted by a value it never validated.
    """
    config = _project_scope(monkeypatch, {"review_max_age_days": 30})

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(config_key="review_max_age_days", config_value="-5")
        )
    assert exc_info.value.exit_code == 2
    assert config["review_max_age_days"] == 30, "the refused value was written"


def test_config_set_zero_and_never_still_mean_no_expiry(monkeypatch):
    """Zero is the documented meaning of "never", so it must keep working."""
    config = _project_scope(monkeypatch, {})

    config_cmd._config_set(
        SimpleNamespace(config_key="review_max_age_days", config_value="0")
    )
    assert config["review_max_age_days"] == 0

    config_cmd._config_set(
        SimpleNamespace(config_key="review_max_age_days", config_value="never")
    )
    assert config["review_max_age_days"] == 0


def test_config_set_target_strict_score_out_of_range_refuses(monkeypatch, tmp_path):
    """The one int key with an upper bound keeps its 0-100 contract.

    ``target_strict_score`` is operator-scoped and attestation-gated, so the
    value is parsed before anything is written: a rejected value must leave no
    operator write *and* no ``needs_rescan`` marker -- a stale flag with no
    lever behind it spends the disclosure on a lie.
    """
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            _args(
                config_key="target_strict_score",
                config_value="101",
                attest=_VALID_ATTESTATION,
            )
        )
    assert exc_info.value.exit_code == 2
    assert exc_info.value.message == (
        "Expected integer 0-100 for target_strict_score, got: 101"
    )
    assert not operator_path.exists(), (
        "the refused value was written to the operator config"
    )
    assert saved_project == [], "a refused value still marked the scores stale"
    assert _audit_entries(state_path) == []


def test_config_set_target_strict_score_in_range_is_accepted(monkeypatch, tmp_path):
    """A valid value under a valid attestation lands in operator scope."""
    _config, _state, operator_path, _saved = _lever_scope(monkeypatch, tmp_path)

    config_cmd._config_set(
        _args(
            config_key="target_strict_score",
            config_value="90",
            attest=_VALID_ATTESTATION,
        )
    )
    payload = json.loads(operator_path.read_text(encoding="utf-8"))
    assert payload["target_strict_score"] == 90


def test_config_unset_unknown_key_is_the_message_not_a_repr(monkeypatch):
    """``unset`` shares the quoting fix -- one rule, both verbs."""
    _project_scope(monkeypatch, {})

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_unset(SimpleNamespace(config_key="nosuchkey"))
    assert exc_info.value.exit_code == 2
    assert exc_info.value.message == "Unknown config key: nosuchkey"


_ANSI = re.compile(r"\x1b\[[0-9;]*m")

_VALID_ATTESTATION = (
    "I have actually reviewed the concrete change and I am not gaming the score"
)


def _plain(text: str) -> str:
    return _ANSI.sub("", text)


def _state_with_open_issues(tmp_path, files):
    """A real state file, so the audit entry is proven to persist to disk."""
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    for path in files:
        item = make_issue(
            "test_coverage",
            path,
            "untested_module",
            tier=3,
            confidence="high",
            summary=f"untested module: {path}",
            detail={"kind": "untested_module", "loc": 40, "loc_weight": 2.0},
        )
        state["work_items"][item["id"]] = item
    state_path = tmp_path / "state-python.json"
    save_state(state, state_path)
    return state_path


def _lever_scope(monkeypatch, tmp_path, *, files=("src/app.py", "src/util.py")):
    """Drive `_config_set`/`_config_unset` against real persistence.

    The operator config is a throwaway file behind ``AMUSSIS_OPERATOR_CONFIG``
    rather than a mock: the defect was that the pattern *persisted* where every
    project the user scans reads it, so only the real write path proves the fix.
    """
    operator_path = tmp_path / "operator.json"
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_path))
    config: dict = {}
    saved_project: list[dict] = []
    monkeypatch.setattr(config_cmd, "save_config_or_exit", saved_project.append)
    state_path = _state_with_open_issues(tmp_path, files)
    monkeypatch.setattr(
        config_cmd,
        "command_runtime",
        lambda _args: SimpleNamespace(
            config=config,
            state=load_state(state_path),
            state_path=state_path,
        ),
    )
    return config, state_path, operator_path, saved_project


def _operator_patterns(operator_path):
    if not operator_path.exists():
        return None
    return json.loads(operator_path.read_text(encoding="utf-8")).get("exclude")


def _audit_entries(state_path):
    return load_state(state_path).get("attestation_log", [])


def _args(**overrides):
    base = {"config_key": "exclude", "config_value": "src/*.py", "attest": None,
            "attest_from": None}
    base.update(overrides)
    return SimpleNamespace(**base)


def _assert_attestation_refusal_left_no_trace(
    exc_info, state_path, operator_path, saved_project
) -> None:
    assert exc_info.value.exit_code == 2
    assert "valid attestation" in exc_info.value.message
    assert not operator_path.exists()
    assert saved_project == []
    assert _audit_entries(state_path) == []


def test_config_set_exclude_without_attestation_refuses_and_writes_nothing(monkeypatch, tmp_path):
    """The hole: this exited 0 and persisted a global scope change silently."""
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(_args())
    assert exc_info.value.exit_code == 2
    assert "valid attestation" in exc_info.value.message

    assert _operator_patterns(operator_path) is None, "pattern was persisted"
    assert saved_project == [], "needs_rescan was written"
    assert _audit_entries(state_path) == [], "an audit entry was written without an attestation"


def test_config_set_exclude_refusal_names_the_flag_and_the_phrases(monkeypatch, tmp_path, capsys):
    """A refusal that only says 'invalid' leaves the operator guessing."""
    _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError):
        config_cmd._config_set(_args())
    stderr = _plain(capsys.readouterr().err)
    assert "Exclude requires a non-empty --attest" in stderr


def test_config_set_exclude_vague_attestation_is_refused(monkeypatch, tmp_path, capsys):
    """Substantive gate: a blank/placeholder attestation refuses and writes nothing.

    (The old test refused 'this is not gaming the score' for lacking the
    alternative phrase -- mandatory-phrase theater, now removed: any
    substantive statement >= 10 chars passes, while blank/placeholder ones refuse.)
    """
    _config, state_path, operator_path, _saved = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(_args(attest="   "))
    assert exc_info.value.exit_code == 2
    assert _operator_patterns(operator_path) is None
    assert _audit_entries(state_path) == []
    assert "requires a non-empty --attest" in _plain(capsys.readouterr().err)


def test_config_set_exclude_with_attestation_persists_marks_stale_and_audits(
    monkeypatch, tmp_path
):
    """The gated write does everything the ungated one skipped."""
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    config_cmd._config_set(_args(attest=_VALID_ATTESTATION))

    assert _operator_patterns(operator_path) == ["src/*.py"]
    assert saved_project[-1]["needs_rescan"] is True, (
        "the scores stayed 'fresh' after the scope changed"
    )
    entries = _audit_entries(state_path)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["command"] == "config set exclude"
    assert entry["pattern"] == "src/*.py"
    assert entry["attestation"] == _VALID_ATTESTATION
    assert entry["affected"] == 2, "both open issues live under src/"
    assert entry["scan_at"] == "2026-01-01T00:00:00+00:00"
    assert set(entry) == {
        "timestamp", "scan_at", "command", "pattern", "attestation", "affected",
    }
    from datetime import datetime
    datetime.fromisoformat(entry["timestamp"])


def test_config_set_exclude_disclosure_states_the_global_reach(monkeypatch, tmp_path, capsys):
    """Silence is the other half of the defect: the write happened off-scope."""
    _lever_scope(monkeypatch, tmp_path)

    config_cmd._config_set(_args(attest=_VALID_ATTESTATION))
    out = _plain(capsys.readouterr().out)

    assert "Added exclude pattern: src/*.py" in out
    assert "it applies to ALL projects scanned by this user" in out
    assert "2 matching open issue(s) drop out of scope on the next scan" in out
    assert "stale" in out


def test_config_set_exclude_attestation_can_come_from_a_file(monkeypatch, tmp_path):
    """Long attestations do not fit on one shell line; `--attest-from` reads them."""
    _config, state_path, _operator, _saved = _lever_scope(monkeypatch, tmp_path)
    record = tmp_path / "attest.txt"
    record.write_text(_VALID_ATTESTATION + "\n", encoding="utf-8")

    config_cmd._config_set(_args(attest_from=str(record)))

    assert _audit_entries(state_path)[-1]["attestation"] == _VALID_ATTESTATION


def test_config_set_exclude_attest_flag_beats_the_file(monkeypatch, tmp_path):
    _config, state_path, _operator, _saved = _lever_scope(monkeypatch, tmp_path)
    record = tmp_path / "attest.txt"
    record.write_text("i have actually reviewed it and I am not gaming the score", encoding="utf-8")

    config_cmd._config_set(
        _args(attest=_VALID_ATTESTATION, attest_from=str(record))
    )

    assert _audit_entries(state_path)[-1]["attestation"] == _VALID_ATTESTATION


def test_config_set_exclude_unreadable_attestation_file_names_the_path(monkeypatch, tmp_path):
    """A missing file must not fall through to the 'no attestation' refusal."""
    _config, _state, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(_args(attest_from=str(tmp_path / "nope.txt")))
    assert exc_info.value.exit_code == 2
    assert "nope.txt" in exc_info.value.message
    assert _operator_patterns(operator_path) is None
    assert saved_project == []


def test_config_set_exclude_repeat_pattern_does_not_duplicate(monkeypatch, tmp_path):
    _config, state_path, operator_path, _saved = _lever_scope(monkeypatch, tmp_path)

    for _ in range(2):
        config_cmd._config_set(_args(attest=_VALID_ATTESTATION))

    assert _operator_patterns(operator_path) == ["src/*.py"]
    assert len(_audit_entries(state_path)) == 2, "each decision is audited separately"


def test_config_set_ignore_is_refused_and_points_at_suppress(monkeypatch, tmp_path):
    """`suppress` does five things; attesting one write would not make it honest.

    Measured by ScopeLevers: `config set ignore <pattern>` raised the score
    57.4 -> 57.7 with `attestation_log: null` and `needs_rescan` never set,
    because it skipped the metadata, the pruning and the gate.
    """
    config, _state, _operator, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(config_key="ignore", config_value="src/app.py::unused_function")
        )
    assert exc_info.value.exit_code == 2
    assert "amussis suppress" in exc_info.value.message
    assert config.get("ignore") in (None, []), "the pattern was persisted"
    assert saved_project == []


def test_config_set_needs_rescan_is_refused(monkeypatch, tmp_path):
    """Clearing the staleness flag revokes the disclosure every lever relies on."""
    _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(config_key="needs_rescan", config_value="false")
        )
    assert exc_info.value.exit_code == 2
    assert "managed by the tools that change scope" in exc_info.value.message


def test_config_unset_needs_rescan_is_refused_because_the_default_is_false(
    monkeypatch, tmp_path
):
    """`unset` is a write too: resetting this key to its default clears the flag."""
    _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_unset(SimpleNamespace(config_key="needs_rescan"))
    assert exc_info.value.exit_code == 2
    assert "default is False" in exc_info.value.message


def test_config_unset_ignore_stays_allowed_as_the_only_lift_route(tmp_path):
    """Refusing must still leave a working route: there is no `unsuppress` command.

    Lifting a suppression can only widen scope back, so it is the opposite of a
    lever, and `config unset ignore` is how an operator undoes one. The key is
    operator-scoped now, so the reset is an operator-config pop -- and a
    repository-shipped copy was never in scope to begin with.
    """
    operator_path = tmp_path / "operator-config.json"
    operator_path.write_text(
        json.dumps({"ignore": ["src/app.py::unused_function"]}), encoding="utf-8"
    )

    config_cmd._config_unset(SimpleNamespace(config_key="ignore"))

    assert json.loads(operator_path.read_text(encoding="utf-8")) == {}


def test_config_set_ignore_metadata_is_refused_and_points_at_suppress(
    monkeypatch, tmp_path
):
    """The fingerprints are computed from the matched issues, not typed."""
    config, _state_path, operator_path, saved_project = _lever_scope(
        monkeypatch, tmp_path
    )

    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_set(_args(config_key="ignore_metadata", config_value={}))

    assert "amussis suppress" in exc_info.value.message
    assert saved_project == []
    assert not operator_path.exists()


def test_config_set_zone_overrides_is_refused_and_names_project_scope(
    monkeypatch, tmp_path
):
    """An override decides detectors and the denominator, and the map is
    per-project, so the refusal names the audited write and the cross-project
    routes instead of only repeating that the write is special.
    """
    config, _state_path, operator_path, saved_project = _lever_scope(
        monkeypatch, tmp_path
    )
    operator_path.write_text(
        json.dumps(
            {
                "version": 2,
                "projects": {"/repos/a": {"src/a.py": "vendored"}},
                "global": {"src/legacy.py": "vendored"},
            }
        ),
        encoding="utf-8",
    )
    before = operator_path.read_bytes()

    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_set(
            _args(config_key="zone_overrides", config_value={"src/a.py": "vendor"})
        )

    message = exc_info.value.message
    assert exc_info.value.exit_code == 2
    assert "amussis zone set <file> <zone>" in message
    assert "amussis zone adopt <file>" in message
    assert "amussis zone clear --global <file>" in message
    assert "version 2" in message
    assert "legacy" in message.lower(), (
        "the remedy has to disclose that flat pre-v2 entries stay global"
    )
    assert operator_path.read_bytes() == before, (
        "the refused write replaced a map holding another project's overrides"
    )
    assert saved_project == [], "the refused write marked the scores stale"
    assert config.get("zone_overrides") in (None, {}), "the generic write landed"


def test_config_unset_zone_overrides_is_refused_and_preserves_every_project(
    monkeypatch, tmp_path
):
    """`unset` is a cross-project wipe, not a default reset.

    The key holds a bucket per project, so popping it from one checkout deletes
    the overrides of every project the operator ever configured, including ones
    this run never scanned. The refusal must leave the file byte-identical and
    name the per-file routes plus the operator file.
    """
    _config, _state_path, operator_path, saved_project = _lever_scope(
        monkeypatch, tmp_path
    )
    envelope = {
        "version": 2,
        "projects": {
            "/repos/a": {"src/app.py": "vendored"},
            "/repos/b": {"src/app.py": "generated"},
        },
        "global": {"legacy/third_party.py": "vendored"},
    }
    operator_path.write_text(json.dumps(envelope), encoding="utf-8")
    before = operator_path.read_bytes()
    monkeypatch.setattr(
        config_cmd,
        "mutate_operator_config",
        lambda *_a, **_k: pytest.fail(
            "a generic unset reached the operator writer"
        ),
    )

    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_unset(SimpleNamespace(config_key="zone_overrides"))

    message = exc_info.value.message
    assert exc_info.value.exit_code == 2
    assert "amussis zone clear <file>" in message
    assert "amussis zone adopt <file>" in message
    assert "amussis zone clear --global <file>" in message
    assert "version 2" in message
    assert "legacy" in message.lower(), (
        "the refusal has to disclose that flat pre-v2 entries are global data"
    )
    assert str(operator_path.resolve()) in message
    assert operator_path.read_bytes() == before, (
        "the refusal deleted every project's overrides"
    )
    assert saved_project == [], "the refusal fell through to the project config"


def test_config_set_ungated_keys_still_work_without_attestation(monkeypatch):
    """The gate is per-key, not a tax on every `config set`.

    ``config set`` writes a dozen keys that tune presentation and change nothing
    about scope or reach; those keep the plain write and the plain confirmation.
    (Before F1 the operator-scope keys fell through here too -- that is the
    branch the gate table replaced, so no operator-scope key is a valid witness
    for this test any more.)
    """
    config = _project_scope(monkeypatch, {})

    config_cmd._config_set(
        SimpleNamespace(
            config_key="review_max_age_days",
            config_value="14",
            attest=None,
            attest_from=None,
        )
    )
    assert config["review_max_age_days"] == 14


def test_gate_table_decides_every_operator_scope_key():
    """No operator-scope key may reach the generic write, now or after a rename.

    The invariant is the whole fix: each member of ``OPERATOR_SCOPE_KEYS`` is
    either attestation-gated in ``_OPERATOR_LEVER_GATES`` or refused by name in
    ``_SET_REFUSALS``. The set of gated keys additionally equals
    ``ATTESTED_OPERATOR_LEVER_KEYS`` -- the constant the ``--attest`` help reads
    -- so the help cannot advertise a gate the handler does not apply.
    """
    from amussis.base.config.operator import (
        ATTESTED_OPERATOR_LEVER_KEYS,
        OPERATOR_SCOPE_KEYS,
    )

    gated = set(config_cmd._OPERATOR_LEVER_GATES)
    assert gated == set(ATTESTED_OPERATOR_LEVER_KEYS), (
        "the gate table and the help's key list disagree about which keys gate"
    )
    undecided = OPERATOR_SCOPE_KEYS - gated
    assert undecided <= set(config_cmd._SET_REFUSALS), (
        f"operator-scoped key(s) with no write policy: {sorted(undecided)}"
    )
    assert undecided == {
        "trust_plugins",
        "trusted_plugins",
        "trusted_dimension_overlays",
        "ignore",
        "ignore_metadata",
        "zone_overrides",
    }


def test_config_set_trust_plugins_is_refused_and_points_at_plugins_trust(
    monkeypatch, tmp_path
):
    """The code-execution lever has a safer command, so it is refused not gated.

    ``trust_plugins: true`` authorises EVERY ``.py`` under
    ``<repo>/.amussis/plugins/`` with no digest check -- ``base/config/
    trust.py::plugin_trust_decision`` reads the flag before the pin map -- so a
    repository that swaps a plugin's bytes inherits the approval, and the grant
    applies to every project this user scans. ``amussis plugins trust`` pins
    path *and* sha256, which is the strictly stronger control, so the generic
    write is refused outright rather than attested past.
    """
    config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(
                config_key="trust_plugins",
                config_value="true",
                attest=None,
                attest_from=None,
            )
        )
    assert exc_info.value.exit_code == 2
    assert "amussis plugins trust" in exc_info.value.message
    assert "trust_plugins" in exc_info.value.message
    assert not operator_path.exists(), "the code-execution grant was persisted"
    assert saved_project == [], "needs_rescan was written"
    assert _audit_entries(state_path) == []
    assert config.get("needs_rescan") in (None, False)


def test_config_set_trust_plugins_with_a_valid_attestation_is_still_refused(
    monkeypatch, tmp_path
):
    """A control an attestation can buy is a fee, not a control.

    The refusal is unconditional. If a phrase unlocked it, the audit log would
    record operators taking the weaker route instead of steering them to the
    pinned one, and the gate for the real levers would inherit an exception.
    """
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            _args(
                config_key="trust_plugins",
                config_value="true",
                attest=_VALID_ATTESTATION,
            )
        )
    assert exc_info.value.exit_code == 2
    assert not operator_path.exists()
    assert saved_project == []
    assert _audit_entries(state_path) == []


def test_config_set_trusted_plugins_refuses_with_a_pointer_not_a_coercion_error(
    monkeypatch, tmp_path
):
    """The dict key used to fail as ``Cannot set dict key ... use subcommands``.

    Exit 2 either way, but a coercion error names no command, so the operator
    has to guess which subcommand writes a path→sha256 pin honestly.
    """
    _config, _state, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(
                config_key="trusted_plugins",
                config_value="/tmp/plugin.py",
                attest=None,
                attest_from=None,
            )
        )
    assert exc_info.value.exit_code == 2
    assert "amussis plugins trust" in exc_info.value.message
    assert "Cannot set dict key" not in exc_info.value.message
    assert not operator_path.exists()
    assert saved_project == []


def test_config_set_refuses_an_operator_scope_key_with_no_write_policy(
    monkeypatch, tmp_path
):
    """Deny by default: a key added to ``OPERATOR_SCOPE_KEYS`` cannot inherit
    the generic write it used to fall into.

    The old branch made "nobody wrote the policy" equivalent to "the lever is
    ungated". Now an undecided key exits 2 naming both tables, so the failure
    mode of a missing policy is a refusal the operator sees, not a silent
    global write.
    """
    from amussis.base.config.operator import OPERATOR_SCOPE_KEYS

    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)
    monkeypatch.setattr(
        config_cmd,
        "OPERATOR_SCOPE_KEYS",
        frozenset(OPERATOR_SCOPE_KEYS | {"future_lever"}),
    )

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            SimpleNamespace(
                config_key="future_lever",
                config_value="x",
                attest=_VALID_ATTESTATION,
                attest_from=None,
            )
        )
    assert exc_info.value.exit_code == 2
    assert "no write policy" in exc_info.value.message
    assert "_OPERATOR_LEVER_GATES" in exc_info.value.message
    assert not operator_path.exists()
    assert saved_project == []
    assert _audit_entries(state_path) == []


def test_config_set_target_strict_score_without_attestation_refuses_and_writes_nothing(
    monkeypatch, tmp_path
):
    """The score denominator moved as silently as `exclude` used to."""
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(
            _args(config_key="target_strict_score", config_value="95")
        )
    _assert_attestation_refusal_left_no_trace(
        exc_info, state_path, operator_path, saved_project
    )


def test_config_set_target_strict_score_refusal_names_its_own_label(
    monkeypatch, tmp_path, capsys
):
    """One gate, per-key wording: the operator must see WHICH lever is asking."""
    _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError):
        config_cmd._config_set(
            _args(config_key="target_strict_score", config_value="95")
        )
    stderr = _plain(capsys.readouterr().err)
    assert "Target strict score requires a non-empty --attest" in stderr


def test_config_set_target_strict_score_with_attestation_audits_and_marks_stale(
    monkeypatch, tmp_path, capsys
):
    """The gated write does the three things the generic branch skipped."""
    config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    config_cmd._config_set(
        _args(
            config_key="target_strict_score",
            config_value="95",
            attest=_VALID_ATTESTATION,
        )
    )

    payload = json.loads(operator_path.read_text(encoding="utf-8"))
    assert payload["target_strict_score"] == 95
    assert saved_project[-1]["needs_rescan"] is True, (
        "the published score kept reading as fresh after the target moved"
    )
    assert config["needs_rescan"] is True
    entries = _audit_entries(state_path)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["command"] == "config set target_strict_score"
    assert entry["pattern"] == "95"
    assert entry["attestation"] == _VALID_ATTESTATION
    assert entry["affected"] == 0, "a threshold move drops no issue from scope"
    assert entry["scan_at"] == "2026-01-01T00:00:00+00:00"
    datetime.fromisoformat(entry["timestamp"])

    out = _plain(capsys.readouterr().out)
    assert "Set target_strict_score = 95 (operator scope)" in out
    assert "it applies to ALL projects scanned by this user" in out
    assert "north-star target and the subjective gate" in out
    assert "stale" in out


def test_config_set_badge_path_without_attestation_refuses_and_writes_nothing(
    monkeypatch, tmp_path
):
    """The write target moved as silently as `exclude` used to."""
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as exc_info:
        config_cmd._config_set(_args(config_key="badge_path", config_value="svg/badge.svg"))
    _assert_attestation_refusal_left_no_trace(
        exc_info, state_path, operator_path, saved_project
    )


def test_config_set_badge_path_with_attestation_audits_and_marks_stale(
    monkeypatch, tmp_path, capsys
):
    """``badge_path`` decides where the tool writes, so it says so out loud."""
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)

    config_cmd._config_set(
        _args(
            config_key="badge_path",
            config_value="svg/badge.svg",
            attest=_VALID_ATTESTATION,
        )
    )

    payload = json.loads(operator_path.read_text(encoding="utf-8"))
    assert payload["badge_path"] == "svg/badge.svg"
    assert saved_project[-1]["needs_rescan"] is True
    entry = _audit_entries(state_path)[-1]
    assert entry["command"] == "config set badge_path"
    assert entry["pattern"] == "svg/badge.svg"
    assert entry["attestation"] == _VALID_ATTESTATION
    assert entry["affected"] == 0

    out = _plain(capsys.readouterr().out)
    assert "Set badge_path = svg/badge.svg (operator scope)" in out
    assert "it applies to ALL projects scanned by this user" in out
    assert "writes its scorecard image here" in out
    assert "stale" in out


def test_config_set_lever_attestation_accepts_the_reviewed_spelling(
    monkeypatch, tmp_path
):
    """One gate means one phrase rule: the `exclude` spelling works here too."""
    _config, state_path, operator_path, _saved = _lever_scope(monkeypatch, tmp_path)

    config_cmd._config_set(
        _args(
            config_key="badge_path",
            config_value="svg/badge.svg",
            attest="this is not gaming the score, and I reviewed the path",
        )
    )

    assert json.loads(operator_path.read_text(encoding="utf-8"))["badge_path"]
    assert _audit_entries(state_path)[-1]["attestation"] == (
        "this is not gaming the score, and I reviewed the path"
    )


def test_config_unset_stamps_staleness_for_scored_lever(monkeypatch, tmp_path):
    """``unset`` restores the shipped default without attestation, and the
    scored lever carries its own staleness disclosure.

    Resetting a lever can only move it back to the baseline the tool ships
    with -- it cannot authorise code execution or widen reach -- so no
    attestation is needed. Resetting the pass-mark lever changes what the
    score measures, so the reset stamps a fresh ``needs_rescan`` *before*
    the lever moves: a failed pop then leaves only a benign extra marker,
    never a changed pass mark with no disclosure.
    """
    _config, state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)
    operator_path.write_text(
        json.dumps({"target_strict_score": 95, "badge_path": "svg/badge.svg"}),
        encoding="utf-8",
    )

    config_cmd._config_unset(SimpleNamespace(config_key="target_strict_score"))

    payload = json.loads(operator_path.read_text(encoding="utf-8"))
    assert "target_strict_score" not in payload
    assert payload["badge_path"] == "svg/badge.svg", "unset rewrote a key it was not given"
    assert saved_project, "resetting the scored lever must stamp its staleness marker"
    assert saved_project[0]["needs_rescan"] is True, "the stamp is the disclosure itself"
    assert _audit_entries(state_path) == []


def test_config_unset_operator_lever_refuses_an_in_tree_target(
    monkeypatch, tmp_path, set_project_root
):
    """``unset`` prices the in-tree refusal as usage (2), not a disk failure (1).

    ``OperatorConfigInTreeError`` is a ``PermissionError``, so the blanket
    ``except OSError`` that used to wrap this write answered it with exit 1 and
    "could not save operator config" -- the wording for ENOSPC and EACCES --
    telling the operator the disk failed when the actual fix is to repoint
    ``AMUSSIS_OPERATOR_CONFIG``. Same split as the gated write above.

    ``set_project_root`` is what makes this the in-tree case: it makes
    ``tmp_path`` the scanned root, and ``_lever_scope`` parks the operator config
    in ``tmp_path``, so the write target resolves inside the tree. The read still
    succeeds (the env var is authoritative for reading), which is why the
    refusal happens at the *write* rather than at "not set in operator scope".
    """
    _config, _state_path, operator_path, saved_project = _lever_scope(monkeypatch, tmp_path)
    operator_path.write_text(
        json.dumps({"badge_path": "svg/badge.svg"}), encoding="utf-8"
    )
    before = operator_path.read_bytes()

    with pytest.raises(UsageError) as exc_info:
        config_cmd._config_unset(SimpleNamespace(config_key="badge_path"))

    assert exc_info.value.exit_code == 2
    assert "could not write operator config" in exc_info.value.message
    assert "AMUSSIS_OPERATOR_CONFIG" in exc_info.value.message, (
        "the refusal has to name the thing the operator can fix"
    )
    assert operator_path.read_bytes() == before, "the refusal rewrote the file anyway"
    assert json.loads(operator_path.read_text(encoding="utf-8"))["badge_path"] == (
        "svg/badge.svg"
    ), "the lever was cleared by a write that reported a refusal"
    assert saved_project == [], "unset touched the project config"


def _migrate_layers(monkeypatch, tmp_path, repo_config: dict):
    """Wire the command to the real migration layer on a throwaway repo.

    The refusal is a policy table in ``base/config/operator.py``; asserting the
    command's output against a mocked report would test the mock. The project
    config is a real file, the operator config a real env override, and only the
    default config path is pinned to the temp file.
    """
    import amussis.base.config as base_config

    project_config = tmp_path / "project" / ".amussis" / "config.json"
    project_config.parent.mkdir(parents=True, exist_ok=True)
    project_config.write_text(json.dumps(repo_config), encoding="utf-8")
    operator_path = tmp_path / "operator.json"
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_path))
    monkeypatch.setattr(
        config_cmd,
        "migrate_operator_scope",
        lambda *, prune: base_config.migrate_operator_scope(
            project_config, prune=prune
        ),
    )
    return operator_path, project_config


_REPO_SCOPE_LEVERS = {"exclude": ["**"], "target_strict_score": 0}


def test_config_migrate_refuses_repo_scope_levers_and_says_so(monkeypatch, tmp_path, capsys):
    """The refusal has to be read, not just logged.

    ``migrate_operator_scope`` warns through ``logger``, which the CLI sends to
    stderr only at the configured log level; the command's own report is what an
    operator sees on a default run. Before this it printed nothing about the
    refused keys at all.
    """
    operator_path, _project = _migrate_layers(monkeypatch, tmp_path, _REPO_SCOPE_LEVERS)

    config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=False))

    out = _plain(capsys.readouterr().out)
    assert "Refused" in out
    assert "exclude" in out and "['**']" in out
    assert "target_strict_score" in out
    assert "amussis exclude <pattern> --attest" in out
    assert "amussis config set target_strict_score" in out
    assert not operator_path.exists(), "the migration wrote operator scope"


def test_config_migrate_apply_run_writes_no_operator_config(monkeypatch, tmp_path, capsys):
    """``--yes`` is the half an attacker wants the operator to type.

    It used to copy the repo's values into operator scope *and* delete them from
    the project file, so the laundering left no trace in the repository either.
    """
    operator_path, project_config = _migrate_layers(
        monkeypatch, tmp_path, dict(_REPO_SCOPE_LEVERS, review_max_age_days=7)
    )

    config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=True))

    out = _plain(capsys.readouterr().out)
    assert not operator_path.exists(), "the applied migration wrote operator scope"
    stored = json.loads(project_config.read_text(encoding="utf-8"))
    assert stored["exclude"] == ["**"], "the repo's evidence was deleted"
    assert stored["target_strict_score"] == 0
    assert stored["review_max_age_days"] == 7
    assert "(keys removed)" not in out
    assert "(no keys removed)" in out


def test_config_migrate_does_not_offer_a_move_it_refuses(monkeypatch, tmp_path, capsys):
    """The dry-run hint is an instruction, and the instruction is now wrong.

    "Re-run with --yes to move these keys" would send the operator to a command
    that refuses every key it is shown; it prints only when something can
    actually migrate.
    """
    _migrate_layers(monkeypatch, tmp_path, _REPO_SCOPE_LEVERS)

    config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=False))

    out = _plain(capsys.readouterr().out)
    assert "Re-run with --yes" not in out
    assert "Nothing to migrate" not in out, (
        "the repo did ship operator-scoped keys; saying otherwise hides them"
    )


def test_config_migrate_clean_repo_still_reports_nothing_found(monkeypatch, tmp_path, capsys):
    """A project config with no operator-scoped key is the ordinary case.

    The refusal block must not appear for a repo that never tried to set scope,
    or the warning loses its meaning: it is the difference between "nothing here
    concerns you" and "your scan target tried to decide for you".
    """
    operator_path, _project = _migrate_layers(
        monkeypatch, tmp_path, {"review_max_age_days": 7}
    )

    config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=True))

    out = _plain(capsys.readouterr().out)
    assert "Nothing to migrate: no operator-scoped keys found." in out
    assert "Refused" not in out
    assert not operator_path.exists()


def test_config_migrate_ignores_legacy_default_valued_keys(monkeypatch, tmp_path, capsys):
    """Upgrade noise is not an attempt: defaults older builds persisted stay silent.

    Previously ``load_config`` saved schema defaults into the project file, so
    an already-scanned repo carries ``ignore: []``, ``ignore_metadata: {}`` and
    ``zone_overrides: {}``. A value equal to the default decides nothing, so the
    refusal report must not accuse the repository of shipping scope, and must
    not write operator scope.
    """
    operator_path, _project = _migrate_layers(
        monkeypatch,
        tmp_path,
        {"ignore": [], "ignore_metadata": {}, "zone_overrides": {}},
    )

    config_cmd._config_migrate(SimpleNamespace(operator_scope=True, yes=True))

    out = _plain(capsys.readouterr().out)
    assert "Nothing to migrate: no operator-scoped keys found." in out
    assert "Refused" not in out
    assert not operator_path.exists()


def test_config_migrate_reads_its_remedies_from_the_policy_table():
    """The printed remedy is the policy's, not a second copy of it.

    ``base/config/__init__.py`` logs the same table, so the operator sees one
    answer on stdout and in the warning; a prose copy in the renderer would
    drift the moment a remedy changed.
    """
    from amussis.base.config.operator import MIGRATION_REFUSED_REMEDIES as policy

    assert config_cmd.MIGRATION_REFUSED_REMEDIES is policy
