"""Tests for amussis.app.commands.zone — zone command helpers."""

import json
from types import SimpleNamespace

import pytest

import amussis.app.commands.scan.workflow as workflow
import amussis.app.commands.zone as zone_mod
import amussis.base.config as config_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.zone import (
    _zone_clear,
    _zone_set,
    _zone_show,
    cmd_zone,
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


def _project(tmp_path, monkeypatch, files=("src/foo.ts",)):
    """Create a project tree with real files and point the tool at it.

    Zone overrides are exact file keys: an override for a path the project
    does not contain can never be applied, so the command has to refuse it
    instead of persisting a phantom.
    """
    root = tmp_path / "root"
    for rel_path in files:
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("export const x = 1;\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return root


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


def _operator_path(tmp_path):
    """The throwaway operator config the autouse fixture points at."""
    return tmp_path / "operator-config.json"


def _operator_json(tmp_path):
    path = _operator_path(tmp_path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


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

    def test_show_action_dispatches(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            "amussis.app.commands.zone._zone_show",
            lambda args: calls.append("show"),
        )

        class FakeArgs:
            zone_action = "show"

        cmd_zone(FakeArgs())
        assert calls == ["show"]

    def test_set_action_dispatches(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            "amussis.app.commands.zone._zone_set",
            lambda args: calls.append("set"),
        )

        class FakeArgs:
            zone_action = "set"

        cmd_zone(FakeArgs())
        assert calls == ["set"]

    def test_clear_action_dispatches(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            "amussis.app.commands.zone._zone_clear",
            lambda args: calls.append("clear"),
        )

        class FakeArgs:
            zone_action = "clear"

        cmd_zone(FakeArgs())
        assert calls == ["clear"]

    def test_unknown_action_prints_usage(self):
        import pytest

        class FakeArgs:
            zone_action = "bogus"

        with pytest.raises(CommandError, match="Usage:"):
            cmd_zone(FakeArgs())


# ---------------------------------------------------------------------------
# _zone_set
# ---------------------------------------------------------------------------


class TestZoneSet:
    """_zone_set validates zone values and persists overrides."""

    def test_invalid_zone_value(self, monkeypatch):
        """Setting an invalid zone value should exit with error."""
        import pytest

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

    def test_valid_zone_value_saves(self, tmp_path, monkeypatch, capsys):
        """Setting a valid zone value should save config."""
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, fake_config))
        out = capsys.readouterr().out
        assert "src/foo.ts" in out
        assert "test" in out
        assert len(saved) == 1
        assert saved[0]["needs_rescan"] is True
        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "test"}
        assert "operator config" in out

    def test_valid_zone_value_marks_the_config_stale(self, tmp_path, monkeypatch, capsys):
        """The score is stale until the next scan, and the user is told so."""
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, fake_config))
        assert saved[0]["needs_rescan"] is True
        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "test"}
        out = capsys.readouterr().out
        assert "scan" in out


