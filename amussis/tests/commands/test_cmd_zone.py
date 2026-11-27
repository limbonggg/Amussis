"""Tests for amussis.app.commands.zone — scoped zone overrides.

Storage is the version-2 operator envelope: project buckets keyed by the
canonical resolved root, plus a ``global`` map stored for every project (a
valid value applies there; an invalid one is ignored), readable from the
pre-v2 flat form. The rules pinned here:

* ``zone set`` writes only the current project's bucket;
* ``zone clear`` removes only the current project's entry;
* ``zone clear --global`` removes one all-project entry and says so;
* ``zone adopt`` moves one global entry here, with attestation/audit order;
* reads never rewrite the operator file;
* malformed envelopes warn on read and are refused, never discarded, on write.
"""

import contextvars
import json
import sys
import threading
from types import SimpleNamespace

import pytest

import amussis.app.commands.scan.workflow as workflow
import amussis.app.commands.zone as zone_mod
import amussis.base.config as config_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.zone import (
    _zone_adopt,
    _zone_clear,
    _zone_set,
    _zone_show,
    cmd_zone,
)
from amussis.base.config.zone_scope import (
    canonical_project_key,
    read_zone_overrides,
)
from amussis.base.exception_sets import EXIT_USAGE, CommandError, UsageError
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._state.filtering import make_issue
from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.zones import (
    EXCLUDED_ZONE_VALUES,
    FINDING_REMOVING_ZONE_VALUES,
    ZONE_POLICIES,
    Zone,
    zone_removes_findings,
)
from amussis.languages.framework import make_lang_run
from amussis.languages.python import PythonConfig

# A valid attestation: "not gaming" plus one of "i have actually"/"reviewed".
ATTEST = "I have actually reviewed the file and I am not gaming the score"


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


def _make_project(
    tmp_path,
    monkeypatch,
    *,
    name="root",
    files=("src/foo.ts",),
):
    """Create a project tree with real files and point the tool at it.

    Zone overrides are exact file keys: an override for a path the project
    does not contain can never be applied, so the command refuses it instead
    of persisting a phantom.
    """
    root = tmp_path / name
    for rel_path in files:
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("export const x = 1;\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return root


def _project(tmp_path, monkeypatch, files=("src/foo.ts",)):
    return _make_project(tmp_path, monkeypatch, files=files)


def _canonical(root) -> str:
    return canonical_project_key(project_root=root)


def _set_args(
    tmp_path,
    config,
    *,
    zone_path="src/foo.ts",
    zone_value="test",
    attest=ATTEST,
):
    return SimpleNamespace(
        zone_path=zone_path,
        zone_value=zone_value,
        attest=attest,
        lang=None,
        path=".",
        state=str(tmp_path / "state.json"),
        runtime=CommandRuntime(
            config=config,
            state={},
            state_path=None,
        ),
    )


def _clear_args(
    tmp_path,
    config,
    *,
    zone_path="src/foo.ts",
    global_scope=False,
):
    return SimpleNamespace(
        zone_path=zone_path,
        global_scope=global_scope,
        lang=None,
        path=".",
        state=str(tmp_path / "state.json"),
        runtime=CommandRuntime(
            config=config,
            state={},
            state_path=None,
        ),
    )


def _adopt_args(tmp_path, config, *, zone_path="src/foo.ts", attest=ATTEST):
    return SimpleNamespace(
        zone_path=zone_path,
        attest=attest,
        lang=None,
        path=".",
        state=str(tmp_path / "state.json"),
        runtime=CommandRuntime(
            config=config,
            state={},
            state_path=None,
        ),
    )


def _operator_path(tmp_path):
    """The throwaway operator config the autouse fixture points at."""
    return tmp_path / "operator-config.json"


def _operator_json(tmp_path):
    path = _operator_path(tmp_path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _write_operator(tmp_path, raw):
    _operator_path(tmp_path).write_text(
        json.dumps({"zone_overrides": raw}), encoding="utf-8"
    )


def _envelope(tmp_path):
    doc = _operator_json(tmp_path)
    assert doc is not None, "the operator config was never written"
    envelope = doc["zone_overrides"]
    assert isinstance(envelope, dict)
    return envelope


def _project_entries(tmp_path, root):
    envelope = _envelope(tmp_path)
    assert envelope["version"] == 2
    return envelope["projects"].get(_canonical(root), {})


def _global_entries(tmp_path):
    envelope = _envelope(tmp_path)
    assert envelope["version"] == 2
    return envelope.get("global", {})


def _effective(tmp_path, root):
    envelope = _envelope(tmp_path)
    return read_zone_overrides(envelope, project_root=root).effective


def _v2(projects=None, global_=None):
    return {
        "version": 2,
        "projects": dict(projects or {}),
        "global": dict(global_ or {}),
    }


# ---------------------------------------------------------------------------
# cmd_zone dispatch
# ---------------------------------------------------------------------------


class TestCmdZoneDispatch:
    """cmd_zone dispatches to sub-actions based on zone_action attr."""

    def test_missing_action_defaults_to_show(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            "amussis.app.commands.zone._zone_show",
            lambda args: calls.append("show"),
        )

        class FakeArgs:
            zone_action = None

        cmd_zone(FakeArgs())
        assert calls == ["show"]

    @pytest.mark.parametrize("action", ["show", "set", "clear", "adopt"])
    def test_action_dispatches(self, monkeypatch, action):
        calls = []
        monkeypatch.setattr(
            f"amussis.app.commands.zone._zone_{action}",
            lambda args: calls.append(action),
        )

        class FakeArgs:
            zone_action = action

        cmd_zone(FakeArgs())
        assert calls == [action]

    def test_unknown_action_prints_usage(self):
        class FakeArgs:
            zone_action = "bogus"

        with pytest.raises(CommandError, match="Usage:.*adopt"):
            cmd_zone(FakeArgs())


# ---------------------------------------------------------------------------
# _zone_set
# ---------------------------------------------------------------------------


class TestZoneSet:
    """_zone_set validates zone values and persists project-scoped overrides."""

    def test_invalid_zone_value(self, monkeypatch):
        """Setting an invalid zone value should exit with error."""
        fake_config = {"zone_overrides": {}}

        class FakeArgs:
            zone_path = "src/foo.ts"
            zone_value = "invalid_zone"
            lang = None
            path = "."
            runtime = CommandRuntime(
                config=fake_config,
                state={},
                state_path=None,
            )

        with pytest.raises(CommandError, match="Invalid zone"):
            _zone_set(FakeArgs())

    def test_valid_zone_value_saves_to_the_project_bucket(
        self, tmp_path, monkeypatch, capsys
    ):
        """Setting a valid zone value writes the v2 project bucket."""
        root = _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, fake_config))
        out = capsys.readouterr().out
        assert "src/foo.ts" in out
        assert "test" in out
        assert "in this project" in out
        assert f"Project: {_canonical(root)}" in out
        assert len(saved) == 1
        assert saved[0]["needs_rescan"] is True
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "test"}
        assert _global_entries(tmp_path) == {}
        assert "operator config" in out
        assert "this project only" in out
        assert "ALL projects" not in out
        # The flat map is a load-time projection, not a write buffer: the
        # command no longer mutates it in memory and then persists the result.
        assert fake_config["zone_overrides"] == {}

    def test_valid_zone_value_marks_the_config_stale(self, tmp_path, monkeypatch, capsys):
        """The score is stale until the next scan, and the user is told so."""
        root = _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, fake_config))
        assert saved[0]["needs_rescan"] is True
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "test"}
        out = capsys.readouterr().out
        assert "scan" in out

    def test_overwrite_replaces_only_this_projects_entry(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)
        fake_config = {"zone_overrides": {}}

        _zone_set(_set_args(tmp_path, fake_config, zone_value="vendor"))
        _zone_set(
            _set_args(
                tmp_path,
                fake_config,
                zone_value="production",
                attest=None,
            )
        )

        assert _project_entries(tmp_path, root) == {"src/foo.ts": "production"}
        out = capsys.readouterr().out
        assert "Replaced this project's previous override 'vendor'" in out

    def test_shadowing_a_global_entry_is_disclosed(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "vendor"})
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_set(_set_args(tmp_path, {"zone_overrides": {}}))

        assert _project_entries(tmp_path, root) == {"src/foo.ts": "test"}
        assert _global_entries(tmp_path) == {"src/foo.ts": "vendor"}
        out = capsys.readouterr().out
        assert "Shadows the global override 'vendor'" in out
        assert "zone clear --global" in out

    def test_explicit_write_normalizes_legacy_without_changing_effective_scope(
        self, tmp_path, monkeypatch
    ):
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts", "src/bar.ts"))
        _write_operator(tmp_path, {"src/foo.ts": "vendor"})
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_set(
            _set_args(
                tmp_path,
                {"zone_overrides": {}},
                zone_path="src/bar.ts",
                zone_value="production",
                attest=None,
            )
        )

        assert _project_entries(tmp_path, root) == {"src/bar.ts": "production"}
        assert _global_entries(tmp_path) == {"src/foo.ts": "vendor"}
        assert _effective(tmp_path, root) == {
            "src/foo.ts": "vendor",
            "src/bar.ts": "production",
        }


