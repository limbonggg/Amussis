"""Bidirectional skip gate: every skip expected, every expectation real.

Replaces the CI step that rejected any skip whose
message contained ``"not installed"`` — 365 of 384 skips on a healthy core
checkout — with a reviewed manifest (``tools/ci/expected_skips.toml``) checked in
both directions.

Three layers are covered here:

1. the manifest is well formed (one key, a real reason, a host condition);
2. the checker reports unexpected skips and stale entries, and understands that
   an entry stops applying when its condition stops holding;
3. the whole pipeline — JUnit report in, exit status out — runs end to end on a
   throwaway suite, and every manifest target still exists in this tree.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

from amussis.tests._hermetic_state import child_sandbox_env


def _child_env() -> dict[str, str]:
    return {**os.environ, **child_sandbox_env()}
from amussis.tests.ci import skip_manifest as sm

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = REPO_ROOT / "tools" / "ci" / "expected_skips.toml"
COLLECTION_BASELINE = REPO_ROOT / "tools" / "ci" / "collection_baseline.toml"

DEGRADATION_POSITIVE_GUARDS = (
    "amussis.tests.lang.common.test_treesitter_degradation.TestFullPluginCapabilityHonesty.test_full_plugin_reports_every_phase_it_lost[cxx]",
    "amussis.tests.lang.common.test_treesitter_degradation.TestFullPluginCapabilityHonesty.test_full_plugin_reports_every_phase_it_lost[rust]",
    "amussis.tests.lang.common.test_treesitter_degradation.TestFullPluginCapabilityHonesty.test_full_plugin_reports_every_phase_it_lost[typescript]",
    "amussis.tests.lang.common.test_treesitter_degradation.TestFullPluginCapabilityHonesty.test_missing_phases_name_the_install_hint",
    "amussis.tests.lang.common.test_treesitter_degradation.TestEveryLanguageIsCovered.test_no_plugin_loses_tree_sitter_support_silently",
    "amussis.tests.lang.common.test_treesitter_degradation.TestEveryLanguageIsCovered.test_generic_plugin_reports_the_signals_it_lost",
    "amussis.tests.lang.common.test_treesitter_degradation.TestEveryLanguageIsCovered.test_rust_reports_its_regex_extraction_fallback",
    "amussis.tests.lang.common.test_treesitter_extras_coverage.test_seeded_scan_coverage_is_reduced_when_extras_absent[rust-expected0]",
    "amussis.tests.lang.common.test_treesitter_extras_coverage.test_seeded_scan_coverage_is_reduced_when_extras_absent[typescript-expected1]",
    "amussis.tests.lang.common.test_treesitter_extras_coverage.test_seeded_scan_coverage_is_reduced_when_extras_absent[javascript-expected2]",
    "amussis.tests.lang.common.test_treesitter_extras_coverage.test_seeded_scan_coverage_is_reduced_when_extras_absent[python-expected3]",
)


def _entry(key: str, *, module: bool = False, **conditions: str) -> sm.SkipEntry:
    return sm.SkipEntry(
        key=key,
        is_module=module,
        reason="synthetic entry for the skip-manifest checker",
        conditions=dict(conditions),
    )


def _record(test_id: str, message: str = "skipped for a reason") -> sm.SkipRecord:
    return sm.SkipRecord(test_id=test_id, message=message)


def _always_holds(_entry: sm.SkipEntry) -> bool:
    return True


def test_manifest_is_wellformed_and_every_entry_has_a_reason() -> None:
    entries = sm.load_manifest(MANIFEST)

    assert entries, "the skip manifest must not be empty"
    for entry in entries:
        assert entry.reason.strip(), f"{entry.key} has no reason"
        assert len(entry.reason) >= 20, f"{entry.key} reason is too thin: {entry.reason!r}"
        assert entry.conditions, f"{entry.key} has no host condition"
        assert set(entry.conditions) <= sm.CONDITION_KEYS, (
            f"{entry.key} uses an unknown condition: {sorted(entry.conditions)}"
        )
    keys = [entry.key for entry in entries]
    assert len(keys) == len(set(keys)), "duplicate manifest keys"


def test_manifest_rejects_an_entry_without_a_condition(tmp_path: Path) -> None:
    path = tmp_path / "manifest.toml"
    path.write_text(
        '[[skip]]\nnodeid = "a.b.test_x"\nreason = "a reason long enough to pass"\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="no condition"):
        sm.load_manifest(path)


def test_manifest_rejects_two_identity_keys(tmp_path: Path) -> None:
    path = tmp_path / "manifest.toml"
    path.write_text(
        textwrap.dedent(
            """
            [[skip]]
            nodeid = "a.b.test_x"
            module = "a.b"
            missing = "ruff"
            reason = "a reason long enough to pass"
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="exactly one of"):
        sm.load_manifest(path)


