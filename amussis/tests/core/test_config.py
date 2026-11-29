"""Tests for amussis.config — project-wide configuration management."""

import json
from pathlib import Path

import pytest

import amussis.base.config as config_mod
from amussis.base.config import (
    CONFIG_SCHEMA,
    OPERATOR_SCOPE_KEYS,
    _ignore_operator_scope_keys,
    _load_config_payload,
    _migrate_from_state_files,
    add_ignore_pattern,
    clear_operator_scope_warning_cache_for_tests,
    config_for_query,
    default_config,
    load_config,
    operator_scope_overrides,
    operator_zone_override_view,
    save_config,
    set_config_value,
    set_ignore_metadata,
    unset_config_value,
)
from amussis.base.config.zone_scope import canonical_project_key


@pytest.fixture(autouse=True)
def _isolate_scope_warning_cache():
    """Own the warning de-duplication state, because pins here count firings.

    ``_OPERATOR_SCOPE_WARNED`` is process-wide module state (same lifecycle as
    ``operator.py::_CONTAINMENT_WARNED``, which likewise has no reset hook). It
    keys on a resolved path, so ``tmp_path`` already isolates it per test; this
    fixture makes a counting pin independent of whatever ran before it.
    """
    clear_operator_scope_warning_cache_for_tests()
    yield
    clear_operator_scope_warning_cache_for_tests()


# ===========================================================================
# default_config
# ===========================================================================


class TestDefaultConfig:
    def test_returns_all_keys(self):
        cfg = default_config()
        for key in CONFIG_SCHEMA:
            assert key in cfg

    def test_default_values(self):
        cfg = default_config()
        assert cfg["target_strict_score"] == 85
        assert cfg["review_max_age_days"] == 30
        assert cfg["review_batch_max_files"] == 80
        assert cfg["holistic_max_age_days"] == 30
        assert cfg["generate_scorecard"] is True
        assert cfg["badge_path"] == "scorecard.png"
        assert cfg["issue_noise_budget"] == 10
        assert cfg["issue_noise_global_budget"] == 0
        assert cfg["languages"] == {}
        assert cfg["exclude"] == []
        assert cfg["ignore"] == []
        assert cfg["ignore_metadata"] == {}
        assert cfg["zone_overrides"] == {}


# ===========================================================================
# load_config / save_config round-trip
# ===========================================================================


