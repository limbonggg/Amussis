"""Wave-74 seam: a stored zone envelope must arrive flat at scan and review.

The operator config stores ``zone_overrides`` as a version-2 envelope::

    {"version": 2,
     "projects": {<canonical project root>: {<rel path>: <zone>}},
     "global": {<rel path>: <zone>}}

``operator_scope_overrides()`` is the single storage-to-effective-config seam.
It owns the projection every downstream consumer relies on: pick the current
project's bucket, let it shadow the global entry for the same relative path,
ignore every other project's bucket, and drop malformed entries. ``load_config``
overlays that flat ``{rel_path: zone}`` map, and scan/review build a
``FileZoneMap`` from it; neither consumer re-parses the envelope.

These regressions go through that seam only -- no envelope parser is
re-implemented here, and the module deliberately imports neither
``zone_scope`` nor its parser, so it also collects at baseline and fails on
the seam's behaviour rather than on an ``ImportError``:

* the current bucket wins over the global entry (``vendor`` over ``config``)
  and another project's entry for the same path never applies (``test``);
* scan and review zone maps, built from the loaded config, see the flat view
  from a foreign CWD and from a project subdirectory;
* ``--state <other>/.amussis/state-*.json`` re-anchors the same document to
  the other project's bucket;
* a nested dict value is malformed data, not a zone. At baseline the stored
  map was forwarded verbatim, so the dict reached ``Zone(...)`` inside
  ``FileZoneMap`` -- outside the seam's ``dict[str, str]`` contract. The
  flat-shape assertion fails at baseline on every interpreter; the enum
  lookup's own error type is an implementation detail (its ``ValueError`` is
  caught today, but nothing at the seam guarantees a non-string value cannot
  abort a consumer).

Baseline ``aa75f447aa``: ``operator_scope_overrides`` returned the raw stored
value, so ``load_config`` handed the whole envelope (or a nested value) to
consumers that expect ``dict[str, str]``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.review.runtime.setup import setup_lang_concrete
from amussis.base.config import load_config
from amussis.base.config.operator import (
    operator_config_path,
    operator_scope_overrides,
)
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.contracts.zones import Zone
from amussis.engine.planning.scan import _build_zone_map
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages.python import PythonConfig

#: One relative path carries a different zone in every scope, so a seam that
#: picks the wrong scope is visible by value rather than only by absence:
#: global ``config``, project A ``vendor``, project B ``test``.
SHARED = "src/shared.py"
A_ONLY = "src/a_only.py"
GLOBAL_ONLY = "src/global_only.py"
B_ONLY = "src/b_only.py"
NESTED = "src/nested.py"

EXPECTED_A = {SHARED: "vendor", A_ONLY: "generated", GLOBAL_ONLY: "test"}
EXPECTED_B = {SHARED: "test", B_ONLY: "script", GLOBAL_ONLY: "test"}


@pytest.fixture
def projects(tmp_path: Path) -> SimpleNamespace:
    """Two unrelated checkouts, a CWD outside both, and a subdirectory."""
    root_a = tmp_path / "project-a"
    root_b = tmp_path / "project-b"
    for root, names in (
        (root_a, ("shared.py", "a_only.py", "global_only.py", "nested.py")),
        (root_b, ("shared.py", "b_only.py", "global_only.py")),
    ):
        (root / "src").mkdir(parents=True)
        for name in names:
            (root / "src" / name).write_text("x = 1\n", encoding="utf-8")
    (root_a / "sub").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    return SimpleNamespace(a=root_a, b=root_b, outside=outside, sub=root_a / "sub")


@pytest.fixture
def operator_config(isolated_operator_config: None) -> Path:
    """The throwaway operator config the suite isolated for this test.

    ``isolated_operator_config`` is the autouse conftest fixture that points
    ``AMUSSIS_OPERATOR_CONFIG`` into ``tmp_path``. Depending on it pins the
    order, so the override is in place before this module seeds a document;
    nothing here can reach the real user-level config.
    """
    return operator_config_path()


def _canonical(root: Path) -> str:
    """The frozen identity formula, spelled here as an independent oracle.

    Calling ``canonical_project_key`` would let the fixture agree with any
    implementation bug. The mission fixes the identity as the resolved path
    with platform case normalization, so the fixture computes exactly that.
    """
    return os.path.normcase(str(Path(root).resolve()))


def _seed_operator_overrides(path: Path, value: object) -> None:
    """Write one operator document to the suite's throwaway config."""
    path.write_text(
        json.dumps({"zone_overrides": value}, indent=2) + "\n",
        encoding="utf-8",
    )


def _v2_envelope(a: Path, b: Path) -> dict[str, object]:
    """A version-2 document whose three scopes disagree on ``SHARED``."""
    return {
        "version": 2,
        "projects": {
            _canonical(a): {SHARED: "vendor", A_ONLY: "generated"},
            _canonical(b): {SHARED: "test", B_ONLY: "script"},
        },
        "global": {SHARED: "config", GLOBAL_ONLY: "test"},
    }


@contextmanager
def _active_project(root: Path) -> Iterator[None]:
    """Make *root* the project root for the block, as the CLI's runtime does."""
    with runtime_scope(RuntimeContext(project_root=root)):
        yield