# ---------------------------------------------------------------------------
# Scope-lever gate: zoning a file INTO a finding-removing zone
# ---------------------------------------------------------------------------


class TestZoneSetAttestationGate:
    """Zoning a file into a finding-removing zone needs an attestation.

    It is the same lever `suppress` pulls: the file's findings leave a scoring
    channel while the published score is not re-measured here. Ungated,
    repeated `zone set ... test` calls walked the ceiling without a single
    line of code changing -- and `zone set ... script` did the same thing
    through four skipped detectors while the file stayed in the denominator,
    which is the hole a name-list gate left open. The gate therefore asks the
    policy table, not a list of zone names.
    """

    def test_excluded_zone_without_attestation_is_refused(
        self, tmp_path, monkeypatch, capsys
    ):
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(tmp_path, fake_config, zone_value="test", attest=None)
        with pytest.raises(UsageError):
            _zone_set(args)

        captured = capsys.readouterr()
        assert saved == []
        assert fake_config["zone_overrides"] == {}
        assert "needs_rescan" not in fake_config
        assert not _operator_path(tmp_path).exists(), "a refusal must write nothing"
        assert "requires --attest" in captured.err
        assert "not gaming" in captured.err

    def test_excluded_zone_with_a_vague_attestation_is_refused(
        self, tmp_path, monkeypatch, capsys
    ):
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(tmp_path, fake_config, attest="looks fine to me")
        with pytest.raises(UsageError):
            _zone_set(args)

        assert saved == []
        assert not _operator_path(tmp_path).exists(), "a refusal must write nothing"
        captured = capsys.readouterr()
        assert "missing required keyword" in captured.err
        assert "not gaming" in captured.err

    def test_excluded_zone_with_attestation_is_accepted(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, fake_config, zone_value="test"))
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "test"}

    @pytest.mark.parametrize("zone_value", ["production"])
    def test_ordinary_zone_needs_no_attestation(self, tmp_path, monkeypatch, zone_value):
        """`production` is the only zone whose policy removes no findings.

        Zoning a file *into* scoring can only add findings to the score, so it
        is not the lever `suppress` pulls and takes no attestation. Every other
        zone in the table skips at least one detector -- `script` skips four
        while staying in the denominator -- so the previous
        ``["production", "script"]`` pairing pinned the bypass, not the rule.
        """
        root = _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(
            _set_args(tmp_path, fake_config, zone_value=zone_value, attest=None)
        )
        assert _project_entries(tmp_path, root) == {"src/foo.ts": zone_value}

    def test_script_zone_without_attestation_is_refused(
        self, tmp_path, monkeypatch, capsys
    ):
        """`zone set <file> script` is a score lever, so it is gated.

        ``ZONE_POLICIES[Zone.SCRIPT]`` skips four detectors with
        ``exclude_from_score=False``: the findings leave the score while the
        file keeps counting in the denominator, so the published score rises
        with nothing excluded anywhere in its policy. The refusal must write
        no override and no staleness flag -- a lever that lands before the
        attestation is checked is not a gate.
        """
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(tmp_path, fake_config, zone_value="script", attest=None)
        with pytest.raises(UsageError) as exc:
            _zone_set(args)

        assert exc.value.exit_code == EXIT_USAGE
        assert saved == []
        assert fake_config == {"zone_overrides": {}}
        assert "needs_rescan" not in fake_config
        assert not _operator_path(tmp_path).exists(), "a refusal must write nothing"
        captured = capsys.readouterr()
        assert "requires --attest" in captured.err
        assert "not gaming" in captured.err

    def test_script_refusal_states_the_effect_it_buys(self, tmp_path, monkeypatch):
        """The message names the policy, not the old "excludes from scoring".

        That wording was false for `script`: the zone skips detectors and
        leaves the file in the denominator. Deriving the sentence from
        ``ZONE_POLICIES`` is the only way the text cannot outlive the policy.
        """
        _project(tmp_path, monkeypatch)
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: None
        )
        skips = len(ZONE_POLICIES[Zone.SCRIPT].skip_detectors)

        args = _set_args(tmp_path, fake_config, zone_value="script", attest=None)
        with pytest.raises(UsageError) as exc:
            _zone_set(args)

        message = exc.value.message
        assert f"{skips} detectors" in message
        assert "stays in the score denominator" in message
        assert "excludes" not in message

    def test_excluded_zone_refusal_still_names_the_exclusion(self, tmp_path, monkeypatch):
        """The widened predicate must not blur the zones that do exclude.

        A single vague sentence for every gated zone would tell a `test`
        user nothing about the denominator, so the two effects stay separated
        in the message the policy produces.
        """
        _project(tmp_path, monkeypatch)
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        args = _set_args(tmp_path, fake_config, zone_value="test", attest=None)
        with pytest.raises(UsageError) as exc:
            _zone_set(args)

        assert "excludes the file from the score denominator" in exc.value.message

    def test_script_zone_with_attestation_is_accepted_and_logged(
        self, tmp_path, monkeypatch
    ):
        """A gated lever that is attested still lands -- and leaves a trail.

        Before the fix this path wrote no audit entry at all: the gate never
        fired for `script`, so ``attestation`` stayed ``None`` and
        ``_record_attested_lever`` never ran. The score-bearing zones are now
        indistinguishable in the log, which is what an audit is for.
        """
        root, state_file = _scanned_state(tmp_path, monkeypatch)
        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": {}}
        args = _set_args(
            tmp_path, config, zone_path="src/owner.py", zone_value="script"
        )
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        _zone_set(args)

        assert _project_entries(tmp_path, root) == {"src/owner.py": "script"}
        after = json.loads(state_file.read_text(encoding="utf-8"))
        entry = after["attestation_log"][-1]
        assert entry["command"] == "zone set"
        assert entry["pattern"] == "src/owner.py"
        assert entry["attestation"] == ATTEST


# ---------------------------------------------------------------------------
# The gate is derived from the policy table, so a new zone cannot be missed
# ---------------------------------------------------------------------------