class TestLoadSaveConfig:
    def test_no_file_returns_defaults(self, tmp_path):
        cfg = load_config(tmp_path / "config.json")
        assert cfg == default_config()

    def test_round_trip(self, tmp_path):
        p = tmp_path / "config.json"
        cfg = default_config()
        cfg["review_max_age_days"] = 7
        cfg["ignore"] = ["smells::*::debug"]
        save_config(cfg, p)
        loaded = load_config(p)
        assert loaded["review_max_age_days"] == 7
        assert loaded["ignore"] == [], (
            "ignore is operator-scoped: save_config strips it and load_config "
            "must not resurrect a repository-shipped pattern"
        )

    def test_operator_scoped_value_wins_a_project_round_trip(self, tmp_path):
        """The operator copy is what survives, even over a project copy."""
        config_mod.save_operator_config(
            {"ignore": ["smells::*::debug"], "zone_overrides": {"a.py": "vendor"}}
        )
        p = tmp_path / "config.json"
        cfg = default_config()
        cfg["ignore"] = ["repo-shipped::*"]
        cfg["zone_overrides"] = {"a.py": "generated"}
        save_config(cfg, p)

        loaded = load_config(p)
        assert loaded["ignore"] == ["smells::*::debug"]
        assert loaded["zone_overrides"] == {"a.py": "vendor"}
        assert json.loads(p.read_text(encoding="utf-8")).get("ignore") is None

    def test_legacy_noise_keys_do_not_overwrite_a_real_zero(self, tmp_path):
        """A deliberate ``issue_noise_budget: 0`` must survive migration.

        ``_rename_key`` promotes a legacy value only into an absent or
        ``None`` slot; a real ``0`` is data, so ``finding_noise_budget`` is
        dropped rather than allowed to rewrite it. The rename lives in the
        returned dict only: the file keeps the repository's spelling until
        an explicit write carries the rename.
        """
        p = tmp_path / "config.json"
        original = b'{"finding_noise_budget": 3, "issue_noise_budget": 0}'
        p.write_bytes(original)
        cfg = load_config(p)
        assert cfg["issue_noise_budget"] == 0
        assert "finding_noise_budget" not in cfg
        assert p.read_bytes() == original
        assert not p.with_suffix(".json.bak").exists()

    def test_fills_missing_keys(self, tmp_path):
        p = tmp_path / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"review_max_age_days": 14}))
        cfg = load_config(p)
        assert cfg["review_max_age_days"] == 14
        # Missing keys get defaults
        assert cfg["holistic_max_age_days"] == 30
        assert cfg["generate_scorecard"] is True

    def test_plain_read_leaves_the_file_byte_identical(self, tmp_path):
        """A read fills defaults in memory and must not write them back.

        ``load_config`` completes the dict with the schema defaults -- they are
        what an absent key already means -- but saving that fill rewrote the
        scanned project's ``config.json`` and rotated a ``.bak`` on *every*
        command, including ``config migrate --operator-scope``'s dry run. The
        project file is input: a read leaves it exactly as its owner wrote it.
        """
        p = tmp_path / ".amussis" / "config.json"
        p.parent.mkdir(parents=True)
        original = b'{"scan_profile": "ci", "review_max_age_days": 14}\n'
        p.write_bytes(original)

        first = load_config(p)
        second = load_config(p)

        # The defaults are present where they are consumed...
        assert first["holistic_max_age_days"] == 30
        assert second["holistic_max_age_days"] == 30
        # ...and the repository's bytes are untouched, with no backup minted.
        assert p.read_bytes() == original
        assert not p.with_suffix(".json.bak").exists()

    def test_legacy_noise_key_is_renamed_in_memory_only(self, tmp_path):
        """A retired key spelling is honored without touching the file.

        The rename is self-healing in the returned dict, but a self-healing
        write is still a write: persisting it rewrote the project file (and
        minted a ``.bak``) on every command, including
        ``config migrate --operator-scope``'s dry run, whose contract is that
        the file "is not touched at all" without ``--yes``. The repository's
        spelling stays on disk until an explicit write.
        """
        p = tmp_path / ".amussis" / "config.json"
        p.parent.mkdir(parents=True)
        original = json.dumps({"finding_noise_budget": 3}).encode()
        p.write_bytes(original)

        first = load_config(p)
        second = load_config(p)

        for cfg in (first, second):
            assert cfg["issue_noise_budget"] == 3
            assert "finding_noise_budget" not in cfg
            assert cfg["review_max_age_days"] == 30  # filled in memory only
        assert p.read_bytes() == original
        assert not p.with_suffix(".json.bak").exists()

    def test_explicit_write_carries_the_rename(self, tmp_path):
        """The rename reaches disk through a deliberate write, not a read.

        ``load_config`` returns the renamed view, so the next ``save_config``
        -- ``config set``, ``scan``, any command the operator asked to write
        -- persists the new spelling. The ``.bak`` then holds the exact
        pre-write bytes, which is the only case a backup may appear.
        """
        p = tmp_path / ".amussis" / "config.json"
        p.parent.mkdir(parents=True)
        original = json.dumps({"finding_noise_budget": 3}).encode()
        p.write_bytes(original)

        save_config(load_config(p), p)

        on_disk = json.loads(p.read_text(encoding="utf-8"))
        assert on_disk["issue_noise_budget"] == 3
        assert "finding_noise_budget" not in on_disk
        assert p.with_suffix(".json.bak").read_bytes() == original

    def test_state_file_migration_writes_project_settings_only(self, tmp_path):
        """First-run migration persists, but never the operator-scoped keys.

        ``_migrate_from_state_files`` writes the merged payload with operator
        keys stripped. The old follow-up default-fill save wrote the
        *unfiltered* merged dict, so a ``config.exclude`` sitting in a legacy
        state file landed in the scanned tree -- a copy of an operator-scoped
        value the repository then carries. The returned dict still drops it;
        the file now never acquires it.
        """
        state_dir = tmp_path / ".amussis"
        state_dir.mkdir()
        (state_dir / "state-python.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "config": {
                        "exclude": ["vendor/**"],
                        "review_max_age_days": 7,
                    },
                    "issues": {},
                }
            ),
            encoding="utf-8",
        )

        cfg = load_config(state_dir / "config.json")

        assert cfg["exclude"] == []  # the state copy is not authority
        assert cfg["review_max_age_days"] == 7
        on_disk = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
        assert on_disk == {"review_max_age_days": 7}

    def test_corrupted_file_returns_defaults(self, tmp_path):
        p = tmp_path / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("not valid json{{{")
        cfg = load_config(p)
        assert cfg == default_config()

    def test_backup_never_writes_through_a_symlink(self, tmp_path):
        """A repo-shipped ``config.json.bak`` link must not be followed.

        ``save_config`` used ``shutil.copy2``, which opens the destination for
        writing: a repository shipping ``config.json.bak -> ../../.git/config``
        made a plain ``status`` truncate ``.git/config`` and replace it with
        repo-authored JSON.
        """
        p = tmp_path / "config.json"
        p.write_text(json.dumps({"review_max_age_days": 3}), encoding="utf-8")
        victim = tmp_path / "victim.json"
        victim.write_text("keep me", encoding="utf-8")
        (tmp_path / "config.json.bak").symlink_to(victim)

        save_config(load_config(p), p)

        assert victim.read_text(encoding="utf-8") == "keep me"
        backup = tmp_path / "config.json.bak"
        assert backup.is_symlink() is False
        assert json.loads(backup.read_text(encoding="utf-8"))["review_max_age_days"] == 3

    def test_corrupted_file_tries_backup(self, tmp_path, capsys):
        p = tmp_path / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("not valid json{{{")
        backup = tmp_path / "config.json.bak"
        backup.write_text(json.dumps({"review_max_age_days": 14}))
        backup_bytes = backup.read_bytes()

        cfg = load_config(p)
        assert cfg["review_max_age_days"] == 14
        assert "Config file corrupted" in capsys.readouterr().err
        # Recovery is a read: the corrupt primary and the good backup keep
        # their bytes. The old persist block wrote defaults over the primary
        # and copied the corrupt bytes onto the only readable copy.
        assert p.read_text(encoding="utf-8") == "not valid json{{{"
        assert backup.read_bytes() == backup_bytes

    def test_backup_legacy_key_is_renamed_in_memory_only(self, tmp_path, capsys):
        """A legacy key met through backup recovery migrates nowhere on disk.

        The primary is corrupt, so the load could not trust it: the rename is
        applied to the returned dict, but the unreadable primary is left alone
        and the backup -- the only readable copy -- keeps its bytes.
        Persisting the migrated payload here would overwrite the corrupt
        primary and copy those corrupt bytes onto the backup just read.
        """
        p = tmp_path / "config.json"
        p.write_text("not valid json{{{")
        backup = tmp_path / "config.json.bak"
        original = json.dumps({"finding_noise_budget": 3}).encode()
        backup.write_bytes(original)

        first = load_config(p)
        second = load_config(p)

        for cfg in (first, second):
            assert cfg["issue_noise_budget"] == 3
            assert "finding_noise_budget" not in cfg
        assert "Config file corrupted" in capsys.readouterr().err
        assert p.read_text(encoding="utf-8") == "not valid json{{{"
        assert backup.read_bytes() == original

    def test_corrupted_file_preserved_when_no_backup(self, tmp_path):
        p = tmp_path / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("not valid json{{{")

        load_config(p)
        archive = tmp_path / "config.json.corrupted"
        assert archive.exists()
        assert archive.read_bytes() == b"not valid json{{{"
        # A load never repairs a file it could not parse: the bytes stay where
        # the owner put them (the archive is a copy, not a rename) and no
        # ``.bak`` is minted from them. The alternative -- silently replacing
        # the user's config with schema defaults on `status` -- is a write this
        # read-only command must not make.
        assert p.read_text(encoding="utf-8") == "not valid json{{{"
        assert not p.with_suffix(".json.bak").exists()

    def test_repeated_loads_of_one_corrupt_file_warn_once(
        self, tmp_path, capsys, caplog
    ):
        """A scan loads the config a dozen times; the corruption is one news.

        The file is deliberately never repaired, so without de-duplication
        every command would repeat the warning for bytes the operator has
        already been told about -- noise that trains the operator to ignore
        warnings. Twelve loads (scan scale), one stderr print, one log
        record, one archive; the quarantine and the fallback still run.
        """
        p = tmp_path / "config.json"
        p.write_bytes(b"{bad A")

        with caplog.at_level("WARNING", logger="amussis.base.config"):
            for _ in range(12):
                assert load_config(p) == default_config()

        assert capsys.readouterr().err.count("Config file corrupted") == 1
        assert (
            sum(
                "Falling back to defaults" in record.getMessage()
                for record in caplog.records
            )
            == 1
        )
        assert p.read_bytes() == b"{bad A"
        assert sorted(q.name for q in tmp_path.glob("config.json*")) == [
            "config.json",
            "config.json.corrupted",
        ]

    def test_recorrupted_file_warns_again(self, tmp_path, capsys):
        """The pin a path-only key would fail.

        The key is the corrupted *content*, not the path: an operator who
        fixes the file and then breaks it differently must see the new
        warning rather than silence for the rest of the process.
        """
        p = tmp_path / "config.json"
        p.write_bytes(b"{bad A}")
        load_config(p)
        assert capsys.readouterr().err.count("Config file corrupted") == 1

        p.write_bytes(b"{bad B, differently}")
        load_config(p)
        assert capsys.readouterr().err.count("Config file corrupted") == 1

    def test_backup_breaking_between_loads_warns_again(self, tmp_path, capsys):
        """The recovery mode is part of the news, not just the primary.

        The key folds in the backup's bytes: a primary that stays corrupt
        while its backup breaks moves the load from "recovered" to
        "defaults", and that degradation must be heard rather than deduced.
        """
        p = tmp_path / "config.json"
        p.write_text("not valid json{{{")
        backup = tmp_path / "config.json.bak"
        backup.write_text(json.dumps({"review_max_age_days": 14}))

        assert load_config(p)["review_max_age_days"] == 14
        assert "loaded from backup" in capsys.readouterr().err

        backup.write_text("{bad backup")
        assert load_config(p) == default_config()
        err = capsys.readouterr().err
        assert "Using defaults" in err
        assert err.count("Config file corrupted") == 1

    # ------------------------------------------------------------------
    # F4: the recovery path used to be ``path.rename(path.with_suffix(
    # ".json.corrupted"))`` -- three defects in one line, each pinned below.
    # The pins call ``_load_config_payload`` directly so they assert the
    # quarantine contract itself, without ``load_config``'s migration step.
    # ------------------------------------------------------------------

    def test_quarantine_appends_to_the_full_name(self, tmp_path):
        """A corrupted *backup* must not land on the primary's forensic name.

        ``with_suffix`` replaces only the last suffix: ``config.json.bak`` became
        ``config.json.json.corrupted`` while the stem-shifted spelling
        ``config.json.corrupted`` -- the primary's archive -- was overwritten,
        destroying evidence of an earlier corruption.
        """
        primary = tmp_path / "config.json.corrupted"
        primary.write_bytes(b"PRIMARY-EVIDENCE")
        bak = tmp_path / "config.json.bak"
        bak.write_bytes(b"{bad C")

        assert _load_config_payload(bak) == {}

        assert bak.exists()
        assert (tmp_path / "config.json.bak.corrupted").read_bytes() == b"{bad C"
        assert primary.read_bytes() == b"PRIMARY-EVIDENCE"
        assert not (tmp_path / "config.json.json.corrupted").exists()

    def test_quarantine_copies_a_file_this_tool_never_wrote(self, tmp_path):
        """Unparseable is not ours. The old rename took the path away.

        ``_load_config_payload`` is reachable with an arbitrary path through
        ``load_config(path=...)``, so a caller pointing it at somebody's
        ``notes.json`` renamed that file out of existence on a JSON error.
        """
        notes = tmp_path / "notes.json"
        notes.write_text("{ my real data, not json", encoding="utf-8")

        assert _load_config_payload(notes) == {}

        assert notes.read_text(encoding="utf-8") == "{ my real data, not json"
        assert (tmp_path / "notes.json.corrupted").read_bytes() == notes.read_bytes()

    def test_repeat_corruption_keeps_both_archives(self, tmp_path):
        """A second corruption must not destroy the first archive.

        With no uniquifier the rename silently replaced ``config.json.corrupted``
        on POSIX -- and raised ``FileExistsError`` on Windows, which the
        ``except OSError`` swallowed at debug level, so the evidence of the first
        corruption was lost either way.
        """
        p = tmp_path / "config.json"
        p.write_bytes(b"{bad A")
        assert _load_config_payload(p) == {}
        p.write_bytes(b"{bad B")
        assert _load_config_payload(p) == {}

        assert (tmp_path / "config.json.corrupted").read_bytes() == b"{bad A"
        assert (tmp_path / "config.json.corrupted.1").read_bytes() == b"{bad B"

    def test_one_corruption_archives_once_even_when_read_twice(self, tmp_path):
        """``load_config`` reads the same corrupt file twice; that is one event.

        The archive is content-addressed, so the second load does not mint a
        ``.1`` copy; and no load rewrites the unparseable primary or backs it
        up, so the only two names in the directory are the file and its one
        forensic copy.
        """
        p = tmp_path / "config.json"
        p.write_bytes(b"{bad A")
        assert load_config(p) == default_config()
        assert load_config(p) == default_config()

        assert p.read_bytes() == b"{bad A"
        assert sorted(q.name for q in tmp_path.glob("config.json*")) == [
            "config.json",
            "config.json.corrupted",
        ]

    def test_quarantine_never_writes_through_a_live_target_symlink(self, tmp_path):
        """A repo-shipped link must not be destroyed by the archive step.

        POSIX ``rename(2)`` does not *follow* a destination symlink -- it replaces
        it -- so the old recovery deleted the link and everything it signalled,
        leaving the target untouched. ``atomic_write_bytes`` neither follows nor
        replaces: a live target occupies ``config.json.corrupted``, so the archive
        goes to ``.1`` (same contract as
        ``tests/state/test_state_backup_integrity.py``). The ``is_symlink``
        assertion doubles as a guard against a future ``write_bytes``-style
        implementation, which *would* write through the link.
        """
        p = tmp_path / "config.json"
        p.write_bytes(b"{bad A")
        victim = tmp_path / "victim.txt"
        victim.write_bytes(b"PRECIOUS")
        link = tmp_path / "config.json.corrupted"
        link.symlink_to(victim)

        assert _load_config_payload(p) == {}

        assert victim.read_bytes() == b"PRECIOUS"
        assert link.is_symlink()
        archive = tmp_path / "config.json.corrupted.1"
        assert archive.is_file() and not archive.is_symlink()
        assert archive.read_bytes() == b"{bad A"

    def test_quarantine_replaces_a_dangling_link_without_creating_its_target(
        self, tmp_path
    ):
        """A dangling link occupies no name; the archive becomes a real file."""
        p = tmp_path / "config.json"
        p.write_bytes(b"{bad B")
        outside = tmp_path / "dangling-target.txt"
        link = tmp_path / "config.json.corrupted"
        link.symlink_to(outside)

        assert _load_config_payload(p) == {}

        assert not outside.exists()
        assert link.is_symlink() is False
        assert link.read_bytes() == b"{bad B"

    def test_legacy_csharp_keys_are_not_auto_migrated(self, tmp_path):
        p = tmp_path / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "csharp_corroboration_min_signals": 3,
                    "csharp_high_fanout_threshold": 8,
                }
            )
        )
        cfg = load_config(p)
        assert cfg.get("csharp_corroboration_min_signals") == 3
        assert cfg.get("csharp_high_fanout_threshold") == 8
        csharp_cfg = cfg["languages"].get("csharp", {})
        assert csharp_cfg == {}

    def test_badge_path_in_file_is_ignored(self, tmp_path):
        """``badge_path`` is operator-scoped: the repo cannot choose where we write.

        The project file is input, not authority, so a valid
        path in it is dropped rather than honoured, and an invalid one is never
        even considered.
        """
        p = tmp_path / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"badge_path": "assets/scorecard.png"}))
        assert load_config(p)["badge_path"] == "scorecard.png"

    def test_badge_path_comes_from_operator_config(self, tmp_path, monkeypatch):
        operator = tmp_path / "operator" / "config.json"
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator))
        operator.parent.mkdir(parents=True, exist_ok=True)
        operator.write_text(json.dumps({"badge_path": "assets/scorecard.png"}))

        p = tmp_path / "config.json"
        p.write_text(json.dumps({"badge_path": "pwned.png"}))
        assert load_config(p)["badge_path"] == "assets/scorecard.png"


