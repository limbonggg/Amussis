"""Tests for boilerplate-duplication zone filtering in shared phases."""

from __future__ import annotations

import concurrent.futures
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.languages._framework.base.shared_phases_prefetch as prefetch_mod
import amussis.languages._framework.base.shared_phases_review as review_mod
import amussis.languages._framework.base.shared_phases_cache as cache_mod
from amussis.base.discovery.file_paths import rel_to_project
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.engine.detectors import jscpd_adapter
from amussis.engine.scan import _build_zone_map
from amussis.languages._framework.base.shared_phases_helpers import (
    _boilerplate_zone_key,
    _filter_boilerplate_entries_by_zone,
)
from amussis.languages._framework.registry.resolution import get_lang
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages.python._zones import PY_ZONE_RULES

_DUP_BODY = "def helper(x):\n    y = x + 1\n    z = y * 2\n    return z\n"


class _ZoneMapStub:
    def __init__(self, mapping: dict[str, Zone]):
        self._mapping = mapping

    def get(self, path: str) -> Zone:
        return self._mapping.get(path, Zone.PRODUCTION)

    def all_files(self) -> list[str]:
        return list(self._mapping.keys())


def test_boilerplate_cache_accepts_entry_without_window_size() -> None:
    """The consumer skips a missing window_size; the loader must not reject it."""
    entries = [
        {
            "id": "dup-no-window",
            "distinct_files": 2,
            "locations": [{"file": "src/a.py", "line": 1}],
            "sample": [],
        }
    ]
    cache = {
        "version": cache_mod._DETECTOR_CACHE_VERSION,
        "fingerprint": "fp",
        "entries": entries,
    }
    assert cache_mod._load_cached_boilerplate_entries(cache, fingerprint="fp") == entries


def test_boilerplate_filter_drops_unknown_artifact_locations() -> None:
    zone_map = _ZoneMapStub({"src/a.py": Zone.PRODUCTION})
    entries = [
        {
            "id": "dup-1",
            "distinct_files": 2,
            "window_size": 10,
            "locations": [
                {"file": "build/lib/src/a.py", "line": 20},
                {"file": "src/a.py", "line": 12},
            ],
            "sample": [],
        }
    ]
    assert _filter_boilerplate_entries_by_zone(entries, zone_map) == []


def test_boilerplate_filter_drops_test_zone_clusters() -> None:
    zone_map = _ZoneMapStub(
        {
            "src/a.py": Zone.PRODUCTION,
            "tests/test_a.py": Zone.TEST,
        }
    )
    entries = [
        {
            "id": "dup-2",
            "distinct_files": 2,
            "window_size": 10,
            "locations": [
                {"file": "src/a.py", "line": 10},
                {"file": "tests/test_a.py", "line": 18},
            ],
            "sample": [],
        }
    ]
    assert _filter_boilerplate_entries_by_zone(entries, zone_map) == []


def test_boilerplate_filter_keeps_two_production_files() -> None:
    zone_map = _ZoneMapStub(
        {
            "src/a.py": Zone.PRODUCTION,
            "src/b.py": Zone.PRODUCTION,
            "tests/test_a.py": Zone.TEST,
        }
    )
    entries = [
        {
            "id": "dup-3",
            "distinct_files": 3,
            "window_size": 10,
            "locations": [
                {"file": "src/a.py", "line": 10},
                {"file": "tests/test_a.py", "line": 18},
                {"file": "src/b.py", "line": 22},
            ],
            "sample": [],
        }
    ]
    filtered = _filter_boilerplate_entries_by_zone(entries, zone_map)
    assert len(filtered) == 1
    assert filtered[0]["distinct_files"] == 2
    assert [loc["file"] for loc in filtered[0]["locations"]] == ["src/a.py", "src/b.py"]