# ---------------------------------------------------------------------------
# Scope-lever gate: zoning a file INTO an excluded zone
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
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, fake_config, zone_value="test"))
        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "test"}

    @pytest.mark.parametrize("zone_value", ["production"])
    def test_ordinary_zone_needs_no_attestation(self, tmp_path, monkeypatch, zone_value):
        """`production` is the only zone whose policy removes no findings.

        Zoning a file *into* scoring can only add findings to the score, so it
        is not the lever `suppress` pulls and takes no attestation. Every other
        zone in the table skips at least one detector -- `script` skips four
        while staying in the denominator -- so the previous
        ``["production", "script"]`` pairing pinned the bypass, not the rule.
        """
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(
            _set_args(tmp_path, fake_config, zone_value=zone_value, attest=None)
        )
        assert _operator_json(tmp_path)["zone_overrides"] == {
            "src/foo.ts": zone_value
        }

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
        _, state_file = _scanned_state(tmp_path, monkeypatch)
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

        assert _operator_json(tmp_path)["zone_overrides"] == {
            "src/owner.py": "script"
        }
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
        _project(tmp_path, monkeypatch)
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
                assert _operator_json(tmp_path)["zone_overrides"] == {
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
        assert _operator_json(tmp_path)["zone_overrides"] == {
            "src/owner.py": "test"
        }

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


# ---------------------------------------------------------------------------
# _zone_clear
# ---------------------------------------------------------------------------


class TestZoneClear:
    """_zone_clear removes zone overrides."""

    def test_clear_existing_override(self, tmp_path, monkeypatch, capsys):
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {"src/foo.ts": "test"}}
        _operator_path(tmp_path).write_text(
            json.dumps({"zone_overrides": {"src/foo.ts": "test"}}), encoding="utf-8"
        )
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_clear(_set_args(tmp_path, fake_config))
        out = capsys.readouterr().out
        assert "Cleared" in out
        assert len(saved) == 1
        assert "src/foo.ts" not in fake_config["zone_overrides"]
        assert _operator_json(tmp_path)["zone_overrides"] == {}

    def test_clear_existing_override_needs_no_attestation(
        self, tmp_path, monkeypatch, capsys
    ):
        """Clearing an override can only lower the score, so it is not gated."""
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {"src/foo.ts": "test"}}
        _operator_path(tmp_path).write_text(
            json.dumps({"zone_overrides": {"src/foo.ts": "test"}}), encoding="utf-8"
        )
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_clear(_set_args(tmp_path, fake_config, attest=None))
        assert len(saved) == 1
        assert "src/foo.ts" not in fake_config["zone_overrides"]
        assert _operator_json(tmp_path)["zone_overrides"] == {}

    def test_clear_nonexistent_override(self, tmp_path, monkeypatch, capsys):
        """A real file without an override is a no-op, not an error."""
        _project(tmp_path, monkeypatch, files=("src/foo.ts", "src/bar.ts"))
        fake_config = {"zone_overrides": {}}

        _zone_clear(_set_args(tmp_path, fake_config, zone_path="src/bar.ts"))
        out = capsys.readouterr().out
        assert "No override found" in out

    def test_clear_nonexistent_path_is_refused(self, tmp_path, monkeypatch):
        """A path the project does not contain is a user error, not a no-op."""
        _project(tmp_path, monkeypatch)
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        with pytest.raises(UsageError):
            _zone_clear(_set_args(tmp_path, fake_config, zone_path="src/bar.ts"))

        assert saved == []


# ---------------------------------------------------------------------------
# Zone path normalization (#159)
# ---------------------------------------------------------------------------


class TestZonePathNormalization:
    """Overrides are keyed by the project-relative path of a real file."""

    def test_zone_set_stores_the_project_relative_key(self, tmp_path, monkeypatch):
        """The stored key is the project's own spelling of the file."""
        root = _project(tmp_path, monkeypatch, files=("src/file.py",))
        saved = []
        fake_config = {"zone_overrides": {}}
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(
            tmp_path, fake_config, zone_path=str(root / "src" / "file.py"),
            zone_value="production",
        )
        _zone_set(args)
        assert len(saved) == 1
        stored = _operator_json(tmp_path)["zone_overrides"]
        assert "src/file.py" in stored
        assert str(root / "src" / "file.py") not in stored

    def test_zone_clear_uses_the_project_relative_key(self, tmp_path, monkeypatch, capsys):
        """_zone_clear looks the override up under the same key."""
        root = _project(tmp_path, monkeypatch, files=("src/file.py",))
        saved = []
        fake_config = {"zone_overrides": {"src/file.py": "test"}}
        _operator_path(tmp_path).write_text(
            json.dumps({"zone_overrides": {"src/file.py": "test"}}), encoding="utf-8"
        )
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        args = _set_args(tmp_path, fake_config, zone_path=str(root / "src" / "file.py"))
        _zone_clear(args)
        out = capsys.readouterr().out
        assert "Cleared" in out
        assert "src/file.py" not in fake_config["zone_overrides"]
        assert _operator_json(tmp_path)["zone_overrides"] == {}


# ---------------------------------------------------------------------------
# Malformed zone_overrides (hand-edited config)
# ---------------------------------------------------------------------------