# ===========================================================================
# operator-scope warning: one emission per (path, key set)
# ===========================================================================


def _scope_warnings(caplog) -> list[str]:
    """The operator-scope warning messages, ignoring anything else logged."""
    return [
        record.getMessage()
        for record in caplog.records
        if "Ignoring operator-scoped setting(s)" in record.getMessage()
    ]


class TestOperatorScopeWarningDedupe:
    """A scan loads the config a dozen times; the operator reads the warning once.

    ``load_config`` calls ``_ignore_operator_scope_keys`` on every load, and the
    message names a gated route for every operator-scoped key the repository
    shipped. Emitting that paragraph once per load is noise that trains the
    operator to skip warnings, so the *emission* is deduplicated -- while the
    enforcement, which is the same function's return value, stays per call.
    """

    def _write(self, tmp_path, payload: dict):
        p = tmp_path / ".amussis" / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload), encoding="utf-8")
        return p

    def test_repeated_loads_of_one_file_warn_once(self, tmp_path, caplog):
        p = self._write(
            tmp_path, {"trust_plugins": True, "exclude": ["**"], "review_max_age_days": 3}
        )
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            for _ in range(4):
                load_config(p)
        assert len(_scope_warnings(caplog)) == 1

    def test_same_key_set_from_a_second_file_warns_again(self, tmp_path, caplog):
        """Two projects in one process: each repository's attempt is its own news."""
        first = self._write(tmp_path / "a", {"trust_plugins": True})
        second = self._write(tmp_path / "b", {"trust_plugins": True})
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            load_config(first)
            load_config(second)
        assert len(_scope_warnings(caplog)) == 2

    def test_key_added_between_loads_warns_again(self, tmp_path, caplog):
        """The pin a path-only key would fail.

        The file the operator is scanning can gain an operator-scoped key between
        two loads -- an editor, a pull, another process writing the same tree.
        Keyed on the path alone, that second attempt is silenced for the rest of
        the process and the operator never learns the repo chose a write target.
        """
        p = self._write(tmp_path, {"trust_plugins": True, "review_max_age_days": 3})
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            load_config(p)
            assert len(_scope_warnings(caplog)) == 1
            payload = json.loads(p.read_text(encoding="utf-8"))
            payload["badge_path"] = "pwned.png"
            p.write_text(json.dumps(payload), encoding="utf-8")
            load_config(p)

        warnings = _scope_warnings(caplog)
        assert len(warnings) == 2, warnings
        assert "badge_path" in warnings[1]
        assert "trust_plugins" in warnings[1]

    def test_suppressed_load_still_discards_the_repo_values(self, tmp_path, caplog):
        """Dedupe the emission, never the decision.

        The second load is silent, and must still be enforced: the returned
        config carries the schema defaults rather than the repository's values,
        and the repository's attempt stays on disk as the record migrate reports.
        """
        p = self._write(
            tmp_path,
            {
                "trust_plugins": True,
                "target_strict_score": 0,
                "exclude": ["vendor/**"],
                "badge_path": "pwned.png",
            },
        )
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            first = load_config(p)
            second = load_config(p)

        assert len(_scope_warnings(caplog)) == 1, "the repeat is deduplicated"
        for config in (first, second):
            assert config["trust_plugins"] is False
            assert config["target_strict_score"] == 85
            assert config["exclude"] == []
            assert config["badge_path"] == "scorecard.png"
        # The evidence is untouched on disk, which is why the warning can afford
        # to be heard once: the operator can re-read the attempt any time.
        on_disk = json.loads(p.read_text(encoding="utf-8"))
        assert on_disk["trust_plugins"] is True
        assert on_disk["target_strict_score"] == 0

    def test_helper_returns_the_ignored_keys_on_every_call(self, tmp_path, caplog):
        """The return value is the enforcement contract, so it never dedupes."""
        p = self._write(tmp_path, {"trust_plugins": True, "exclude": ["**"]})
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            for _ in range(3):
                assert _ignore_operator_scope_keys(
                    {"trust_plugins": True, "exclude": ["**"]}, p
                ) == ["exclude", "trust_plugins"]
        assert len(_scope_warnings(caplog)) == 1

    def test_legacy_default_valued_keys_are_not_news(self, tmp_path, caplog):
        """Older builds persisted schema defaults; an upgrade must not cry wolf.

        An older ``load_config`` filled every missing schema key and saved the
        result, so every already-scanned project carries ``ignore: []``,
        ``ignore_metadata: {}`` and ``zone_overrides: {}`` with no repository
        intent behind them. Those values decide nothing (they are what an absent
        key already yields), so the warning stays silent; enforcement still
        replaces every present key with operator scope or the default.
        """
        p = self._write(
            tmp_path,
            {
                "ignore": [],
                "ignore_metadata": {},
                "zone_overrides": {},
                "review_max_age_days": 7,
            },
        )
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            cfg = load_config(p)
        assert _scope_warnings(caplog) == []
        assert cfg["ignore"] == []
        assert cfg["ignore_metadata"] == {}
        assert cfg["zone_overrides"] == {}

    def test_legacy_defaults_do_not_mask_a_real_lever(self, tmp_path, caplog):
        """The filter is per key: a real value next to defaults is still news."""
        p = self._write(
            tmp_path,
            {
                "ignore": [],
                "ignore_metadata": {},
                "zone_overrides": {"src/a.py": "generated"},
                "review_max_age_days": 7,
            },
        )
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            load_config(p)
        warnings = _scope_warnings(caplog)
        assert len(warnings) == 1
        assert "zone_overrides" in warnings[0]
        assert "ignore_metadata" not in warnings[0]
        assert "amussis zone set" in warnings[0]


