"""Prepare-side evidence manifest tests.

Every per-dimension batch must name the files its collector emitted (ordered,
deduped, capped, scope-filtered) and the sweep batch must declare its scope
without listing files. These tests drive the assembly boundary, not just the
individual helpers, because a key that never reaches the packet is not
evidence a reviewer can use.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.intelligence.review.prepare_batches_builders as builders
from amussis.intelligence.review._prepare.helpers import append_full_sweep_batch
from amussis.intelligence.review._context.models import HolisticContext
from amussis.intelligence.review.prepare_holistic_batches import (
    HolisticBatchAssemblyDependencies,
    assemble_holistic_batches,
)
from amussis.intelligence.review.prepare_holistic_orchestration import (
    _resolve_review_files,
)
from amussis.intelligence.review.prepare_holistic_scope import (
    file_in_allowed_scope,
    filter_batches_to_file_scope,
    filter_evidence_to_scope,
)


def _context() -> dict:
    """A context carrying at least one signal for every collector family."""
    return {
        "architecture": {
            "god_modules": [{"file": "core/engine.py", "importers": 12}],
        },
        "coupling": {
            "module_level_io": [{"file": "core/io.py"}],
            "boundary_violations": [{"file": "ui/direct_db.py"}],
        },
        "dependencies": {
            "deferred_import_density": [{"file": "api/lazy.py"}],
            "cycle_summaries": ["cycle detected in core/cycles.py"],
        },
        "conventions": {
            "sibling_behavior": {
                "commands/": {"outliers": [{"file": "commands/odd.py"}]},
            },
            "duplicate_clusters": [{"files": ["core/dup_a.py", "core/dup_b.py"]}],
            "naming_drift": [{"directory": "src/legacy/"}],
        },
        "errors": {
            "strategy_by_directory": {"src/": {"try": 3, "raise": 2, "return": 1}},
            "exception_hotspots": [{"file": "src/errors.py"}],
        },
        "abstractions": {
            "util_files": [{"file": "core/utils.py"}],
            "pass_through_wrappers": [{"file": "core/wrappers.py"}],
            "indirection_hotspots": [{"file": "core/chains.py"}],
            "wide_param_bags": [{"file": "core/options.py"}],
            "one_impl_interfaces": [
                {
                    "declared_in": ["core/contracts.py"],
                    "implemented_in": ["core/widget.py"],
                }
            ],
            "delegation_heavy_classes": [{"file": "core/delegates.py"}],
            "facade_modules": [{"file": "core/facade.py"}],
            "typed_dict_violations": [{"file": "core/types_guard.py"}],
            "complexity_hotspots": [{"file": "core/complex.py"}],
        },
        "testing": {"critical_untested": [{"file": "core/scoring.py"}]},
        "api_surface": {"sync_async_mix": ["api/mixed.py"]},
        "structure": {
            "flat_dir_issues": [{"directory": "src/"}],
            "root_files": [{"file": "setup.py", "role": "peripheral"}],
            "directory_profiles": {
                "src/": {"file_count": 4, "files": ["a.py", "b.py", "c.py"]},
                "core/": {"file_count": 3, "files": ["engine.py", "io.py"]},
            },
            "coupling_matrix": {"src/ → core/": 3, "core/ → src/": 2},
        },
        "authorization": {
            "route_auth_coverage": {
                "routes/admin.py": {"with_auth": 0, "without_auth": 2},
                "routes/users.py": {"with_auth": 1, "without_auth": 0},
            },
            "service_role_usage": ["lib/supabase.ts"],
            "rls_coverage": {"files": {"tables": ["db/rls.sql"]}},
        },
        "ai_debt_signals": {"file_signals": {"legacy/ai.py": {"ratio": 0.5}}},
        "migration_signals": {
            "deprecated_markers": {"files": {"legacy/old.py": 2}},
            "migration_todos": [{"file": "legacy/todo.py"}],
        },
        "scan_evidence": {
            "mutable_globals": [{"file": "state/globals.py"}],
            "complexity_hotspots": [{"file": "state/complex.py"}],
            "error_hotspots": [{"file": "state/errors.py"}],
            "signal_density": [{"file": "state/dense.py"}],
        },
    }


def _batch(dimension: str) -> dict:
    return {
        "name": dimension,
        "dimensions": [dimension],
        "why": f"{dimension} review",
    }


def _deps() -> HolisticBatchAssemblyDependencies:
    return HolisticBatchAssemblyDependencies(
        build_investigation_batches_fn=builders.build_investigation_batches,
        batch_concerns_fn=lambda *_args, **_kwargs: None,
        filter_batches_to_dimensions_fn=builders.filter_batches_to_dimensions,
        append_full_sweep_batch_fn=append_full_sweep_batch,
        log_best_effort_failure_fn=lambda *_args, **_kwargs: None,
        logger=logging.getLogger("test-review-evidence"),
    )


def _evidence_paths(ctx: dict) -> set[str]:
    batches = builders.build_investigation_batches(ctx, object())
    builders.attach_evidence_manifest(batches, ctx)
    return {
        path for batch in batches for path in batch.get("evidence_files", [])
    }


def test_every_default_dimension_batch_carries_evidence() -> None:
    ctx = _context()
    batches = builders.build_investigation_batches(ctx, object())
    assert len(batches) == 20

    builders.attach_evidence_manifest(batches, ctx)

    for batch in batches:
        assert batch["evidence_files"], batch["name"]
        assert isinstance(batch["evidence_collector"], str)
        assert "evidence_collector_error" not in batch
        assert "evidence_files_truncated" not in batch

    by_dimension = {batch["dimensions"][0]: batch for batch in batches}
    assert by_dimension["type_safety"]["evidence_collector"] == "abstractions"
    assert (
        by_dimension["authorization_consistency"]["evidence_collector"]
        == "authorization"
    )
    assert by_dimension["high_level_elegance"]["evidence_collector"] == "package_org"
    assert by_dimension["convention_outlier"]["evidence_collector"] == "conventions"
    assert (
        by_dimension["initialization_coupling"]["evidence_collector"]
        == "state_design"
    )
    assert by_dimension["cross_module_architecture"]["evidence_collector"] == (
        "arch_coupling"
    )
    assert by_dimension["mid_level_elegance"]["evidence_collector"] == "workflow_seams"
    assert by_dimension["test_strategy"]["evidence_collector"] == "testing_api"
    assert by_dimension["ai_generated_debt"]["evidence_collector"] == "ai_debt"


def test_dimension_filter_limits_evidence_and_custom_dimension_gets_none() -> None:
    ctx = _context()
    batches = builders.build_investigation_batches(ctx, object())
    filtered = builders.filter_batches_to_dimensions(
        batches, ["type_safety", "custom_house_style"]
    )
    assert [batch["name"] for batch in filtered] == [
        "type_safety",
        "custom_house_style",
    ]

    builders.attach_evidence_manifest(filtered, ctx)

    type_batch, custom_batch = filtered
    assert type_batch["evidence_collector"] == "abstractions"
    assert type_batch["evidence_files"]
    assert "evidence_files" not in custom_batch
    assert "evidence_collector" not in custom_batch
    assert "evidence_collector_error" not in custom_batch


def test_attach_skips_batches_that_already_carry_evidence_keys() -> None:
    batch = _batch("type_safety")
    batch["evidence_files"] = ["pre/existing.py"]
    batch["evidence_collector"] = "legacy"

    builders.attach_evidence_manifest([batch], _context())

    assert batch["evidence_files"] == ["pre/existing.py"]
    assert batch["evidence_collector"] == "legacy"
    assert "evidence_files_truncated" not in batch


def test_two_full_assemblies_are_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("amussis.engine._concerns.generators.generate_concerns", lambda _state: [])
    ctx = _context()
    allowed = _evidence_paths(ctx)
    dimensions = list(builders._DIMENSION_FILE_MAPPING)

    def _assemble() -> list[dict]:
        return assemble_holistic_batches(
            ctx,
            lang=object(),
            repo_root=Path("."),
            state={},
            dims=dimensions,
            allowed_review_files=allowed,
            scoped_file_count=len(allowed),
            include_full_sweep=True,
            max_files_per_batch=None,
            deps=_deps(),
        )

    first = _assemble()
    second = _assemble()

    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    sweep = first[-1]
    assert sweep["name"] == "Full Codebase Sweep"
    assert sweep["evidence_scope"] == "all_scoped_files"
    assert sweep["scoped_file_count"] == len(allowed)
    type_batch = next(
        batch for batch in first if batch["dimensions"] == ["type_safety"]
    )
    assert type_batch["evidence_files"]
    assert set(type_batch["evidence_files"]) <= allowed


def test_collector_priority_order_and_exact_string_dedupe() -> None:
    ctx = {
        "abstractions": {
            "util_files": [
                {"file": "shared/util.py"},
                {"file": "core/wrappers.py"},
            ],
            "pass_through_wrappers": [
                {"file": "core/wrappers.py"},
                {"file": "core/dup.py"},
            ],
            "complexity_hotspots": [{"file": "shared/util.py"}],
        },
        "coupling": {
            "boundary_violations": [{"file": "core/wrappers.py"}],
            "module_level_io": [{"file": "core/io.py"}],
        },
        "api_surface": {"sync_async_mix": ["api/mixed.py"]},
    }
    batches = [_batch("type_safety"), _batch("mid_level_elegance")]

    builders.attach_evidence_manifest(batches, ctx)

    abstractions, workflow_seams = batches
    assert abstractions["evidence_files"] == [
        "shared/util.py",
        "core/wrappers.py",
        "core/dup.py",
    ]
    assert workflow_seams["evidence_files"] == [
        "core/wrappers.py",
        "core/io.py",
        "core/dup.py",
        "api/mixed.py",
    ]


def test_cap_truncates_and_discloses_the_dropped_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_max_files: list[int | None] = []

    def _flooding_collector(_ctx, *, max_files=None):
        seen_max_files.append(max_files)
        return [f"src/f{index}.py" for index in range(150)]

    monkeypatch.setitem(builders._FILE_COLLECTORS, "abstractions", _flooding_collector)
    batch = _batch("type_safety")

    builders.attach_evidence_manifest([batch], {})

    assert seen_max_files == [None]
    assert batch["evidence_collector"] == "abstractions"
    assert batch["evidence_files"] == [
        f"src/f{index}.py" for index in range(builders.EVIDENCE_FILES_CAP)
    ]
    assert batch["evidence_files_truncated"] == 150 - builders.EVIDENCE_FILES_CAP
    assert "evidence_collector_error" not in batch


def test_under_cap_keeps_full_list_without_truncation_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _small_collector(_ctx, *, max_files=None):
        return ["src/a.py", "src/b.py"]

    monkeypatch.setitem(builders._FILE_COLLECTORS, "abstractions", _small_collector)
    batch = _batch("type_safety")

    builders.attach_evidence_manifest([batch], {})

    assert batch["evidence_files"] == ["src/a.py", "src/b.py"]
    assert "evidence_files_truncated" not in batch


def test_collector_failure_is_disclosed_and_does_not_abort_other_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _exploding_collector(_ctx, *, max_files=None):
        raise RuntimeError("collector exploded " + "x" * 300)

    monkeypatch.setitem(builders._FILE_COLLECTORS, "abstractions", _exploding_collector)
    batches = [_batch("type_safety"), _batch("naming_quality")]

    builders.attach_evidence_manifest(batches, _context())

    failed, healthy = batches
    assert failed["evidence_files"] == []
    assert failed["evidence_collector"] == "abstractions"
    error = failed["evidence_collector_error"]
    assert error.startswith("RuntimeError: collector exploded")
    assert len(error) <= 200
    assert "evidence_files_truncated" not in failed

    assert healthy["evidence_collector"] == "conventions"
    assert healthy["evidence_files"]
    assert "evidence_collector_error" not in healthy


def test_scope_filter_strips_evidence_without_touching_cap_disclosure() -> None:
    batch = {
        "name": "type_safety",
        "dimensions": ["type_safety"],
        "evidence_files": [
            "src/a.py",
            "src/b.py",
            "../outside.py",
            "/etc/passwd.py",
        ],
        "evidence_files_truncated": 7,
        "evidence_collector": "abstractions",
    }

    scoped = filter_evidence_to_scope(batch, {"src/a.py"})

    assert scoped["evidence_files"] == ["src/a.py"]
    assert scoped["evidence_files_truncated"] == 7
    assert scoped["evidence_collector"] == "abstractions"
    assert batch["evidence_files"] == [
        "src/a.py",
        "src/b.py",
        "../outside.py",
        "/etc/passwd.py",
    ]


def test_batch_scope_filter_empties_evidence_but_keeps_collector() -> None:
    batch = {
        "name": "type_safety",
        "dimensions": ["type_safety"],
        "evidence_files": ["src/b.py", "../outside.py", "/etc/passwd.py"],
        "evidence_collector": "abstractions",
    }

    scoped = filter_batches_to_file_scope([batch], allowed_files={"src/a.py"})

    assert len(scoped) == 1
    assert scoped[0]["evidence_files"] == []
    assert scoped[0]["evidence_collector"] == "abstractions"


def test_sweep_batch_declares_scope_without_listing_files() -> None:
    ctx = {"architecture": {"god_modules": [{"file": "core/engine.py"}]}}
    allowed = {"core/engine.py", "src/other.py"}

    batches = assemble_holistic_batches(
        ctx,
        lang=object(),
        repo_root=Path("."),
        state={},
        dims=["cross_module_architecture"],
        allowed_review_files=allowed,
        scoped_file_count=2,
        include_full_sweep=True,
        max_files_per_batch=None,
        deps=_deps(),
    )

    dimension_batch = next(
        batch for batch in batches if batch["dimensions"] == ["cross_module_architecture"]
    )
    sweep = next(batch for batch in batches if batch["name"] == "Full Codebase Sweep")
    assert dimension_batch["evidence_files"] == ["core/engine.py"]
    assert dimension_batch["evidence_collector"] == "arch_coupling"
    assert sweep["evidence_scope"] == "all_scoped_files"
    assert sweep["scoped_file_count"] == 2
    assert "evidence_files" not in sweep
    assert "evidence_collector" not in sweep
    assert "evidence_files_truncated" not in sweep


def test_allowlist_is_canonical_and_sweep_count_matches_census(
    tmp_path: Path, set_project_root
) -> None:
    root = tmp_path / "project"
    source = root / "src" / "alpha.py"
    source.parent.mkdir(parents=True)
    source.write_text("VALUE = 1\n", encoding="utf-8")
    lang = SimpleNamespace(
        name="python", file_finder=lambda _path: [str(source)], zone_map=None
    )

    scoped_files, allowed = _resolve_review_files(
        root, lang, SimpleNamespace(files=None)
    )

    assert scoped_files == ["project/src/alpha.py"]
    assert allowed == {"project/src/alpha.py"}, (
        "the allowlist holds the canonical spelling, not absolute/relative aliases"
    )
    assert file_in_allowed_scope(str(source), allowed) is True

    batches = assemble_holistic_batches(
        {"architecture": {"god_modules": [{"file": "project/src/alpha.py"}]}},
        lang=lang,
        repo_root=root,
        state={},
        dims=["cross_module_architecture"],
        allowed_review_files=allowed,
        scoped_file_count=len(scoped_files),
        include_full_sweep=True,
        max_files_per_batch=None,
        deps=_deps(),
    )

    sweep = next(batch for batch in batches if batch["name"] == "Full Codebase Sweep")
    assert sweep["scoped_file_count"] == 1
    assert sweep["scoped_file_count"] == len(allowed)
    dimension_batch = next(
        batch
        for batch in batches
        if batch["dimensions"] == ["cross_module_architecture"]
    )
    assert dimension_batch["evidence_files"] == ["project/src/alpha.py"]

def test_testing_api_collector_merges_test_and_definition_files_in_order() -> None:
    from amussis.intelligence.review.prepare_batches_collectors_quality import (
        _testing_api_files,
    )

    ctx = HolisticContext.from_raw(
        {
            "testing": {
                "critical_untested": [{"file": "src/core.rs"}],
                "test_files": ["tests/big.rs", "tests/small.rs"],
            },
            "api_surface": {
                "sync_async_mix": ["src/mixed.rs"],
                "definition_files": ["src/lib.rs", "tests/big.rs"],
            },
        }
    )

    assert _testing_api_files(ctx) == [
        "src/core.rs",
        "tests/big.rs",
        "tests/small.rs",
        "src/mixed.rs",
        "src/lib.rs",
    ]

    many_tests = HolisticContext.from_raw(
        {
            "testing": {
                "test_files": [f"tests/t{i:02d}.rs" for i in range(20)],
            }
        }
    )
    capped = _testing_api_files(many_tests, max_files=10)
    assert capped == [f"tests/t{i:02d}.rs" for i in range(5)]


def test_scope_filter_allows_test_files_only_for_test_strategy() -> None:
    """The test_strategy pierce admits exact TEST-zone members only.

    Membership comes from the zone classification threaded as
    ``test_zone_files`` -- never from path-shape guessing -- so colocated
    conventions like ``.spec.ts`` survive exactly when the zone rules
    classified them TEST, and vendor/generated/secret paths, which the
    zone rules never classify TEST, cannot enter regardless of shape.
    """
    test_zone = frozenset({"tests/big.rs", "src/widget_test.py", "src/widget.spec.ts"})
    batches = [
        {
            "name": "test_strategy",
            "dimensions": ["test_strategy"],
            "evidence_files": ["src/a.py", "tests/big.rs", "src/widget_test.py", "src/widget.spec.ts", "vendor/big.rs", "src/generated/big.rs", "src/secret.py", "../outside.rs"],
            "evidence_collector": "testing_api",
        },
        {
            "name": "api_surface_coherence",
            "dimensions": ["api_surface_coherence"],
            "evidence_files": ["src/a.py", "tests/big.rs"],
            "evidence_collector": "testing_api",
        },
        {
            "name": "type_safety",
            "dimensions": ["type_safety"],
            "evidence_files": ["src/a.py", "tests/big.rs"],
            "evidence_collector": "abstractions",
        },
    ]

    scoped = filter_batches_to_file_scope(
        batches, allowed_files={"src/a.py"}, test_zone_files=test_zone
    )

    by_dimension = {batch["dimensions"][0]: batch for batch in scoped}
    assert by_dimension["test_strategy"]["evidence_files"] == [
        "src/a.py", "tests/big.rs", "src/widget_test.py", "src/widget.spec.ts",
    ]
    assert by_dimension["api_surface_coherence"]["evidence_files"] == ["src/a.py"]
    assert by_dimension["type_safety"]["evidence_files"] == ["src/a.py"]


def test_scope_filter_without_zone_set_strips_test_files_everywhere() -> None:
    """No threaded zone set, no pierce: the bar falls back to production-only.

    The second filtering pass in the prepare flow must receive the same
    zone set or it strips what the first admitted; this pin locks the
    fail-closed direction when the set is absent.
    """
    batches = [
        {
            "name": "test_strategy",
            "dimensions": ["test_strategy"],
            "evidence_files": ["src/a.py", "tests/big.rs"],
            "evidence_collector": "testing_api",
        },
    ]

    scoped = filter_batches_to_file_scope(batches, allowed_files={"src/a.py"})

    assert scoped[0]["evidence_files"] == ["src/a.py"]


def test_testing_api_collector_curates_definition_files_directory_diverse() -> None:
    """Definition-file evidence is capped and breadth-first across directories.

    API-heavy projects yield hundreds of definition files; an unbounded or
    alphabetically-truncated list either floods the reviewer or concentrates
    the sample in one crate. The collector must cap at the documented limit
    and spread the first round one-per-directory so cross-module consistency
    is judged on a representative slice.
    """
    from amussis.intelligence.review.prepare_batches_collectors_quality import (
        _DEFINITION_FILES_LIMIT,
        _testing_api_files,
    )

    definition_files = []
    for crate in ("crate_a", "crate_b", "crate_c"):
        for index in range(15):
            definition_files.append(f"{crate}/src/f{index:02d}.rs")
    ctx = HolisticContext.from_raw({"api_surface": {"definition_files": definition_files}})

    result = _testing_api_files(ctx)

    assert len(result) == _DEFINITION_FILES_LIMIT
    first_round = result[:3]
    assert {path.split("/")[0] for path in first_round} == {"crate_a", "crate_b", "crate_c"}
    # deterministic: identical input reproduces the identical list
    assert _testing_api_files(ctx) == result

def test_directory_diverse_curation_strides_when_dirs_exceed_limit() -> None:
    """More directories than slots must not starve alphabetically later ones.

    A plain round-robin first round fills the cap in sorted directory order,
    so with 40 single-file directories and a cap of 30 the last ten crates
    would never be represented; the strided selection spans the whole tree.
    """
    from amussis.intelligence.review.prepare_batches_collectors_quality import (
        _directory_diverse_files,
    )

    paths = [f"crate{index:02d}/src/lib.rs" for index in range(40)]

    result = _directory_diverse_files(paths, 30)

    assert len(result) == 30
    represented = {path.split("/")[0] for path in result}
    assert "crate39/src/lib.rs" in result or max(represented) > "crate29"
    assert len(represented) == 30  # one per directory when dirs outnumber slots
    assert _directory_diverse_files(paths, 30) == result  # deterministic


def test_directory_diverse_files_zero_limit_is_empty_not_division_error() -> None:
    """A zero cap is a valid 'select nothing' request, not a crash."""
    from amussis.intelligence.review.prepare_batches_collectors_quality import (
        _directory_diverse_files,
    )

    paths = [f"crate{index:02d}/src/lib.rs" for index in range(40)]

    assert _directory_diverse_files(paths, 0) == []
    assert _directory_diverse_files(paths, -1) == []
    assert _directory_diverse_files([], 0) == []


def test_abstractions_collector_selects_type_shape_cluster_files() -> None:
    """Type-shape clusters must contribute evidence files, not just context.

    The abstractions selector reads exact context keys; a cluster key it
    never reads would populate context while selecting zero files.
    """
    from amussis.intelligence.review.prepare_batches_collectors_quality import (
        _abstractions_files,
    )

    ctx = HolisticContext.from_raw(
        {
            "abstractions": {
                "type_shape_clusters": [
                    {
                        "fields": ["id", "name"],
                        "types": ["Alpha", "Beta"],
                        "files": ["src/a.rs", "src/b.rs"],
                        "type_count": 2,
                    }
                ]
            }
        }
    )

    assert _abstractions_files(ctx) == ["src/a.rs", "src/b.rs"]

