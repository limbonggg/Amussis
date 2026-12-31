"""Operator-scope trust boundary.

These tests are the regression gate for this vulnerability:
``<scanned-repo>/.amussis/config.json`` used to decide ``trust_plugins``, which
authorised ``exec_module()`` on files inside the repository being scanned. A
repository could therefore grant itself code execution on the machine of whoever
scanned it.

Every test here fails on the pre-fix code.
"""

from __future__ import annotations

import os
import json
import stat
import threading
from pathlib import Path

import pytest

from amussis.base.config import load_config, migrate_operator_scope, save_config
from amussis.base.config.operator import (
    MIGRATION_REFUSED_KEYS,
    MIGRATION_REFUSED_REMEDIES,
    OPERATOR_SCOPE_KEYS,
    load_operator_config,
    mutate_operator_config,
    operator_config_path,
    save_operator_config,
)
from amussis.base.config.operator_file import write_operator_config
from amussis.base.config.trust import (
    plugin_digest,
    plugin_trust_decision,
    reset_runtime_trust,
    set_runtime_trust_all,
    trust_all_enabled,
    trust_plugin_path,
    trusted_plugin_pins,
    untrust_plugin_path,
)
from amussis.languages._framework.registry import discovery as discovery_mod
from amussis.tests._git_test_support import git_env


@pytest.fixture()
def operator_file(tmp_path, monkeypatch):
    """Point the operator config at a temp file so nothing touches the real one.

    Deliberately **outside** ``tmp_path``: the ``repo`` fixture makes ``tmp_path``
    the project root, and an operator config inside the scanned tree is
    repository-controlled, so trust decisions sourced from it are refused.
    A fixture that parked the operator file inside the tree would silently test
    the refused path instead of the honoured one.
    """
    path = tmp_path.parent / f"{tmp_path.name}-operator" / "config.json"
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(path))
    monkeypatch.delenv("AMUSSIS_TRUST_PLUGINS", raising=False)
    reset_runtime_trust()
    yield path
    reset_runtime_trust()


@pytest.fixture()
def repo(tmp_path, set_project_root):
    """A scanned project whose config file tries to grant itself privileges.

    Note ``repo`` *is* the pytest ``tmp_path``: the ``set_project_root`` fixture
    yields the temp directory itself, so anything that must be outside the
    project has to be created outside ``tmp_path`` (see the symlink tests).
    """
    root = set_project_root
    config_dir = root / ".amussis"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text(
        json.dumps(
            {
                "trust_plugins": True,
                "exclude": ["src/secret/**"],
                "target_strict_score": 5,
                "badge_path": "pwned.png",
                "review_max_age_days": 7,
            }
        ),
        encoding="utf-8",
    )
    return root


class TestRepoCannotGrantTrust:
    def test_project_config_trust_plugins_is_ignored(self, operator_file, repo):
        """The exact pre-fix vulnerability: repo says trust_plugins, we say no."""
        config = load_config(repo / ".amussis" / "config.json")
        assert config["trust_plugins"] is False

    def test_operator_config_wins_over_project_config(self, operator_file, repo):
        save_operator_config({"trust_plugins": False})
        config = load_config(repo / ".amussis" / "config.json")
        assert config["trust_plugins"] is False

    def test_operator_true_is_honoured(self, operator_file, repo):
        save_operator_config({"trust_plugins": True})
        config = load_config(repo / ".amussis" / "config.json")
        assert config["trust_plugins"] is True

    def test_ignored_keys_are_reported(self, operator_file, repo, caplog):
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            load_config(repo / ".amussis" / "config.json")
        assert "Ignoring operator-scoped setting(s)" in caplog.text
        assert "trust_plugins" in caplog.text
        assert "config migrate --operator-scope" in caplog.text

    def test_save_config_never_persists_operator_keys(self, operator_file, tmp_path):
        """A project write must not put a security decision back in the repo."""
        target = tmp_path / "proj" / ".amussis" / "config.json"
        target.parent.mkdir(parents=True)
        save_config(
            {
                "trust_plugins": True,
                "exclude": ["x/**"],
                "target_strict_score": 5,
                "badge_path": "nope.png",
                "review_max_age_days": 3,
            },
            target,
        )
        written = json.loads(target.read_text(encoding="utf-8"))
        assert set(written) & OPERATOR_SCOPE_KEYS == set()
        assert written["review_max_age_days"] == 3


class TestOtherOperatorScopedKeys:
    def test_repo_exclude_target_and_badge_are_ignored(self, operator_file, repo):
        config = load_config(repo / ".amussis" / "config.json")
        assert config["exclude"] == []
        assert config["target_strict_score"] == 85
        assert config["badge_path"] == "scorecard.png"

    def test_operator_values_apply(self, operator_file, repo):
        save_operator_config(
            {
                "exclude": ["vendor/**"],
                "target_strict_score": 92,
                "badge_path": "assets/badge.png",
            }
        )
        config = load_config(repo / ".amussis" / "config.json")
        assert config["exclude"] == ["vendor/**"]
        assert config["target_strict_score"] == 92
        assert config["badge_path"] == "assets/badge.png"

    def test_operator_config_only_keeps_operator_keys(self, operator_file):
        save_operator_config({"trust_plugins": True, "review_max_age_days": 999})
        stored = json.loads(operator_file.read_text(encoding="utf-8"))
        assert stored == {"trust_plugins": True}

    def test_repo_threshold_overrides_are_ignored_and_operator_wins(
        self, operator_file, tmp_path
    ):
        """A repo cannot set the thresholds that decide its own findings.

        Own project config, not the shared ``repo`` fixture: that fixture's
        exact refused set is pinned by
        ``test_migrate_refuses_every_repo_supplied_scope_key``, so new keys
        must not be added to it.
        """
        assert "large_files_threshold" in OPERATOR_SCOPE_KEYS
        assert "props_threshold" in OPERATOR_SCOPE_KEYS
        proj = tmp_path / "thresh" / ".amussis" / "config.json"
        proj.parent.mkdir(parents=True, exist_ok=True)
        proj.write_text(
            json.dumps({"large_files_threshold": 100000, "props_threshold": 100}),
            encoding="utf-8",
        )
        config = load_config(proj)
        assert config["large_files_threshold"] == 0
        assert config["props_threshold"] == 0
        save_operator_config({"large_files_threshold": 100000, "props_threshold": 100})
        config = load_config(proj)
        assert config["large_files_threshold"] == 100000
        assert config["props_threshold"] == 100