def _lang_with_one_file() -> SimpleNamespace:
    """Language config whose discovery returns one project-relative key.

    A file must be present: the pre-fix crash was the override-marker lookup
    ``rp in overrides``, which never ran on an empty file list.
    """
    return SimpleNamespace(zone_rules=[], file_finder=lambda _path: ["src/foo.ts"])


def _show_args(tmp_path, config: dict) -> SimpleNamespace:
    state_file = tmp_path / ".amussis" / "state-python.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("{}", encoding="utf-8")
    return SimpleNamespace(
        state=str(state_file),
        path=str(tmp_path),
        lang=None,
        runtime=CommandRuntime(config=config, state={}, state_path=None),
    )


class TestMalformedZoneOverrides:
    """A hand-edited operator config must not crash zone commands.

    ``load_config`` sources ``zone_overrides`` from the operator config and
    fills a missing key with ``{}``, but a hand edit can still leave ``null``
    (or a list/string). Every zone command reads it as "no overrides"; a
    wrong-typed value is reported instead of swallowed.
    """

    def test_show_treats_null_as_no_overrides(self, monkeypatch, capsys, tmp_path):
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())
        config = {"zone_overrides": None}

        _zone_show(_show_args(tmp_path, config))

        out = capsys.readouterr().out
        assert "Zone classifications (1 files)" in out
        assert "production (1 files)" in out
        assert "(override)" not in out
        assert "override(s) active" not in out
        assert "malformed" not in out
        assert config["zone_overrides"] == {}

    def test_set_treats_null_as_no_overrides(
        self, monkeypatch, capsys, tmp_path
    ):
        _project(tmp_path, monkeypatch)
        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": None}

        _zone_set(_set_args(tmp_path, config))

        assert config["zone_overrides"] == {"src/foo.ts": "test"}
        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "test"}

    def test_load_config_discards_a_repo_shipped_override(
        self, monkeypatch, capsys, tmp_path
    ):
        """End to end: the operator overlay replaces the repo's value.

        ``zone_overrides`` is operator-scoped, so a repository-shipped mapping
        — even a malformed ``null`` — never reaches the effective config. The
        command then writes the operator document, which is the only place the
        lever lives.
        """
        _project(tmp_path, monkeypatch)
        config_path = tmp_path / "root" / ".amussis" / "config.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text('{"zone_overrides": {"src/foo.ts": "generated"}}', encoding="utf-8")

        config = config_mod.load_config(config_path)
        assert config["zone_overrides"] == {}, (
            "a repository-shipped override was honoured"
        )

        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )

        _zone_set(_set_args(tmp_path, config))

        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "test"}

    def test_clear_treats_null_as_no_overrides(self, monkeypatch, capsys, tmp_path):
        _project(tmp_path, monkeypatch)
        config = {"zone_overrides": None}

        _zone_clear(_set_args(tmp_path, config))

        out = capsys.readouterr().out
        assert "No override found" in out
        assert config["zone_overrides"] == {}

    def test_show_warns_about_wrong_typed_overrides(self, monkeypatch, capsys, tmp_path):
        monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: _lang_with_one_file())
        config = {"zone_overrides": [1, 2]}

        _zone_show(_show_args(tmp_path, config))

        out = capsys.readouterr().out
        assert "malformed 'zone_overrides'" in out
        assert "expected an object, got list" in out
        assert "(override)" not in out
        assert config["zone_overrides"] == {}

    def test_set_replaces_wrong_typed_overrides(self, monkeypatch, capsys, tmp_path):
        _project(tmp_path, monkeypatch)
        saved: list[dict] = []
        monkeypatch.setattr(
            config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
        )
        config = {"zone_overrides": "oops"}

        _zone_set(_set_args(tmp_path, config))

        out = capsys.readouterr().out
        assert "malformed 'zone_overrides'" in out
        assert "expected an object, got str" in out
        assert _operator_json(tmp_path)["zone_overrides"] == {"src/foo.ts": "test"}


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

    assert _operator_json(tmp_path)["zone_overrides"] == {"sub/helper.py": "test"}