def _manifest(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "manifest.toml"
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def test_manifest_rejects_a_typo_in_a_condition_name(tmp_path: Path) -> None:
    """A misspelt condition used to be dropped, leaving an entry that held everywhere."""
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "a.b.test_x"
        missing = "ruff"
        platfrom = "linux"
        reason = "a reason long enough to pass"
        """,
    )

    with pytest.raises(ValueError, match="unknown field"):
        sm.load_manifest(path)


def test_manifest_rejects_an_empty_condition_value(tmp_path: Path) -> None:
    """``platform = ""`` holds on every platform: ``"win32".startswith("")`` is True."""
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "a.b.test_x"
        platform = ""
        reason = "a reason long enough to pass"
        """,
    )

    with pytest.raises(ValueError, match="empty value"):
        sm.load_manifest(path)


def test_manifest_rejects_a_platform_prefix_it_cannot_match(tmp_path: Path) -> None:
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "a.b.test_x"
        platform = "freebsd"
        reason = "a reason long enough to pass"
        """,
    )

    with pytest.raises(ValueError, match="platform"):
        sm.load_manifest(path)


def test_manifest_rejects_a_module_rooted_at_the_package(tmp_path: Path) -> None:
    """A module key at the package root covers every test below it."""
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        module = "amussis"
        missing = "ruff"
        reason = "a reason long enough to pass"
        """,
    )

    with pytest.raises(ValueError, match="module"):
        sm.load_manifest(path)


def test_manifest_accepts_a_module_key_inside_the_package(tmp_path: Path) -> None:
    """The control for the rule above: a real module key still loads."""
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        module = "amussis.languages.cxx.tests.test_treesitter"
        missing = "ruff"
        reason = "a reason long enough to pass"
        """,
    )

    assert len(sm.load_manifest(path)) == 1


def test_manifest_rejects_a_command_outside_the_probe_allowlist(tmp_path: Path) -> None:
    """The ``command`` probe executes the invocation on every manifest check,
    including untrusted-PR CI: the first token must be an allowlisted tool.
    """
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "a.b.test_x"
        command = "bash -c id"
        reason = "a reason long enough to pass"
        """,
    )

    with pytest.raises(ValueError, match="COMMAND_PROBE_ALLOWLIST"):
        sm.load_manifest(path)


