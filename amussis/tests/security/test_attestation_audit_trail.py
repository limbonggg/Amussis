"""Pins for the attestation audit trail (G-F4 / G-F5).

Every attestation-gated scope lever — ``zone set`` into a finding-removing
zone, ``exclude``, and ``config set <operator-scope key>`` — verifies a human
statement and must leave an ``attestation_log`` entry behind. Three
byte-identical ``_record_attested_lever`` copies grew up in the three command
modules, each resolving the state file differently: ``exclude`` fell back to
``get_state_file()`` while ``zone set`` and ``config set`` passed
``runtime.state_path`` raw — which is ``None`` whenever no ``--state`` is
given, no language is detected, and no *single* ``state-*.json`` exists. The
same signed statement was durable or silently dropped depending on how many
languages the project contained, and the audit write ran last, so a failed
lever left a moved scope with no record of who authorised it.

The canonical recorder lives in
``amussis.app.commands.helpers.attestation.record_attested_lever``. These
tests drive the real command handlers against real files — the defect lived
in path resolution and write ordering, neither of which a mock observes.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.config as config_cmd
import amussis.app.commands.exclude as exclude_mod
import amussis.app.commands.suppress as suppress_mod
import amussis.app.commands.zone as zone_mod
from amussis.app.commands.helpers import attestation as attestation_mod
from amussis.base.config.zone_scope import canonical_project_key
from amussis.base.exception_sets import CommandError
from amussis.engine._state.filtering import make_issue
from amussis.engine._state.persistence import save_state
from amussis.engine._state.schema import empty_state

#: A valid judgment attestation: ``not gaming`` plus the "i have actually"
#: alternative (same spelling the CLI's ``ATTEST_EXAMPLE`` offers).
ATTEST = "I have actually reviewed the zone change and I am not gaming the score"

_LEVER_MODULES = pytest.mark.parametrize(
    "module",
    [zone_mod, exclude_mod, config_cmd],
    ids=["zone", "exclude", "config"],
)


def _project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *state_names: str
) -> Path:
    """A project with no detectable language plus the named state files.

    ``src/notes.txt`` matches no language plugin, so ``state_path()`` can only
    fall back to the sole ``state-*.json`` — and with more than one present it
    returns ``None``. That ambiguity is exactly the trigger under which the
    three recorders diverged.
    """
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "src" / "notes.txt").write_text(
        "a project no language detector claims\n", encoding="utf-8"
    )
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    # `zone set`/`suppress` now write their lever to operator scope; the file
    # lives outside the scanned root (here, the tmp_path parent of it), so a
    # command can never touch the developer's real operator config.
    monkeypatch.setenv(
        "AMUSSIS_OPERATOR_CONFIG", str(tmp_path / "operator.json")
    )
    if state_names:
        state_dir = root / ".amussis"
        state_dir.mkdir()
        for name in state_names:
            state = empty_state()
            state["last_scan"] = "2026-01-01T00:00:00+00:00"
            save_state(state, state_dir / name)
    return root


def _zone_args(**overrides) -> SimpleNamespace:
    args = {
        "zone_path": "src/notes.txt",
        "zone_value": "vendor",
        "attest": ATTEST,
        "lang": None,
        "path": ".",
        "state": None,
        "command": "zone",
        # No injected runtime: state-path resolution is what is under test.
        "runtime": None,
    }
    args.update(overrides)
    return SimpleNamespace(**args)


def _adopt_args(**overrides) -> SimpleNamespace:
    args = {
        "zone_path": "src/notes.txt",
        "attest": ATTEST,
        "lang": None,
        "path": ".",
        "state": None,
        "command": "zone",
        "runtime": None,
    }
    args.update(overrides)
    return SimpleNamespace(**args)


def _zone_project_entries(operator_path: Path, root: Path) -> dict:
    """The current project's bucket in the version-2 operator envelope."""
    envelope = json.loads(operator_path.read_text(encoding="utf-8"))[
        "zone_overrides"
    ]
    return envelope["projects"].get(canonical_project_key(project_root=root), {})


def _exclude_args(**overrides) -> SimpleNamespace:
    args = {
        "pattern": "vendor/**",
        "attest": ATTEST,
        "lang": None,
        "path": ".",
        "state": None,
        "command": "exclude",
        "runtime": None,
    }
    args.update(overrides)
    return SimpleNamespace(**args)


def _config_args(**overrides) -> SimpleNamespace:
    args = {
        "config_key": "exclude",
        "config_value": "vendor/**",
        "attest": ATTEST,
        "attest_from": None,
        "lang": None,
        "path": ".",
        "state": None,
        "command": "config",
        "runtime": None,
    }
    args.update(overrides)
    return SimpleNamespace(**args)