class TestZoneGateFollowsThePolicyTable:
    """Anti-drift pins: the gate asks ZONE_POLICIES, never a list of names.

    The hole this slice closed is a name-list failure, not a coding slip:
    ``EXCLUDED_ZONE_VALUES`` answers the *denominator* question ("does this
    file still count?") and the gate needs the *findings* question ("does any
    scoring channel lose entries?"). ``script`` sits between the two, so every
    assertion here iterates the table -- a fifth detector-skipping zone is
    covered by this file with no edit to it.
    """

    def test_gate_fires_exactly_for_finding_removing_zones(
        self, tmp_path, monkeypatch
    ):
        """For every zone in the table: gated iff it removes findings.

        Kills the regression directly -- restoring the ``EXCLUDED_ZONE_VALUES``
        membership test leaves `script` ungated and this fails -- and kills
        the opposite over-correction of gating `production`.
        """
        root = _project(tmp_path, monkeypatch)
        for zone in ZONE_POLICIES:
            _operator_path(tmp_path).unlink(missing_ok=True)
            saved: list[dict] = []
            monkeypatch.setattr(
                config_mod,
                "save_config",
                lambda cfg, path=None: saved.append(dict(cfg)),
            )
            config = {"zone_overrides": {}}
            args = _set_args(tmp_path, config, zone_value=zone.value, attest=None)

            if zone_removes_findings(zone):
                with pytest.raises(UsageError) as exc:
                    _zone_set(args)
                assert exc.value.exit_code == EXIT_USAGE, zone.value
                assert saved == [], zone.value
                assert config == {"zone_overrides": {}}, zone.value
                assert not _operator_path(tmp_path).exists(), zone.value
            else:
                _zone_set(args)
                assert _project_entries(tmp_path, root) == {
                    "src/foo.ts": zone.value
                }, zone.value

    def test_derived_gate_set_is_derived_from_the_table(self):
        """The constant is a projection of ZONE_POLICIES, not a spelled set.

        A hand-maintained ``frozenset({...})`` reads identically today and
        rots the moment the policy table changes -- which is what happened to
        the list this replaced.
        """
        assert FINDING_REMOVING_ZONE_VALUES == frozenset(
            z.value for z in ZONE_POLICIES if zone_removes_findings(z)
        )

    def test_production_is_the_only_ungated_zone(self):
        """The accepted contract: exactly one zone needs no attestation."""
        ungated = {
            z.value for z in ZONE_POLICIES if not zone_removes_findings(z)
        }
        assert ungated == {"production"}

    def test_refusal_message_matches_whatever_the_policy_does(self, tmp_path, monkeypatch):
        """Every gated zone's message states its own effect, branch by branch.

        The sentence is built from the table, so the pin is too: the detector
        count must equal ``skip_detectors`` and the word "excludes" may appear
        only when ``exclude_from_score`` is set. Swapping either branch -- or
        hardcoding one sentence for all gated zones -- fails here.
        """
        _project(tmp_path, monkeypatch)
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        for zone in ZONE_POLICIES:
            if not zone_removes_findings(zone):
                continue
            policy = ZONE_POLICIES[zone]
            args = _set_args(
                tmp_path,
                {"zone_overrides": {}},
                zone_value=zone.value,
                attest=None,
            )
            with pytest.raises(UsageError) as exc:
                _zone_set(args)
            message = exc.value.message
            count = len(policy.skip_detectors)
            plural = "s" if count != 1 else ""
            assert f"from {count} detector{plural}" in message, zone.value
            assert ("excludes the file from the score denominator" in message) == (
                policy.exclude_from_score
            ), zone.value
            assert (
                "stays in the score denominator" in message
            ) == (not policy.exclude_from_score), zone.value

    def test_gate_is_never_narrower_than_the_denominator_set(self):
        """The gate covers every zone the denominator set excludes, and more.

        Fully derived: it needs no edit when the policy table grows, which is
        the point -- the hole was a gate narrower than the set of zones that
        remove findings. It kills both conflations: gating on
        ``EXCLUDED_ZONE_VALUES`` again (surplus becomes empty while
        ``skip_detectors`` still fires) and "fixing" the hole by widening
        ``EXCLUDED_ZONES`` (the gate would then equal the denominator set and
        the surplus assertion collapses to the trivial one).
        """
        assert EXCLUDED_ZONE_VALUES <= FINDING_REMOVING_ZONE_VALUES
        surplus = {
            z.value
            for z in ZONE_POLICIES
            if zone_removes_findings(z) and z.value not in EXCLUDED_ZONE_VALUES
        }
        assert FINDING_REMOVING_ZONE_VALUES - EXCLUDED_ZONE_VALUES == surplus
        assert surplus, (
            "every finding-removing zone is also denominator-excluded: the two "
            "predicates have been collapsed into one name list again"
        )

    def test_script_is_the_zone_the_two_predicates_disagree_on(self):
        """Today exactly one zone skips detectors without leaving the score.

        A name list on purpose: this is a fact about the current table, not a
        gate. It fails when someone introduces a second such zone, and the
        failure is the prompt to decide whether the denominator should follow
        -- which is the scoring question this slice deliberately did not
        answer by widening ``EXCLUDED_ZONES``.
        """
        assert FINDING_REMOVING_ZONE_VALUES - EXCLUDED_ZONE_VALUES == {"script"}


# ---------------------------------------------------------------------------
# Path validation
# ---------------------------------------------------------------------------


class TestZoneSetPathValidation:
    """An override for a path the project does not contain is a phantom."""

    def test_nonexistent_path_is_refused(self, tmp_path, monkeypatch, capsys):
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(tmp_path, fake_config, zone_path="src/missing.ts")
        with pytest.raises(UsageError, match="No such file"):
            _zone_set(args)

        assert saved == []
        assert fake_config["zone_overrides"] == {}
        assert not _operator_path(tmp_path).exists()

    def test_directory_is_refused(self, tmp_path, monkeypatch):
        _project(tmp_path, monkeypatch, files=("src/keep.ts",))
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(tmp_path, fake_config, zone_path="src")
        with pytest.raises(UsageError, match="single file"):
            _zone_set(args)

        assert saved == []
        assert fake_config["zone_overrides"] == {}
        assert not _operator_path(tmp_path).exists()

    def test_path_outside_the_project_is_refused(self, tmp_path, monkeypatch):
        _project(tmp_path, monkeypatch)
        outside = tmp_path / "outside.ts"
        outside.write_text("x = 1\n", encoding="utf-8")
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(tmp_path, fake_config, zone_path=str(outside))
        with pytest.raises(UsageError, match="outside the project"):
            _zone_set(args)

        assert saved == []
        assert fake_config["zone_overrides"] == {}
        assert not _operator_path(tmp_path).exists()


# ---------------------------------------------------------------------------
# The lever must not move a score that has not been re-measured
# ---------------------------------------------------------------------------


def _scanned_state(tmp_path, monkeypatch):
    """A project whose state was produced by a real scan merge.

    The contract is about the *published* score, so the fixture has to be a
    score the scoring layer really computed: a hand-written state carries no
    dimension rows and can only ever report 100.
    """
    root = _project(tmp_path, monkeypatch, files=("src/owner.py",))
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    runtime = workflow.ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_dir / "state-python.json",
        state=empty_state(),
        path=root,
        config={"ignore": [], "needs_rescan": False},
        lang=make_lang_run(PythonConfig()),
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )
    issue = make_issue(
        "test_coverage",
        "src/owner.py",
        "untested_module",
        tier=3,
        confidence="high",
        summary="Synthetic owner has no direct mapping",
        detail={"kind": "untested_module", "loc": 40, "loc_weight": 2.0},
    )
    with runtime_scope(RuntimeContext(project_root=root)):
        workflow.merge_scan_results(
            runtime, [issue], {"test_coverage": 10}, {"total_files": 1}
        )
    return root, runtime.state_path


class TestZoneSetDoesNotMoveTheScore:
    """The score may only move when a scan re-measures it."""

    def test_the_published_score_survives_the_lever(self, tmp_path, monkeypatch):
        root, state_file = _scanned_state(tmp_path, monkeypatch)
        before = json.loads(state_file.read_text(encoding="utf-8"))
        # A fixture that cannot move would make this assertion vacuous.
        assert before["overall_score"] < 100.0

        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": {}}
        args = _set_args(tmp_path, config, zone_path="src/owner.py")
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        _zone_set(args)

        after = json.loads(state_file.read_text(encoding="utf-8"))
        assert after["overall_score"] == before["overall_score"]
        assert after["strict_score"] == before["strict_score"]
        assert after["work_items"] == before["work_items"]
        assert after["potentials"] == before["potentials"]
        assert _project_entries(tmp_path, root) == {"src/owner.py": "test"}

    def test_the_lever_is_logged_in_the_attestation_log(self, tmp_path, monkeypatch):
        root, state_file = _scanned_state(tmp_path, monkeypatch)
        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": {}}
        args = _set_args(tmp_path, config, zone_path="src/owner.py")
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        _zone_set(args)

        after = json.loads(state_file.read_text(encoding="utf-8"))
        entry = after["attestation_log"][-1]
        assert entry["command"] == "zone set"
        assert entry["pattern"] == "src/owner.py"
        assert entry["attestation"] == ATTEST
        assert entry["affected"] == 1


class TestOperatorScopeBoundary:
    """An in-tree operator config has no authority and cannot be a target."""

    def test_set_refuses_before_audit_or_marker_when_config_is_in_tree(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        operator = root / "operator.json"
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator))
        state_file = root / ".amussis" / "state-python.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text('{"attestation_log": []}', encoding="utf-8")
        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": {}}
        args = _set_args(tmp_path, config, zone_value="test")
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        with pytest.raises(UsageError, match="could not write operator config"):
            _zone_set(args)

        assert saved == [], "the staleness marker landed before the refusal"
        assert "needs_rescan" not in config
        assert json.loads(state_file.read_text(encoding="utf-8")) == {
            "attestation_log": []
        }, "the audit entry landed before the refusal"
        assert not operator.exists()
        assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# _zone_clear (project scope)