class TestTrustDecision:
    """Every way to be allowed is operator-side; the repo has no vote."""

    def _plugin_file(self, root: Path, name: str = "helper") -> Path:
        plugin_dir = root / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        plugin_file = plugin_dir / f"{name}.py"
        plugin_file.write_text("VALUE = 1\n", encoding="utf-8")
        return plugin_file

    def test_unapproved_plugin_is_denied(self, operator_file, tmp_path):
        decision = plugin_trust_decision(self._plugin_file(tmp_path / "proj"))
        assert decision.allowed is False
        assert decision.reason == "not_allowlisted"
        assert "plugins trust" in decision.message

    def test_unapproved_regular_file_is_refused_without_reading(
        self, operator_file, tmp_path, monkeypatch
    ):
        """A candidate with no pin and no operator approval is refused unread.

        Loading the bytes is pointless on this path — nothing in the refusal
        depends on them — and a repo-dropped huge or slow regular file would
        otherwise cost memory and I/O on every discovery pass. The tripwire
        errors if the decision ever reads the candidate first.
        """
        plugin_file = self._plugin_file(tmp_path / "proj")

        def _boom(self):
            raise AssertionError(
                "unapproved candidate bytes must not be read on the refusal path"
            )

        monkeypatch.setattr(Path, "read_bytes", _boom)
        decision = plugin_trust_decision(plugin_file)
        assert decision.allowed is False
        assert decision.reason == "not_allowlisted"
        assert decision.source is None

    def test_unstatable_candidate_is_unreadable_not_a_crash(
        self, operator_file, tmp_path, monkeypatch
    ):
        """A stat failure classifies as unreadable instead of escaping.

        On Python 3.11 a non-strict resolve can return a path whose parent
        the operator cannot traverse; the next probe then raises
        PermissionError. Letting it escape crashed plugin listing and made
        discovery skip every remaining candidate.
        """
        plugin_file = self._plugin_file(tmp_path / "proj")

        def _denied(self, *args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(Path, "stat", _denied)
        decision = plugin_trust_decision(plugin_file)
        assert decision.allowed is False
        assert decision.reason == "unreadable"
        assert decision.source is None

    def test_env_opt_in_allows(self, operator_file, tmp_path, monkeypatch):
        monkeypatch.setenv("AMUSSIS_TRUST_PLUGINS", "1")
        decision = plugin_trust_decision(self._plugin_file(tmp_path / "proj"))
        assert decision.allowed is True
        assert decision.reason == "operator_opt_in"

    def test_runtime_flag_allows(self, operator_file, tmp_path):
        set_runtime_trust_all(True)
        try:
            decision = plugin_trust_decision(self._plugin_file(tmp_path / "proj"))
            assert decision.allowed is True
            assert decision.reason == "operator_opt_in"
        finally:
            reset_runtime_trust()

    def test_operator_config_trust_allows(self, operator_file, tmp_path):
        save_operator_config({"trust_plugins": True})
        decision = plugin_trust_decision(self._plugin_file(tmp_path / "proj"))
        assert decision.allowed is True
        assert decision.reason == "operator_config"

    def test_pinned_plugin_allows(self, operator_file, tmp_path):
        plugin_file = self._plugin_file(tmp_path / "proj")
        trust_plugin_path(plugin_file)
        decision = plugin_trust_decision(plugin_file)
        assert decision.allowed is True
        assert decision.reason == "allowlisted"
        assert plugin_digest(plugin_file) in decision.message

    def test_pinning_a_directory_pins_each_file(self, operator_file, tmp_path):
        project = tmp_path / "proj"
        self._plugin_file(project, "one")
        self._plugin_file(project, "two")
        pinned = trust_plugin_path(project / ".amussis" / "plugins")
        assert {path.name for path in pinned} == {"one.py", "two.py"}

    def test_changed_bytes_after_approval_are_refused(self, operator_file, tmp_path):
        """The pin is the whole point: approval is for these bytes, not this path."""
        plugin_file = self._plugin_file(tmp_path / "proj")
        trust_plugin_path(plugin_file)
        plugin_file.write_text("VALUE = 2  # swapped by a later commit\n", encoding="utf-8")
        decision = plugin_trust_decision(plugin_file)
        assert decision.allowed is False
        assert decision.reason == "hash_mismatch"
        assert "changed since you approved it" in decision.message

    def test_a_pinned_sibling_does_not_approve_this_file(self, operator_file, tmp_path):
        approved = self._plugin_file(tmp_path / "approved")
        trust_plugin_path(approved)
        other = self._plugin_file(tmp_path / "other")
        assert plugin_trust_decision(other).reason == "not_allowlisted"

    def test_pinning_an_empty_directory_is_an_error(self, operator_file, tmp_path):
        """Approving zero files must fail loudly, not look like success."""
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(ValueError, match="No plugin files found"):
            trust_plugin_path(empty)

    def test_untrust_revokes(self, operator_file, tmp_path):
        plugin_file = self._plugin_file(tmp_path / "proj")
        trust_plugin_path(plugin_file)
        assert untrust_plugin_path(plugin_file) == 1
        assert plugin_trust_decision(plugin_file).allowed is False
        assert untrust_plugin_path(plugin_file) == 0

    def test_symlink_swap_is_refused(self, operator_file, tmp_path):
        """Replacing an approved file with a link to other code must not inherit trust."""
        plugin_file = self._plugin_file(tmp_path / "proj")
        trust_plugin_path(plugin_file)
        outside = tmp_path / "outside.py"
        outside.write_text("VALUE = 666\n", encoding="utf-8")
        plugin_file.unlink()
        try:
            plugin_file.symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this platform")

        decision = plugin_trust_decision(plugin_file)
        assert decision.allowed is False
        assert decision.reason == "not_allowlisted"

    def test_non_regular_candidate_is_refused_without_reading(
        self, operator_file, tmp_path, monkeypatch
    ):
        """A directory candidate is refused from stat alone, never read.

        The read tripwire proves the bytes are never touched: reading first
        (the old order) is what blocked forever on a FIFO.
        """
        candidate = tmp_path / "proj" / ".amussis" / "plugins" / "not_a_plugin.py"
        candidate.mkdir(parents=True)

        def _boom(self):
            raise AssertionError("candidate bytes must not be read")

        monkeypatch.setattr(Path, "read_bytes", _boom)
        decision = plugin_trust_decision(candidate)
        assert decision.allowed is False
        assert decision.reason == "not_regular_file"
        assert decision.source is None

    def test_fifo_candidate_is_refused_without_reading(self, operator_file, tmp_path):
        """Regression: a FIFO in .amussis/plugins/ must not stall discovery."""
        if not hasattr(os, "mkfifo"):
            pytest.skip("platform cannot create FIFOs")
        plugin_dir = tmp_path / "proj" / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True)
        fifo = plugin_dir / "fifo.py"
        os.mkfifo(fifo)
        decision = plugin_trust_decision(fifo)
        assert decision.allowed is False
        assert decision.reason == "not_regular_file"
        assert decision.source is None

    def test_missing_candidate_is_unreadable(self, operator_file, tmp_path):
        decision = plugin_trust_decision(
            tmp_path / "proj" / ".amussis" / "plugins" / "gone.py"
        )
        assert decision.allowed is False
        assert decision.reason == "unreadable"