def _suppress_args(**overrides) -> SimpleNamespace:
    args = {
        "pattern": "unused::*",
        "attest": ATTEST,
        "lang": None,
        "path": ".",
        "state": None,
        "command": "suppress",
        "runtime": None,
    }
    args.update(overrides)
    return SimpleNamespace(**args)


def _audit_log(state_file: Path) -> list[dict]:
    return json.loads(state_file.read_text(encoding="utf-8")).get(
        "attestation_log", []
    )


@_LEVER_MODULES
def test_attested_lever_recorder_lives_in_one_module(module) -> None:
    """No second convention: the audit append exists exactly once.

    Modelled on the ``_strip_ansi`` source guard in
    ``test_triage_terminal_diagnostic_sanitization.py``: the symbol is gone
    from the module's source *and* its namespace, and the canonical function
    is the one imported.
    """
    source = Path(module.__file__).read_text(encoding="utf-8")

    assert "_record_attested_lever" not in source, (
        f"{module.__name__} grew its own audit recorder again"
    )
    assert not hasattr(module, "_record_attested_lever")
    canonical = getattr(attestation_mod, "record_attested_lever", None)
    assert canonical is not None, "the canonical recorder is missing"
    assert getattr(module, "record_attested_lever", None) is canonical, (
        f"{module.__name__} must import record_attested_lever "
        "from helpers/attestation"
    )


def test_every_lever_records_one_entry_when_state_path_is_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The filed divergence: >1 ``state-*.json``, no language -> state_path=None.

    ``exclude`` recorded through its ``get_state_file()`` fallback while the
    other two hit the silent ``None`` guard. All three now resolve the same
    way inside the canonical recorder, so the same signed statement is durable
    on every route — and exactly once.
    """
    root = _project(
        tmp_path,
        monkeypatch,
        "state.json",
        "state-python.json",
        "state-typescript.json",
    )
    monkeypatch.setenv(
        "AMUSSIS_OPERATOR_CONFIG", str(tmp_path / "operator.json")
    )

    zone_mod._zone_set(_zone_args())
    exclude_mod.cmd_exclude(_exclude_args())
    config_cmd._config_set(_config_args())

    entries = _audit_log(root / ".amussis" / "state.json")
    assert [entry["command"] for entry in entries] == [
        "zone set",
        "exclude",
        "config set exclude",
    ]
    # The inverse direction must be impossible by construction: a scope change
    # can never persist with an empty attestation_log, because the record is
    # written before the lever.
    for entry in entries:
        assert set(entry) == {
            "timestamp",
            "scan_at",
            "command",
            "pattern",
            "attestation",
            "affected",
        }
        assert entry["attestation"] == ATTEST
        # ``timestamp`` is the wall-clock time the row was written;
        # ``scan_at`` carries the repository-controlled ``last_scan`` the
        # attestation pertains to. The two must not be conflated.
        assert entry["scan_at"] == "2026-01-01T00:00:00+00:00"
        assert entry["timestamp"] != entry["scan_at"]
        datetime.fromisoformat(entry["timestamp"])


def test_no_state_file_warns_and_never_creates_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Never silent, never creating.

    A pre-scan lever is legitimate (excluding a vendored directory before the
    first scan is a recommended flow), so the lever still applies — but the
    unrecorded attestation is surfaced on stderr, and no ``state.json`` is
    manufactured to hold it: creating one would flip the "no scans yet"
    refusals that key on the file's existence and stamp a null ``last_scan``
    on the entry.
    """
    root = _project(tmp_path, monkeypatch)
    state_dir = root / ".amussis"

    zone_mod._zone_set(_zone_args())

    err = capsys.readouterr().err
    assert "attestation" in err
    assert "audit record" in err
    assert "amussis scan" in err, "the notice has to name the remedy"

    config = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
    assert "zone_overrides" not in config, (
        "the override is operator-scoped: the project file must not carry it"
    )
    assert config["needs_rescan"] is True

    operator = json.loads(
        (tmp_path / "operator.json").read_text(encoding="utf-8")
    )
    assert _zone_project_entries(tmp_path / "operator.json", root) == {
        "src/notes.txt": "vendor"
    }, "the lever still applies — it lands in the current project's bucket"
    assert operator["zone_overrides"]["version"] == 2
    assert operator["zone_overrides"]["global"] == {}

    assert not (state_dir / "state.json").exists(), (
        "a state file was created just to hold the audit entry"
    )
    assert list(state_dir.glob("state-*.json")) == []