def _write_duplicate_project(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    for name in ("a.py", "b.py"):
        (root / "src" / name).write_text(_DUP_BODY)
    (root / "tests" / "test_a.py").write_text(_DUP_BODY)


@pytest.fixture
def fake_jscpd(monkeypatch):
    """Serve a real jscpd JSON report through the adapter's subprocess seam.

    Only the external process is faked: ``detect_with_jscpd_result`` still resolves a
    command, reads ``jscpd-report.json`` from the output directory, and parses
    it with the real ``_parse_jscpd_report``, so the entry key space is the one
    production produces.
    """

    def _install(pairs: list[tuple[Path, Path]]) -> dict[str, int]:
        report = {
            "duplicates": [
                {
                    "format": "python",
                    "lines": 4,
                    "tokens": 60,
                    "fragment": _DUP_BODY,
                    "firstFile": {"name": str(first), "start": 1, "end": 4},
                    "secondFile": {"name": str(second), "start": 1, "end": 4},
                }
                for first, second in pairs
            ]
        }
        calls = {"count": 0}

        def _run(cmd, *, timeout, env=None):
            del timeout
            calls["count"] += 1
            output = Path(cmd[cmd.index("--output") + 1])
            (output / "jscpd-report.json").write_text(json.dumps(report))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(jscpd_adapter, "_resolve_jscpd_command", lambda *_a, **_k: ["jscpd"])
        monkeypatch.setattr(jscpd_adapter, "_run_jscpd_command", _run)
        return calls

    return _install


def test_boilerplate_clusters_survive_scan_path_subdir(
    set_project_root, fake_jscpd
) -> None:
    """Regression: ``scan --path src`` must not drop every boilerplate cluster."""
    root = set_project_root
    _write_duplicate_project(root)
    scan_root = root / "src"
    fake_jscpd([(scan_root / "a.py", scan_root / "b.py")])

    lang = make_lang_run(get_lang("python"))
    _build_zone_map(scan_root, lang, None)

    issues, potentials = review_mod.phase_boilerplate_duplication(scan_root, lang)

    assert potentials == {"boilerplate_duplication": 2}
    assert [issue["file"] for issue in issues] == ["src/a.py"]
    issue = issues[0]
    assert (root / issue["file"]).is_file()
    assert [loc["file"] for loc in issue["detail"]["locations"]] == ["a.py", "b.py"]
    assert "src/src/" not in issue["summary"]
    assert "src/a.py:1" in issue["summary"]


def test_boilerplate_filter_unchanged_when_scan_root_is_project_root(
    set_project_root, fake_jscpd
) -> None:
    """Without ``--path`` both key spaces already agree: filtering is unchanged."""
    root = set_project_root
    _write_duplicate_project(root)
    fake_jscpd(
        [
            (root / "src" / "a.py", root / "src" / "b.py"),
            (root / "src" / "a.py", root / "tests" / "test_a.py"),
        ]
    )

    lang = make_lang_run(get_lang("python"))
    _build_zone_map(root, lang, None)

    issues, potentials = review_mod.phase_boilerplate_duplication(root, lang)

    assert potentials == {"boilerplate_duplication": 2}
    assert [issue["file"] for issue in issues] == ["src/a.py"]
    issue = issues[0]
    assert [loc["file"] for loc in issue["detail"]["locations"]] == [
        "src/a.py",
        "src/b.py",
    ]
    assert "src/a.py:1" in issue["summary"]


def test_filter_applies_zone_policy_to_normalized_scan_relative_paths(
    set_project_root,
) -> None:
    """The zone lookup must use the normalized key, not the scan-relative one.

    A ``src/tests/...`` location is only classifiable once composed with the
    scan root; passing the raw path to ``should_skip_issue`` would leave it
    unclassified (production) and keep a test file in the cluster.
    """
    root = set_project_root
    zone_map = FileZoneMap(
        ["src/a.py", "src/b.py", "src/tests/t.py"],
        PY_ZONE_RULES,
        rel_fn=rel_to_project,
    )
    entries = [
        {
            "id": "dup-scan-relative",
            "distinct_files": 3,
            "window_size": 10,
            "locations": [
                {"file": "a.py", "line": 10},
                {"file": "b.py", "line": 20},
                {"file": "tests/t.py", "line": 30},
            ],
            "sample": [],
        }
    ]

    filtered = _filter_boilerplate_entries_by_zone(
        entries, zone_map, scan_root=root / "src"
    )

    assert len(filtered) == 1
    assert filtered[0]["distinct_files"] == 2
    assert [loc["file"] for loc in filtered[0]["locations"]] == ["a.py", "b.py"]


def test_filter_without_scan_root_matches_keys_literally() -> None:
    """Omitting ``scan_root`` compares raw keys — the helper's documented default.

    Callers that own no scan root keep the literal comparison, so keys already
    in the zone map's space (and absolute keys, normalized by ``_zone_map_keys``)
    still match.
    """
    assert _boilerplate_zone_key("src/a.py", None) == "src/a.py"
    assert _boilerplate_zone_key("", Path("/scan")) == ""

    zone_map = _ZoneMapStub({"src/a.py": Zone.PRODUCTION, "src/b.py": Zone.PRODUCTION})
    entries = [
        {
            "id": "dup-raw",
            "distinct_files": 2,
            "window_size": 10,
            "locations": [
                {"file": "src/a.py", "line": 1},
                {"file": "src/b.py", "line": 2},
            ],
            "sample": [],
        }
    ]

    filtered = _filter_boilerplate_entries_by_zone(entries, zone_map)

    assert len(filtered) == 1
    assert filtered[0]["distinct_files"] == 2


def test_boilerplate_fingerprint_tracks_content_under_scan_path(
    set_project_root,
) -> None:
    """Regression: the cache key must read the files it claims to hash.

    Detector file lists are project-relative discovery keys, so anchoring them
    at ``--path src`` looked for ``src/src/a.py``, never opened, and hashed the
    same error marker for every edit: ``review_cache`` then replayed stale
    boilerplate entries forever.
    """
    root = set_project_root
    _write_duplicate_project(root)
    scan_root = root / "src"
    lang = make_lang_run(get_lang("python"))
    _build_zone_map(scan_root, lang, None)

    files = cache_mod._resolve_detector_files(scan_root, lang)
    assert files == ["src/a.py", "src/b.py"]
    assert all(
        cache_mod._resolve_detector_file_path(scan_root, name).is_file()
        for name in files
    )

    before = cache_mod._file_fingerprint(
        scan_root=scan_root, files=files, salt="boilerplate:python"
    )
    (root / "src" / "a.py").write_text(_DUP_BODY + "# edited\n")
    after = cache_mod._file_fingerprint(
        scan_root=scan_root, files=files, salt="boilerplate:python"
    )

    assert before != after


@pytest.fixture
def operator_config_outside_project(tmp_path_factory, monkeypatch):
    """Operator config outside the project root used by ``set_project_root``."""
    path = tmp_path_factory.mktemp("operator") / "config.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(path))
    return path


class _ImmediateExecutor:
    def submit(self, fn, *args, **kwargs):
        future: concurrent.futures.Future = concurrent.futures.Future()
        future.set_result(fn(*args, **kwargs))
        return future


def test_boilerplate_cache_is_invalidated_by_allow_jscpd_npx_change(
    set_project_root, fake_jscpd, operator_config_outside_project
) -> None:
    """Changing the operator npx consent must re-run jscpd, not replay cache."""
    root = set_project_root
    _write_duplicate_project(root)
    scan_root = root / "src"
    calls = fake_jscpd([(scan_root / "a.py", scan_root / "b.py")])

    lang = make_lang_run(get_lang("python"))
    _build_zone_map(scan_root, lang, None)

    review_mod.phase_boilerplate_duplication(scan_root, lang)
    assert calls["count"] == 1

    review_mod.phase_boilerplate_duplication(scan_root, lang)
    assert calls["count"] == 1, "unchanged config must replay the cache"

    operator_config_outside_project.write_text(
        '{"allow_jscpd_npx": true}', encoding="utf-8"
    )
    review_mod.phase_boilerplate_duplication(scan_root, lang)
    assert calls["count"] == 2, "changed allow_jscpd_npx must invalidate the cache"

    review_mod.phase_boilerplate_duplication(scan_root, lang)
    assert calls["count"] == 2, "new config must replay while unchanged"


def test_prefetch_boilerplate_fingerprint_tracks_allow_jscpd_npx(
    set_project_root, fake_jscpd, operator_config_outside_project, monkeypatch
) -> None:
    """Prewarm must use the same config-sensitive fingerprint as the phase."""
    root = set_project_root
    _write_duplicate_project(root)
    scan_root = root / "src"
    calls = fake_jscpd([(scan_root / "a.py", scan_root / "b.py")])

    lang = make_lang_run(get_lang("python"))
    _build_zone_map(scan_root, lang, None)
    monkeypatch.setattr(prefetch_mod, "_PREFETCH_EXECUTOR", _ImmediateExecutor())
    phases = [
        SimpleNamespace(
            label="Boilerplate duplication",
            run=review_mod.phase_boilerplate_duplication,
        )
    ]

    def _scan() -> None:
        prefetch_mod.prewarm_review_phase_detectors(scan_root, lang, phases)
        review_mod.phase_boilerplate_duplication(scan_root, lang)
        prefetch_mod.clear_review_phase_prefetch(lang)

    _scan()
    assert calls["count"] == 1

    _scan()
    assert calls["count"] == 1, "unchanged config must replay the cache"

    operator_config_outside_project.write_text(
        '{"allow_jscpd_npx": true}', encoding="utf-8"
    )
    _scan()
    assert calls["count"] == 2, "prefetch must rerun on config change"

    _scan()
    assert calls["count"] == 2, "new config must replay while unchanged"


def test_boilerplate_cache_is_invalidated_by_an_edit_under_scan_path(
    set_project_root, fake_jscpd
) -> None:
    """End to end: an edited file must re-run jscpd, not replay the cache."""
    root = set_project_root
    _write_duplicate_project(root)
    scan_root = root / "src"
    calls = fake_jscpd([(scan_root / "a.py", scan_root / "b.py")])

    lang = make_lang_run(get_lang("python"))
    _build_zone_map(scan_root, lang, None)

    review_mod.phase_boilerplate_duplication(scan_root, lang)
    assert calls["count"] == 1

    review_mod.phase_boilerplate_duplication(scan_root, lang)
    assert calls["count"] == 1

    (root / "src" / "b.py").write_text(_DUP_BODY + "# edited\n")
    issues, potentials = review_mod.phase_boilerplate_duplication(scan_root, lang)

    assert calls["count"] == 2
    assert potentials == {"boilerplate_duplication": 2}
    assert [issue["file"] for issue in issues] == ["src/a.py"]