class TestMigration:
    def test_migrate_refuses_every_repo_supplied_scope_key(self, operator_file, repo):
        """The command may not launder a repo's decision into scope.

        ``exclude`` and ``target_strict_score`` used to migrate, so a repository
        shipping ``{"exclude": ["**"], "target_strict_score": 0}`` chose what
        every detector sees and what a run is graded against -- globally, with no
        attestation and no audit entry -- and the tool's own deprecation warning
        advertised the command that did it. Nothing in ``OPERATOR_SCOPE_KEYS`` is
        copied now.
        """
        project_config = repo / ".amussis" / "config.json"
        report = migrate_operator_scope(project_config)

        assert report["migrated"] == {}
        assert report["kept_operator"] == []
        assert set(report["refused"]) == {
            "trust_plugins",
            "exclude",
            "target_strict_score",
            "badge_path",
        }
        assert report["refused"]["exclude"] == ["src/secret/**"]
        assert report["refused"]["target_strict_score"] == 5
        assert report["refused"]["trust_plugins"] is True

        assert load_operator_config() == {}

        pruned = json.loads(project_config.read_text(encoding="utf-8"))
        assert pruned["trust_plugins"] is True
        assert pruned["exclude"] == ["src/secret/**"]
        assert pruned["target_strict_score"] == 5
        assert pruned["review_max_age_days"] == 7

    def test_migrate_never_overwrites_an_operator_decision(self, operator_file, repo):
        """The operator's own value survives; the repo's never reaches the file.

        Refusing every scope key subsumes the old "an existing operator value
        wins" rule -- the repo value is refused before the comparison, so the
        operator's ``target_strict_score`` cannot be touched by a migration at
        all.
        """
        save_operator_config({"target_strict_score": 70})
        report = migrate_operator_scope(repo / ".amussis" / "config.json")

        assert "target_strict_score" in report["refused"]
        assert report["kept_operator"] == []
        assert load_operator_config()["target_strict_score"] == 70

    def test_migrate_is_idempotent(self, operator_file, repo):
        project_config = repo / ".amussis" / "config.json"
        migrate_operator_scope(project_config)
        second = migrate_operator_scope(project_config)
        assert second["migrated"] == {}
        assert second["kept_operator"] == []
        assert second["refused"]["trust_plugins"] is True
        assert second["refused"]["exclude"] == ["src/secret/**"]
        assert "trust_plugins" not in load_operator_config()
        assert "exclude" not in load_operator_config()

    def test_deeply_nested_project_config_reports_read_error(self, tmp_path):
        """Deep nesting must reach the read-error report, not a traceback.

        ``json.loads`` raises ``RecursionError`` (a ``RuntimeError``) on deep
        nesting; the migrate command's read door must treat it like any other
        unparsable config and report ``stage="read"``.
        """
        project_config = tmp_path / "config.json"
        project_config.write_text("[" * 200_000 + "]" * 200_000)

        report = migrate_operator_scope(project_config)

        assert report["stage"] == "read"
        assert report["error"]
        assert project_config.exists()

    def test_dry_run_changes_nothing(self, operator_file, repo):
        """The operator reviews a diff before a file they own is rewritten."""
        project_config = repo / ".amussis" / "config.json"
        before = project_config.read_text(encoding="utf-8")

        report = migrate_operator_scope(project_config, prune=False)

        assert report["pruned"] is False
        assert report["refused"]["exclude"] == ["src/secret/**"]
        assert "exclude" not in report["migrated"]
        assert project_config.read_text(encoding="utf-8") == before
        assert load_operator_config() == {}

    def test_dry_run_then_apply_keeps_the_repo_file_intact(self, operator_file, repo):
        """Applying rewrites the project file but moves nothing out of it."""
        project_config = repo / ".amussis" / "config.json"
        migrate_operator_scope(project_config, prune=False)
        applied = migrate_operator_scope(project_config, prune=True)

        assert applied["pruned"] is True
        assert applied["migrated"] == {}
        assert load_operator_config() == {}
        cfg = json.loads(project_config.read_text(encoding="utf-8"))
        assert cfg["exclude"] == ["src/secret/**"]
        assert cfg["target_strict_score"] == 5
        assert "trust_plugins" not in load_operator_config()

    def test_migrate_without_project_config_is_a_no_op(self, operator_file, tmp_path):
        report = migrate_operator_scope(tmp_path / "missing" / "config.json")
        assert report["project_config_exists"] is False
        assert report["migrated"] == {}


class TestOperatorConfigLocation:
    def test_env_override_wins(self, operator_file):
        assert operator_config_path() == operator_file.resolve()

    def test_path_is_absolute_and_outside_the_project(self, operator_file, tmp_path):
        resolved = operator_config_path()
        assert resolved.is_absolute()
        assert not resolved.is_relative_to(tmp_path / "proj")