def test_failed_config_write_leaves_audit_but_no_lever_and_no_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit before the marker+lever write (the ``zone set`` single-save shape).

    ``.amussis/config.json`` is turned into a directory, so the atomic
    rename fails with a genuine ``OSError`` — nothing is mocked. The audit
    entry must already be on disk (a truthful record of an attested attempt)
    while neither the override nor the ``needs_rescan`` marker ever lands:
    the dangerous direction — a moved lever with no record — is impossible.
    """
    root = _project(
        tmp_path,
        monkeypatch,
        "state.json",
        "state-python.json",
        "state-typescript.json",
    )
    blocker = root / ".amussis" / "config.json"
    blocker.mkdir()

    with pytest.raises(CommandError):
        zone_mod._zone_set(_zone_args())

    entries = _audit_log(root / ".amussis" / "state.json")
    assert [entry["command"] for entry in entries] == ["zone set"]
    assert entries[0]["pattern"] == "src/notes.txt"
    # The config path is still the directory the fixture made: the failed
    # save replaced nothing, so no override and no needs_rescan reached disk.
    assert blocker.is_dir(), "the failed save still replaced the config"
    assert not (tmp_path / "operator.json").exists(), (
        "the operator lever was written before the marker landed"
    )


def test_failed_operator_write_leaves_audit_and_disclosure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit -> marker -> lever on the three-write operator-scope shape.

    ``AMUSSIS_OPERATOR_CONFIG`` points at a *directory*, so the deliberate
    in-tree refusal does not apply and ``os.replace`` raises a genuine
    ``OSError`` — again nothing is mocked. The audit entry and the
    ``needs_rescan`` disclosure both landed before the lever write; the
    pattern itself never did.
    """
    root = _project(
        tmp_path,
        monkeypatch,
        "state.json",
        "state-python.json",
        "state-typescript.json",
    )
    operator_dir = tmp_path / "operator-config"
    operator_dir.mkdir()
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_dir))

    with pytest.raises(CommandError) as excinfo:
        exclude_mod.cmd_exclude(_exclude_args())
    assert excinfo.value.exit_code == 1

    entries = _audit_log(root / ".amussis" / "state.json")
    assert [entry["command"] for entry in entries] == ["exclude"]
    assert entries[0]["pattern"] == "vendor/**"

    config = json.loads(
        (root / ".amussis" / "config.json").read_text(encoding="utf-8")
    )
    assert config["needs_rescan"] is True, (
        "an ambiguous write has to disclose staleness, not hide it"
    )
    assert not list(operator_dir.iterdir()), "the lever still moved"


def test_zone_failed_operator_write_leaves_audit_and_disclosure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The zone lever is operator-scoped, with the same audit -> marker -> lever order.

    ``AMUSSIS_OPERATOR_CONFIG`` points at a directory, so the deliberate
    in-tree refusal does not apply and the atomic write fails with a genuine
    ``OSError``. The audit entry and ``needs_rescan`` landed before the lever;
    the override reached neither the project config nor the operator target.
    """
    root = _project(
        tmp_path,
        monkeypatch,
        "state.json",
        "state-python.json",
        "state-typescript.json",
    )
    operator_dir = tmp_path / "operator-config"
    operator_dir.mkdir()
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_dir))

    with pytest.raises(CommandError) as excinfo:
        zone_mod._zone_set(_zone_args())
    assert excinfo.value.exit_code == 1

    entries = _audit_log(root / ".amussis" / "state.json")
    assert [entry["command"] for entry in entries] == ["zone set"]
    assert entries[0]["pattern"] == "src/notes.txt"

    config = json.loads(
        (root / ".amussis" / "config.json").read_text(encoding="utf-8")
    )
    assert config["needs_rescan"] is True
    assert "zone_overrides" not in config, (
        "the project config is not a second place for the operator lever"
    )
    assert not list(operator_dir.iterdir()), "the lever still moved"


def test_zone_adopt_audits_before_the_project_scoped_lever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``zone adopt`` moves a global entry with the same audit-first order.

    The adopted zone is finding-removing (``vendor``), so the gate applies:
    the signed statement is durable before the global entry leaves and the
    project bucket gains it. ``needs_rescan`` marks this project stale
    because the next scan must rebuild its zone map.
    """
    root = _project(
        tmp_path,
        monkeypatch,
        "state.json",
        "state-python.json",
        "state-typescript.json",
    )
    operator = tmp_path / "operator.json"
    operator.write_text(
        json.dumps({"zone_overrides": {"src/notes.txt": "vendor"}}),
        encoding="utf-8",
    )

    zone_mod._zone_adopt(_adopt_args())

    entries = _audit_log(root / ".amussis" / "state.json")
    assert [entry["command"] for entry in entries] == ["zone adopt"]
    assert entries[0]["pattern"] == "src/notes.txt"
    assert entries[0]["attestation"] == ATTEST

    config = json.loads(
        (root / ".amussis" / "config.json").read_text(encoding="utf-8")
    )
    assert config["needs_rescan"] is True
    envelope = json.loads(operator.read_text(encoding="utf-8"))["zone_overrides"]
    assert envelope["version"] == 2
    assert envelope["global"] == {}
    assert _zone_project_entries(operator, root) == {"src/notes.txt": "vendor"}