# ---------------------------------------------------------------------------


class TestZoneClear:
    """_zone_clear removes only the current project's override."""

    def test_clear_existing_override(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {"src/foo.ts": "test"}}
        _write_operator(
            tmp_path,
            _v2(projects={_canonical(root): {"src/foo.ts": "test"}}),
        )
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_clear(_clear_args(tmp_path, fake_config))
        out = capsys.readouterr().out
        assert "Cleared override for src/foo.ts in this project" in out
        assert f"Project: {_canonical(root)}" in out
        assert len(saved) == 1
        assert saved[0]["needs_rescan"] is True
        assert _project_entries(tmp_path, root) == {}
        assert _global_entries(tmp_path) == {}
        assert "ALL projects" not in out

    def test_clear_existing_override_needs_no_attestation(
        self, tmp_path, monkeypatch, capsys
    ):
        """Clearing an override can only lower the score, so it is not gated."""
        root = _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {"src/foo.ts": "test"}}
        _write_operator(
            tmp_path,
            _v2(projects={_canonical(root): {"src/foo.ts": "test"}}),
        )
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_clear(_clear_args(tmp_path, fake_config))
        assert len(saved) == 1
        assert _project_entries(tmp_path, root) == {}

    def test_clear_nonexistent_override(self, tmp_path, monkeypatch, capsys):
        """A real file without an override is a no-op, not an error."""
        _project(tmp_path, monkeypatch, files=("src/foo.ts", "src/bar.ts"))
        fake_config = {"zone_overrides": {}}

        _zone_clear(_clear_args(tmp_path, fake_config, zone_path="src/bar.ts"))
        out = capsys.readouterr().out
        assert "No override found in this project" in out

    def test_clear_nonexistent_path_is_refused(self, tmp_path, monkeypatch):
        """A path the project does not contain is a user error, not a no-op."""
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        with pytest.raises(UsageError):
            _zone_clear(_clear_args(tmp_path, fake_config, zone_path="src/bar.ts"))

        assert saved == []

    def test_clear_directory_is_refused(self, tmp_path, monkeypatch):
        _project(tmp_path, monkeypatch, files=("src/keep.ts",))
        with pytest.raises(UsageError, match="single files"):
            _zone_clear(_clear_args(tmp_path, {"zone_overrides": {}}, zone_path="src"))

    def test_clear_reveals_the_shadowed_global_entry(
        self, tmp_path, monkeypatch, capsys
    ):
        """Removing the project entry says the global entry applies again."""
        root = _project(tmp_path, monkeypatch)
        _write_operator(
            tmp_path,
            _v2(
                projects={_canonical(root): {"src/foo.ts": "test"}},
                global_={"src/foo.ts": "vendor"},
            ),
        )
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_clear(_clear_args(tmp_path, {"zone_overrides": {"src/foo.ts": "test"}}))

        out = capsys.readouterr().out
        assert "Global override 'vendor' remains" in out
        assert "applies to every project again" in out
        assert _project_entries(tmp_path, root) == {}
        assert _global_entries(tmp_path) == {"src/foo.ts": "vendor"}

    def test_clear_with_no_project_entry_points_at_the_global_forms(
        self, tmp_path, monkeypatch, capsys
    ):
        """A legacy global entry is not this project's entry to delete."""
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "vendor"})
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_clear(_clear_args(tmp_path, {"zone_overrides": {"src/foo.ts": "vendor"}}))

        out = capsys.readouterr().out
        assert "No override found in this project" in out
        assert "A global override 'vendor'" in out
        assert "zone clear --global" in out
        assert "zone adopt" in out
        # The legacy global entry is still byte-present and still applies.
        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "vendor"}


# ---------------------------------------------------------------------------
# zone clear --global
# ---------------------------------------------------------------------------


class TestZoneGlobalClear:
    """``--global`` removes one all-project entry and discloses its reach."""

    def test_removes_only_the_named_global_entry(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts", "src/bar.ts"))
        _write_operator(
            tmp_path,
            {"src/foo.ts": "vendor", "src/bar.ts": "production"},
        )
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_clear(
            _clear_args(
                tmp_path, {"zone_overrides": {}}, global_scope=True
            )
        )

        out = capsys.readouterr().out
        assert "Cleared global override for src/foo.ts (was vendor)" in out
        assert "ALL projects" in out
        assert _global_entries(tmp_path) == {"src/bar.ts": "production"}
        assert _project_entries(tmp_path, root) == {}

    def test_never_touches_project_buckets(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch)
        other = _make_project(tmp_path, monkeypatch, name="other")
        monkeypatch.setenv("AMUSSIS_ROOT", str(root))
        other_bucket = {_canonical(other): {"src/foo.ts": "test"}}
        _write_operator(
            tmp_path,
            _v2(
                projects={_canonical(root): {"src/foo.ts": "generated"}, **other_bucket},
                global_={"src/foo.ts": "vendor"},
            ),
        )
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_clear(
            _clear_args(tmp_path, {"zone_overrides": {}}, global_scope=True)
        )

        out = capsys.readouterr().out
        assert "This project keeps its own override 'generated'" in out
        assert "1 other project keeps its own override for this path" in out
        assert _global_entries(tmp_path) == {}
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "generated"}
        assert _project_entries(tmp_path, other) == {"src/foo.ts": "test"}

    def test_missing_global_entry_is_a_noop(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch)
        _write_operator(
            tmp_path,
            _v2(projects={_canonical(root): {"src/foo.ts": "test"}}),
        )
        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_clear(
            _clear_args(tmp_path, {"zone_overrides": {}}, global_scope=True)
        )

        out = capsys.readouterr().out
        assert "No global override found" in out
        assert saved == []
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "test"}

    def test_missing_global_entry_and_missing_file_is_refused(
        self, tmp_path, monkeypatch
    ):
        _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, _v2())

        with pytest.raises(UsageError, match="No global zone override"):
            _zone_clear(
                _clear_args(
                    tmp_path,
                    {"zone_overrides": {}},
                    zone_path="src/missing.ts",
                    global_scope=True,
                )
            )


# ---------------------------------------------------------------------------
# zone adopt
# ---------------------------------------------------------------------------


