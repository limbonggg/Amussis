"""Tests for state and data-integrity invariants.

Covers, by area:

* logging is configured and reachable
* load-path repair: repairable documents are repaired and reported,
  unrepairable ones are quarantined instead of overwritten
* write path: durable atomic writes, atomic backups, one backup per
  transaction, ``mutate_state`` / ``mutate_plan`` as the only
  read-modify-write door
* scoring semantics: a detector with findings but no denominator is
  scored conservatively instead of silently ignored
"""

from __future__ import annotations

from amussis.engine._state import persistence as state_persistence

import argparse
import json
import logging
from pathlib import Path

import pytest

import amussis.app.commands.plan.repair_state as repair_state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.base.discovery import file_paths
from amussis.base.exception_sets import CommandError, ForwardIncompatibleWriteRefused
from amussis.base.output import logging_setup
from amussis.engine._plan import persistence as plan_persistence
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    STATE_MIGRATIONS,
    empty_state,
    ensure_state_defaults,
    migrate_state_keys,
    migrate_state_version,
    repair_state_document,
    validate_work_item,
)
from amussis.state_io import load_state, mutate_state, save_state


def _item(item_id: str, **overrides) -> dict:
    base = {
        "id": item_id,
        "detector": "unused_import",
        "tier": 2,
        "status": "open",
        "file": "a.py",
        "confidence": "high",
        "summary": "s",
    }
    base.update(overrides)
    return base


def _complete_potential(value: int) -> dict:
    """A complete v6 headline record (eligible measured evidence)."""
    return {
        "value": value,
        "unit": "check",
        "scope": "project",
        "scan": "2026-01-01T00:00:00+00:00",
        "complete": True,
        "scoped": None,
    }


def _write(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload))


def _quarantined(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob("state.json.corrupted*"))


class TestLoggingConfigured:
    def test_configure_logging_attaches_one_stderr_handler(self):
        logging_setup.configure_logging()
        package_logger = logging.getLogger("amussis")
        assert len(package_logger.handlers) == 1
        assert package_logger.level == logging.WARNING
        assert package_logger.propagate is False

    def test_configure_logging_is_idempotent(self):
        logging_setup.configure_logging()
        logging_setup.configure_logging()
        logging_setup.configure_logging(verbose=True)
        assert len(logging.getLogger("amussis").handlers) == 1

    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [({}, logging.WARNING), ({"verbose": True}, logging.DEBUG), ({"quiet": True}, logging.ERROR)],
    )
    def test_levels(self, kwargs, expected):
        logging_setup.configure_logging(**kwargs)
        assert logging.getLogger("amussis").level == expected

    def test_warning_from_state_path_is_not_lost(self, tmp_path):
        """A repair warning must reach a handler, not just lastResort."""
        logging_setup.configure_logging()
        records: list[logging.LogRecord] = []

        class _Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        package_logger = logging.getLogger("amussis")
        package_logger.addHandler(_Capture())
        try:
            path = tmp_path / "state.json"
            _write(
                path,
                {"version": CURRENT_VERSION, "work_items": {"a": _item("a", tier="3")}},
            )
            load_state(path)
        finally:
            package_logger.handlers = [
                h for h in package_logger.handlers if not isinstance(h, _Capture)
            ]

        assert any("Repaired state" in record.getMessage() for record in records)