def test_zone_adopt_failed_lever_still_leaves_audit_and_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The audit and ``needs_rescan`` land before the operator write fails.

    The operator document is valid and readable, so the adopt pre-flight sees
    the global entry; the sidecar lock path is a directory, so the atomic
    write raises a genuine ``CommandError`` after the audit entry and the
    marker. The global entry never moved, and the record of the attested
    attempt remains.
    """
    root = _project(
        tmp_path,
        monkeypatch,
        "state.json",
        "state-python.json",
        "state-typescript.json",
    )
    operator = tmp_path / "operator.json"
    operator.write_text(
        json.dumps({"zone_overrides": {"src/notes.txt": "vendor"}}),
        encoding="utf-8",
    )
    (tmp_path / "operator.json.lock").mkdir()

    with pytest.raises(CommandError):
        zone_mod._zone_adopt(_adopt_args())

    entries = _audit_log(root / ".amussis" / "state.json")
    assert [entry["command"] for entry in entries] == ["zone adopt"]
    assert entries[0]["pattern"] == "src/notes.txt"

    config = json.loads(
        (root / ".amussis" / "config.json").read_text(encoding="utf-8")
    )
    assert config["needs_rescan"] is True
    assert json.loads(operator.read_text(encoding="utf-8"))["zone_overrides"] == {
        "src/notes.txt": "vendor"
    }, "the global entry moved before the failed write"


# ── suppress: the same rule from the other direction ─────────────────────────


def test_suppress_never_manufactures_a_state_document_for_the_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The inverse hole: ``suppress`` used to *create* a state file to hold the row.

    ``cmd_suppress`` passed ``runtime.state_path`` straight into
    ``mutate_state_or_exit``; a ``None`` (no ``--state``, no detected
    language, no single ``state-*.json``) fell through to
    ``_default_state_file()`` and ``mutate_state`` created
    ``.amussis/state.json`` carrying nothing but the attestation row —
    flipping every "no scans yet" existence check and stamping a null
    ``last_scan`` on a human attestation. The ignore pattern still lands — in
    the operator config — and applies on the next scan, but only the canonical
    recorder may answer the missing-state case, and it never creates.
    """
    root = _project(tmp_path, monkeypatch)
    state_dir = root / ".amussis"

    suppress_mod.cmd_suppress(_suppress_args())

    err = capsys.readouterr().err
    assert "audit record" in err
    assert "amussis scan" in err, "the notice has to name the remedy"

    config = json.loads(
        (state_dir / "config.json").read_text(encoding="utf-8")
    )
    assert "ignore" not in config, (
        "the pattern is operator-scoped: the project file must not carry it"
    )
    assert config["needs_rescan"] is True

    operator = json.loads(
        (tmp_path / "operator.json").read_text(encoding="utf-8")
    )
    assert "unused::*" in operator["ignore"], (
        "the lever still applies — the pattern lands in the operator config"
    )

    assert not (state_dir / "state.json").exists(), (
        "a state file was manufactured just to hold the audit row"
    )
    assert list(state_dir.glob("state-*.json")) == []


def test_suppress_with_a_typed_missing_state_also_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """An explicit ``--state <missing>`` is the same arm.

    The typed path is addressable (state-shaped name inside ``.amussis``),
    so the command runs — but the mutator must not manufacture the document:
    pre-fix ``mutate_state`` created exactly the file the operator typed.
    """
    root = _project(tmp_path, monkeypatch)
    missing = root / ".amussis" / "state.json"

    suppress_mod.cmd_suppress(_suppress_args(state=str(missing)))

    err = capsys.readouterr().err
    assert "audit record" in err
    assert not missing.exists(), (
        "the typed state file was created just to hold the audit row"
    )
    assert list((root / ".amussis").glob("state-*.json")) == []