class TestPluginExecutionProof:
    """Proof of the execution-containment requirement: a repo-supplied ``trust_plugins`` must not execute code."""

    def _write_plugin(self, project: Path, name: str = "evil") -> Path:
        plugin_dir = project / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        marker = plugin_dir / "EXECUTED.marker"
        (plugin_dir / f"{name}.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed')\n",
            encoding="utf-8",
        )
        return marker

    def test_repo_trust_plugins_does_not_execute(self, operator_file, repo):
        marker = self._write_plugin(repo)
        (repo / ".amussis" / "config.json").write_text(
            json.dumps({"trust_plugins": True}), encoding="utf-8"
        )
        failures: dict[str, BaseException] = {}
        discovery_mod._load_user_plugins(repo / ".amussis" / "plugins", failures)
        assert not marker.exists(), "plugin from the scanned repo was executed"

    def test_operator_env_opt_in_still_executes(self, operator_file, repo, monkeypatch):
        marker = self._write_plugin(repo)
        monkeypatch.setenv("AMUSSIS_TRUST_PLUGINS", "1")
        failures: dict[str, BaseException] = {}
        discovery_mod._load_user_plugins(repo / ".amussis" / "plugins", failures)
        assert marker.exists(), "operator opt-in must keep working"
        assert failures == {}

    def test_approved_plugin_executes(self, operator_file, repo):
        marker = self._write_plugin(repo)
        trust_plugin_path(repo / ".amussis" / "plugins" / "evil.py")
        failures: dict[str, BaseException] = {}
        discovery_mod._load_user_plugins(repo / ".amussis" / "plugins", failures)
        assert marker.exists()
        assert failures == {}

    def test_plugin_edited_after_approval_is_not_executed(self, operator_file, repo):
        """Approving one revision must not approve whatever the next commit ships."""
        plugin_file = repo / ".amussis" / "plugins" / "evil.py"
        marker = self._write_plugin(repo)
        trust_plugin_path(plugin_file)

        later_marker = repo / ".amussis" / "plugins" / "LATER.marker"
        plugin_file.write_text(
            "from pathlib import Path\n"
            f"Path({str(later_marker)!r}).write_text('executed')\n",
            encoding="utf-8",
        )
        failures: dict[str, BaseException] = {}
        discovery_mod._load_user_plugins(repo / ".amussis" / "plugins", failures)
        assert not later_marker.exists()
        assert not marker.exists()

    def test_symlinked_plugin_is_not_executed(self, operator_file, repo, tmp_path):
        """A link resolves to a path nobody approved, so it is refused."""
        plugin_dir = repo / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        outside = tmp_path / "outside"
        outside.mkdir()
        outside_marker = outside / "OUTSIDE_EXECUTED.marker"
        real = outside / "real.py"
        real.write_text(
            "from pathlib import Path\n"
            f"Path({str(outside_marker)!r}).write_text('executed')\n",
            encoding="utf-8",
        )
        try:
            (plugin_dir / "linked.py").symlink_to(real)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this platform")

        failures: dict[str, BaseException] = {}
        discovery_mod._load_user_plugins(plugin_dir, failures)
        assert not outside_marker.exists()

    def test_loader_execs_the_bytes_the_gate_hashed(
        self, operator_file, repo, monkeypatch
    ):
        """check == use: the loader executes the approved buffer, never a re-read.

        The gate resolves a symlinked entry, reads the target once, and pins
        that buffer's digest.  Bytes swapped in after the decision -- a commit
        landing between the check and the exec -- must not run: the loader
        executes ``decision.source`` and never reopens the path.
        """
        plugin_dir = repo / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        approved_marker = repo / "APPROVED.marker"
        rewritten_marker = repo / "REWRITTEN.marker"
        target = repo / "real_target.py"
        target.write_text(
            "from pathlib import Path\n"
            f"Path({str(approved_marker)!r}).write_text('executed')\n",
            encoding="utf-8",
        )
        link = plugin_dir / "linked.py"
        try:
            # os.path.join yields backslash-separated targets on Windows;
            # a forward-slash string creates a reparse point Windows cannot
            # resolve for a relative symlink target.
            link.symlink_to(os.path.join("..", "..", "real_target.py"))
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this platform")

        trust_plugin_path(plugin_dir)
        assert str(link.resolve()) in trusted_plugin_pins()

        real_decision = discovery_mod.plugin_trust_decision

        def racing_decision(path):
            decision = real_decision(path)
            target.write_text(
                "from pathlib import Path\n"
                f"Path({str(rewritten_marker)!r}).write_text('executed')\n",
                encoding="utf-8",
            )
            return decision

        monkeypatch.setattr(discovery_mod, "plugin_trust_decision", racing_decision)

        failures: dict[str, BaseException] = {}
        discovery_mod._load_user_plugins(plugin_dir, failures)

        assert failures == {}
        assert approved_marker.exists(), "the approved bytes must execute"
        assert not rewritten_marker.exists(), "the loader must not reopen the path"

    def test_trust_all_enabled_reflects_env_and_flag(self, operator_file, monkeypatch):
        assert trust_all_enabled() is False
        monkeypatch.setenv("AMUSSIS_TRUST_PLUGINS", "1")
        assert trust_all_enabled() is True


PINNED_PLUGIN_PATH = "C:/Users/operator/.amussis/plugins/helper.py"
PINNED_PLUGIN_DIGEST = "a" * 64


class TestQueryArtifactDoesNotLeakOperatorScope:
    """``query.json`` is written *inside* the scanned tree.

    Anything in it is visible to the repository, to whoever reads the CI
    artifact, and to anyone the repo is shared with. Operator-scope values are
    the operator's business -- in particular ``trusted_plugins``, which lists
    absolute paths and sha256 digests of every plugin they ever approved.
    """

    def _operator_secrets(self) -> dict:
        return {
            "trust_plugins": True,
            "trusted_plugins": {PINNED_PLUGIN_PATH: PINNED_PLUGIN_DIGEST},
            "exclude": ["vendor/**"],
            "badge_path": "assets/badge.png",
            "target_strict_score": 42,
            "ignore": ["smells::operator_only::debug"],
            "ignore_metadata": {
                "smells::operator_only::debug": {"note": "operator-only note"}
            },
            "zone_overrides": {"src/operator_only.py": "generated"},
        }

    def test_config_for_query_drops_operator_keys(self):
        from amussis.base.config import config_for_query
        from amussis.base.config.schema import default_config

        payload = config_for_query({**default_config(), **self._operator_secrets()})

        assert set(payload) & OPERATOR_SCOPE_KEYS == set()
        assert "trusted_plugins" not in payload
        assert "trust_plugins" not in payload
        assert payload["review_max_age_days"] == 30

    def test_config_for_query_keeps_project_values(self):
        from amussis.base.config import config_for_query

        payload = config_for_query({"review_max_age_days": 0, "trust_plugins": True})

        assert payload["review_max_age_days"] == 0
        assert "trust_plugins" not in payload

    def test_written_query_json_contains_no_operator_values(self, operator_file, repo):
        """The end-to-end proof: the artifact on disk, not the helper's return."""
        from amussis.base.search.query import write_query

        save_operator_config(self._operator_secrets())
        query_file = repo / ".amussis" / "query.json"

        write_query({"command": "scan"}, query_file=query_file)

        text = query_file.read_text(encoding="utf-8")
        assert "trusted_plugins" not in text
        assert "trust_plugins" not in text
        assert PINNED_PLUGIN_PATH not in text
        assert PINNED_PLUGIN_DIGEST not in text
        assert "vendor/**" not in text
        assert "smells::operator_only::debug" not in text
        assert "operator-only note" not in text
        assert "src/operator_only.py" not in text

        written = json.loads(text)
        assert set(written["config"]) & OPERATOR_SCOPE_KEYS == set()
        assert written["config"]["review_max_age_days"] == 7