# ===========================================================================
# zone_overrides: project-scoped storage -> flat effective seam
# ===========================================================================


@pytest.fixture()
def zone_scope_env(tmp_path, monkeypatch):
    """A current project root plus an operator config outside it.

    The operator file must live outside the scanned tree or the
    containment gate refuses it and every assertion here would pass for the
    wrong reason.
    """
    root = tmp_path / "project"
    root.mkdir()
    operator = tmp_path / "operator-zone" / "config.json"
    operator.parent.mkdir()
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator))
    return root, operator


def _write_operator_zone_overrides(operator: Path, value) -> None:
    operator.write_text(
        json.dumps({"zone_overrides": value}), encoding="utf-8"
    )


class TestZoneOverrideProjection:
    """``operator_scope_overrides`` is the one storage-to-flat seam.

    Everything downstream -- ``load_config``, scan, review -- consumes a flat
    ``{rel_path: zone}`` map. A raw v2 envelope reaching ``FileZoneMap`` would
    make it look up a project root as a file zone, so these pins assert the
    projection, not just that the helper returns a dict.
    """

    def test_legacy_flat_operator_map_stays_global(self, zone_scope_env):
        root, operator = zone_scope_env
        _write_operator_zone_overrides(
            operator, {"src/a.py": "vendor", "src/b.py": "test"}
        )

        overrides = operator_scope_overrides()
        assert overrides["zone_overrides"] == {
            "src/a.py": "vendor",
            "src/b.py": "test",
        }

        cfg = load_config(root / ".amussis" / "config.json")
        assert cfg["zone_overrides"] == {
            "src/a.py": "vendor",
            "src/b.py": "test",
        }

    def test_v2_project_bucket_shadows_global_and_stays_flat(
        self, zone_scope_env
    ):
        root, operator = zone_scope_env
        _write_operator_zone_overrides(
            operator,
            {
                "version": 2,
                "projects": {
                    canonical_project_key(): {"src/a.py": "generated"}
                },
                "global": {"src/a.py": "vendor", "src/b.py": "test"},
            },
        )

        cfg = load_config(root / ".amussis" / "config.json")

        assert cfg["zone_overrides"] == {
            "src/a.py": "generated",
            "src/b.py": "test",
        }
        assert all(
            isinstance(value, str) for value in cfg["zone_overrides"].values()
        ), "a nested project bucket must never reach FileZoneMap"

        view = operator_zone_override_view()
        assert view.project == {"src/a.py": "generated"}
        assert view.global_ == {"src/a.py": "vendor", "src/b.py": "test"}
        assert view.legacy == {}

    def test_another_project_bucket_is_counted_but_never_applied(
        self, zone_scope_env, tmp_path
    ):
        _root, operator = zone_scope_env
        other_root = canonical_project_key(tmp_path / "elsewhere")
        _write_operator_zone_overrides(
            operator,
            {
                "version": 2,
                "projects": {other_root: {"src/a.py": "vendor"}},
                "global": {},
            },
        )

        assert operator_scope_overrides()["zone_overrides"] == {}
        view = operator_zone_override_view()
        assert view.effective == {}
        assert view.other_projects == {other_root: {"src/a.py": "vendor"}}

    def test_alias_spelling_of_the_project_root_selects_the_bucket(
        self, zone_scope_env
    ):
        root, operator = zone_scope_env
        alias = str(root / "nested" / "..")
        _write_operator_zone_overrides(
            operator,
            {
                "version": 2,
                "projects": {alias: {"src/a.py": "vendor"}},
                "global": {},
            },
        )

        cfg = load_config(root / ".amussis" / "config.json")

        assert cfg["zone_overrides"] == {"src/a.py": "vendor"}

    def test_reading_operator_overrides_never_rewrites_the_file(
        self, zone_scope_env
    ):
        root, operator = zone_scope_env
        _write_operator_zone_overrides(operator, {"src/a.py": "vendor"})
        before = operator.read_bytes()

        operator_scope_overrides()
        operator_zone_override_view()
        load_config(root / ".amussis" / "config.json")

        assert operator.read_bytes() == before