class TestLoadPathRepair:
    def test_string_tier_is_coerced_and_reported(self, tmp_path, capsys):
        path = tmp_path / "state.json"
        _write(path, {"version": CURRENT_VERSION, "work_items": {"a": _item("a", tier="2")}})

        state = load_state(path)

        assert state["work_items"]["a"]["tier"] == 2
        stderr = capsys.readouterr().err
        assert "tier" in stderr
        assert path.exists()
        assert _quarantined(tmp_path)
        assert '"tier": "2"' in _quarantined(tmp_path)[0].read_text()

    def test_id_mismatch_is_rekeyed_not_dropped(self, tmp_path):
        path = tmp_path / "state.json"
        _write(
            path,
            {
                "version": CURRENT_VERSION,
                "work_items": {"wrong_key": _item("real-id")},
            },
        )

        state = load_state(path)

        assert list(state["work_items"]) == ["real-id"]
        assert state["work_items"]["real-id"]["id"] == "real-id"

    def test_duplicate_id_target_keeps_map_key(self, tmp_path):
        path = tmp_path / "state.json"
        _write(
            path,
            {
                "version": CURRENT_VERSION,
                "work_items": {
                    "a": _item("a"),
                    "b": _item("a"),
                },
            },
        )

        state = load_state(path)

        assert sorted(state["work_items"]) == ["a", "b"]
        assert state["work_items"]["b"]["id"] == "b"

    def test_unrepairable_item_is_dropped_and_reported(self, tmp_path, capsys):
        """A non-dict record cannot be repaired; it must be dropped *visibly*."""
        path = tmp_path / "state.json"
        _write(
            path,
            {
                "version": CURRENT_VERSION,
                "work_items": {"good": _item("good"), "junk": "not-a-dict"},
            },
        )

        state = load_state(path)

        assert list(state["work_items"]) == ["good"]
        assert "dropped" in capsys.readouterr().err

    def test_clean_state_produces_no_report(self, tmp_path, capsys):
        path = tmp_path / "state.json"
        _write(path, {"version": CURRENT_VERSION, "work_items": {"a": _item("a")}})

        load_state(path)

        assert "repaired" not in capsys.readouterr().err.lower()
        assert _quarantined(tmp_path) == []

    def test_unparseable_state_is_quarantined_not_overwritten(self, tmp_path, capsys):
        """Corrupt bytes are preserved in a sibling copy, never overwritten.

        The original keeps its path here: ``tmp_path/state.json`` is the legacy
        flat shape, outside the tool's ``.amussis`` directory, so the file is
        not ours to move (see :func:`_is_tool_owned_state_file`).  What the next
        save cannot destroy is the *evidence*, and a copy secures that as well as
        a rename does.
        """
        path = tmp_path / "state.json"
        path.write_text("{ this is not json")

        state = load_state(path)

        assert state["work_items"] == {}
        assert "corrupted" in capsys.readouterr().err.lower()
        assert path.exists()
        assert path.read_text() == "{ this is not json"
        assert _quarantined(tmp_path)[0].read_text() == "{ this is not json"

    def test_deeply_nested_state_degrades_instead_of_crashing(self, tmp_path, capsys):
        """A pathologically nested state file is corrupt, not a traceback.

        ``json.loads`` raises ``RecursionError`` on deep nesting -- it is a
        ``RuntimeError``, not a ``ValueError`` -- so the load path's parse
        catch must name it or the recovery order never runs.
        """
        path = tmp_path / "state.json"
        path.write_text("[" * 200_000 + "]" * 200_000)

        state = load_state(path)

        assert state["work_items"] == {}
        assert "corrupted" in capsys.readouterr().err.lower()
        assert path.exists()
        assert _quarantined(tmp_path)[0].read_text() == "[" * 200_000 + "]" * 200_000

    def test_deeply_nested_backup_degrades_instead_of_crashing(self, tmp_path, capsys):
        """The backup door is the same parse exchange: deep nesting is corrupt.

        A corrupt primary sends the loader to ``state.json.bak``; when the
        backup itself is pathologically nested, ``json.loads`` raises
        ``RecursionError`` and the recovery order must still finish at fresh
        start, never a traceback.
        """
        path = tmp_path / "state.json"
        path.write_text("{ this is not json")
        backup = tmp_path / "state.json.bak"
        backup.write_text("[" * 200_000 + "]" * 200_000)

        state = load_state(path)

        assert state["work_items"] == {}
        assert "corrupted" in capsys.readouterr().err.lower()

    def test_state_in_the_state_directory_is_renamed_not_copied(self, tmp_path):
        """Inside ``.amussis`` the grant is still a rename.

        The narrowing must not cost the protection it was written alongside:
        a file the tool wrote is moved away, so the next save meets an absent
        path rather than a corrupt one.
        """
        directory = tmp_path / ".amussis"
        directory.mkdir()
        path = directory / "state.json"
        path.write_text("{ this is not json")

        load_state(path)

        assert not path.exists()
        assert (directory / "state.json.corrupted").read_text() == "{ this is not json"

    def test_a_symlinked_state_file_is_copied_not_renamed(self, tmp_path):
        """A link archives bytes, not the pointer — the archive must be real.

        ``state.json -> payload.json`` inside the state dir resolved to a
        tool-looking file, so the corrupt-state path used to ``rename`` the
        *link*: ``state.json.corrupted`` stayed a live symlink the repository
        could rewrite or delete while the log claimed its bytes "have been
        preserved for inspection". A link is by construction not a file this
        tool wrote — its writers replace links, never leave one — so the
        case routes to the copy arm and the archive holds real content.
        """
        directory = tmp_path / ".amussis"
        directory.mkdir()
        payload = directory / "payload.json"
        payload.write_text("{ this is not json")
        link = directory / "state.json"
        link.symlink_to(payload)

        load_state(link)

        archive = directory / "state.json.corrupted"
        assert archive.exists()
        assert not archive.is_symlink(), (
            "the archive is the pointer, not the bytes it was claimed to preserve"
        )
        assert archive.read_text() == "{ this is not json"
        assert link.is_symlink()

    def test_state_shaped_name_elsewhere_keeps_its_path(self, tmp_path):
        """A state-shaped *name* is no licence to move a file.

        ``scratch/state-foo.json`` is indistinguishable from our own state by
        name alone, and renaming it takes a path away from whoever put it
        there -- the loss the ownership gate exists to prevent.  Bytes are
        preserved by copy instead.
        """
        directory = tmp_path / "scratch"
        directory.mkdir()
        path = directory / "state-foo.json"
        path.write_text("{ this is not json")

        load_state(path)

        assert path.exists()
        assert path.read_text() == "{ this is not json"
        assert (directory / "state-foo.json.corrupted").read_text() == "{ this is not json"

    def test_second_corruption_gets_a_unique_quarantine_name(self, tmp_path):
        """Windows rename onto an existing file used to fail silently."""
        path = tmp_path / "state.json"

        path.write_text("{ first corruption")
        load_state(path)
        path.write_text("{ second corruption")
        load_state(path)

        names = [p.name for p in _quarantined(tmp_path)]
        assert len(names) == 2
        assert len(set(names)) == 2

    def test_backup_recovery_preserves_the_corrupt_primary(self, tmp_path):
        """Recovery must keep the corrupt bytes the next write will replace.

        The primary used to be left at its path and silently overwritten by the
        next save, which also rotated the corrupt bytes over the good backup.
        """
        path = tmp_path / "state.json"
        path.write_text("{ broken")
        _write(tmp_path / "state.json.bak", {"version": CURRENT_VERSION, "work_items": {}})

        state = load_state(path)

        assert state["version"] == CURRENT_VERSION
        assert path.exists()
        quarantined = _quarantined(tmp_path)
        assert quarantined
        assert quarantined[0].read_text() == "{ broken"