def _flat_zone_map(mapping: object) -> dict[str, str]:
    """Assert the seam's ``dict[str, str]`` contract and return the map."""
    assert isinstance(mapping, dict), (
        "the storage-to-config seam must return a flat {rel_path: zone} map, "
        f"got {type(mapping).__name__}: {mapping!r}"
    )
    nested = {
        key: value
        for key, value in mapping.items()
        if not isinstance(key, str) or not isinstance(value, str)
    }
    assert not nested, (
        "the storage-to-config seam must flatten the version-2 envelope and "
        "drop malformed entries; these would reach FileZoneMap as Zone(...) "
        f"arguments: {nested!r}"
    )
    return mapping


def test_seam_returns_flat_current_project_view(
    projects: SimpleNamespace,
    operator_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given two project buckets and a global entry, when the active root is A,
    then the seam and ``load_config`` expose only A's effective flat map.

    The CWD is outside both checkouts: the bucket must follow the active
    project root, never the process CWD. Switching the root to B from the same
    stored document must select B's bucket instead.
    """
    _seed_operator_overrides(operator_config, _v2_envelope(projects.a, projects.b))
    monkeypatch.chdir(projects.outside)

    with _active_project(projects.a):
        overrides_a = _flat_zone_map(
            operator_scope_overrides()["zone_overrides"]
        )
        loaded_a = _flat_zone_map(load_config()["zone_overrides"])

    assert overrides_a == EXPECTED_A
    assert loaded_a == EXPECTED_A

    with _active_project(projects.b):
        overrides_b = _flat_zone_map(
            operator_scope_overrides()["zone_overrides"]
        )
        loaded_b = _flat_zone_map(load_config()["zone_overrides"])

    assert overrides_b == EXPECTED_B
    assert loaded_b == EXPECTED_B


def test_scan_zone_map_consumes_flat_view_from_load_config(
    projects: SimpleNamespace,
    operator_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given project A's loaded config, when the scan builds its zone map from a
    foreign CWD, then A's bucket applies, the global entry it does not shadow
    still applies, and B's bucket never does.
    """
    _seed_operator_overrides(operator_config, _v2_envelope(projects.a, projects.b))
    monkeypatch.chdir(projects.outside)

    with _active_project(projects.a):
        config = load_config()
        zone_overrides = _flat_zone_map(config["zone_overrides"])
        assert zone_overrides == EXPECTED_A
        run = make_lang_run(PythonConfig())
        _build_zone_map(projects.a, run, zone_overrides)

    assert run.zone_map is not None
    # A's entry shadows the global ``config``; B's entry would be ``test``.
    assert run.zone_map.get(SHARED) is Zone.VENDOR
    assert run.zone_map.get(A_ONLY) is Zone.GENERATED
    # The global entry survives where the current project is silent.
    assert run.zone_map.get(GLOBAL_ONLY) is Zone.TEST


def test_review_setup_consumes_flat_view_from_load_config(
    projects: SimpleNamespace,
    operator_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given project A's loaded config, when review setup runs from a project
    subdirectory, then its zone map applies the same effective overrides.
    """
    _seed_operator_overrides(operator_config, _v2_envelope(projects.a, projects.b))
    monkeypatch.chdir(projects.sub)

    with _active_project(projects.a):
        config = load_config()
        assert _flat_zone_map(config["zone_overrides"]) == EXPECTED_A
        run, _files = setup_lang_concrete(PythonConfig(), projects.a, config)

    assert run.zone_map is not None
    assert run.zone_map.get(SHARED) is Zone.VENDOR
    assert run.zone_map.get(A_ONLY) is Zone.GENERATED
    assert run.zone_map.get(GLOBAL_ONLY) is Zone.TEST


def test_state_path_reanchors_seam_to_the_other_projects_bucket(
    projects: SimpleNamespace,
    operator_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given a ``--state`` path inside project B, when the CLI infers the root
    from it, then the seam (and review setup) read B's bucket, not A's.

    The process CWD is project A: only the explicit state path moves the root,
    which is the re-anchoring ``cli.main`` performs before loading config.
    """
    _seed_operator_overrides(operator_config, _v2_envelope(projects.a, projects.b))
    state_file = projects.b / ".amussis" / "state-python.json"
    state_file.parent.mkdir()
    state_file.write_text("{}", encoding="utf-8")
    monkeypatch.chdir(projects.a)

    from amussis.cli import _project_root_from_state_path

    inferred = _project_root_from_state_path(str(state_file))
    assert inferred == projects.b.resolve()

    with _active_project(projects.a):
        # Without the re-anchoring, the same document reads as A's bucket.
        assert (
            _flat_zone_map(operator_scope_overrides()["zone_overrides"])
            == EXPECTED_A
        )

    with _active_project(inferred):
        overrides = _flat_zone_map(
            operator_scope_overrides()["zone_overrides"]
        )
        config = load_config()
        loaded = _flat_zone_map(config["zone_overrides"])
        run, _files = setup_lang_concrete(PythonConfig(), projects.b, config)

    assert overrides == EXPECTED_B
    assert loaded == EXPECTED_B
    assert run.zone_map is not None
    # ``vendor`` would mean A leaked; ``config`` would mean the global entry
    # beat B's project bucket.
    assert run.zone_map.get(SHARED) is Zone.TEST
    assert run.zone_map.get(B_ONLY) is Zone.SCRIPT
    assert run.zone_map.get(GLOBAL_ONLY) is Zone.TEST


def test_nested_override_value_is_filtered_before_file_zone_map(
    projects: SimpleNamespace,
    operator_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given a stored map whose value is a nested dict, when scan and review
    consume the loaded config, then the malformed entry is dropped rather than
    handed to ``FileZoneMap`` as a zone.

    At baseline the raw map was returned, so ``classify_file`` passed
    ``{"zone": "test"}`` to ``Zone(...)`` for ``src/nested.py`` -- outside the
    ``dict[str, str]`` contract ``FileZoneMap`` documents. The flat-shape
    assertion fails at baseline on every interpreter (the enum's ``ValueError``
    happens to be caught today, but that is an interpreter detail); the final
    assertions pin the post-fix outcome (valid sibling still applies,
    malformed value does not).
    """
    _seed_operator_overrides(
        operator_config, {SHARED: "vendor", NESTED: {"zone": "test"}}
    )
    monkeypatch.chdir(projects.outside)

    with _active_project(projects.a):
        overrides = _flat_zone_map(
            operator_scope_overrides()["zone_overrides"]
        )
        assert overrides == {SHARED: "vendor"}
        config = load_config()
        assert _flat_zone_map(config["zone_overrides"]) == {SHARED: "vendor"}
        run = make_lang_run(PythonConfig())
        _build_zone_map(projects.a, run, config["zone_overrides"])
        review_run, _files = setup_lang_concrete(
            PythonConfig(), projects.a, config
        )

    for zone_map in (run.zone_map, review_run.zone_map):
        assert zone_map is not None
        assert zone_map.get(SHARED) is Zone.VENDOR
        # No Python path rule names this file: only the malformed override
        # could move it off the production default.
        assert zone_map.get(NESTED) is Zone.PRODUCTION


def test_v2_project_bucket_nested_value_is_filtered_before_consumers(
    projects: SimpleNamespace,
    operator_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given a v2 current-project bucket containing a nested dict value, when
    scan and review load the config, then only the bucket's string values
    apply -- the malformed entry never becomes a ``Zone(...)`` argument.

    This is the loaded-v2 form of the hazard: a seam that copies the bucket
    without filtering hands a dict to ``Zone(...)`` inside ``FileZoneMap``
    instead of a zone name. Baseline failed the flat-shape assertion here for
    the same reason as the legacy case above.
    """
    envelope = {
        "version": 2,
        "projects": {
            _canonical(projects.a): {
                SHARED: "vendor",
                NESTED: {"zone": "test"},
            }
        },
        "global": {GLOBAL_ONLY: "test"},
    }
    _seed_operator_overrides(operator_config, envelope)
    monkeypatch.chdir(projects.outside)

    expected = {SHARED: "vendor", GLOBAL_ONLY: "test"}
    with _active_project(projects.a):
        overrides = _flat_zone_map(
            operator_scope_overrides()["zone_overrides"]
        )
        assert overrides == expected
        config = load_config()
        assert _flat_zone_map(config["zone_overrides"]) == expected
        run = make_lang_run(PythonConfig())
        _build_zone_map(projects.a, run, config["zone_overrides"])
        review_run, _files = setup_lang_concrete(
            PythonConfig(), projects.a, config
        )

    for zone_map in (run.zone_map, review_run.zone_map):
        assert zone_map is not None
        assert zone_map.get(SHARED) is Zone.VENDOR
        assert zone_map.get(GLOBAL_ONLY) is Zone.TEST
        assert zone_map.get(NESTED) is Zone.PRODUCTION


def test_malformed_storage_root_never_reaches_consumers(
    projects: SimpleNamespace,
    operator_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given a list where the stored map belongs, when scan and review load the
    config, then the seam yields an empty flat map.

    At baseline ``operator_scope_overrides`` returned the list verbatim: scan
    filtered it by ``isinstance(dict)``, but review passed it to
    ``FileZoneMap`` where ``overrides.get(...)`` raised ``AttributeError`` and
    aborted review setup. The seam must filter the shape so neither consumer
    has to.
    """
    _seed_operator_overrides(operator_config, [SHARED])
    monkeypatch.chdir(projects.outside)

    with _active_project(projects.a):
        overrides = _flat_zone_map(
            operator_scope_overrides()["zone_overrides"]
        )
        assert overrides == {}
        config = load_config()
        assert _flat_zone_map(config["zone_overrides"]) == {}
        run = make_lang_run(PythonConfig())
        _build_zone_map(projects.a, run, config["zone_overrides"])
        review_run, _files = setup_lang_concrete(
            PythonConfig(), projects.a, config
        )

    for zone_map in (run.zone_map, review_run.zone_map):
        assert zone_map is not None
        assert zone_map.get(SHARED) is Zone.PRODUCTION