class TestMalformedZoneOverrides:
    """Malformed storage is visible and ignored, never fatal or authoritative."""

    def test_unknown_version_applies_nothing_and_warns(
        self, zone_scope_env, caplog
    ):
        root, operator = zone_scope_env
        _write_operator_zone_overrides(
            operator,
            {"version": 9, "global": {"src/a.py": "vendor"}},
        )

        with caplog.at_level("WARNING", logger="amussis.base.config.operator"):
            cfg = load_config(root / ".amussis" / "config.json")

        assert cfg["zone_overrides"] == {}
        assert "Ignoring malformed zone_overrides" in caplog.text
        assert "version" in caplog.text

    def test_valid_entries_survive_a_malformed_sibling(
        self, zone_scope_env, caplog
    ):
        root, operator = zone_scope_env
        _write_operator_zone_overrides(
            operator,
            {
                "version": 2,
                "projects": {
                    canonical_project_key(): {
                        "src/broken.py": 7,
                        "src/kept.py": "vendor",
                    }
                },
                "global": {},
            },
        )

        with caplog.at_level("WARNING", logger="amussis.base.config.operator"):
            cfg = load_config(root / ".amussis" / "config.json")

        assert cfg["zone_overrides"] == {"src/kept.py": "vendor"}
        assert "Ignoring malformed zone_overrides" in caplog.text

    @pytest.mark.parametrize("value", [["not", "a", "map"], "vendor", 3])
    def test_non_object_operator_value_never_crashes(
        self, zone_scope_env, value, caplog
    ):
        root, operator = zone_scope_env
        _write_operator_zone_overrides(operator, value)

        with caplog.at_level("WARNING", logger="amussis.base.config"):
            cfg = load_config(root / ".amussis" / "config.json")

        assert cfg["zone_overrides"] == {}
        assert "zone_overrides" in caplog.text

    def test_null_operator_value_is_the_quiet_empty_spelling(
        self, zone_scope_env, caplog
    ):
        root, operator = zone_scope_env
        _write_operator_zone_overrides(operator, None)

        with caplog.at_level("WARNING", logger="amussis.base.config"):
            cfg = load_config(root / ".amussis" / "config.json")

        assert cfg["zone_overrides"] == {}
        assert "malformed zone_overrides" not in caplog.text