def test_manifest_accepts_an_allowlisted_command_probe(tmp_path: Path) -> None:
    """Control for the rule above: the rust clippy probe still loads."""
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "a.b.test_x"
        command = "cargo clippy --version"
        reason = "a reason long enough to pass"
        """,
    )

    assert len(sm.load_manifest(path)) == 1


def test_unexpected_skip_is_reported() -> None:
    report = sm.check([_record("a.b.test_new")], [_entry("a.b.test_old")], holds=_always_holds)

    assert not report.ok
    assert [record.test_id for record in report.unexpected] == ["a.b.test_new"]
    assert [entry.key for entry in report.stale] == ["a.b.test_old"]


def test_stale_entry_is_reported() -> None:
    entries = [_entry("a.b.test_gone"), _entry("a.b.test_here")]
    report = sm.check([_record("a.b.test_here")], entries, holds=_always_holds)

    assert not report.ok
    assert [entry.key for entry in report.stale] == ["a.b.test_gone"]
    assert report.unexpected == ()


def test_matching_manifest_accepts_the_observed_set() -> None:
    entries = [_entry("a.b.test_one"), _entry("a.b", module=True)]
    report = sm.check(
        [_record("a.b.test_one"), _record("a.b.test_two"), _record("a.b.test_three")],
        entries,
        holds=_always_holds,
    )

    assert report.ok, report.render()
    assert report.matched == 2
    assert report.skipped_total == 3


def test_module_entry_matches_collection_skip_and_test_nodes() -> None:
    """Pytest can skip collection before it knows any child test ID."""
    entries = [_entry("a.b.test_mod", module=True)]
    records = [_record("a.b.test_mod"), _record("a.b.test_mod.test_one")]

    report = sm.check(records, entries, holds=_always_holds)

    assert report.ok, report.render()
    assert report.matched == 1


def test_module_entry_does_not_leak_into_a_neighbouring_module() -> None:
    entries = [_entry("a.b.test_mod", module=True)]
    report = sm.check([_record("a.b.test_mod_extra.test_one")], entries, holds=_always_holds)

    assert not report.ok, "a module entry must not cover a same-prefix sibling module"


def test_entry_stops_applying_once_its_condition_stops_holding() -> None:
    """The core of the replacement: a skip is expected only while the cause holds."""
    entry = _entry("a.b.test_treesitter", missing="tree-sitter-language-pack")
    records = [_record("a.b.test_treesitter")]

    core_host = sm.check(records, [entry], holds=lambda e: e.conditions["missing"] == "tree-sitter-language-pack")
    full_host = sm.check(records, [entry], holds=lambda e: False)

    assert core_host.ok, core_host.render()
    assert not full_host.ok
    assert [record.test_id for record in full_host.unexpected] == ["a.b.test_treesitter"]
    assert full_host.expected_total == 0


def test_condition_holds_probes_every_condition_kind() -> None:
    missing = _entry("a.b.test_missing", missing="tree-sitter-language-pack")
    assert sm.condition_holds(missing, dist=lambda name: False)
    assert not sm.condition_holds(missing, dist=lambda name: True)

    tool = _entry("a.b.test_tool", tool="ktlint")
    assert sm.condition_holds(tool, tool=lambda name: False)
    assert not sm.condition_holds(tool, tool=lambda name: True)

    env = _entry("a.b.test_env", env="AMUSSIS_TEST_CSHARP_ROSLYN_CMD")
    assert sm.condition_holds(env, env=lambda name: False)
    assert not sm.condition_holds(env, env=lambda name: True)

    grammar = _entry("a.b.test_grammar", grammar="dart")
    assert sm.condition_holds(grammar, grammar=lambda name: False)
    assert not sm.condition_holds(grammar, grammar=lambda name: True)

    command = _entry("a.b.test_command", command="cargo clippy --version")
    assert sm.condition_holds(command, command=lambda cmd: False)
    assert not sm.condition_holds(command, command=lambda cmd: True)

    windows = _entry("a.b.test_platform", platform="win32")
    assert sm.condition_holds(windows, platform="win32")
    assert not sm.condition_holds(windows, platform="linux")

    assert set(sm.CONDITION_KEYS) == {
        "missing", "present", "tool", "env", "grammar", "platform", "command",
    }


def test_command_succeeds_runs_the_real_invocation_not_a_path_lookup() -> None:
    """A proxy binary whose payload is missing must probe False, so ``which``
    cannot answer this: only a non-zero exit, a missing binary, or a hang.
    """
    assert sm.command_succeeds(f"{sys.executable} -c exit(0)")
    assert not sm.command_succeeds(f"{sys.executable} -c exit(1)")
    assert not sm.command_succeeds("definitely-not-a-real-binary-xyz --version")


def test_present_condition_has_the_mirror_polarity_of_missing() -> None:
    """``present`` is ``missing`` with the probe's answer flipped, nothing else."""
    provisioned = _entry("a.b.test_provisioned", present="tree-sitter-language-pack")
    absent = _entry("a.b.test_absent", missing="tree-sitter-language-pack")

    assert sm.condition_holds(provisioned, dist=lambda name: True)
    assert not sm.condition_holds(provisioned, dist=lambda name: False)
    assert sm.condition_holds(absent, dist=lambda name: False)
    assert not sm.condition_holds(absent, dist=lambda name: True)


def test_present_entries_are_not_candidates_on_a_host_without_the_extra() -> None:
    """The symmetry is structural: the entry never enters ``expected``, so no STALE."""
    entry = _entry("a.b.test_provisioned", present="tree-sitter-language-pack")
    report = sm.check([_record("a.b.test_other")], [entry], holds=lambda _entry: False)

    assert report.expected_total == 0
    assert report.stale == ()
    assert [record.test_id for record in report.unexpected] == ["a.b.test_other"]


