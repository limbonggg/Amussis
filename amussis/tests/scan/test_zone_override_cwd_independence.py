"""Zone overrides must resolve from discovery keys, never from the CWD.

``amussis zone set <file> <zone>`` stores the override under the file's
project-relative key (``src/real.py``), and file discovery hands the zone map
keys in that same space. Both zone-map builders re-anchored those keys at the
process CWD with ``rel()``, so any scan started outside the project root
escaped the project (``../root/src/real.py``, or ``sub/src/real.py`` from a
subdirectory) and the override key never matched. The file then fell back to
its rule-derived zone: a directory the user marked ``vendor`` was scanned as
production, and its findings counted against the score.

The fix anchors discovery keys with ``rel_to_project``. ``_zone_set`` and
``_zone_clear`` resolve their argument against the process CWD first -- the
argument is user-supplied and means "relative to where I am standing" -- then
store the project-relative key from ``rel_to_project``, so the two spaces meet.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.zone as zone_mod
import amussis.base.config as config_mod
from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.base.config.zone_scope import (
    canonical_project_key,
    read_zone_overrides,
)
from amussis.engine.contracts.zones import Zone
from amussis.engine.planning.scan import (
    PlanScanOptions,
    _build_zone_map,
    _stamp_issue_context,
    generate_issues,
)
from amussis.languages._framework.base.types import DetectorPhase
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages.python import PythonConfig

OVERRIDES = {"src/real.py": "vendor"}

# A valid attestation: "not gaming" plus one of "i have actually"/"reviewed".
# `zone set ... test` is gated because TEST is excluded from scoring.
ATTEST = "I have actually reviewed the file and I am not gaming the score"

@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Project root with src/vendor/sub trees, plus a CWD outside the root."""
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "vendor" / "lib").mkdir(parents=True)
    (root / "sub").mkdir()
    (root / "src" / "real.py").write_text("x = 1\n", encoding="utf-8")
    (root / "vendor" / "lib" / "dep.py").write_text("y = 2\n", encoding="utf-8")
    (root / "sub" / "helper.py").write_text("z = 3\n", encoding="utf-8")

    outside = tmp_path / "elsewhere"
    outside.mkdir()

    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return SimpleNamespace(root=root, outside=outside, sub=root / "sub")

def _python_run():
    return make_lang_run(PythonConfig())

# ---------------------------------------------------------------------------
# engine/planning/scan.py — the scan-time zone map
# ---------------------------------------------------------------------------

def test_zone_override_wins_when_scan_runs_from_foreign_cwd(project, monkeypatch):
    monkeypatch.chdir(project.outside)
    # Same construction as _generate_issues_from_lang: discovery keys in,
    # zone map out.
    run = _python_run()
    _build_zone_map(project.root, run, OVERRIDES)

    assert run.zone_map is not None
    assert run.zone_map.get("src/real.py") is Zone.VENDOR
    # Files the override does not name keep their rule-derived zone.
    assert run.zone_map.get("sub/helper.py") is Zone.PRODUCTION

def test_zone_override_wins_when_scan_runs_from_project_subdirectory(project, monkeypatch):
    monkeypatch.chdir(project.sub)
    run = _python_run()
    _build_zone_map(project.root, run, OVERRIDES)

    assert run.zone_map is not None
    assert run.zone_map.get("src/real.py") is Zone.VENDOR
    assert run.zone_map.get("sub/helper.py") is Zone.PRODUCTION

def test_override_stamps_the_issue_zone_from_foreign_cwd(project, monkeypatch):
    monkeypatch.chdir(project.outside)
    run = _python_run()
    _build_zone_map(project.root, run, OVERRIDES)

    issue = {"file": "src/real.py", "detector": "unused"}
    _stamp_issue_context([issue], run)
    assert issue["zone"] == "vendor"

def test_scan_drops_findings_in_overridden_vendor_file_from_foreign_cwd(
    project, monkeypatch
):
    monkeypatch.chdir(project.outside)
    # End to end: a real generate_issues pass from a foreign CWD must classify
    # the overridden file as vendor and therefore skip its findings.
    def _phase(_path: Path, _lang: object):
        issue = state_mod.make_issue(
            "unused",
            "src/real.py",
            "finding",
            tier=2,
            confidence="high",
            summary="unused",
        )
        return [issue], {"unused": 1}

    config = PythonConfig()
    config.phases = [DetectorPhase("Unused (ruff)", _phase)]

    issues, potentials = generate_issues(
        project.root,
        lang=make_lang_run(config),
        options=PlanScanOptions(
            include_slow=False, zone_overrides=dict(OVERRIDES), profile="full"
        ),
    )

    assert issues == []
    assert potentials == {"unused": 1}

