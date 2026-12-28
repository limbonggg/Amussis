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
from amussis.tests._zone_project_support import (
    ZONE_OVERRIDES,
    assert_zone_overrides,
    build_zone_project,
)

OVERRIDES = dict(ZONE_OVERRIDES)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Project root with a src tree, plus a CWD outside the root."""
    return build_zone_project(tmp_path, monkeypatch)


def test_review_zone_override_applies_from_foreign_cwd(project, monkeypatch):
    monkeypatch.chdir(project.outside)

    run, files = setup_lang_concrete(
        PythonConfig(), project.root, {"zone_overrides": dict(OVERRIDES)}
    )

    assert "src/real.py" in files
    assert_zone_overrides(run.zone_map)


def test_review_zone_override_applies_from_project_subdirectory(project, monkeypatch):
    monkeypatch.chdir(project.sub)

    run, _files = setup_lang_concrete(
        PythonConfig(), project.root, {"zone_overrides": dict(OVERRIDES)}
    )

    assert_zone_overrides(run.zone_map)
    assert run.zone_map is not None
    assert run.zone_map.get("src/real.py") is Zone.VENDOR