class TestInvalidGlobalValueHints:
    """A stored value scans ignore is described as ignored, never as active."""

    def test_set_shadow_project_clear_and_global_clear_say_ignored(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(
            tmp_path, monkeypatch, files=("src/foo.ts", "src/bar.ts")
        )
        _write_operator(
            tmp_path,
            {"src/foo.ts": "bogus", "src/bar.ts": "bogus"},
        )
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)
        config = {"zone_overrides": {}}

        _zone_set(
            _set_args(
                tmp_path,
                config,
                zone_path="src/foo.ts",
                zone_value="production",
                attest=None,
            )
        )
        out = capsys.readouterr().out
        assert "A global entry for src/foo.ts is 'bogus'" in out
        assert "zone clear --global src/foo.ts" in out
        assert "Shadows" not in out
        assert "applies to every project" not in out
        assert "zone adopt" not in out

        # No project entry for bar: the hint must not suggest adopting an
        # invalid global value, and must not say it applies anywhere.
        _zone_clear(_clear_args(tmp_path, config, zone_path="src/bar.ts"))
        out = capsys.readouterr().out
        assert "A global entry for src/bar.ts is 'bogus'" in out
        assert "zone clear --global src/bar.ts" in out
        assert "applies to every project" not in out
        assert "zone adopt" not in out

        _zone_clear(
            _clear_args(
                tmp_path, config, zone_path="src/foo.ts", global_scope=True
            )
        )
        out = capsys.readouterr().out
        assert "Cleared global override for src/foo.ts (was bogus)" in out
        assert "stored globally but ignored" in out
        assert "does not change any project's classification" in out
        assert "No other project has its own override for this path." in out
        assert "applied to ALL projects" not in out
        assert "every other project classifies" not in out
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "production"}
        assert _global_entries(tmp_path) == {"src/bar.ts": "bogus"}

    def test_clearing_a_project_entry_does_not_revive_an_invalid_global(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        _write_operator(
            tmp_path,
            _v2(
                projects={_canonical(root): {"src/foo.ts": "production"}},
                global_={"src/foo.ts": "bogus"},
            ),
        )
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_clear(_clear_args(tmp_path, {"zone_overrides": {}}))

        out = capsys.readouterr().out
        assert "A global entry for src/foo.ts is 'bogus'" in out
        assert "zone clear --global src/foo.ts" in out
        assert "applies to every project again" not in out
        assert "zone adopt" not in out
        assert _project_entries(tmp_path, root) == {}
        assert _global_entries(tmp_path) == {"src/foo.ts": "bogus"}


class TestZoneAdopt:
    """Adoption moves one global entry into the current project."""

    def test_moves_the_entry_and_stops_other_projects_inheriting(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        other = _make_project(tmp_path, monkeypatch, name="other")
        monkeypatch.setenv("AMUSSIS_ROOT", str(root))
        _write_operator(
            tmp_path,
            _v2(
                projects={_canonical(other): {"src/other.ts": "production"}},
                global_={"src/foo.ts": "vendor", "src/other.ts": "script"},
            ),
        )
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_adopt(_adopt_args(tmp_path, {"zone_overrides": {}}))

        out = capsys.readouterr().out
        assert "Adopted global override for src/foo.ts → vendor into this project" in out
        assert "Other projects stop inheriting this override" in out
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "vendor"}
        assert _global_entries(tmp_path) == {"src/other.ts": "script"}
        assert _project_entries(tmp_path, other) == {"src/other.ts": "production"}

    def test_requires_the_attestation_for_a_finding_removing_zone(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "test"})
        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        with pytest.raises(UsageError) as exc:
            _zone_adopt(_adopt_args(tmp_path, {"zone_overrides": {}}, attest=None))

        assert exc.value.exit_code == EXIT_USAGE
        assert "requires --attest" in capsys.readouterr().err
        assert saved == []
        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "test"}
        assert read_zone_overrides(
            _operator_json(tmp_path)["zone_overrides"], project_root=root
        ).project == {}

    def test_audit_entry_lands_before_the_lever(self, tmp_path, monkeypatch):
        root, state_file = _scanned_state(tmp_path, monkeypatch)
        _operator_path(tmp_path).write_text(
            json.dumps({"zone_overrides": {"src/owner.py": "vendor"}}),
            encoding="utf-8",
        )
        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": {}}
        args = _adopt_args(tmp_path, config, zone_path="src/owner.py")
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        _zone_adopt(args)

        after = json.loads(state_file.read_text(encoding="utf-8"))
        entry = after["attestation_log"][-1]
        assert entry["command"] == "zone adopt"
        assert entry["pattern"] == "src/owner.py"
        assert entry["attestation"] == ATTEST
        assert entry["affected"] == 1
        assert saved[0]["needs_rescan"] is True
        assert _project_entries(tmp_path, root) == {"src/owner.py": "vendor"}
        assert _global_entries(tmp_path) == {}

    def test_conflict_with_an_existing_project_entry_is_refused(
        self, tmp_path, monkeypatch
    ):
        root = _project(tmp_path, monkeypatch)
        raw = _v2(
            projects={_canonical(root): {"src/foo.ts": "test"}},
            global_={"src/foo.ts": "vendor"},
        )
        _write_operator(tmp_path, raw)
        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        with pytest.raises(UsageError, match="already has a zone override"):
            _zone_adopt(_adopt_args(tmp_path, {"zone_overrides": {}}))

        assert saved == []
        assert _operator_json(tmp_path)["zone_overrides"] == raw

    def test_missing_global_entry_is_refused(self, tmp_path, monkeypatch):
        _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, _v2())
        saved = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        with pytest.raises(UsageError, match="No global override found"):
            _zone_adopt(_adopt_args(tmp_path, {"zone_overrides": {}}))

        assert saved == []
        assert _operator_json(tmp_path)["zone_overrides"] == _v2()

    def test_production_needs_no_attestation(self, tmp_path, monkeypatch):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "production"})
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_adopt(_adopt_args(tmp_path, {"zone_overrides": {}}, attest=None))

        assert _project_entries(tmp_path, root) == {"src/foo.ts": "production"}
        assert _global_entries(tmp_path) == {}

    def test_race_to_a_gated_value_without_attestation_is_refused(
        self, tmp_path, monkeypatch, capsys
    ):
        """The pre-flight saw ``production``; the locked value became ``vendor``.

        The gate must follow the value that would actually move, not the stale
        pre-flight read: no attestation was supplied, so the transform refuses
        before the audit, the staleness marker, or the operator write.
        """
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "production"})
        state_dir = root / ".amussis"
        state_dir.mkdir()
        state_file = state_dir / "state-python.json"
        state_file.write_text(json.dumps(empty_state()), encoding="utf-8")

        def _race(*_args, **_kwargs):
            _write_operator(tmp_path, {"src/foo.ts": "vendor"})
            return 0

        monkeypatch.setattr(zone_mod, "_open_issue_count", _race)
        monkeypatch.setattr(
            config_mod,
            "save_config",
            lambda *_args, **_kwargs: pytest.fail(
                "a race refusal must not mark the project stale"
            ),
        )
        config = {"zone_overrides": {}}
        args = _adopt_args(tmp_path, config, attest=None)
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        with pytest.raises(UsageError, match="changed to 'vendor'"):
            _zone_adopt(args)

        assert "--attest" in capsys.readouterr().err
        assert "needs_rescan" not in config
        raw = _operator_json(tmp_path)["zone_overrides"]
        assert raw == {"src/foo.ts": "vendor"}, "the entry moved without a gate"
        assert "projects" not in raw, "the entry was adopted despite the refusal"
        after = json.loads(state_file.read_text(encoding="utf-8"))
        assert after.get("attestation_log", []) == []

    def test_invalid_global_zone_name_is_refused_before_any_write(
        self, tmp_path, monkeypatch
    ):
        """A hand-edited value outside ``Zone`` cannot be adopted as a lever."""
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "bogus"})
        state_dir = root / ".amussis"
        state_dir.mkdir()
        state_file = state_dir / "state-python.json"
        state_file.write_text(json.dumps(empty_state()), encoding="utf-8")
        monkeypatch.setattr(
            config_mod,
            "save_config",
            lambda *_args, **_kwargs: pytest.fail(
                "an invalid stored zone must not mark the project stale"
            ),
        )
        config = {"zone_overrides": {}}
        args = _adopt_args(tmp_path, config, attest=None)
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        with pytest.raises(UsageError, match="not a valid zone") as exc:
            _zone_adopt(args)

        assert "zone clear --global src/foo.ts" in exc.value.message
        assert "needs_rescan" not in config
        assert _operator_json(tmp_path)["zone_overrides"] == {
            "src/foo.ts": "bogus"
        }
        after = json.loads(state_file.read_text(encoding="utf-8"))
        assert after.get("attestation_log", []) == []

    def test_race_to_an_invalid_zone_name_is_refused(self, tmp_path, monkeypatch):
        """The locked value must still be a real zone, not just a string."""
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "production"})
        state_dir = root / ".amussis"
        state_dir.mkdir()
        state_file = state_dir / "state-python.json"
        state_file.write_text(json.dumps(empty_state()), encoding="utf-8")

        def _race(*_args, **_kwargs):
            _write_operator(tmp_path, {"src/foo.ts": "bogus"})
            return 0

        monkeypatch.setattr(zone_mod, "_open_issue_count", _race)
        monkeypatch.setattr(
            config_mod,
            "save_config",
            lambda *_args, **_kwargs: pytest.fail(
                "a race to an invalid zone must not mark the project stale"
            ),
        )
        config = {"zone_overrides": {}}
        args = _adopt_args(tmp_path, config, attest=None)
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        with pytest.raises(UsageError, match="not a valid zone") as exc:
            _zone_adopt(args)

        assert "zone clear --global src/foo.ts" in exc.value.message
        assert "needs_rescan" not in config
        assert _operator_json(tmp_path)["zone_overrides"] == {
            "src/foo.ts": "bogus"
        }
        after = json.loads(state_file.read_text(encoding="utf-8"))
        assert after.get("attestation_log", []) == []

    def test_race_to_a_gated_value_with_valid_attestation_is_audited_then_moved(
        self, tmp_path, monkeypatch
    ):
        """A supplied attestation authorises the newly gated locked value.

        The audit must be on disk before the staleness marker and the operator
        write, even though the pre-flight value (``production``) needed none.
        """
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, {"src/foo.ts": "production"})
        state_dir = root / ".amussis"
        state_dir.mkdir()
        state_file = state_dir / "state-python.json"
        state_file.write_text(json.dumps(empty_state()), encoding="utf-8")

        def _race(*_args, **_kwargs):
            _write_operator(tmp_path, {"src/foo.ts": "vendor"})
            return 0

        monkeypatch.setattr(zone_mod, "_open_issue_count", _race)
        saved: list[dict] = []

        def _save(config, path=None):
            entries = json.loads(
                state_file.read_text(encoding="utf-8")
            )["attestation_log"]
            assert [entry["command"] for entry in entries] == ["zone adopt"], (
                "the audit has to land before the marker and the lever"
            )
            saved.append(dict(config))

        monkeypatch.setattr(config_mod, "save_config", _save)
        config = {"zone_overrides": {}}
        args = _adopt_args(tmp_path, config)  # attest=ATTEST
        args.runtime = CommandRuntime(
            config=config,
            state=json.loads(state_file.read_text(encoding="utf-8")),
            state_path=state_file,
        )

        _zone_adopt(args)

        assert len(saved) == 1
        assert saved[0]["needs_rescan"] is True
        entries = json.loads(state_file.read_text(encoding="utf-8"))[
            "attestation_log"
        ]
        assert entries[-1]["pattern"] == "src/foo.ts"
        assert entries[-1]["attestation"] == ATTEST
        assert _project_entries(tmp_path, root) == {"src/foo.ts": "vendor"}
        assert _global_entries(tmp_path) == {}