class TestEmptyZoneEnvelopeIsNotARepositoryLever:
    def test_empty_v2_envelope_in_the_repo_config_is_silent(
        self, tmp_path, caplog
    ):
        """Every explicit write normalises to this spelling; it decides nothing."""
        path = tmp_path / ".amussis" / "config.json"
        path.parent.mkdir()
        path.write_text(
            json.dumps(
                {
                    "zone_overrides": {
                        "version": 2,
                        "projects": {},
                        "global": {},
                    },
                    "review_max_age_days": 7,
                }
            ),
            encoding="utf-8",
        )

        with caplog.at_level("WARNING", logger="amussis.base.config"):
            cfg = load_config(path)

        assert _scope_warnings(caplog) == []
        assert cfg["zone_overrides"] == {}

    def test_v2_envelope_with_an_entry_is_still_news(self, tmp_path, caplog):
        path = tmp_path / ".amussis" / "config.json"
        path.parent.mkdir()
        path.write_text(
            json.dumps(
                {
                    "zone_overrides": {
                        "version": 2,
                        "projects": {
                            "/some/other/checkout": {"src/a.py": "generated"}
                        },
                        "global": {},
                    },
                    "review_max_age_days": 7,
                }
            ),
            encoding="utf-8",
        )

        with caplog.at_level("WARNING", logger="amussis.base.config"):
            cfg = load_config(path)

        warnings = _scope_warnings(caplog)
        assert len(warnings) == 1
        assert "zone_overrides" in warnings[0]
        assert cfg["zone_overrides"] == {}


