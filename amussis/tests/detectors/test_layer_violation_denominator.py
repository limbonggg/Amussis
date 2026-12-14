"""The layer-violation denominator is the zone-adjusted file count.

Every sibling Python phase returns ``adjust_potential(lang.zone_map, total)``
so that a finding's cost is a share of the files the score actually covers.
``phase_layer_violation`` returned the raw file count, so a repo with tests and
vendored code gave each architecture violation a cheaper share of its pool than
the same violation costs in any other detector.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from amussis.engine.contracts.zones import COMMON_ZONE_RULES, FileZoneMap
from amussis.languages.python.phases_quality import phase_layer_violation

_WHICH = "amussis.languages.python.detectors.import_linter_adapter.shutil.which"
_RUN_BOUNDED = "amussis.languages.python.detectors.import_linter_adapter.run_bounded"

_BROKEN_LAYERS = "Broken contract 'Layers':\n    foo.engine imports foo.ui\n"

def _write_config(tmp_path) -> None:
    (tmp_path / ".importlinter").write_text("[importlinter]\nroot_package=foo\n")

def _lang(files: tuple[str, ...], zone_map: FileZoneMap) -> SimpleNamespace:
    return SimpleNamespace(
        name="python",
        detector_coverage={},
        coverage_warnings=[],
        file_finder=lambda _path: list(files),
        zone_map=zone_map,
    )

def _completed(returncode: int, stdout: str = "", stderr: str = "") -> MagicMock:
    result = MagicMock()
    result.returncode = returncode
    result.stdout = stdout
    result.stderr = stderr
    return result

def test_non_production_files_do_not_inflate_the_pool(tmp_path):
    """A test/vendor file cannot buy a violation a cheaper share.

    Before: the raw count (3) was returned while every sibling phase returned
    ``adjust_potential`` (1 here), so one violation cost a third of the pool
    instead of all of it.
    """
    _write_config(tmp_path)
    files = ("src/app.py", "tests/test_app.py", "vendor/lib.py")
    lang = _lang(files, FileZoneMap(list(files), COMMON_ZONE_RULES))

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, return_value=_completed(1, _BROKEN_LAYERS)
    ):
        issues, signals = phase_layer_violation(tmp_path, lang)

    assert len(issues) == 1
    assert signals == {"layer_violation": 1}

def test_all_production_repo_keeps_the_raw_count(tmp_path):
    """With nothing excluded the adjustment is a no-op."""
    _write_config(tmp_path)
    files = ("src/app.py", "src/util.py")
    lang = _lang(files, FileZoneMap(list(files), COMMON_ZONE_RULES))

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, return_value=_completed(0, "All contracts kept.\n")
    ):
        _, signals = phase_layer_violation(tmp_path, lang)

    assert signals == {"layer_violation": 2}

def test_missing_zone_map_still_reports_the_file_count(tmp_path):
    """``adjust_potential`` documents ``None`` as a no-op; keep that contract."""
    _write_config(tmp_path)
    files = ("src/app.py", "tests/test_app.py")
    lang = SimpleNamespace(
        name="python",
        detector_coverage={},
        coverage_warnings=[],
        file_finder=lambda _path: list(files),
        zone_map=None,
    )

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, return_value=_completed(0, "All contracts kept.\n")
    ):
        _, signals = phase_layer_violation(tmp_path, lang)

    assert signals == {"layer_violation": 2}