# ---------------------------------------------------------------------------
# Two-project isolation: set / overwrite / clear
# ---------------------------------------------------------------------------


class TestProjectScopeIsolation:
    """A write in one project never reaches another project's bucket."""

    def test_set_in_b_does_not_overwrite_a(self, tmp_path, monkeypatch):
        alpha = _make_project(tmp_path, monkeypatch, name="alpha")
        beta = _make_project(tmp_path, monkeypatch, name="beta")
        monkeypatch.setenv("AMUSSIS_ROOT", str(alpha))
        config = {"zone_overrides": {}}
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_set(_set_args(tmp_path, config, zone_value="vendor"))
        monkeypatch.setenv("AMUSSIS_ROOT", str(beta))
        _zone_set(_set_args(tmp_path, config, zone_value="test"))

        assert _project_entries(tmp_path, alpha) == {"src/foo.ts": "vendor"}
        assert _project_entries(tmp_path, beta) == {"src/foo.ts": "test"}
        assert read_zone_overrides(
            _envelope(tmp_path), project_root=alpha
        ).effective == {"src/foo.ts": "vendor"}
        assert read_zone_overrides(
            _envelope(tmp_path), project_root=beta
        ).effective == {"src/foo.ts": "test"}

    def test_overwrite_in_a_leaves_b_untouched(self, tmp_path, monkeypatch):
        alpha = _make_project(tmp_path, monkeypatch, name="alpha")
        beta = _make_project(tmp_path, monkeypatch, name="beta")
        monkeypatch.setenv("AMUSSIS_ROOT", str(alpha))
        config = {"zone_overrides": {}}
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_set(_set_args(tmp_path, config, zone_value="vendor"))
        monkeypatch.setenv("AMUSSIS_ROOT", str(beta))
        _zone_set(_set_args(tmp_path, config, zone_value="test"))
        monkeypatch.setenv("AMUSSIS_ROOT", str(alpha))
        _zone_set(
            _set_args(tmp_path, config, zone_value="production", attest=None)
        )

        assert _project_entries(tmp_path, alpha) == {"src/foo.ts": "production"}
        assert _project_entries(tmp_path, beta) == {"src/foo.ts": "test"}

    def test_clear_in_b_never_deletes_a(self, tmp_path, monkeypatch, capsys):
        alpha = _make_project(tmp_path, monkeypatch, name="alpha")
        beta = _make_project(tmp_path, monkeypatch, name="beta")
        monkeypatch.setenv("AMUSSIS_ROOT", str(alpha))
        config = {"zone_overrides": {}}
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        _zone_set(_set_args(tmp_path, config, zone_value="vendor"))
        monkeypatch.setenv("AMUSSIS_ROOT", str(beta))
        _zone_set(_set_args(tmp_path, config, zone_value="test"))

        _zone_clear(_clear_args(tmp_path, config))
        assert _project_entries(tmp_path, beta) == {}
        assert _project_entries(tmp_path, alpha) == {"src/foo.ts": "vendor"}

        # Clearing B again -- with no entry of its own -- is a no-op that
        # leaves A's bucket alone too.
        capsys.readouterr()
        _zone_clear(_clear_args(tmp_path, config))
        assert "No override found in this project" in capsys.readouterr().out
        assert _project_entries(tmp_path, alpha) == {"src/foo.ts": "vendor"}

    def test_concurrent_sets_in_two_projects_keep_both_buckets(
        self, tmp_path, monkeypatch
    ):
        """Two writers overlapping in different projects lose neither bucket.

        Each thread gets its own project root through ``runtime_scope`` (the
        env var is process-global); the operator mutator reloads under the
        sidecar lock, so the second writer must see the first writer's bucket
        rather than replace the document it loaded before the lock.
        """
        alpha = _make_project(tmp_path, monkeypatch, name="alpha")
        beta = _make_project(tmp_path, monkeypatch, name="beta")
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)
        configs = {"alpha": {"zone_overrides": {}}, "beta": {"zone_overrides": {}}}
        barrier = threading.Barrier(2, timeout=30)
        failures: list[BaseException] = []

        def worker(root, config, zone):
            def run():
                with runtime_scope(RuntimeContext(project_root=root)):
                    args = _set_args(
                        tmp_path,
                        config,
                        zone_value=zone,
                        attest=ATTEST if zone != "production" else None,
                    )
                    barrier.wait()
                    _zone_set(args)

            try:
                contextvars.copy_context().run(run)
            except BaseException as exc:  # noqa: BLE001 - reported after join
                failures.append(exc)

        threads = [
            threading.Thread(
                target=worker,
                args=(alpha, configs["alpha"], "production"),
                name="zone-writer-alpha",
            ),
            threading.Thread(
                target=worker,
                args=(beta, configs["beta"], "vendor"),
                name="zone-writer-beta",
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        assert failures == []
        assert not any(thread.is_alive() for thread in threads)
        assert _project_entries(tmp_path, alpha) == {"src/foo.ts": "production"}
        assert _project_entries(tmp_path, beta) == {"src/foo.ts": "vendor"}
        assert _global_entries(tmp_path) == {}

    def test_legacy_global_applies_to_both_until_explicitly_removed(
        self, tmp_path, monkeypatch
    ):
        alpha = _make_project(tmp_path, monkeypatch, name="alpha")
        beta = _make_project(tmp_path, monkeypatch, name="beta")
        monkeypatch.setenv("AMUSSIS_ROOT", str(alpha))
        _write_operator(tmp_path, {"src/foo.ts": "vendor"})
        config = {"zone_overrides": {}}
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        # A read-only upgrade keeps the legacy entry global for both.
        assert read_zone_overrides(
            _envelope(tmp_path), project_root=alpha
        ).effective == {"src/foo.ts": "vendor"}
        assert read_zone_overrides(
            _envelope(tmp_path), project_root=beta
        ).effective == {"src/foo.ts": "vendor"}

        # A project override in A shadows it there and nowhere else.
        _zone_set(_set_args(tmp_path, config, zone_value="test"))
        assert read_zone_overrides(
            _envelope(tmp_path), project_root=alpha
        ).effective == {"src/foo.ts": "test"}
        assert read_zone_overrides(
            _envelope(tmp_path), project_root=beta
        ).effective == {"src/foo.ts": "vendor"}

        # Clearing A's project entry reveals the legacy global again.
        _zone_clear(_clear_args(tmp_path, config))
        assert read_zone_overrides(
            _envelope(tmp_path), project_root=alpha
        ).effective == {"src/foo.ts": "vendor"}
        assert _global_entries(tmp_path) == {"src/foo.ts": "vendor"}


# ---------------------------------------------------------------------------
# zone show: source labels and scope counts
# ---------------------------------------------------------------------------


def _lang_with_files(*paths: str) -> SimpleNamespace:
    """Language config whose discovery returns the named project-relative keys."""
    return SimpleNamespace(zone_rules=[], file_finder=lambda _path: list(paths))


def _lang_with_one_file() -> SimpleNamespace:
    return _lang_with_files("src/foo.ts")


def _show_args(root, config: dict) -> SimpleNamespace:
    state_file = root / ".amussis" / "state-python.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("{}", encoding="utf-8")
    return SimpleNamespace(
        state=str(state_file),
        path=str(root),
        lang=None,
        runtime=CommandRuntime(config=config, state={}, state_path=None),
    )


class TestZoneShowScopeDisclosure:
    """``zone show`` labels the source and separates active from stored counts."""

    def test_labels_project_and_global_sources(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts", "src/other.ts"))
        raw = _v2(
            projects={_canonical(root): {"src/foo.ts": "test"}},
            global_={"src/foo.ts": "vendor", "src/other.ts": "script"},
        )
        _write_operator(tmp_path, raw)
        effective = read_zone_overrides(raw, project_root=root).effective
        monkeypatch.setattr(
            zone_mod, "resolve_lang", lambda _args: _lang_with_files(
                "src/foo.ts", "src/other.ts"
            )
        )

        _zone_show(_show_args(root, {"zone_overrides": effective}))

        out = capsys.readouterr().out
        assert f"Project: {canonical_project_key(project_root=root)}" in out
        assert "src/foo.ts (override: project)" in out
        assert "src/other.ts (override: global)" in out
        assert "Overrides active here: 2" in out
        assert (
            "Stored scopes: 1 in this project, 2 global — "
            "1 global entry is shadowed here"
        ) in out
        assert "Other projects:" not in out

    def test_counts_other_projects_without_counting_them_as_overrides(
        self, tmp_path, monkeypatch, capsys
    ):
        """An outer bucket is not a file override in this project."""
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts",))
        other = tmp_path / "other"
        _write_operator(
            tmp_path,
            _v2(projects={_canonical(other): {"src/foo.ts": "vendor"}}),
        )
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())

        _zone_show(_show_args(root, {"zone_overrides": {}}))

        out = capsys.readouterr().out
        assert "src/foo.ts (override" not in out
        assert "No zone overrides active here." in out
        assert "Overrides active here" not in out
        assert "Stored scopes:" not in out
        assert "Other projects: 1 override(s) in 1 project(s) — not applied here." in out

    def test_shadowed_global_is_still_reported(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts",))
        raw = _v2(
            projects={_canonical(root): {"src/foo.ts": "test"}},
            global_={"src/foo.ts": "vendor"},
        )
        _write_operator(tmp_path, raw)
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())

        _zone_show(
            _show_args(
                root,
                {"zone_overrides": read_zone_overrides(raw, project_root=root).effective},
            )
        )

        out = capsys.readouterr().out
        assert "src/foo.ts (override: project)" in out
        assert "Overrides active here: 1" in out
        assert (
            "Stored scopes: 1 in this project, 1 global — "
            "1 global entry is shadowed here"
        ) in out

    def test_valid_project_stays_active_when_global_is_invalid(
        self, tmp_path, monkeypatch, capsys
    ):
        """The project entry applies; the invalid global is stored and ignored."""
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts",))
        raw = _v2(
            projects={_canonical(root): {"src/foo.ts": "test"}},
            global_={"src/foo.ts": "bogus"},
        )
        _write_operator(tmp_path, raw)
        effective = read_zone_overrides(raw, project_root=root).effective
        assert effective == {"src/foo.ts": "test"}
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())

        _zone_show(_show_args(root, {"zone_overrides": effective}))

        out = capsys.readouterr().out
        assert "src/foo.ts (override: project)" in out
        assert "Overrides active here: 1" in out
        assert "Stored scopes: 1 in this project, 1 global" in out
        assert "shadowed here" not in out
        assert "1 zone override entry is ignored because it cannot apply" in out
        assert "src/foo.ts='bogus' (global, ignored)" in out
        assert "amussis zone clear --global src/foo.ts" in out
        assert "keeps it shadowed" not in out

    def test_invalid_project_does_not_hide_a_valid_global(
        self, tmp_path, monkeypatch, capsys
    ):
        """Raw counts stay stored, and the shadowed valid global is named."""
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts",))
        raw = _v2(
            projects={_canonical(root): {"src/foo.ts": "bogus"}},
            global_={"src/foo.ts": "vendor"},
        )
        _write_operator(tmp_path, raw)
        effective = read_zone_overrides(raw, project_root=root).effective
        assert effective == {"src/foo.ts": "bogus"}
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())

        _zone_show(_show_args(root, {"zone_overrides": effective}))

        out = capsys.readouterr().out
        assert "No zone overrides active here." in out
        assert "src/foo.ts (override" not in out
        assert "production (1 files)" in out
        assert (
            "Stored scopes: 1 in this project, 1 global — "
            "1 global entry is shadowed here"
        ) in out
        assert "1 zone override entry is ignored because it cannot apply" in out
        assert "src/foo.ts='bogus' (project, ignored)" in out
        assert "Global override for src/foo.ts is 'vendor'" in out
        assert "amussis zone clear src/foo.ts" in out
        assert "restore the global" in out
        assert "Remove ignored global entries with" not in out

    def test_legacy_global_is_labelled_and_counted(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts",))
        raw = {"src/foo.ts": "vendor"}
        _write_operator(tmp_path, raw)
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())

        _zone_show(
            _show_args(
                root,
                {"zone_overrides": read_zone_overrides(raw, project_root=root).effective},
            )
        )

        out = capsys.readouterr().out
        assert "src/foo.ts (override: global)" in out
        assert "Overrides active here: 1" in out
        assert "Stored scopes: 0 in this project, 1 global (1 legacy)" in out