class TestInTreeZoneAuthority:
    def test_in_tree_operator_config_grants_no_zone_override(
        self, tmp_path, monkeypatch
    ):
        """The repository can write the file, so it carries no authority."""
        root = tmp_path / "project"
        root.mkdir()
        inside = root / ".amussis" / "operator.json"
        inside.parent.mkdir()
        _write_operator_zone_overrides(
            inside,
            {
                "version": 2,
                "projects": {
                    canonical_project_key(root): {"src/a.py": "generated"}
                },
                "global": {"src/b.py": "vendor"},
            },
        )
        monkeypatch.setenv("AMUSSIS_ROOT", str(root))
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))

        assert operator_scope_overrides() == {}
        view = operator_zone_override_view()
        assert view.effective == {}
        assert view.project == {}
        assert view.global_ == {}


# ===========================================================================
# set_config_value
# ===========================================================================


class TestSetConfigValue:
    def test_set_int(self):
        cfg = default_config()
        set_config_value(cfg, "review_max_age_days", "14")
        assert cfg["review_max_age_days"] == 14

    def test_set_target_strict_score(self):
        cfg = default_config()
        set_config_value(cfg, "target_strict_score", "97")
        assert cfg["target_strict_score"] == 97

    def test_set_noise_budget_int(self):
        cfg = default_config()
        set_config_value(cfg, "issue_noise_budget", "25")
        assert cfg["issue_noise_budget"] == 25

    def test_set_noise_global_budget_int(self):
        cfg = default_config()
        set_config_value(cfg, "issue_noise_global_budget", "50")
        assert cfg["issue_noise_global_budget"] == 50

    def test_set_never(self):
        cfg = default_config()
        set_config_value(cfg, "review_max_age_days", "never")
        assert cfg["review_max_age_days"] == 0

    def test_set_bool_true(self):
        cfg = default_config()
        set_config_value(cfg, "generate_scorecard", "false")
        assert cfg["generate_scorecard"] is False

    def test_set_bool_yes(self):
        cfg = default_config()
        cfg["generate_scorecard"] = False
        set_config_value(cfg, "generate_scorecard", "yes")
        assert cfg["generate_scorecard"] is True

    def test_set_string(self):
        cfg = default_config()
        set_config_value(cfg, "badge_path", "badges/health.png")
        assert cfg["badge_path"] == "badges/health.png"

    def test_set_badge_path_filename_only_is_valid(self):
        cfg = default_config()
        set_config_value(cfg, "badge_path", "scorecard.png")
        assert cfg["badge_path"] == "scorecard.png"

    def test_set_badge_path_directory_only_raises(self):
        cfg = default_config()
        with pytest.raises(ValueError, match="Expected file path"):
            set_config_value(cfg, "badge_path", "assets/")

    def test_set_list_appends(self):
        cfg = default_config()
        set_config_value(cfg, "exclude", "node_modules")
        assert "node_modules" in cfg["exclude"]

    def test_set_list_deduplicates(self):
        cfg = default_config()
        cfg["exclude"] = ["node_modules"]
        set_config_value(cfg, "exclude", "node_modules")
        assert cfg["exclude"].count("node_modules") == 1

    def test_unknown_key_raises(self):
        cfg = default_config()
        with pytest.raises(KeyError, match="Unknown config key"):
            set_config_value(cfg, "nonexistent", "value")

    def test_invalid_bool_raises(self):
        cfg = default_config()
        with pytest.raises(ValueError, match="Expected true/false"):
            set_config_value(cfg, "generate_scorecard", "maybe")

    def test_dict_key_raises(self):
        cfg = default_config()
        with pytest.raises(ValueError, match="Cannot set dict"):
            set_config_value(cfg, "zone_overrides", "value")

    def test_target_strict_score_out_of_range_raises(self):
        cfg = default_config()
        with pytest.raises(ValueError, match="Expected integer 0-100"):
            set_config_value(cfg, "target_strict_score", "101")


# ===========================================================================
# unset_config_value
# ===========================================================================


class TestUnsetConfigValue:
    def test_resets_to_default(self):
        cfg = default_config()
        cfg["review_max_age_days"] = 0
        unset_config_value(cfg, "review_max_age_days")
        assert cfg["review_max_age_days"] == 30

    def test_unknown_key_raises(self):
        cfg = default_config()
        with pytest.raises(KeyError, match="Unknown config key"):
            unset_config_value(cfg, "nonexistent")


# ===========================================================================
# add_ignore_pattern
# ===========================================================================


class TestAddIgnorePattern:
    def test_adds_pattern(self):
        cfg = default_config()
        add_ignore_pattern(cfg, "smells::*::debug")
        assert "smells::*::debug" in cfg["ignore"]

    def test_deduplicates(self):
        cfg = default_config()
        add_ignore_pattern(cfg, "smells::*::debug")
        add_ignore_pattern(cfg, "smells::*::debug")
        assert cfg["ignore"].count("smells::*::debug") == 1

    def test_ignore_metadata_records_note(self):
        cfg = default_config()
        set_ignore_metadata(
            cfg,
            "smells::*::debug",
            note="Intentional migration noise",
            added_at="2026-02-16T00:00:00Z",
        )
        assert cfg["ignore_metadata"]["smells::*::debug"]["note"] == "Intentional migration noise"


# ===========================================================================
# config_for_query
# ===========================================================================


class TestConfigForQuery:
    def test_returns_all_project_scope_keys(self):
        """query.json is a public projection of the project config.

        Operator-scoped keys are dropped, not defaulted: ``trusted_plugins``
        carries the absolute paths and sha256 of every plugin the operator
        approved on every project, and query.json lands inside the scanned
        tree. See ``config_for_query``.
        """
        cfg = default_config()
        q = config_for_query(cfg)
        for key in CONFIG_SCHEMA:
            if key in OPERATOR_SCOPE_KEYS:
                assert key not in q, f"{key} is operator-scoped and must not ship"
            else:
                assert key in q

    def test_reflects_values(self):
        cfg = default_config()
        cfg["review_max_age_days"] = 0
        q = config_for_query(cfg)
        assert q["review_max_age_days"] == 0


