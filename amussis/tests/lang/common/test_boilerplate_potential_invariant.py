"""Invariant tests for boilerplate potential semantics."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from amussis.engine._scoring.detection import detector_pass_rate
from amussis.engine.detectors import jscpd_adapter
from amussis.engine.scan import _build_zone_map
from amussis.languages._framework.base import shared_phases_review as review_mod
from amussis.languages._framework.registry.resolution import get_lang
from amussis.languages._framework.runtime_support.runtime import make_lang_run

_DUP_BODY = "def helper(x):\n    y = x + 1\n    z = y * 2\n    return z\n"


def _write_project(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (root / "src" / name).write_text(_DUP_BODY + f"# {name}\n", encoding="utf-8")
    (root / "tests" / "test_a.py").write_text(_DUP_BODY, encoding="utf-8")


def _install_jscpd(
    monkeypatch, pairs: list[tuple[Path, Path]]
) -> dict[str, int]:
    report = {
        "duplicates": [
            {
                "format": "python",
                "lines": 4,
                "tokens": 60,
                "fragment": _DUP_BODY.replace("helper", f"helper_{index}"),
                "firstFile": {"name": str(first), "start": 1, "end": 4},
                "secondFile": {"name": str(second), "start": 1, "end": 4},
            }
            for index, (first, second) in enumerate(pairs)
        ]
    }
    calls = {"count": 0}

    def _run(cmd, *, timeout, env=None):
        del timeout
        calls["count"] += 1
        output = Path(cmd[cmd.index("--output") + 1])
        (output / "jscpd-report.json").write_text(json.dumps(report))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(
        jscpd_adapter, "_resolve_jscpd_command", lambda *_a, **_k: ["jscpd"]
    )
    monkeypatch.setattr(jscpd_adapter, "_run_jscpd_command", _run)
    return calls


def _run_phase(root: Path) -> tuple[list[dict], dict[str, int]]:
    lang = make_lang_run(get_lang("python"))
    _build_zone_map(root, lang, None)
    return review_mod.phase_boilerplate_duplication(root, lang)


def test_clean_measured_run_votes_with_positive_scoped_denominator(
    set_project_root, monkeypatch
) -> None:
    root = set_project_root
    _write_project(root)
    _install_jscpd(monkeypatch, [])

    issues, potentials = _run_phase(root)

    assert issues == []
    assert potentials == {"boilerplate_duplication": 3}
    assert potentials["boilerplate_duplication"] > 0


def test_clean_run_without_zone_map_still_has_positive_denominator(
    set_project_root, monkeypatch
) -> None:
    root = set_project_root
    _write_project(root)
    _install_jscpd(monkeypatch, [])
    lang = make_lang_run(get_lang("python"))
    lang.zone_map = None

    issues, potentials = review_mod.phase_boilerplate_duplication(root, lang)

    assert issues == []
    assert potentials["boilerplate_duplication"] == 4


def test_more_findings_do_not_improve_pass_rate(
    set_project_root, monkeypatch
) -> None:
    root = set_project_root
    _write_project(root)
    a, b, c = (root / "src" / name for name in ("a.py", "b.py", "c.py"))

    _install_jscpd(monkeypatch, [])
    clean_issues, clean_potentials = _run_phase(root)
    clean_potential = clean_potentials["boilerplate_duplication"]

    _install_jscpd(monkeypatch, [(a, b)])
    one_issues, one_potentials = _run_phase(root)
    one_potential = one_potentials["boilerplate_duplication"]

    _install_jscpd(monkeypatch, [(a, b), (a, c)])
    two_issues, two_potentials = _run_phase(root)
    two_potential = two_potentials["boilerplate_duplication"]

    assert clean_issues == []
    assert len(one_issues) == 1
    assert len(two_issues) == 2
    assert clean_potential == one_potential == two_potential == 3

    clean_rate = detector_pass_rate("boilerplate_duplication", {}, clean_potential)[0]
    one_rate = detector_pass_rate(
        "boilerplate_duplication",
        {issue["id"]: issue for issue in one_issues},
        one_potential,
    )[0]
    two_rate = detector_pass_rate(
        "boilerplate_duplication",
        {issue["id"]: issue for issue in two_issues},
        two_potential,
    )[0]

    assert clean_rate == 1.0
    assert one_rate < clean_rate
    assert two_rate <= one_rate