# ---------------------------------------------------------------------------
# Malformed zone_overrides (hand-edited config)
# ---------------------------------------------------------------------------


class TestMalformedZoneOverrides:
    """A hand-edited operator config must not crash zone commands.

    Reads stay permissive: valid entries apply, malformed ones are named and
    ignored. Writes are strict: they refuse rather than rewrite data they
    cannot represent, and they refuse before the audit entry, the staleness
    marker, or the lever.
    """

    def test_show_treats_null_as_no_overrides(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, None)
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())
        config = {"zone_overrides": None}

        _zone_show(_show_args(root, config))

        out = capsys.readouterr().out
        assert "Zone classifications (1 files)" in out
        assert "production (1 files)" in out
        assert "(override" not in out
        assert "No zone overrides active here." in out
        assert "malformed" not in out
        assert config["zone_overrides"] is None, "a read must not rewrite the config"

    def test_set_treats_null_as_no_overrides(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, None)
        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": None}

        _zone_set(_set_args(tmp_path, config))

        assert _project_entries(tmp_path, root) == {"src/foo.ts": "test"}
        assert _global_entries(tmp_path) == {}

    def test_load_config_discards_a_repo_shipped_override(
        self, monkeypatch, capsys, tmp_path
    ):
        """End to end: the operator overlay replaces the repo's value.

        ``zone_overrides`` is operator-scoped, so a repository-shipped mapping
        — even a malformed ``null`` — never reaches the effective config. The
        command then writes the operator document, which is the only place the
        lever lives.
        """
        root = _project(tmp_path, monkeypatch)
        config_path = root / ".amussis" / "config.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            '{"zone_overrides": {"src/foo.ts": "generated"}}', encoding="utf-8"
        )

        config = config_mod.load_config(config_path)
        assert config["zone_overrides"] == {}, (
            "a repository-shipped override was honoured"
        )

        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, config))

        assert _project_entries(tmp_path, root) == {"src/foo.ts": "test"}

    def test_clear_treats_null_as_no_overrides(self, monkeypatch, capsys, tmp_path):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, None)
        config = {"zone_overrides": None}

        _zone_clear(_clear_args(tmp_path, config))

        out = capsys.readouterr().out
        assert "No override found in this project" in out
        assert config["zone_overrides"] is None

    def test_show_warns_about_wrong_typed_overrides(self, monkeypatch, capsys, tmp_path):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, [1, 2])
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())
        config = {"zone_overrides": [1, 2]}

        _zone_show(_show_args(root, config))

        out = capsys.readouterr().out
        assert "expected an object, got list" in out
        assert "malformed" in out
        assert "(override" not in out
        assert config["zone_overrides"] == [1, 2]

    def test_set_refuses_a_wrong_typed_document(self, tmp_path, monkeypatch, capsys):
        root = _project(tmp_path, monkeypatch)
        _write_operator(tmp_path, "oops")
        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": "oops"}

        with pytest.raises(UsageError, match="Repair"):
            _zone_set(_set_args(tmp_path, config))

        assert saved == []
        assert "needs_rescan" not in config
        assert _operator_json(tmp_path)["zone_overrides"] == "oops"
        assert capsys.readouterr().err == ""

    def test_set_refuses_an_unknown_version_without_discarding_it(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        raw = {"version": 99, "projects": {_canonical(root): {"src/foo.ts": "test"}}}
        _write_operator(tmp_path, raw)
        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        with pytest.raises(UsageError, match="malformed"):
            _zone_set(
                _set_args(
                    tmp_path,
                    {"zone_overrides": {}},
                    zone_value="production",
                    attest=None,
                )
            )

        assert saved == []
        assert _operator_json(tmp_path)["zone_overrides"] == raw

    def test_set_refuses_unknown_envelope_keys(self, tmp_path, monkeypatch):
        root = _project(tmp_path, monkeypatch)
        raw = {
            "version": 2,
            "projects": {_canonical(root): {}},
            "global": {},
            "surprise": {"src/foo.ts": "test"},
        }
        _write_operator(tmp_path, raw)
        monkeypatch.setattr(config_mod, "save_config", lambda cfg, path=None: None)

        with pytest.raises(UsageError, match="malformed"):
            _zone_set(
                _set_args(
                    tmp_path,
                    {"zone_overrides": {}},
                    zone_value="production",
                    attest=None,
                )
            )

        assert _operator_json(tmp_path)["zone_overrides"] == raw

    def test_show_warns_about_a_malformed_project_bucket(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        raw = _v2(projects={_canonical(root): "not-a-map"})
        _write_operator(tmp_path, raw)
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())

        _zone_show(_show_args(root, {"zone_overrides": {}}))

        out = capsys.readouterr().out
        assert "expected a path-to-zone object" in out
        assert "malformed" in out
        assert "(override" not in out
        assert "No zone overrides active here." in out

    def test_set_refuses_a_malformed_project_bucket(
        self, tmp_path, monkeypatch, capsys
    ):
        root = _project(tmp_path, monkeypatch)
        raw = _v2(projects={_canonical(root): ["src/foo.ts", "test"]})
        _write_operator(tmp_path, raw)
        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        with pytest.raises(UsageError, match="malformed"):
            _zone_set(
                _set_args(
                    tmp_path,
                    {"zone_overrides": {}},
                    zone_value="production",
                    attest=None,
                )
            )

        assert saved == []
        assert _operator_json(tmp_path)["zone_overrides"] == raw

    def test_show_ignores_an_unknown_zone_value(self, tmp_path, monkeypatch, capsys):
        """An unknown name never classifies, so it must not be labelled either."""
        root = _project(tmp_path, monkeypatch)
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())
        config = {"zone_overrides": {"src/foo.ts": "not-a-zone"}}

        _zone_show(_show_args(root, config))

        out = capsys.readouterr().out
        assert "cannot apply" in out
        assert "src/foo.ts='not-a-zone'" in out
        assert "production (1 files)" in out
        assert "src/foo.ts (override" not in out
        assert "No zone overrides active here." in out
        assert "Stored scopes:" not in out

    def test_show_ignores_a_non_string_zone_value(
        self, tmp_path, monkeypatch, capsys
    ):
        """Defense in depth: a value that skipped the read seam cannot crash."""
        root = _project(tmp_path, monkeypatch)
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())
        config = {"zone_overrides": {"src/foo.ts": ["test"]}}

        _zone_show(_show_args(root, config))

        out = capsys.readouterr().out
        assert "cannot apply" in out
        assert "['test']" in out
        assert "src/foo.ts (override" not in out
        assert "No zone overrides active here." in out

    def test_show_ignores_a_non_string_key(self, tmp_path, monkeypatch, capsys):
        """A malformed key must not crash sorting or hide the valid sibling."""
        root = _project(tmp_path, monkeypatch)
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())
        config = {"zone_overrides": {1: "production", "src/foo.ts": "test"}}

        _zone_show(_show_args(root, config))

        out = capsys.readouterr().out
        assert "cannot apply" in out
        assert "1='production'" in out
        assert "Overrides active here: 1" in out
        assert "src/foo.ts (override)" in out
        assert "test (1 files)" in out

    def test_show_keeps_valid_entries_from_a_partly_malformed_envelope(
        self, tmp_path, monkeypatch, capsys
    ):
        """A bad global value is reported and skipped; the project entry applies."""
        root = _project(tmp_path, monkeypatch, files=("src/foo.ts", "src/other.ts"))
        raw = _v2(
            projects={_canonical(root): {"src/foo.ts": "test"}},
            global_={"src/other.ts": 7},
        )
        _write_operator(tmp_path, raw)
        view = read_zone_overrides(raw, project_root=root)
        assert view.effective == {"src/foo.ts": "test"}
        monkeypatch.setattr(
            zone_mod, "resolve_lang", lambda _args: _lang_with_files(
                "src/foo.ts", "src/other.ts"
            )
        )

        _zone_show(_show_args(root, {"zone_overrides": view.effective}))

        out = capsys.readouterr().out
        assert "src/foo.ts (override: project)" in out
        assert "src/other.ts (override" not in out
        assert "malformed" in out