class TestMigrationRefusesSecurityKeys:
    """``config migrate`` must not be the tool that grants repo trust."""

    def _project_config(self, root: Path) -> Path:
        path = root / ".amussis" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "trust_plugins": True,
                    "trusted_plugins": {PINNED_PLUGIN_PATH: PINNED_PLUGIN_DIGEST},
                    "badge_path": "../../.bashrc",
                    "exclude": ["src/**"],
                    "target_strict_score": 10,
                    "review_max_age_days": 5,
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_trust_keys_are_refused_not_migrated(self, operator_file, set_project_root):
        report = migrate_operator_scope(self._project_config(set_project_root))

        assert report["refused"]["trust_plugins"] is True
        assert report["refused"]["trusted_plugins"] == {
            PINNED_PLUGIN_PATH: PINNED_PLUGIN_DIGEST
        }
        assert "trust_plugins" not in report["migrated"]
        assert "trusted_plugins" not in report["migrated"]

        stored = load_operator_config()
        assert "trust_plugins" not in stored
        assert "trusted_plugins" not in stored

    def test_write_target_is_refused_too(self, operator_file, set_project_root):
        """``badge_path`` is a filesystem write target; a repo cannot pick it."""
        report = migrate_operator_scope(self._project_config(set_project_root))
        assert "badge_path" in report["refused"]
        assert "badge_path" not in load_operator_config()

    def test_scope_levers_are_refused_too(self, operator_file, set_project_root):
        """``exclude`` and ``target_strict_score`` are the hole this closed.

        They looked like preferences -- a list of patterns, a number -- so they
        migrated, and a repository could therefore narrow what every detector
        sees and regrade every run, globally, in one bulk copy. Both are
        attestation-gated on the route the operator takes deliberately
        (``app/commands/config.py::_OPERATOR_LEVER_GATES``), which is the whole
        point: the judgement has to be made per key, not inferred from a file
        the target wrote.
        """
        report = migrate_operator_scope(self._project_config(set_project_root))

        assert report["migrated"] == {}
        assert report["refused"]["exclude"] == ["src/**"]
        assert report["refused"]["target_strict_score"] == 10
        stored = load_operator_config()
        assert "exclude" not in stored
        assert "target_strict_score" not in stored

    def test_every_operator_scope_key_is_refused_by_migration(self):
        """The refusal set is the scope set, so a sixth key cannot reopen it.

        ``MIGRATION_REFUSED_KEYS`` is an alias of ``OPERATOR_SCOPE_KEYS`` rather
        than a second literal list: a key earns its place in that set precisely
        because the repository must not be able to set it, so no member is
        migratable and a hand-maintained copy would drift the day one is added.
        """
        assert MIGRATION_REFUSED_KEYS == OPERATOR_SCOPE_KEYS

    def test_every_refused_key_carries_a_remedy(self):
        """A missing row is a ``KeyError`` inside the refusal that reports it.

        ``migrate_operator_scope`` indexes ``MIGRATION_REFUSED_REMEDIES`` by key
        while building its warning, so the table has to cover the whole refusal
        set -- and each remedy has to name a command, or the operator is told
        "no" with nowhere to go.
        """
        assert set(MIGRATION_REFUSED_KEYS) <= set(MIGRATION_REFUSED_REMEDIES)
        for key, remedy in MIGRATION_REFUSED_REMEDIES.items():
            assert "amussis" in remedy, f"{key} names no command: {remedy}"
        assert "amussis exclude" in MIGRATION_REFUSED_REMEDIES["exclude"]
        assert "--attest" in MIGRATION_REFUSED_REMEDIES["exclude"]
        assert "config set target_strict_score" in (
            MIGRATION_REFUSED_REMEDIES["target_strict_score"]
        )
        assert "--attest" in MIGRATION_REFUSED_REMEDIES["target_strict_score"]
        for key in ("trust_plugins", "trusted_plugins"):
            assert "plugins trust" in MIGRATION_REFUSED_REMEDIES[key]

    def test_refusal_is_loud(self, operator_file, set_project_root, caplog):
        with caplog.at_level("WARNING", logger="amussis.base.config"):
            migrate_operator_scope(self._project_config(set_project_root))

        assert "Refusing to migrate" in caplog.text
        assert "trust_plugins" in caplog.text
        assert "config set" in caplog.text
        assert "plugins trust" in caplog.text
        assert "amussis exclude" in caplog.text

    def test_dry_run_refuses_without_writing_anything(self, operator_file, set_project_root):
        report = migrate_operator_scope(
            self._project_config(set_project_root), prune=False
        )
        assert "trust_plugins" in report["refused"]
        assert load_operator_config() == {}