# ---------------------------------------------------------------------------
# app/commands/zone.py — the show path
# ---------------------------------------------------------------------------

def test_zone_show_marks_override_and_uses_project_paths_from_foreign_cwd(
    project, monkeypatch, capsys
):
    state_file = project.root / ".amussis" / "state-python.json"
    state_file.parent.mkdir()
    state_file.write_text("{}", encoding="utf-8")
    monkeypatch.chdir(project.outside)

    run = _python_run()
    monkeypatch.setattr(zone_mod, "resolve_lang", lambda _args: run)
    monkeypatch.setattr(
        zone_mod,
        "command_runtime",
        lambda _args: CommandRuntime(
            config={"zone_overrides": dict(OVERRIDES)},
            state={},
            state_path=None,
        ),
    )
    args = SimpleNamespace(state=str(state_file), path=str(project.root))

    zone_mod._zone_show(args)
    out = capsys.readouterr().out

    assert "src/real.py (override)" in out
    assert "vendor (2 files)" in out
    assert "../" not in out

# ---------------------------------------------------------------------------
# app/commands/zone.py — user-supplied paths keep CWD semantics
# ---------------------------------------------------------------------------

def test_zone_set_keeps_cwd_relative_semantics(project, monkeypatch, capsys):
    # The user stands in ``root/sub`` and names the file next to them. The
    # stored key must be that file's project-relative path (sub/helper.py),
    # not a project-root-anchored spelling (helper.py, a different file).
    monkeypatch.chdir(project.sub)
    saved: list[dict] = []
    monkeypatch.setattr(
        config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
    )
    args = SimpleNamespace(
        zone_path="helper.py",
        zone_value="test",
        attest=ATTEST,
        lang=None,
        path=".",
        runtime=CommandRuntime(
            config={"zone_overrides": {}}, state={}, state_path=None
        ),
    )

    zone_mod._zone_set(args)

    envelope = json.loads(
        (project.root.parent / "operator-config.json").read_text(encoding="utf-8")
    )["zone_overrides"]
    assert envelope["version"] == 2
    project_key = canonical_project_key(project_root=project.root)
    assert envelope["projects"][project_key] == {"sub/helper.py": "test"}
    assert envelope["global"] == {}

    # And the stored key is exactly what discovery yields for that file, so the
    # override applies on the next scan regardless of the scan CWD.
    stored = read_zone_overrides(envelope, project_root=project.root).effective
    run = _python_run()
    _build_zone_map(project.root, run, stored)
    assert run.zone_map is not None
    assert run.zone_map.get("sub/helper.py") is Zone.TEST

def test_zone_clear_uses_the_same_cwd_relative_key(project, monkeypatch, capsys):
    monkeypatch.chdir(project.sub)
    saved: list[dict] = []
    monkeypatch.setattr(
        config_mod, "save_config", lambda cfg, path=None: saved.append(dict(cfg))
    )
    config = {"zone_overrides": {"sub/helper.py": "test"}}
    project_key = canonical_project_key(project_root=project.root)
    operator_path = project.root.parent / "operator-config.json"
    operator_path.write_text(
        json.dumps(
            {
                "zone_overrides": {
                    "version": 2,
                    "projects": {project_key: {"sub/helper.py": "test"}},
                    "global": {},
                }
            }
        ),
        encoding="utf-8",
    )
    args = SimpleNamespace(
        zone_path="helper.py",
        global_scope=False,
        lang=None,
        path=".",
        runtime=CommandRuntime(config=config, state={}, state_path=None),
    )

    zone_mod._zone_clear(args)

    envelope = json.loads(operator_path.read_text(encoding="utf-8"))[
        "zone_overrides"
    ]
    assert envelope["version"] == 2
    assert envelope["projects"].get(project_key, {}) == {}
    assert read_zone_overrides(
        envelope, project_root=project.root
    ).effective == {}
    assert config["zone_overrides"] == {"sub/helper.py": "test"}, (
        "the loaded flat map is a read-only projection, not a write buffer"
    )