def test_every_positive_guard_in_the_degradation_module_is_in_the_manifest() -> None:
    """On a core host the gate cannot see these skips, so it cannot miss them either.

    Without this, deleting the 7 entries is green locally and red only in the full
    CI profile -- the slowest possible feedback for the cheapest possible mistake.
    """
    covered = {
        entry.key
        for entry in sm.load_manifest(MANIFEST)
        if entry.conditions.get("present") == "tree-sitter-language-pack"
    }
    assert covered == set(DEGRADATION_POSITIVE_GUARDS)


def test_cli_gate_end_to_end(tmp_path: Path) -> None:
    """JUnit in, exit status out — the same path CI would take."""
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_probe.py").write_text(
        textwrap.dedent(
            """
            import pytest


            def test_passes():
                assert True


            @pytest.mark.skipif(True, reason="probe skip")
            def test_skips():
                assert True
            """
        ),
        encoding="utf-8",
    )
    report_path = tmp_path / "probe.xml"
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "suite",
            "-q",
            "-p",
            "no:cacheprovider",
            f"--junitxml={report_path}",
        ],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    assert collected.returncode == 0, collected.stdout + collected.stderr
    assert report_path.is_file(), collected.stdout

    record = sm.read_junit_skips(report_path)
    assert [item.test_id for item in record] == ["suite.test_probe.test_skips"]
    assert sm.read_junit_counts(report_path) == (2, 1, 1)

    blind = tmp_path / "blind.toml"
    blind.write_text(
        '[[skip]]\nnodeid = "suite.test_probe.test_other"\nmissing = "no-such-distribution-anywhere"\n'
        'reason = "entry that never matches the observed skip"\n'
        "\n[gate]\nmin_collected_core = 2\nmin_collected_full = 2\n",
        encoding="utf-8",
    )
    failing = subprocess.run(
        [sys.executable, "-m", "amussis.tests.ci.skip_manifest", "--check", str(report_path), "--manifest", str(blind)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=_child_env(),
    )
    assert failing.returncode == 1, failing.stdout + failing.stderr
    assert "UNEXPECTED suite.test_probe.test_skips" in failing.stdout
    assert "STALE      suite.test_probe.test_other" in failing.stdout

    matching = tmp_path / "matching.toml"
    matching.write_text(
        '[[skip]]\nnodeid = "suite.test_probe.test_skips"\nmissing = "no-such-distribution-anywhere"\n'
        'reason = "probe suite skips unconditionally in this test"\n'
        "\n[gate]\nmin_collected_core = 2\nmin_collected_full = 2\n",
        encoding="utf-8",
    )
    passing = subprocess.run(
        [sys.executable, "-m", "amussis.tests.ci.skip_manifest", "--check", str(report_path), "--manifest", str(matching)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=_child_env(),
    )
    assert passing.returncode == 0, passing.stdout + passing.stderr
    assert "1 matched" in passing.stdout


def _junit_with_one_skip(tmp_path: Path) -> Path:
    """A minimal report the loader accepts, so the floor test needs no pytest run."""
    path = tmp_path / "one.xml"
    path.write_text(
        textwrap.dedent(
            """\
            <?xml version="1.0" encoding="utf-8"?>
            <testsuites><testsuite name="pytest" tests="1" errors="0" failures="0" skipped="1">
            <testcase classname="suite.test_probe" name="test_skips">
            <skipped type="pytest.skip" message="probe skip">skip</skipped>
            </testcase>
            </testsuite></testsuites>
            """
        ),
        encoding="utf-8",
    )
    return path


def test_collection_below_the_floor_fails_even_when_every_skip_matches(
    tmp_path: Path,
) -> None:
    """A green skip report over a deselect-ed suite is the failure mode the floor exists for."""
    report_path = _junit_with_one_skip(tmp_path)
    manifest = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "suite.test_probe.test_skips"
        missing = "no-such-distribution-anywhere"
        reason = "the probe suite skips unconditionally"

        [gate]
        min_collected_core = 100
        min_collected_full = 100
        """,
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "amussis.tests.ci.skip_manifest",
            "--check",
            str(report_path),
            "--manifest",
            str(manifest),
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=_child_env(),
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 matched" in result.stdout, "the skip logic must pass; only the floor fails"
    assert "UNDER FLOOR 1 collected < 100" in result.stdout


def test_a_manifest_without_a_collection_floor_is_refused(tmp_path: Path) -> None:
    """Fail closed: a gate with no floor stays green when the whole suite is deselected."""
    report_path = _junit_with_one_skip(tmp_path)
    manifest = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "suite.test_probe.test_skips"
        missing = "no-such-distribution-anywhere"
        reason = "the probe suite skips unconditionally"
        """,
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "amussis.tests.ci.skip_manifest",
            "--check",
            str(report_path),
            "--manifest",
            str(manifest),
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=_child_env(),
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "declares no min_collected_" in result.stderr


def test_the_manifest_declares_a_floor_for_both_profiles() -> None:
    """CI runs both profiles; a floor on one of them leaves the other half-open."""
    assert set(sm.load_gate_floors(MANIFEST)) == {"core", "full"}


def test_gate_floors_equal_the_checked_in_collection_baseline() -> None:
    """A floor below the baseline is a deselection allowance nobody reviewed.

    The measured baseline is checked in so the floor's provenance is visible
    and reviewable: it must move in the same commit as the tests it counts.
    Any difference means one of the two was edited alone.
    """
    measured = tomllib.loads(COLLECTION_BASELINE.read_text(encoding="utf-8"))["baseline"]
    assert set(measured) == {"core", "full"}
    assert sm.load_gate_floors(MANIFEST) == measured


def test_every_manifest_target_still_exists_in_the_tree() -> None:
    """Stale entries die here even when no JUnit report is around.

    Collection is enough to prove a manifest key still names a real test, which
    is the direction that silently rots when tests are renamed.
    """
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "amussis/tests",
            "amussis/languages",
            "-q",
            "--collect-only",
            "-p",
            "no:cacheprovider",
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert collected.returncode == 0, collected.stdout + collected.stderr

    known: set[str] = set()
    for line in collected.stdout.splitlines():
        line = line.strip()
        if "::" not in line or not line.startswith("amussis"):
            continue
        path, _, rest = line.partition("::")
        module = path.removesuffix(".py").replace("/", ".")
        known.add(f"{module}.{rest.replace('::', '.')}")
    assert known, "collection produced no test ids"

    missing = [
        entry.key for entry in sm.load_manifest(MANIFEST) if not _entry_is_in(entry, known)
    ]
    assert not missing, f"manifest entries name tests that no longer exist: {missing}"

    # A [param] entry excused by a *sibling* param on a host without the
    # conditioned distribution is recorded, and the excuse must be empty on
    # a host where the distribution IS installed (there the exact param id
    # either collects or the parametrization really is gone, and the JUnit
    # STALE direction is the backstop -- late and slow by design).
    excused = _sibling_excused_params(sm.load_manifest(MANIFEST), known)
    if sm.dist_installed("tree-sitter-language-pack"):
        assert not excused, (
            "param entries excused by a sibling param on a host WITH "
            f"tree-sitter-language-pack installed: {sorted(excused)}"
        )


@pytest.mark.parametrize(("dependency_present", "expected"), [(False, True), (True, False)])
def test_module_skip_target_is_valid_only_when_dependency_is_missing(
    monkeypatch, dependency_present, expected
):
    """An importorskip aborts collection instead of producing test node IDs."""
    monkeypatch.setattr(sm, "dist_installed", lambda _name: dependency_present)
    entry = sm.SkipEntry(
        "amussis.tests.scoring.test_scorecard_mark",
        True,
        "Pillow is required to import this module",
        {"missing": "Pillow"},
    )

    assert _entry_is_in(entry, set()) is expected

def _entry_matches_module_skip(entry: sm.SkipEntry) -> bool:
    missing = entry.conditions.get("missing")
    return bool(entry.is_module and missing and not sm.dist_installed(missing))


def _entry_matches_present_sibling(
    entry: sm.SkipEntry, known: set[str]
) -> bool:
    present = entry.conditions.get("present")
    if not present or not entry.key.endswith("]"):
        return False
    if sm.dist_installed(present):
        return False
    base = entry.key[: entry.key.rindex("[")]
    if entry.key in known:
        return True
    return any(test_id.startswith(f"{base}[") for test_id in known)


def _entry_is_in(entry: sm.SkipEntry, known: set[str]) -> bool:
    """True when ``entry`` names a test this collection produced.

    ``[rust]`` only exists as a parametrization when the pack is importable, and
    the entries that name it are exactly the ones conditioned on the pack being
    present -- so on a host without the pack the id cannot be collected at all.
    For those the check falls back to the function the param belongs to: the
    full profile is where the param itself gets verified, by the gate going
    STALE if the parametrization ever disappears.
    """
    if any(entry.matches(test_id) for test_id in known):
        return True
    if _entry_matches_module_skip(entry):
        # pytest.importorskip aborts module collection before pytest can emit
        # any child test ID; load_manifest has already proven the key names a
        # real module file. Rejecting it here would make that sanctioned
        # module-level skip impossible to register.
        return True
    # A sibling param sharing this *function* (recorded excuse): excuses the
    # entry only on a host without the distribution, and
    # ``_sibling_excused_params`` records that it did so. A bare ``base``
    # without brackets (the unparametrized id) does not excuse a [param]
    # entry: deleting the parametrization must not pass on the function's
    # plain id alone.
    return _entry_matches_present_sibling(entry, known)


def _sibling_excused_params(
    entries: list[sm.SkipEntry], known: set[str]
) -> set[str]:
    """[param] entry keys excused by a sibling param.

    An entry is excused when it is not itself collected, its ``present``
    distribution is absent on this host, and another parametrization of the
    same function *is* collected.  The caller asserts this set is empty on
    hosts where the distribution is installed: there, an uncollected param
    is a deleted parametrization, not an excuse.
    """
    excused: set[str] = set()
    for entry in entries:
        if entry.key in known or any(entry.matches(t) for t in known):
            continue
        present = entry.conditions.get("present")
        if not present or not entry.key.endswith("]"):
            continue
        if sm.dist_installed(present):
            continue
        base = entry.key[: entry.key.rindex("[")]
        if any(t.startswith(f"{base}[") for t in known):
            excused.add(entry.key)
    return excused


def test_suite_report_carries_three_numbers_and_the_install_profile() -> None:
    line = sm.format_suite_report(8553, 8169, 384, "core")

    assert "8553 collected" in line
    assert "8169 executed" in line
    assert "384 skipped" in line
    assert "install profile: core" in line


@pytest.mark.parametrize("profile", ["", "partial", "FULL-ish"])
def test_suite_report_refuses_to_render_without_a_known_profile(profile: str) -> None:
    with pytest.raises(ValueError, match="install profile"):
        sm.format_suite_report(10, 9, 1, profile)


def test_manifest_rejects_a_contradictory_missing_and_present_entry(
    tmp_path: Path,
) -> None:
    """``missing = X`` + ``present = X`` can never hold -- a dead entry."""
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "a.b.test_x"
        missing = "ruff"
        present = "ruff"
        reason = "a reason long enough to pass"
        """,
    )

    with pytest.raises(ValueError, match="contradict"):
        sm.load_manifest(path)


def test_manifest_rejects_a_command_probe_outside_the_full_string_allowlist(
    tmp_path: Path,
) -> None:
    """``cargo build`` widens probe vocabulary; only full strings pass."""
    path = _manifest(
        tmp_path,
        """
        [[skip]]
        nodeid = "a.b.test_x"
        command = "cargo build"
        reason = "a reason long enough to pass"
        """,
    )

    with pytest.raises(ValueError, match="COMMAND_PROBE_ALLOWLIST"):
        sm.load_manifest(path)


def test_sibling_param_does_not_excuse_a_deleted_parametrization_on_a_full_host(
    monkeypatch,
) -> None:
    """With the pack installed, a [rust] entry with only [cxx] collected
    is not excused -- the parametrization is gone, not host-shaped."""
    monkeypatch.setattr(sm, "dist_installed", lambda _name: True)
    entry = sm.SkipEntry(
        "a.b.test_f[rust]",
        False,
        "synthetic entry for the sibling-excuse check",
        {"present": "tree-sitter-language-pack"},
    )

    assert not _entry_is_in(entry, {"a.b.test_f[cxx]"})
    assert _sibling_excused_params([entry], {"a.b.test_f[cxx]"}) == set()