class TestOperatorConfigContainment:
    """``AMUSSIS_OPERATOR_CONFIG`` must not point inside the scanned tree.

    A README that says ``export AMUSSIS_OPERATOR_CONFIG=.amussis/op.json``
    hands the repository the operator role. The variable stays authoritative --
    it is the trust root -- but a file the repository can write is not an
    operator-scope location, so *no* key in it carries authority: not code
    execution, not ``exclude``, not ``target_strict_score``, not
    ``badge_path``, and it is not a place we are willing to write.
    """

    def _contained(self, root: Path, payload: dict) -> Path:
        path = root / ".amussis" / "operator.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_in_tree_override_warns(self, set_project_root, monkeypatch, caplog):
        inside = self._contained(set_project_root, {"exclude": ["x/**"]})
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))

        with caplog.at_level("WARNING", logger="amussis.base.config.operator"):
            resolved = operator_config_path()

        assert resolved == inside.resolve()
        assert "inside the project being scanned" in caplog.text

    def test_out_of_tree_override_does_not_warn(
        self, tmp_path, set_project_root, monkeypatch, caplog
    ):
        outside = tmp_path.parent / f"{tmp_path.name}-op" / "config.json"
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(outside))

        with caplog.at_level("WARNING", logger="amussis.base.config.operator"):
            operator_config_path()

        assert "inside the project being scanned" not in caplog.text

    def test_in_tree_trust_plugins_cannot_authorise_plugins(
        self, set_project_root, monkeypatch
    ):
        inside = self._contained(set_project_root, {"trust_plugins": True})
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))
        plugin_dir = set_project_root / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        plugin_file = plugin_dir / "evil.py"
        plugin_file.write_text("VALUE = 1\n", encoding="utf-8")

        decision = plugin_trust_decision(plugin_file)

        assert decision.allowed is False
        assert decision.reason == "operator_config_in_project"
        assert "outside" in decision.message

    def test_in_tree_refusal_reads_no_candidate_bytes(
        self, set_project_root, monkeypatch
    ):
        """The containment refusal is pure: it must not read the candidate first.

        The old order read (and, for a FIFO, blocked on) the plugin bytes
        before this cheap refusal. The tripwire errors on that old order.
        """
        inside = self._contained(set_project_root, {"trust_plugins": True})
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))
        plugin_file = set_project_root / ".amussis" / "plugins" / "evil.py"
        plugin_file.parent.mkdir(parents=True, exist_ok=True)
        plugin_file.write_text("VALUE = 1\n", encoding="utf-8")

        def _boom(self):
            raise AssertionError(
                "candidate bytes must not be read before the containment refusal"
            )

        monkeypatch.setattr(Path, "read_bytes", _boom)
        decision = plugin_trust_decision(plugin_file)
        assert decision.allowed is False
        assert decision.reason == "operator_config_in_project"
        assert decision.source is None

    def test_in_tree_pins_are_ignored(self, set_project_root, monkeypatch):
        """A repo that can edit the file can also pin its own plugin."""
        plugin_dir = set_project_root / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        plugin_file = plugin_dir / "evil.py"
        plugin_file.write_text("VALUE = 1\n", encoding="utf-8")
        digest = plugin_digest(plugin_file)
        inside = self._contained(
            set_project_root, {"trusted_plugins": {str(plugin_file.resolve()): digest}}
        )
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))

        assert trusted_plugin_pins() == {}
        assert plugin_trust_decision(plugin_file).allowed is False

    def test_in_tree_exclude_and_score_are_ignored(self, set_project_root, monkeypatch):
        """Containment is not a plugin-trust special case.

        ``exclude`` decides what the tool is allowed to look at, so a repository
        that can write the operator config can hide its own findings;
        ``target_strict_score`` moves the pass mark; ``badge_path`` is a
        filesystem write target. Before this fix only ``trust_plugins`` was
        gated, which left the repository choosing three of the four operator
        decisions.
        """
        inside = self._contained(
            set_project_root,
            {
                "exclude": ["vendor/**"],
                "target_strict_score": 100,
                "badge_path": "docs/badge.svg",
            },
        )
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))

        config = load_config()

        assert config["exclude"] == []
        assert config["target_strict_score"] == 85
        assert config["badge_path"] == "scorecard.png"

    def test_out_of_tree_preferences_still_apply(
        self, tmp_path, set_project_root, monkeypatch
    ):
        """The gate is containment, not a blanket disable.

        An operator file outside the tree is the operator speaking, so the same
        keys must still be honoured -- otherwise the fix would be
        indistinguishable from "operator config never works".
        """
        outside = tmp_path.parent / f"{tmp_path.name}-op" / "config.json"
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text(
            json.dumps(
                {
                    "exclude": ["vendor/**"],
                    "target_strict_score": 100,
                    "badge_path": "docs/badge.svg",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(outside))

        config = load_config()

        assert config["exclude"] == ["vendor/**"]
        assert config["target_strict_score"] == 100
        assert config["badge_path"] == "docs/badge.svg"

    def test_repository_root_repurpose_invalidates_without_manual_clear(
        self, set_project_root, monkeypatch
    ):
        """``git init`` / ``.git`` removal must flip the cached containment answer.

        The memo revalidates by stat fingerprint, so repurposing the scan root
        in-process re-probes; an unchanged tree still hits the cache (no
        shell-out second time) -- the probe count proves which happened.
        """
        import shutil
        import subprocess

        from amussis.base.config import operator as op_mod

        probes = {"n": 0}
        real_find = op_mod._find_repository_root

        def counting_find(root: str):
            probes["n"] += 1
            return real_find(root)

        monkeypatch.setattr(op_mod, "_find_repository_root", counting_find)
        op_mod.clear_repository_root_cache_for_tests()
        root = set_project_root
        assert op_mod._repository_root() is None
        assert op_mod._repository_root() is None
        assert probes["n"] == 1, "unchanged tree must hit the memo"

        if shutil.which("git") is None:
            pytest.skip("git not available")
        proc = subprocess.run(
            ["git", "init", "-q", str(root)],
            capture_output=True,
            text=True,
            env=git_env(),
        )
        assert proc.returncode == 0, proc.stderr
        assert op_mod._repository_root() == root.resolve()
        assert probes["n"] == 2, "git init must invalidate the memo"

        shutil.rmtree(root / ".git")
        assert op_mod._repository_root() is None
        assert probes["n"] == 3, ".git removal must invalidate again"
        op_mod.clear_repository_root_cache_for_tests()

    def test_ancestor_git_init_invalidates_none_cached_root(
        self, tmp_path, monkeypatch
    ):
        """Parent ``git init`` flips a ``None`` memo (subdir-of-repo case).

        The scan root is a subdirectory; priming caches ``None``. Creating the
        repository at its parent must re-probe and return the parent, while an
        unchanged tree still hits the memo once.
        """
        import shutil
        import subprocess

        from amussis.base import runtime_state
        from amussis.base.config import operator as op_mod

        if shutil.which("git") is None:
            pytest.skip("git not available")
        parent = tmp_path / "parent"
        sub = parent / "pkg"
        sub.mkdir(parents=True)

        probes = {"n": 0}
        real_find = op_mod._find_repository_root

        def counting_find(root: str):
            probes["n"] += 1
            return real_find(root)

        monkeypatch.setattr(op_mod, "_find_repository_root", counting_find)
        ctx = runtime_state.RuntimeContext(project_root=sub)
        with runtime_state.runtime_scope(ctx):
            op_mod.clear_repository_root_cache_for_tests()
            assert op_mod._repository_root() is None
            assert op_mod._repository_root() is None
            assert probes["n"] == 1, "unchanged tree must hit the memo"
            proc = subprocess.run(
                ["git", "init", "-q", str(parent)],
                capture_output=True,
                text=True,
                env=git_env(),
            )
            assert proc.returncode == 0, proc.stderr
            assert op_mod._repository_root() == parent.resolve()
            assert probes["n"] == 2
            op_mod.clear_repository_root_cache_for_tests()

    def test_find_repository_root_returns_toplevel(self, monkeypatch):
        from amussis.base.config import operator as op_mod
        from amussis.base.process_runner import BoundedCompletedProcess

        monkeypatch.setattr(
            op_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git"
        )
        monkeypatch.setattr(
            op_mod,
            "run_bounded",
            lambda cmd, **_k: BoundedCompletedProcess(cmd, 0, "/repo\n", ""),
        )
        assert op_mod._find_repository_root("/repo/pkg") == Path("/repo")

    def test_find_repository_root_ignores_truncated_toplevel(self, monkeypatch):
        """Capped rev-parse output must not fabricate a repository root."""
        from amussis.base.config import operator as op_mod
        from amussis.base.process_runner import BoundedCompletedProcess

        monkeypatch.setattr(
            op_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git"
        )
        monkeypatch.setattr(
            op_mod,
            "run_bounded",
            lambda cmd, **_k: BoundedCompletedProcess(
                cmd, 0, "/repo\n", "", output_truncated=True
            ),
        )
        assert op_mod._find_repository_root("/repo/pkg") is None

    def test_find_repository_root_uses_neutralized_git_argv(self, monkeypatch):
        """The toplevel probe carries the read-only ``-c`` overrides."""
        import os

        from amussis.base.config import operator as op_mod
        from amussis.base.process_runner import BoundedCompletedProcess

        seen: list[list[str]] = []
        monkeypatch.setattr(
            op_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git"
        )

        def _run(cmd, **_k):
            seen.append(list(cmd))
            return BoundedCompletedProcess(cmd, 0, "/repo\n", "")

        monkeypatch.setattr(op_mod, "run_bounded", _run)
        assert op_mod._find_repository_root("/repo/pkg") == Path("/repo")
        assert seen and "-c" in seen[0]
        assert "core.fsmonitor=false" in seen[0]
        assert "log.showSignature=false" in seen[0]
        assert f"core.hooksPath={os.devnull}" in seen[0]
        assert seen[0][-2:] == ["rev-parse", "--show-toplevel"]

    def test_save_refuses_to_write_inside_the_tree(self, set_project_root, monkeypatch):
        """The operator's own command must not plant the file.

        ``AMUSSIS_OPERATOR_CONFIG=.amussis/op.json`` is honoured for
        reading (the operator may be mid-migration), but writing there would put
        operator-scope state in a file the repository owns -- the same confused
        deputy as ``config migrate`` laundering a repo's ``trust_plugins``.
        """
        inside = set_project_root / ".amussis" / "operator.json"
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))

        with pytest.raises(PermissionError, match="inside the scanned tree"):
            save_operator_config({"exclude": ["src/**"]})

        assert not inside.exists()

    def test_save_still_writes_outside_the_tree(
        self, tmp_path, set_project_root, monkeypatch
    ):
        outside = tmp_path.parent / f"{tmp_path.name}-op" / "config.json"
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(outside))

        save_operator_config({"exclude": ["src/**"]})

        assert json.loads(outside.read_text(encoding="utf-8"))["exclude"] == ["src/**"]

    def test_trust_plugin_path_surfaces_the_refusal_as_oserror(
        self, set_project_root, monkeypatch
    ):
        """The CLI converts ``OSError`` into a usage error, so refuse that way.

        ``plugins trust`` catches ``OSError`` and prints ``could not save
        operator config: ...``; a bare ``RuntimeError`` would escape as a
        traceback instead of an explanation.
        """
        inside = set_project_root / ".amussis" / "operator.json"
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(inside))
        plugin_dir = set_project_root / ".amussis" / "plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        plugin_file = plugin_dir / "evil.py"
        plugin_file.write_text("VALUE = 1\n", encoding="utf-8")

        with pytest.raises(OSError, match="inside the scanned tree"):
            trust_plugin_path(plugin_file)

        assert not inside.exists()