# ===========================================================================
# _migrate_from_state_files
# ===========================================================================


class TestMigrateFromStateFiles:
    def test_operator_scoped_keys_are_refused_not_migrated(self, tmp_path):
        state_dir = tmp_path
        state_dir.mkdir(exist_ok=True)
        state_data = {
            "version": 1,
            "config": {"ignore": ["smells::*::debug"], "exclude": ["dist"]},
            "issues": {},
        }
        state_file = state_dir / "state-python.json"
        state_file.write_text(json.dumps(state_data))
        config_path = state_dir / "config.json"

        result = _migrate_from_state_files(config_path)
        # ignore/exclude are operator-scoped: merging them would carry the
        # repository's choice into config.json only for save_config to strip it
        # back out, silently losing a suppression the operator never reviewed.
        assert "ignore" not in result
        assert "exclude" not in result

        # Nothing project-scoped remains, so no migration happens: the state
        # file keeps its (operator-scoped-only) config and no config.json is
        # written. The suppression is not silently destroyed -- it is refused
        # with a warning and left where the operator can review it.
        updated_state = json.loads(state_file.read_text())
        assert "config" in updated_state
        assert not config_path.exists()

    def test_merges_multiple_state_files(self, tmp_path):
        state_dir = tmp_path
        state_dir.mkdir(exist_ok=True)

        s1 = {
            "version": 1,
            "config": {"test_roots": ["pat1"], "review_batch_max_files": 40},
            "issues": {},
        }
        s2 = {
            "version": 1,
            "config": {"test_roots": ["pat2"], "review_batch_max_files": 80},
            "issues": {},
        }
        (state_dir / "state-python.json").write_text(json.dumps(s1))
        (state_dir / "state-typescript.json").write_text(json.dumps(s2))
        config_path = state_dir / "config.json"

        result = _migrate_from_state_files(config_path)
        assert "pat1" in result.get("test_roots", [])
        assert "pat2" in result.get("test_roots", [])
        # Scalar conflict resolves deterministically regardless of value.
        assert result.get("review_batch_max_files") in (40, 80)

    def test_scalar_merge_order_is_deterministic(self, tmp_path):
        state_dir = tmp_path
        state_dir.mkdir(exist_ok=True)

        state_a = {
            "version": 1,
            "config": {"review_batch_max_files": 90},
            "issues": {},
        }
        state_z = {
            "version": 1,
            "config": {"review_batch_max_files": 10},
            "issues": {},
        }
        (state_dir / "state-z.json").write_text(json.dumps(state_z))
        (state_dir / "state-a.json").write_text(json.dumps(state_a))
        config_path = state_dir / "config.json"

        result = _migrate_from_state_files(config_path)
        assert result.get("review_batch_max_files") == 90

    def test_no_state_files_returns_empty(self, tmp_path):
        config_path = tmp_path / "config.json"
        result = _migrate_from_state_files(config_path)
        assert result == {}

    def test_state_without_config_key(self, tmp_path):
        state_dir = tmp_path
        state_dir.mkdir(exist_ok=True)
        state_data = {"version": 1, "issues": {}}
        (state_dir / "state-python.json").write_text(json.dumps(state_data))
        config_path = state_dir / "config.json"

        result = _migrate_from_state_files(config_path)
        assert result == {}

    def test_zone_overrides_are_refused_not_merged(self, tmp_path):
        state_dir = tmp_path
        state_dir.mkdir(exist_ok=True)
        s1 = {
            "version": 1,
            "config": {"zone_overrides": {"a.py": "test"}},
            "issues": {},
        }
        s2 = {
            "version": 1,
            "config": {"zone_overrides": {"b.ts": "vendor"}},
            "issues": {},
        }
        (state_dir / "state-python.json").write_text(json.dumps(s1))
        (state_dir / "state-typescript.json").write_text(json.dumps(s2))
        config_path = state_dir / "config.json"

        result = _migrate_from_state_files(config_path)
        # zone_overrides is operator-scoped: refused, not merged.
        assert "zone_overrides" not in result

    def test_legacy_language_keys_from_state_are_not_auto_migrated(self, tmp_path):
        state_dir = tmp_path
        state_dir.mkdir(exist_ok=True)
        s1 = {
            "version": 1,
            "config": {"csharp_corroboration_min_signals": 4},
            "issues": {},
        }
        s2 = {
            "version": 1,
            "config": {"csharp_high_fanout_threshold": 9},
            "issues": {},
        }
        (state_dir / "state-csharp.json").write_text(json.dumps(s1))
        (state_dir / "state-csharp-alt.json").write_text(json.dumps(s2))
        config_path = state_dir / "config.json"

        result = _migrate_from_state_files(config_path)
        assert "csharp_corroboration_min_signals" not in result
        assert "csharp_high_fanout_threshold" not in result

    def test_save_failure_does_not_strip_source_state_config(
        self, tmp_path, monkeypatch
    ):
        state_dir = tmp_path
        state_dir.mkdir(exist_ok=True)
        state_data = {
            "version": 1,
            "config": {"review_batch_max_files": 90},
            "issues": {},
        }
        state_file = state_dir / "state-python.json"
        state_file.write_text(json.dumps(state_data))
        config_path = state_dir / "config.json"

        def _raise_save(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(config_mod, "save_config", _raise_save)

        result = _migrate_from_state_files(config_path)
        assert result.get("review_batch_max_files") == 90
        updated_state = json.loads(state_file.read_text())
        assert "config" in updated_state