class TestVersionLadder:
    def test_old_version_is_advanced_by_the_ladder(self, tmp_path):
        path = tmp_path / "state.json"
        _write(path, {"version": 1, "work_items": {"a": _item("a")}})

        assert load_state(path)["version"] == CURRENT_VERSION

    def test_ladder_is_the_only_thing_that_stamps_the_version(self):
        state = {"version": 1, "work_items": {}}
        report = migrate_state_version(state)
        assert state["version"] == CURRENT_VERSION
        assert report.start == 1
        assert report.applied

    def test_ladder_is_idempotent(self):
        state = {"version": 1, "work_items": {}}
        migrate_state_version(state)
        first = state["version"]
        assert migrate_state_version(state).applied == []
        assert state["version"] == first

    def test_version_zero_is_migrated_instead_of_quarantined(self, tmp_path):
        """A file that declares v0 must advance, not become a dead end."""
        state = {"version": 0, "work_items": {}}
        report = migrate_state_version(state)
        assert state["version"] == CURRENT_VERSION
        assert report.start == 0
        assert report.applied

    def test_version_zero_file_loads_without_losing_records(self, tmp_path):
        path = tmp_path / "state.json"
        _write(path, {"version": 0, "issues": {"a": _item("a")}})

        state = load_state(path)

        assert state["version"] == CURRENT_VERSION
        assert "a" in state["work_items"]
        assert not (tmp_path / "state.json.corrupted").exists()

    def test_unknown_version_raises(self):
        with pytest.raises(ValueError, match="no state migration path"):
            migrate_state_version({"version": -1, "work_items": {}})

    def test_every_migration_targets_a_registered_version(self):
        for step in STATE_MIGRATIONS:
            assert step.from_version < step.to_version

    def test_migrate_keys_promotes_a_legacy_payload_into_an_empty_slot(self):
        """``{"work_items": None}`` must not discard a legacy ``issues`` map.

        ``_rename_key`` used to drop the legacy payload whenever the canonical
        key merely existed, so a file that stored ``work_items: None`` lost
        every finding it carried under ``issues`` — the m3/m4 shape.
        """
        state = {"work_items": None, "issues": {"a": _item("a")}}

        migrate_state_keys(state)

        assert state["work_items"] == {"a": _item("a")}
        assert "issues" not in state

    def test_migrate_keys_never_overwrites_real_canonical_data(self):
        """A present canonical value wins, including a real ``0`` count."""
        state = {
            "work_items": {"a": _item("a")},
            "issues": {"stale": _item("stale")},
            "dimension_scores": {"d": {"failing": 0, "issues": 3}},
        }

        migrate_state_keys(state)

        assert set(state["work_items"]) == {"a"}
        assert "issues" not in state
        assert state["dimension_scores"]["d"] == {"failing": 0}

    def test_migrate_keys_promotes_a_legacy_map_into_an_empty_container(self):
        """``{"work_items": {}}`` carries no data; the legacy map is the copy."""
        state = {"work_items": {}, "issues": {"a": _item("a")}}

        migrate_state_keys(state)

        assert state["work_items"] == {"a": _item("a")}
        assert "issues" not in state

    def test_migrate_keys_tolerates_a_non_dict_dimension_scores(self):
        """A non-dict ``dimension_scores`` must not raise during migration.

        ``.values()`` on a list/int/None raised ``AttributeError``, which the
        load path caught as an invalid document and quarantined — losing the
        work items in the same file. The ``scan_history`` guard below already
        exists for exactly this shape.
        """
        for bad in ([], 7, None):
            state = {
                "version": 1,
                "work_items": {"a": _item("a")},
                "dimension_scores": bad,
            }

            migrate_state_keys(state)

            assert state["work_items"] == {"a": _item("a")}


    def test_newer_version_loads_read_only_and_refuses_to_save(self, tmp_path, capsys):
        path = tmp_path / "state.json"
        payload = dict(empty_state())
        payload["version"] = CURRENT_VERSION + 1
        payload["future_field"] = {"kept": True}
        _write(path, payload)

        state = load_state(path)

        assert state.get("_forward_incompatible") is True
        assert state["future_field"] == {"kept": True}
        assert "newer than supported" in capsys.readouterr().err
        with pytest.raises(ValueError, match="read-only"):
            save_state(state, path)
        assert json.loads(path.read_text())["version"] == CURRENT_VERSION + 1

    def test_newer_version_with_a_resumable_plan_stays_read_only(self, tmp_path, capsys):
        """A newer file must not be rebuilt from the plan and then written back.

        ``load_state`` wraps the read-only load in the plan-recovery helper, and
        that helper's ``has_saved_plan_without_scan`` branch rebuilds from
        ``empty_state()``.  The rebuild discarded the read-only marker, so
        ``save_state`` saw an ordinary version-3 state and overwrote the
        version-4 file — destroying the fields this version cannot parse, which
        is the exact damage the read-only load exists to prevent, one line after
        stderr told the user "saving over it is refused".  It also handed back a
        plan-derived empty state, so the user's newer data was gone from memory
        too.
        """
        path = tmp_path / "state.json"
        payload = dict(empty_state())
        payload["version"] = CURRENT_VERSION + 1
        payload["future_field"] = {"kept": True}
        _write(path, payload)

        plan = plan_persistence.document.empty_plan()
        plan["queue_order"] = ["i1"]
        (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        assert plan_persistence.load_plan(tmp_path / "plan.json")["queue_order"] == ["i1"]

        state = load_state(path)

        assert state.get("_forward_incompatible") is True
        assert state["version"] == CURRENT_VERSION + 1
        assert state["future_field"] == {"kept": True}
        assert "newer than supported" in capsys.readouterr().err
        with pytest.raises(ValueError, match="read-only"):
            save_state(state, path)
        on_disk = json.loads(path.read_text())
        assert on_disk["version"] == CURRENT_VERSION + 1
        assert on_disk["future_field"] == {"kept": True}

    def test_unusable_newer_payload_is_still_read_only(self, tmp_path, monkeypatch):
        """The normalize-failure fallback keeps the refusal, not just the file.

        When a newer payload cannot even be defaulted, the load returns
        ``empty_state()``.  Unflagged, that reads to the writer as a fresh
        project, so the next save would downgrade the file.  No current payload
        shape reaches this branch — ``ensure_state_defaults`` coerces every
        wrong-typed field and contains no ``raise`` — so the branch is driven by
        patching it to fail.  The contract is "whatever the reason the payload
        was rejected, a newer FILE stays read-only".
        """
        path = tmp_path / "state.json"
        payload = dict(empty_state())
        payload["version"] = CURRENT_VERSION + 1
        payload["future_field"] = {"kept": True}
        _write(path, payload)

        def _undefaultable(_state, **_kwargs):
            raise ValueError("cannot default this payload")

        monkeypatch.setattr(state_persistence, "ensure_state_defaults", _undefaultable)

        state = load_state(path)

        assert state.get("_forward_incompatible") is True
        with pytest.raises(ValueError, match="read-only"):
            save_state(state, path)
        assert json.loads(path.read_text())["version"] == CURRENT_VERSION + 1


    def test_write_door_refuses_a_newer_state_as_a_command_error(self, tmp_path):
        """A forward-incompatible state fails the door as a typed error.

        ``ValueError`` alone reaches library catches, but the CLI funnel only
        maps ``CommandError`` to an exit code.  The refusal is both so a
        degrading caller still works and the command exits 3.
        """
        path = tmp_path / "state.json"
        payload = dict(empty_state())
        payload["version"] = CURRENT_VERSION + 1
        payload["future_field"] = {"kept": True}
        _write(path, payload)
        before = path.read_bytes()

        with pytest.raises(ForwardIncompatibleWriteRefused) as excinfo:
            mutate_state(lambda state: state.__setitem__("scan_count", 9), path)

        error = excinfo.value
        assert isinstance(error, CommandError)
        assert isinstance(error, ValueError)
        assert error.code == "forward-incompatible-write"
        assert error.exit_code == 3
        assert str(CURRENT_VERSION + 1) in error.message
        assert path.read_bytes() == before

    def test_newer_backup_is_loaded_read_only_not_accepted(self, tmp_path):
        """A backup from the future must not be accepted as a compatible state.

        The backup branch normalised and migrated whatever version it found, so
        a newer backup was silently downgraded and every later write persisted
        that downgrade.  It must come back read-only, exactly like the primary.
        """
        path = tmp_path / "state.json"
        backup = tmp_path / "state.json.bak"
        path.write_text("{ this is not json")
        payload = dict(empty_state())
        payload["version"] = CURRENT_VERSION + 1
        payload["future_field"] = {"kept": True}
        _write(backup, payload)
        before_primary = path.read_bytes()
        before_backup = backup.read_bytes()

        state = load_state(path)

        assert state.get("_forward_incompatible") is True
        assert state["version"] == CURRENT_VERSION + 1
        assert state["future_field"] == {"kept": True}
        with pytest.raises(ForwardIncompatibleWriteRefused):
            mutate_state(lambda current: None, path)
        assert path.read_bytes() == before_primary
        assert backup.read_bytes() == before_backup

    def test_repair_state_refuses_a_newer_state_and_keeps_bytes(
        self, tmp_path, monkeypatch
    ):
        """The repair command must not rebuild over a newer document."""
        plan_path = tmp_path / "plan.json"
        plan_path.write_text(
            json.dumps(
                {
                    "version": 8,
                    "queue_order": ["review::src/foo.ts::abcd1234"],
                    "clusters": {},
                    "epic_triage_meta": {
                        "triage_stages": {"observe": {"report": "done"}}
                    },
                    "skipped": {},
                }
            )
        )
        state_path = tmp_path / "state.json"
        payload = dict(empty_state())
        payload["version"] = CURRENT_VERSION + 1
        payload["future_field"] = {"kept": True}
        _write(state_path, payload)
        before = state_path.read_bytes()

        runtime = CommandRuntime(
            config={}, state=load_state(state_path), state_path=state_path
        )
        monkeypatch.setattr(
            repair_state_mod, "command_runtime", lambda _args: runtime
        )

        with pytest.raises(ForwardIncompatibleWriteRefused) as excinfo:
            repair_state_mod.cmd_plan_repair_state(argparse.Namespace())

        assert excinfo.value.exit_code == 3
        assert excinfo.value.code == "forward-incompatible-write"
        assert state_path.read_bytes() == before

    def test_replace_state_keeps_the_forward_marker(self):
        """Adopting a rebuilt document must not launder a newer state."""
        state = {"version": CURRENT_VERSION + 1, "_forward_incompatible": True}

        repair_state_mod._replace_state(state, dict(empty_state()))

        assert state["_forward_incompatible"] is True


class TestRepairPrimitives:
    def test_validate_work_item_reports_each_problem(self):
        normalized = empty_state()
        normalized["work_items"] = {"a": _item("a")}
        ensure_state_defaults(normalized)
        assert validate_work_item("a", normalized["work_items"]["a"]) == []

        problems = validate_work_item("a", _item("b", tier=9))
        assert "id mismatch" in problems
        assert "invalid tier" in problems

    def test_repair_is_idempotent(self):
        state = {"work_items": {"a": _item("a", tier="3")}}
        first = repair_state_document(state)
        second = repair_state_document(state)
        assert first.changed()
        assert not second.changed()

    def test_work_items_of_never_returns_the_legacy_key(self):
        state = {"work_items": {"a": _item("a")}, "issues": {"b": _item("b")}}
        assert list(work_items_of(state)) == ["a"]
        assert work_items_of({}) == {}


class TestDurableWrites:
    def test_safe_write_text_fsyncs_when_durable(self, tmp_path, monkeypatch):
        calls: list[int] = []
        real_fsync = file_paths.os.fsync

        def spy(fd):
            calls.append(fd)
            return real_fsync(fd)

        monkeypatch.setattr(file_paths.os, "fsync", spy)
        target = tmp_path / "out.txt"
        file_paths.safe_write_text(target, "hello", durable=True)

        assert target.read_text() == "hello"
        assert calls, "durable=True must fsync the temp file before the rename"

    def test_safe_write_text_is_cheap_by_default(self, tmp_path, monkeypatch):
        calls: list[int] = []
        monkeypatch.setattr(file_paths.os, "fsync", lambda fd: calls.append(fd))
        file_paths.safe_write_text(tmp_path / "out.txt", "hello")
        assert calls == []

    def test_state_write_is_durable(self, tmp_path, monkeypatch):
        seen: list[bool] = []
        real = state_persistence.safe_write_text

        def spy(path, content, *, durable=False):
            seen.append(durable)
            return real(path, content, durable=durable)

        monkeypatch.setattr(state_persistence, "safe_write_text", spy)
        save_state(empty_state(), tmp_path / "state.json")
        assert seen == [True]

    def test_save_leaves_no_temp_file_behind(self, tmp_path):
        path = tmp_path / "state.json"
        save_state(empty_state(), path)
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


class TestBackupRotation:
    def test_backup_is_written_atomically_and_matches_previous_state(self, tmp_path):
        path = tmp_path / "state.json"
        state = empty_state()
        state["work_items"] = {"a": _item("a")}
        save_state(state, path)

        state["work_items"]["b"] = _item("b")
        save_state(state, path)

        backup = json.loads((tmp_path / "state.json.bak").read_text())
        assert list(backup["work_items"]) == ["a"]
        assert not list(tmp_path.glob("*.tmp"))

    def test_backup_is_not_churned_when_content_is_unchanged(self, tmp_path):
        path = tmp_path / "state.json"
        # One shared state object: ``empty_state()`` embeds ``created`` from
        # the clock, so three fresh calls are byte-identical only when they
        # land inside the same second — the churn premise this test pins
        # (identical content must not rotate the backup) needs genuinely
        # identical input, not timing luck.
        state = empty_state()
        save_state(state, path)
        save_state(state, path)
        first = (tmp_path / "state.json.bak").read_bytes()

        save_state(state, path)

        assert (tmp_path / "state.json.bak").read_bytes() == first

    def test_rotate_backup_false_keeps_the_transaction_start_copy(self, tmp_path):
        path = tmp_path / "state.json"
        state = empty_state()
        state["work_items"] = {"a": _item("a")}
        save_state(state, path)

        state["work_items"]["b"] = _item("b")
        save_state(state, path, rotate_backup=True)
        state["work_items"]["c"] = _item("c")
        save_state(state, path, rotate_backup=False)

        backup = json.loads((tmp_path / "state.json.bak").read_text())
        assert list(backup["work_items"]) == ["a"]
        assert sorted(json.loads(path.read_text())["work_items"]) == ["a", "b", "c"]

    def test_serialized_state_never_contains_the_legacy_alias(self, tmp_path):
        path = tmp_path / "state.json"
        save_state(empty_state(), path)
        on_disk = json.loads(path.read_text())
        assert "issues" not in on_disk
        assert "_forward_incompatible" not in on_disk

    def test_plan_backup_is_atomic(self, tmp_path):
        path = tmp_path / "state.json"
        plan = plan_persistence.document.empty_plan()
        plan_persistence.save_plan(plan, path)
        plan_persistence.save_plan(plan, path)
        assert (tmp_path / "state.json.bak").exists()
        assert not list(tmp_path.glob("*.tmp"))


class TestMutateState:
    def test_returns_the_callable_result_and_persists(self, tmp_path):
        path = tmp_path / "state.json"
        save_state(empty_state(), path)

        def add(state):
            state["work_items"]["a"] = _item("a")
            return "done"

        assert mutate_state(add, path) == "done"
        assert "a" in load_state(path)["work_items"]

    def test_holds_the_lock_for_the_whole_read_modify_write(self, tmp_path):
        """A nested acquire must fail fast instead of deadlocking."""
        path = tmp_path / "state.json"
        save_state(empty_state(), path)

        def nested(state):
            with pytest.raises(TimeoutError, match="state lock"):
                mutate_state(lambda s: s, path, timeout=0.2)
            return "nested-refused"

        assert mutate_state(nested, path, timeout=5.0) == "nested-refused"
        assert path.is_file()

    def test_plan_mutate_round_trips(self, tmp_path):
        path = tmp_path / "plan.json"
        plan_persistence.save_plan(plan_persistence.document.empty_plan(), path)

        def touch(plan):
            plan["objective"] = "ship it"
            return 7

        assert plan_persistence.mutate_plan(touch, path) == 7
        assert plan_persistence.load_plan(path)["objective"] == "ship it"


class TestWriteFailureIsVisible:
    def test_state_write_failure_logs_and_raises(self, tmp_path, caplog):
        def boom(*args, **kwargs):
            raise OSError("disk full")

        monkey = pytest.MonkeyPatch()
        monkey.setattr(state_persistence, "safe_write_text", boom)
        try:
            with caplog.at_level(logging.ERROR, logger="amussis"):
                with pytest.raises(OSError, match="disk full"):
                    save_state(empty_state(), tmp_path / "state.json")
        finally:
            monkey.undo()

        assert any("Could not" in r.message or "Failed to write" in r.message for r in caplog.records)

    def test_plan_write_failure_logs_and_raises(self, tmp_path, caplog):
        def boom(*args, **kwargs):
            raise OSError("disk full")

        monkey = pytest.MonkeyPatch()
        monkey.setattr(state_persistence, "safe_write_text", boom)
        try:
            with caplog.at_level(logging.ERROR, logger="amussis"):
                with pytest.raises(OSError, match="disk full"):
                    plan_persistence.save_plan(
                        plan_persistence.document.empty_plan(), tmp_path / "plan.json"
                    )
        finally:
            monkey.undo()

        assert any("Failed to write" in r.message for r in caplog.records)


class TestScoringIntegrity:
    def _state_with(self, potentials: dict, items: dict) -> dict:
        state = empty_state()
        state["potentials"] = potentials
        state["work_items"] = items
        return state

    def test_detector_with_findings_and_no_denominator_is_scored(self, tmp_path):
        """Before: the failure vanished and the score stayed at 100."""
        state = self._state_with(
            {"python": {"unused_import": _complete_potential(10)}},
            {
                "a": _item("a", detector="unused_import"),
                "b": _item("b", detector="mystery_detector"),
            },
        )
        save_state(state, tmp_path / "state.json")
        loaded = load_state(tmp_path / "state.json")

        assert loaded["scoring_integrity"]["degraded"] is True
        assert loaded["scoring_integrity"]["unscored_detectors"] == {"mystery_detector": 1}

    def test_synthesize_denominators_substitutes_the_constant_lower_bound(self):
        """Two counted findings still get the constant lower-bound denominator."""
        from amussis.engine._scoring.state_integration import (
            _synthesize_denominators,
        )

        merged, unscored = _synthesize_denominators(
            {"unused_import": 10},
            {
                "a": _item("a", detector="unused_import"),
                "b": _item("b", detector="mystery_detector"),
                "c": _item("c", detector="mystery_detector"),
            },
        )

        assert merged == {"unused_import": 10, "mystery_detector": 1}
        assert unscored == {"mystery_detector": 1}

    def test_unscored_detector_no_longer_yields_a_perfect_score(self, tmp_path):
        """The perfect-score cliff: findings used to be invisible at 100.

        ``dupes`` rather than a made-up detector name: the synthesized
        denominator only reaches the score when the detector has a scoring
        dimension, so a dimension-less name would pass this test while the
        score stayed perfect.
        """
        state = self._state_with(
            {"python": {"dupes": 0}},
            {"b": _item("b", detector="dupes")},
        )
        save_state(state, tmp_path / "state.json")
        loaded = load_state(tmp_path / "state.json")

        assert loaded["overall_score"] != 100.0
        assert loaded["scoring_integrity"]["degraded"] is True

    def test_healthy_scan_is_not_flagged_degraded(self, tmp_path):
        """A complete headline record is a measured denominator: not degraded.

        Only a complete record prevents the degraded/synthesized marking
        (schema v6 eligibility); a legacy integer would arrive incomplete
        and the same findings would flag the scan degraded.
        """
        state = self._state_with(
            {"python": {"unused_import": _complete_potential(10)}},
            {"a": _item("a", detector="unused_import")},
        )
        save_state(state, tmp_path / "state.json")

        loaded = load_state(tmp_path / "state.json")
        assert loaded["scoring_integrity"]["degraded"] is False
        assert loaded["scoring_integrity"]["unscored_detectors"] == {}

    def test_resolved_findings_do_not_count_as_unscored(self, tmp_path):
        """A scan-corroborated ``fixed`` synthesizes nothing.

        An *unverified* fixed is verified-channel debt and does synthesize
        (see ``test_verified_only_resolutions_synthesize``); a corroborated
        one passes verified, so a detector carrying only corroborated
        resolutions stays unflagged.
        """
        state = self._state_with(
            {"python": {"unused_import": 10}},
            {
                "b": _item(
                    "b",
                    detector="mystery_detector",
                    status="fixed",
                    resolution_kind="scan_corroborated",
                    resolution_attestation={"scan_verified": True},
                )
            },
        )
        save_state(state, tmp_path / "state.json")

        assert load_state(tmp_path / "state.json")["scoring_integrity"]["degraded"] is False

    def test_suppressed_strict_charged_findings_without_denominator_count_as_unscored(self, tmp_path):
        """Suppressed strict debt still needs a denominator (suppression-aware
        synthesis): a suppressed finding on a detector with no potential at
        all synthesizes one and flags the scan degraded — suppression hides
        the finding from the queue, not from the strict channels.
        """
        state = self._state_with(
            {"python": {"unused_import": 10}},
            {"b": _item("b", detector="mystery_detector", suppressed=True)},
        )
        save_state(state, tmp_path / "state.json")

        integrity = load_state(tmp_path / "state.json")["scoring_integrity"]
        assert integrity["degraded"] is True
        assert integrity["unscored_detectors"] == {"mystery_detector": 1}