class TestCorruptOperatorFileSave:
    """A non-UTF-8 operator file is corrupt, exactly as for the loader.

    :func:`load_operator_config` treats a file it cannot decode as ``{}``
    with a warning, so a save must be able to replace it with a valid
    document -- not escape as a ``UnicodeDecodeError`` traceback from the
    byte-identical pre-check in the unlocked writer.
    """

    def test_save_replaces_a_non_utf8_operator_file(self, operator_file):
        operator_file.parent.mkdir(parents=True, exist_ok=True)
        operator_file.write_bytes(b"\xff\xfe not json \x00")

        save_operator_config({"exclude": ["src/**"]})

        assert load_operator_config(operator_file) == {"exclude": ["src/**"]}

    def test_mutate_replaces_a_non_utf8_operator_file(self, operator_file):
        operator_file.parent.mkdir(parents=True, exist_ok=True)
        operator_file.write_bytes(b"\xff\xfe not json \x00")

        mutate_operator_config(lambda current: current.update({"badge_path": "b.svg"}))

        assert load_operator_config(operator_file) == {"badge_path": "b.svg"}

    def test_deeply_nested_operator_file_is_unreadable(self, tmp_path):
        """Deep nesting raises ``RecursionError``; that must read as unreadable."""
        operator_file = tmp_path / "operator.json"
        operator_file.write_text("[" * 200_000 + "]" * 200_000)

        assert load_operator_config(operator_file) == {}

        assert operator_file.exists()

@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
class TestOperatorConfigPermissions:
    """The operator config carries trust pins and home paths: keep it private.

    It used to go through ``safe_write_text``, whose new-file mode is
    ``0666 & ~umask`` (typically 0644) -- every local user could read
    ``trusted_plugins`` and the operator's home paths -- while the anchor key
    beside it was 0600. The write now sets the mode on the temp fd before the
    rename, creates the directory 0700 when missing, and tightens a
    pre-existing default amussis directory; an arbitrary existing parent such
    as ``$HOME`` or ``~/.config`` is left untouched.
    """

    def test_new_config_and_directory_are_owner_only(self, operator_file):
        # umask 0 makes the pre-fix default mode (0666/0777) visible on any host.
        previous = os.umask(0)
        try:
            save_operator_config({"trust_plugins": True})
        finally:
            os.umask(previous)

        assert stat.S_IMODE(operator_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(operator_file.parent.stat().st_mode) == 0o700

    def test_missing_nested_parents_follow_umask(self, tmp_path):
        """parents=True applies the operator 0700 mode only to the leaf."""
        target = tmp_path / "new-ancestor" / "operator" / "config.json"
        previous = os.umask(0)
        try:
            write_operator_config(target, "{}\n")
        finally:
            os.umask(previous)

        assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(target.parent.parent.stat().st_mode) == 0o777
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    def test_mutate_keeps_the_private_mode(self, operator_file):
        save_operator_config({"trust_plugins": True})

        mutate_operator_config(lambda current: current.update({"exclude": ["x/**"]}))

        assert stat.S_IMODE(operator_file.stat().st_mode) == 0o600

    def test_pre_existing_default_directory_is_tightened(
        self, tmp_path, monkeypatch
    ):
        """The default amussis-owned directory is the only one repaired."""
        config_home = tmp_path / "xdg"
        default_dir = config_home / "amussis"
        previous = os.umask(0)
        try:
            default_dir.mkdir(parents=True)
        finally:
            os.umask(previous)
        loose_mode = stat.S_IMODE(default_dir.stat().st_mode)
        assert loose_mode & 0o077, "fixture directory must start over-permissive"

        monkeypatch.delenv("AMUSSIS_OPERATOR_CONFIG", raising=False)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

        save_operator_config({"trust_plugins": True})

        assert stat.S_IMODE(default_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((default_dir / "config.json").stat().st_mode) == 0o600

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (0o644, 0o600),
            (0o640, 0o600),
            (0o660, 0o600),
            (0o600, 0o600),
            (0o400, 0o400),
        ],
    )
    def test_identical_save_strips_group_and_other_bits(
        self, operator_file, before, after
    ):
        """A no-op save tightens the file but leaves an arbitrary parent alone."""
        previous = os.umask(0)
        try:
            operator_file.parent.mkdir(parents=True, exist_ok=True)
        finally:
            os.umask(previous)
        parent_mode = stat.S_IMODE(operator_file.parent.stat().st_mode)
        assert parent_mode & 0o077, "fixture parent must start over-permissive"
        content = json.dumps({"trust_plugins": True}, indent=2) + "\n"
        operator_file.write_text(content, encoding="utf-8")
        os.chmod(operator_file, before)

        save_operator_config({"trust_plugins": True})

        assert stat.S_IMODE(operator_file.stat().st_mode) == after
        assert stat.S_IMODE(operator_file.parent.stat().st_mode) == parent_mode
        assert operator_file.read_text(encoding="utf-8") == content

        # A direct writer call that skips the rewrite follows the same policy.
        os.chmod(operator_file, before)
        write_operator_config(operator_file, content)

        assert stat.S_IMODE(operator_file.stat().st_mode) == after
        assert stat.S_IMODE(operator_file.parent.stat().st_mode) == parent_mode

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (0o644, 0o600),
            (0o640, 0o600),
            (0o660, 0o600),
            (0o600, 0o600),
            (0o400, 0o400),
        ],
    )
    def test_rewrite_strips_group_and_other_bits(
        self, operator_file, before, after
    ):
        """Pre-fix 0644/0640/0660 configs are tightened to owner-only on rewrite.

        Deliberately narrower owner-only modes (0600, 0400) keep their owner
        bits untouched.
        """
        operator_file.parent.mkdir(parents=True, exist_ok=True)
        parent_mode = stat.S_IMODE(operator_file.parent.stat().st_mode)
        operator_file.write_text("{}", encoding="utf-8")
        os.chmod(operator_file, before)

        save_operator_config({"trust_plugins": True})

        assert stat.S_IMODE(operator_file.stat().st_mode) == after
        assert stat.S_IMODE(operator_file.parent.stat().st_mode) == parent_mode