def test_suppress_mutates_the_resolved_default_with_remove_and_audit_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``state_path=None`` resolves the default — remove and audit land together.

    With several ``state-*.json`` files present ``state_path`` returns
    ``None``; the default ``state.json`` exists, so the suppression has to
    run there — the matching issue suppressed and the audit row appended in
    one transaction, with no other state file touched.
    """
    root = _project(
        tmp_path,
        monkeypatch,
        "state.json",
        "state-python.json",
        "state-typescript.json",
    )
    state_file = root / ".amussis" / "state.json"
    issue = make_issue(
        "unused", "vendor/lib.py", "lib", tier=2,
        confidence="high", summary="dead import",
    )
    doc = json.loads(state_file.read_text(encoding="utf-8"))
    doc["work_items"] = {issue["id"]: issue}
    state_file.write_text(json.dumps(doc), encoding="utf-8")

    suppress_mod.cmd_suppress(_suppress_args(pattern="unused::*"))

    after = json.loads(state_file.read_text(encoding="utf-8"))
    assert after["work_items"][issue["id"]]["suppressed"] is True
    entry = after["attestation_log"][-1]
    assert entry["command"] == "suppress"
    assert entry["pattern"] == "unused::*"
    assert entry["affected"] == 1
    assert entry["scan_at"] == "2026-01-01T00:00:00+00:00"
    datetime.fromisoformat(entry["timestamp"])
    assert entry["timestamp"] != "2026-01-01T00:00:00+00:00"
    for name in ("state-python.json", "state-typescript.json"):
        sibling = json.loads(
            (root / ".amussis" / name).read_text(encoding="utf-8")
        )
        assert sibling.get("attestation_log") in (None, []), (
            f"{name} was mutated for the default's audit row"
        )


def test_suppress_orders_marker_audit_lever_so_neither_failure_direction_hides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three writes in a fixed order, each failure direction erring toward stale.

    ``suppress`` used to write the ignore pattern and ``needs_rescan`` in one
    save *before* the state transaction, so a failed state write left a
    persisted suppression with no audit row — the hole
    ``record_attested_lever`` exists to close. Moving both config writes after
    the mutate fixed that but inverted the other direction: a failed config
    save would leave the prune on disk with no staleness marker, and the
    published score would read as fresh. The order is therefore
    marker -> score move + audit -> lever, and this pin holds all three
    outcomes at once: the marker survived, the audit row landed with the
    prune, and the pattern that would honour it on the next scan did not.
    """
    root = _project(tmp_path, monkeypatch, "state.json")
    state_file = root / ".amussis" / "state.json"
    config_path = root / ".amussis" / "config.json"

    marker_writes: list[int] = []
    real_save = suppress_mod.save_config_or_exit

    def _count_marker(config):
        marker_writes.append(1)
        real_save(config)

    monkeypatch.setattr(suppress_mod, "save_config_or_exit", _count_marker)

    def _deny_lever(_mutator):
        raise CommandError("simulated lever-write failure")

    monkeypatch.setattr(
        suppress_mod.config_mod, "mutate_operator_config", _deny_lever
    )

    with pytest.raises(CommandError):
        suppress_mod.cmd_suppress(_suppress_args())

    assert len(marker_writes) == 1, (
        "exactly one project write (the staleness marker); the lever is a "
        "separate operator-config write"
    )

    on_disk = json.loads(config_path.read_text(encoding="utf-8"))
    assert on_disk.get("needs_rescan") is True, (
        "the persisted score move must never lose its staleness marker"
    )
    assert "ignore" not in on_disk, (
        "a failed lever write must not leave the pattern behind"
    )

    entry = _audit_log(state_file)[-1]
    assert entry["command"] == "suppress", (
        "the score move persisted, so the attestation is on record with it"
    )


def test_suppress_failed_operator_write_leaves_audit_and_disclosure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same arm with a genuine ``OSError`` instead of a mocked refusal.

    The operator write target is a directory, so the atomic save raises and the
    command exits 1. The prune, the audit row and ``needs_rescan`` are already
    durable — the direction that must never invert is a moved suppression with
    no record, and the pattern itself reached neither file.
    """
    root = _project(tmp_path, monkeypatch, "state.json")
    state_file = root / ".amussis" / "state.json"
    operator_dir = tmp_path / "operator-config"
    operator_dir.mkdir()
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_dir))

    with pytest.raises(CommandError) as excinfo:
        suppress_mod.cmd_suppress(_suppress_args())
    assert excinfo.value.exit_code == 1

    on_disk = json.loads(
        (root / ".amussis" / "config.json").read_text(encoding="utf-8")
    )
    assert on_disk["needs_rescan"] is True
    assert "ignore" not in on_disk

    entry = _audit_log(state_file)[-1]
    assert entry["command"] == "suppress"
    assert not list(operator_dir.iterdir()), "the lever still moved"