# ---------------------------------------------------------------------------
# User-supplied paths keep CWD semantics
# ---------------------------------------------------------------------------


def test_zone_set_stores_user_supplied_path_relative_to_cwd(
    monkeypatch, capsys, tmp_path
):
    """``zone set`` resolves its argument against the CWD, then stores the
    project-relative key. Anchoring it at the project root would name a
    different file (``helper.py`` instead of ``sub/helper.py``)."""
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "helper.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.chdir(root / "sub")

    saved: list[dict] = []
    monkeypatch.setattr(
        config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
    )
    config = {"zone_overrides": {}}

    _zone_set(_set_args(tmp_path, config, zone_path="helper.py"))

    assert _project_entries(tmp_path, root) == {"sub/helper.py": "test"}


# ---------------------------------------------------------------------------
# --state re-anchors the project identity (end to end through the CLI)
# ---------------------------------------------------------------------------


def test_state_from_another_project_selects_that_projects_bucket(
    tmp_path, monkeypatch, capsys
):
    """``--state B/.amussis/state-*.json`` makes B the project for the write.

    The canonical root is the write key, so the re-anchoring the CLI already
    performs for state must carry through to the zone bucket -- never A's.
    """
    alpha = _make_project(tmp_path, monkeypatch, name="alpha")
    beta = _make_project(tmp_path, monkeypatch, name="beta")
    state_dir = beta / ".amussis"
    state_dir.mkdir()
    state_file = state_dir / "state-python.json"
    state_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(alpha))

    from amussis import cli  # imported here: pulls the parser tree

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "zone",
            "--state",
            str(state_file),
            "set",
            "src/foo.ts",
            "vendor",
            "--attest",
            ATTEST,
        ],
    )
    cli.main()

    assert _project_entries(tmp_path, beta) == {"src/foo.ts": "vendor"}
    assert _project_entries(tmp_path, alpha) == {}
    assert (beta / ".amussis" / "config.json").exists()


def test_state_after_the_subcommand_also_selects_that_projects_bucket(
    tmp_path, monkeypatch, capsys
):
    """The operator's natural spelling places ``--state`` after the action.

    Both placements must re-anchor the project identity; a subparser default
    that reset the parent's value would silently write the invoking project's
    bucket instead.
    """
    alpha = _make_project(tmp_path, monkeypatch, name="alpha")
    beta = _make_project(tmp_path, monkeypatch, name="beta")
    state_dir = beta / ".amussis"
    state_dir.mkdir()
    state_file = state_dir / "state-python.json"
    state_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(alpha))

    from amussis import cli

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "zone",
            "set",
            "src/foo.ts",
            "vendor",
            "--attest",
            ATTEST,
            "--state",
            str(state_file),
        ],
    )
    cli.main()

    assert _project_entries(tmp_path, beta) == {"src/foo.ts": "vendor"}
    assert _project_entries(tmp_path, alpha) == {}