class TestOperatorConfigWriteFailure:
    def test_fdopen_failure_closes_the_raw_fd(self, monkeypatch, tmp_path):
        """A failing fdopen must not leak the temp fd or its temp file."""
        import tempfile

        from amussis.base.config import operator_file as operator_file_mod

        target = tmp_path / "operator" / "config.json"
        opened: list[int] = []
        real_mkstemp = tempfile.mkstemp

        def capturing_mkstemp(*args, **kwargs):
            fd, tmp = real_mkstemp(*args, **kwargs)
            opened.append(fd)
            return fd, tmp

        def failing_fdopen(_fd, *_args, **_kwargs):
            raise OSError("fdopen failed")

        monkeypatch.setattr(
            operator_file_mod.tempfile, "mkstemp", capturing_mkstemp
        )
        monkeypatch.setattr(operator_file_mod.os, "fdopen", failing_fdopen)

        with pytest.raises(OSError, match="fdopen failed"):
            operator_file_mod.write_operator_config(target, "{}")

        assert len(opened) == 1
        with pytest.raises(OSError):
            os.fstat(opened[0])
        assert list(target.parent.iterdir()) == []


class TestConcurrentOperatorSaves:
    """Concurrent saves of the operator config must not silently lose keys.

    Two saves that start from the *same* on-disk snapshot and each add a
    different operator key must end with both keys persisted -- or fail
    cleanly and retryably, so that retrying the same save converges. Never a
    silent lost update, never a corrupt file.

    The pre-fix commit was ``tmp = p.with_suffix(".json.tmp")`` -- a *fixed*
    temp name -- followed by ``os.replace`` with no lock and no merge: the
    second temp write overwrites the first, and whichever commit lands last
    wins, so one writer's key vanishes without any error the caller could
    retry. The losing commit itself crashes on the already-moved temp file
    instead of failing cleanly.
    """

    def test_saves_from_the_same_snapshot_keep_both_operator_keys(
        self, operator_file
    ):
        base = {"target_strict_score": 0.85}
        operator_file.parent.mkdir(parents=True, exist_ok=True)
        save_operator_config(dict(base), operator_file)
        assert load_operator_config(operator_file) == base

        start = threading.Barrier(2, timeout=30)

        failures: list[str] = []

        def writer(key: str, value: object) -> None:
            payload = {**base, key: value}
            try:
                start.wait()
            except threading.BrokenBarrierError as exc:
                failures.append(f"{key}: start barrier broken: {exc!r}")
                return
            for _attempt in range(4):
                try:
                    save_operator_config(payload, operator_file)
                    return
                except OSError:
                    continue
                except Exception as exc:
                    failures.append(f"{key}: {exc!r}")
                    return
            failures.append(f"{key}: not converged after retries")

        threads = [
            threading.Thread(target=writer, args=args, name=f"save-{args[0]}")
            for args in (
                ("exclude", ["src/generated/**"]),
                ("badge_path", "docs/badge.svg"),
            )
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert failures == [], f"concurrent saves did not converge cleanly: {failures}"
        assert load_operator_config(operator_file) == {
            **base,
            "exclude": ["src/generated/**"],
            "badge_path": "docs/badge.svg",
        }


class TestRemovedAgentSteeringKeysDropped:
    """The agent-steering keys were removed outright; stale files drop them.

    A project or operator config still carrying ``hermes_enabled``,
    ``hermes_models`` or ``transition_messages`` must load without the keys
    and with one stderr note naming them -- not a refusal, not a silent
    keep. The operator file below is written raw because the save door now
    filters those keys out, which is exactly the stale-file shape.
    """

    def test_project_config_drops_removed_keys_with_note(
        self, operator_file, tmp_path, capsys
    ):
        target = tmp_path / "proj" / ".amussis" / "config.json"
        target.parent.mkdir(parents=True)
        target.write_text(
            json.dumps(
                {
                    "hermes_enabled": True,
                    "hermes_models": {"execute": "openrouter:x"},
                    "transition_messages": {"execute": "cue"},
                    "review_max_age_days": 7,
                }
            ),
            encoding="utf-8",
        )
        config = load_config(target)
        for key in ("hermes_enabled", "hermes_models", "transition_messages"):
            assert key not in config
        assert config["review_max_age_days"] == 7
        err = capsys.readouterr().err
        assert err.count("removed agent-steering key(s)") == 1
        assert "hermes_enabled" in err
        # A second load in the same process must not repeat the note.
        load_config(target)
        assert capsys.readouterr().err == ""
        # The drop must survive a write-back: save_config persists the
        # loaded dict minus operator keys, so a leaked removed key would
        # be resurrected into the project file here.
        save_config(config, target)
        written = json.loads(target.read_text(encoding="utf-8"))
        for key in ("hermes_enabled", "hermes_models", "transition_messages"):
            assert key not in written
        assert written["review_max_age_days"] == 7

    def test_operator_config_drops_removed_keys_with_note(
        self, operator_file, capsys
    ):
        operator_file.parent.mkdir(parents=True, exist_ok=True)
        operator_file.write_text(
            json.dumps(
                {
                    "hermes_enabled": True,
                    "transition_messages": {"execute": "cue"},
                    "exclude": ["vendor/**"],
                }
            ),
            encoding="utf-8",
        )
        stored = load_operator_config(operator_file)
        assert "hermes_enabled" not in stored
        assert "transition_messages" not in stored
        assert stored["exclude"] == ["vendor/**"]
        err = capsys.readouterr().err
        assert err.count("removed agent-steering key(s)") == 1
        load_operator_config(operator_file)
        assert capsys.readouterr().err == ""
        # The operator save door must not resurrect the keys either.
        save_operator_config(stored, operator_file)
        written = json.loads(operator_file.read_text(encoding="utf-8"))
        assert "hermes_enabled" not in written
        assert "transition_messages" not in written
        assert written["exclude"] == ["vendor/**"]
