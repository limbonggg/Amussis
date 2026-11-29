"""The review zone map must anchor discovery keys at the project root.

``setup_lang_concrete`` feeds ``file_finder`` output — project-root-relative
discovery keys, the same space ``zone set`` stores overrides in — into
``FileZoneMap``. It passed ``rel``, which re-anchors a relative key at the
process CWD, so a review started anywhere but the project root turned
``src/real.py`` into ``../elsewhere/src/real.py`` and every configured
``zone_overrides`` entry stopped matching. The file then fell back to its
rule-derived zone. The zone map now uses ``rel_to_project``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.review.runtime.setup import setup_lang_concrete
from amussis.engine.contracts.zones import Zone
from amussis.languages.python import PythonConfig

OVERRIDES = {"src/real.py": "vendor"}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Project root with a src tree, plus a CWD outside the root."""
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "sub").mkdir()
    (root / "src" / "real.py").write_text("x = 1\n", encoding="utf-8")
    (root / "sub" / "helper.py").write_text("y = 2\n", encoding="utf-8")

    outside = tmp_path / "elsewhere"
    outside.mkdir()

    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return SimpleNamespace(root=root, outside=outside, sub=root / "sub")


def test_review_zone_override_applies_from_foreign_cwd(project, monkeypatch):
    monkeypatch.chdir(project.outside)

    run, files = setup_lang_concrete(
        PythonConfig(), project.root, {"zone_overrides": dict(OVERRIDES)}
    )

    # Discovery hands back project-root-relative keys even though the process
    # CWD is elsewhere; those are the keys the override map is written in.
    assert "src/real.py" in files
    assert run.zone_map is not None
    assert run.zone_map.get("src/real.py") is Zone.VENDOR
    # Files the override does not name keep their rule-derived zone.
    assert run.zone_map.get("sub/helper.py") is Zone.PRODUCTION


def test_review_zone_override_applies_from_project_subdirectory(project, monkeypatch):
    monkeypatch.chdir(project.sub)

    run, _files = setup_lang_concrete(
        PythonConfig(), project.root, {"zone_overrides": dict(OVERRIDES)}
    )

    assert run.zone_map is not None
    assert run.zone_map.get("src/real.py") is Zone.VENDOR
    assert run.zone_map.get("sub/helper.py") is Zone.PRODUCTION
