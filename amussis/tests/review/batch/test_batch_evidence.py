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
        # Small fixture pools (<=5 files) halve to the 3-file floor, so
        # truncation disclosure legitimately appears when the pool exceeds
        # the emitted half; when disclosed it must equal pool-minus-emitted.
        if "evidence_files_truncated" in batch:
            assert batch["evidence_files_truncated"] > 0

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
    # Dedupe holds (exact-string, first occurrence wins in the pool); the
    # emitted order is now the type_safety rerank — util (util_files) first,
    # then the two score-0 files in collector order. Membership is the
    # collector contract; order is the ranking contract.
    assert set(abstractions["evidence_files"]) == {
        "shared/util.py",
        "core/wrappers.py",
        "core/dup.py",
    }
    assert len(abstractions["evidence_files"]) == 3
    # Workflow pool has 4 files; the half-pool quota emits 3. The directory
    # spread interleaves equal-scored core/ files with the api/ file, so
    # the retained three span both directories instead of concentrating in
    # core/. Membership of the pool itself is unchanged; one file drops.
    assert len(workflow_seams["evidence_files"]) == 3
    assert workflow_seams["evidence_files_truncated"] == 1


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
    # The ranker sees the full uncapped pool; the per-dimension quota then
    # retains the strongest 25. With no signals every file scores 0, so
    # collector order survives and the first 25 emit. The disclosure counts
    # the whole collector pool minus emitted (150 - 25), cap drops included.
    assert batch["evidence_files"] == [
        f"src/f{index}.py" for index in range(builders.EVIDENCE_DIMENSION_QUOTA)
    ]
    assert batch["evidence_files_truncated"] == 150 - builders.EVIDENCE_DIMENSION_QUOTA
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


def test_per_dimension_ranking_discriminates_shared_family_pool() -> None:
    """Same collector pool, different dimensions: retained files differ.

    The abstractions family feeds six dimensions; type_safety must retain
    its typed-dict violators while abstraction_fitness retains wrappers,
    and both lists must respect the quota with honest truncation.
    """
    ctx = HolisticContext.from_raw(
        {
            "abstractions": {
                "pass_through_wrappers": [
                    {"file": f"src/wrapper{i}.py", "count": 3} for i in range(30)
                ],
                "typed_dict_violations": [
                    {"file": f"src/typed{i}.py", "count": 2} for i in range(30)
                ],
                "complexity_hotspots": [
                    {"file": f"src/complex{i}.py", "loc": 500, "complexity_score": 9}
                    for i in range(10)
                ],
            }
        }
    )
    batches = [_batch("type_safety"), _batch("abstraction_fitness")]
    builders.attach_evidence_manifest(batches, ctx)

    type_batch, abstraction_batch = batches
    type_set = set(type_batch["evidence_files"])
    abstraction_set = set(abstraction_batch["evidence_files"])

    assert len(type_set) == builders.EVIDENCE_DIMENSION_QUOTA
    assert len(abstraction_set) == builders.EVIDENCE_DIMENSION_QUOTA
    # Rubric-first retention: each dimension keeps its own signal files.
    assert any(path.startswith("src/typed") for path in type_set)
    assert any(path.startswith("src/wrapper") for path in abstraction_set)
    assert type_set != abstraction_set
    assert type_batch["evidence_files_truncated"] == 70 - builders.EVIDENCE_DIMENSION_QUOTA
    assert (
        abstraction_batch["evidence_files_truncated"]
        == 70 - builders.EVIDENCE_DIMENSION_QUOTA
    )


def test_ranking_is_deterministic_and_pool_bounded() -> None:
    """Reranking never invents files and repeats identically."""
    from amussis.intelligence.review.prepare_batches_ranking import (
        rank_evidence_for_dimension,
    )

    ctx = HolisticContext.from_raw(
        {
            "abstractions": {
                "typed_dict_violations": [{"file": "src/b.py", "count": 4}],
                "pass_through_wrappers": [{"file": "src/a.py", "count": 9}],
            }
        }
    )
    pool = ["src/a.py", "src/b.py", "src/c.py"]

    first = rank_evidence_for_dimension("type_safety", pool, ctx)
    second = rank_evidence_for_dimension("type_safety", pool, ctx)

    assert first == second
    assert set(first) == set(pool)
    assert first[0] == "src/b.py"
    # Unmapped dimensions keep collector order untouched.
    assert rank_evidence_for_dimension("custom_dim", pool, ctx) == pool


def test_quota_binds_below_cap_on_typical_pool() -> None:
    """A pool under the 100 cap still truncates at the pool-scaled quota."""
    ctx = HolisticContext.from_raw(
        {
            "abstractions": {
                "pass_through_wrappers": [
                    {"file": f"src/w{i}.py", "count": 1} for i in range(40)
                ],
            }
        }
    )
    batch = _batch("abstraction_fitness")
    builders.attach_evidence_manifest([batch], ctx)

    # Half of 40 = 20, under the 25 ceiling: pool-scaled quota binds.
    assert len(batch["evidence_files"]) == 20
    assert batch["evidence_files_truncated"] == 20


def _protected_pool_context() -> dict:
    """40 typed-violator files: a large pool whose quota (20) binds."""
    return {
        "abstractions": {
            "typed_dict_violations": [
                {"file": f"src/typed{i}.py", "count": 2} for i in range(40)
            ],
        }
    }


def test_protected_low_rank_file_survives_quota_cut() -> None:
    """A protected pool file below the quota cut is still emitted.

    ``src/typed39.py`` ranks last (equal scores keep collector order,
    last in the fixture), so without protection the half-pool quota of
    20 drops it. Protecting it must promote it into the emitted prefix
    while the disclosure stays pool-minus-emitted.
    """
    ctx = _protected_pool_context()
    protected_batch = _batch("type_safety")
    builders.attach_evidence_manifest(
        [protected_batch],
        ctx,
        protected_by_dimension={"type_safety": {"src/typed39.py"}},
    )

    assert "src/typed39.py" in protected_batch["evidence_files"]
    assert len(protected_batch["evidence_files"]) == 20
    assert protected_batch["evidence_files_truncated"] == 20

    plain_batch = _batch("type_safety")
    builders.attach_evidence_manifest([plain_batch], ctx)
    assert "src/typed39.py" not in plain_batch["evidence_files"]


def test_protected_file_outside_pool_is_not_injected() -> None:
    """Protection reorders the pool; it never invents evidence files."""
    ctx = _protected_pool_context()
    batch = _batch("type_safety")
    builders.attach_evidence_manifest(
        [batch],
        ctx,
        protected_by_dimension={"type_safety": {"src/ghost.py", "src/typed0.py"}},
    )

    assert "src/ghost.py" not in batch["evidence_files"]
    assert set(batch["evidence_files"]) <= {
        f"src/typed{i}.py" for i in range(40)
    }
    assert len(batch["evidence_files"]) == 20


def test_no_protected_mapping_is_byte_identical_to_today() -> None:
    """Default (no mapping) and empty mapping emit today's exact output."""
    ctx = _context()
    plain = builders.build_investigation_batches(ctx, object())
    builders.attach_evidence_manifest(plain, ctx)

    empty = builders.build_investigation_batches(ctx, object())
    builders.attach_evidence_manifest(
        empty, ctx, protected_by_dimension={}
    )

    assert json.dumps(plain, sort_keys=True) == json.dumps(empty, sort_keys=True)


def test_protected_overflow_truncates_in_rank_order_with_disclosure() -> None:
    """More protected files than the quota: rank order decides, truthfully."""
    ctx = _protected_pool_context()
    protected = {f"src/typed{i}.py" for i in range(30)}
    batch = _batch("type_safety")
    builders.attach_evidence_manifest(
        [batch], ctx, protected_by_dimension={"type_safety": protected}
    )

    emitted = batch["evidence_files"]
    assert len(emitted) == 20
    # All scores tie, so rank order is collector order: the first 20
    # protected files survive, the remaining 10 protected files are
    # disclosed as dropped (40 pool - 20 emitted), never silent.
    assert set(emitted) == {f"src/typed{i}.py" for i in range(20)}
    assert batch["evidence_files_truncated"] == 20


def test_protected_files_by_dimension_uses_subjective_keyspace() -> None:
    """Open items protect their subjective dimensions' files, keyed by
    batch dimension (``type_safety``), never mechanical display names."""
    state = {
        "work_items": {
            "dict_keys::src/a.py::k": {
                "detector": "dict_keys",
                "status": "open",
                "file": "src/a.py",
            },
            "dict_keys::src/b.py::k": {
                "detector": "dict_keys",
                "status": "fixed",
                "file": "src/b.py",
            },
            "smells::src/c.py::s": {
                "detector": "smells",
                # A reopened item persists as canonical 'open' (the
                # schema normalizer repairs legacy tokens on load).
                "status": "open",
                "file": "src\\win\\c.py",
            },
            "dict_keys::src/e.py::k": {
                "detector": "dict_keys",
                # Suppressed rows stay 'open' but are silenced; the queue
                # ignores them, so they earn no protection either.
                "status": "open",
                "suppressed": True,
                "file": "src/e.py",
            },
            "unknown::src/d.py::x": {
                "detector": "no_such_detector",
                "status": "open",
                "file": "src/d.py",
            },
        }
    }

    protected = builders.protected_files_by_dimension(state)  # type: ignore[arg-type]

    assert protected["type_safety"] == {"src/a.py"}
    # smells feeds several subjective dimensions; the (persisted-open)
    # reopened item and the backslash spelling normalize into every one.
    assert protected["logic_clarity"] == {"src/win/c.py"}
    assert protected["design_coherence"] == {"src/win/c.py"}
    assert "Code quality" not in protected
    assert builders.protected_files_by_dimension(None) == {}


def test_contract_coherence_ranks_contract_signal_first() -> None:
    """Contract evidence outranks abstraction evidence for this dimension.

    Fail-pre: ``type_safety + 0.5*abstraction`` ranked the wrapper file
    first and the exception-hotspot file last.
    """
    from amussis.intelligence.review.prepare_batches_ranking import (
        rank_evidence_for_dimension,
    )

    ctx = HolisticContext.from_raw(
        {
            "abstractions": {
                "pass_through_wrappers": [
                    {"file": "src/abstract_only.py", "count": 4}
                ],
            },
            "errors": {
                "exception_hotspots": [
                    # Real hotspot shape: 'total' folds the per-smell counts.
                    {"file": "src/contract_file.py", "total": 3}
                ],
            },
            "api_surface": {
                "definition_files": [
                    "src/abstract_only.py",
                    "src/contract_file.py",
                ]
            },
        }
    )
    pool = ["src/abstract_only.py", "src/contract_file.py", "src/quiet.py"]

    assert rank_evidence_for_dimension("contract_coherence", pool, ctx)[0] == (
        "src/contract_file.py"
    )


def test_contract_coherence_evidence_differs_from_both_siblings() -> None:
    """Emitted contract evidence is not identical to either sibling's.

    The old blended scorer collapsed onto abstraction_fitness (J=1.000
    on django); the differentiated scorer must differ from both
    abstraction_fitness and type_safety at quota on a mixed pool.
    """
    from amussis.intelligence.review.prepare_batches_ranking import (
        rank_evidence_for_dimension,
    )

    ctx = HolisticContext.from_raw(
        {
            "abstractions": {
                "pass_through_wrappers": [
                    {"file": f"src/wrap{i}.py", "count": 3} for i in range(20)
                ],
                "typed_dict_violations": [
                    {"file": f"src/typed{i}.py", "count": 2} for i in range(20)
                ],
                # Facade files put a third group in the abstractions
                # pool so contract's own error+api signals can pick a
                # distinct mix within the half-pool quota.
                "facade_modules": [
                    {"file": f"src/fac{i}.py", "re_export_ratio": 0.5}
                    for i in range(20)
                ],
            },
            "errors": {
                "exception_hotspots": [
                    {"file": f"src/fac{i}.py", "total": 4} for i in range(20)
                ],
            },
            "api_surface": {
                "definition_files": [f"src/fac{i}.py" for i in range(20)]
            },
        }
    )
    batches = [
        _batch("contract_coherence"),
        _batch("abstraction_fitness"),
        _batch("type_safety"),
    ]
    builders.attach_evidence_manifest(batches, ctx)
    emitted = {b["dimensions"][0]: set(b["evidence_files"]) for b in batches}

    def _jaccard(a: str, b: str) -> float:
        left, right = emitted[a], emitted[b]
        union = left | right
        return len(left & right) / len(union) if union else 0.0

    assert _jaccard("contract_coherence", "abstraction_fitness") < 1.0
    assert _jaccard("contract_coherence", "type_safety") < 1.0
    # Contract evidence leads with its own error-contract files, which
    # neither sibling prioritizes.
    assert any(p.startswith("src/fac") for p in emitted["contract_coherence"])


def test_dimension_quota_scales_with_pool_and_floors() -> None:
    """Quota = min(25, ceil(pool/2)), floored at 3, bounded by the cap."""
    q = builders._dimension_quota
    assert q(0, 100) == 0
    assert q(2, 100) == 3  # quota value; emission slices to pool length
    assert q(4, 100) == 3
    assert q(6, 100) == 3
    assert q(14, 100) == 7
    assert q(54, 100) == 25
    assert q(150, 100) == 25
    assert q(54, 10) == 10
    assert q(54, 0) == 0
    assert q(54, -1) == 0


def _consolidate_batches(batches, allowed, *, test_zone_files=None):
    """Drive the post-scope-filter consolidation point in payload assembly."""
    from amussis.intelligence.review.prepare_holistic_payload_parts import (
        _attach_issue_history_context,
    )

    payload: dict = {}
    options = SimpleNamespace(
        include_issue_history=False,
        issue_history_max_issues=10,
        issue_history_max_batch_items=5,
    )
    return _attach_issue_history_context(
        payload,
        batches,
        {},
        options,
        set(allowed),
        test_zone_files=test_zone_files,
    )


def _expected_family_names(mapping: dict[str, str]) -> set[str]:
    names: set[str] = set()
    for family in set(mapping.values()):
        members = [dim for dim, mapped in mapping.items() if mapped == family]
        names.add(family if len(members) > 1 else members[0])
    return names


def _assert_merged_family(
    batch: dict,
    snapshot: dict,
    expected_dims: list[str],
) -> None:
    assert "evidence_files" not in batch
    assert "evidence_files_truncated" not in batch
    assert "evidence_collector_error" not in batch
    for dim in expected_dims:
        files, truncated, _collector = snapshot[dim]
        assert batch["evidence_by_dimension"][dim] == files
        if truncated is None:
            assert dim not in batch.get("evidence_truncated_by_dimension", {})
        else:
            assert batch["evidence_truncated_by_dimension"][dim] == truncated


def _assert_family_batch(
    batch: dict,
    family: str,
    snapshot: dict,
    expected_dims: list[str],
) -> None:
    assert batch["dimensions"] == expected_dims
    assert batch["evidence_collector"] == family
    if len(expected_dims) == 1:
        dim = expected_dims[0]
        assert batch["evidence_files"] == snapshot[dim][0]
        assert "evidence_by_dimension" not in batch
        return
    _assert_merged_family(batch, snapshot, expected_dims)


def test_default_twenty_dimensions_consolidate_into_nine_family_batches() -> None:
    ctx = _context()
    batches = builders.build_investigation_batches(ctx, object())
    builders.attach_evidence_manifest(batches, ctx)
    snapshot = {
        batch["dimensions"][0]: (
            list(batch.get("evidence_files", [])),
            batch.get("evidence_files_truncated"),
            batch.get("evidence_collector"),
        )
        for batch in batches
    }
    assert len(snapshot) == 20

    merged = _consolidate_batches(batches, _evidence_paths(ctx))

    mapping = builders._DIMENSION_FILE_MAPPING
    assert len(merged) == 9
    families = {f for f in mapping.values()}
    # Multi-dimension families take the family name; singleton families keep
    # their untouched single-dimension batch (name and shape included).
    assert {batch["name"] for batch in merged} == _expected_family_names(mapping)
    by_name = {batch["name"]: batch for batch in merged}
    for family in families:
        expected_dims = [d for d, f in mapping.items() if f == family]
        batch = by_name[family if len(expected_dims) > 1 else expected_dims[0]]
        _assert_family_batch(batch, family, snapshot, expected_dims)


def test_full_sweep_batch_survives_family_consolidation() -> None:
    ctx = _context()
    batches = builders.build_investigation_batches(ctx, object())
    builders.attach_evidence_manifest(batches, ctx)
    dims = [batch["dimensions"][0] for batch in batches]
    append_full_sweep_batch(batches=batches, dims=dims, scoped_file_count=3)

    merged = _consolidate_batches(batches, _evidence_paths(ctx))

    assert len(merged) == 10
    sweep = next(b for b in merged if b["name"] == "Full Codebase Sweep")
    assert sweep["dimensions"] == dims
    assert sweep["evidence_scope"] == "all_scoped_files"
    assert sweep["scoped_file_count"] == 3
    assert "evidence_by_dimension" not in sweep


def test_custom_unmapped_dimension_stays_singleton_after_merge() -> None:
    ctx = _context()
    batches = builders.build_investigation_batches(ctx, object())
    batches = builders.filter_batches_to_dimensions(
        batches, ["type_safety", "logic_clarity", "custom_house_style"]
    )
    builders.attach_evidence_manifest(batches, ctx)

    merged = _consolidate_batches(batches, _evidence_paths(ctx))

    assert len(merged) == 2
    family = next(b for b in merged if b["name"] == "abstractions")
    # Member order follows the mapping's batch order, deterministically.
    assert family["dimensions"] == ["logic_clarity", "type_safety"]
    assert set(family["evidence_by_dimension"]) == {
        "type_safety",
        "logic_clarity",
    }
    custom = next(b for b in merged if b["name"] == "custom_house_style")
    assert custom["dimensions"] == ["custom_house_style"]
    assert "evidence_files" not in custom
    assert "evidence_by_dimension" not in custom


def test_merge_drops_out_of_scope_and_pierces_test_strategy_only() -> None:
    """Scope filtering runs while singleton, before any family merge."""
    batches = [
        {
            "name": "test_strategy",
            "dimensions": ["test_strategy"],
            "why": "test_strategy review",
            "evidence_collector": "testing_api",
            "evidence_files": [
                "src/a.py",
                "tests/test_x.py",
                "../outside.py",
            ],
        },
        {
            "name": "api_surface_coherence",
            "dimensions": ["api_surface_coherence"],
            "why": "api_surface_coherence review",
            "evidence_collector": "testing_api",
            "evidence_files": ["src/b.py", "tests/test_x.py", "../outside.py"],
        },
    ]

    merged = _consolidate_batches(
        batches,
        {"src/a.py", "src/b.py"},
        test_zone_files=frozenset({"tests/test_x.py"}),
    )

    assert len(merged) == 1
    batch = merged[0]
    assert batch["name"] == "testing_api"
    assert batch["evidence_by_dimension"] == {
        "test_strategy": ["src/a.py", "tests/test_x.py"],
        "api_surface_coherence": ["src/b.py"],
    }


def test_collector_error_is_per_dimension_in_merged_batch() -> None:
    batches = [
        {
            **_batch("type_safety"),
            "evidence_collector": "abstractions",
            "evidence_files": ["src/a.py"],
        },
        {
            **_batch("logic_clarity"),
            "evidence_collector": "abstractions",
            "evidence_files": [],
            "evidence_collector_error": "RuntimeError: boom",
        },
        {
            **_batch("contract_coherence"),
            "evidence_collector": "abstractions",
            "evidence_files": ["src/c.py"],
            "evidence_files_truncated": 4,
        },
    ]

    merged = _consolidate_batches(batches, {"src/a.py", "src/c.py"})

    assert len(merged) == 1
    batch = merged[0]
    assert "evidence_collector_error" not in batch
    assert batch["evidence_error_by_dimension"] == {
        "logic_clarity": "RuntimeError: boom"
    }
    assert set(batch["evidence_by_dimension"]) == {
        "type_safety",
        "contract_coherence",
    }
    assert batch["evidence_truncated_by_dimension"] == {"contract_coherence": 4}


def test_singleton_collector_error_keeps_top_level_shape() -> None:
    batch = {
        **_batch("logic_clarity"),
        "evidence_collector": "abstractions",
        "evidence_files": [],
        "evidence_collector_error": "RuntimeError: boom",
    }

    merged = _consolidate_batches([batch], {"src/a.py"})

    assert len(merged) == 1
    assert merged[0]["evidence_collector_error"] == "RuntimeError: boom"
    assert merged[0]["evidence_files"] == []
    assert "evidence_error_by_dimension" not in merged[0]


def test_design_coherence_concern_payload_survives_state_design_merge() -> None:
    signal = {
        "type": "design_concern",
        "file": "src/b.py",
        "summary": "s",
        "question": "q",
        "evidence": [],
    }
    batches = [
        {
            **_batch("initialization_coupling"),
            "evidence_collector": "state_design",
            "evidence_files": ["src/a.py"],
            "persona": "Architect",
            "judgment_finding_counts": {"other": 3},
            "mechanical_finding_counts": {"mech": 1},
        },
        {
            **_batch("design_coherence"),
            "evidence_collector": "state_design",
            "evidence_files": ["src/b.py"],
            "persona": "Pragmatist",
            "concern_signals": [signal],
            "concern_signal_count": 1,
            "judgment_finding_counts": {"smells": 7},
        },
    ]

    merged = _consolidate_batches(batches, {"src/a.py", "src/b.py"})

    assert len(merged) == 1
    batch = merged[0]
    assert batch["name"] == "state_design"
    assert batch["dimensions"] == ["initialization_coupling", "design_coherence"]
    assert batch["concern_signals"] == [signal]
    assert batch["concern_signal_count"] == 1
    # Counts stay with their design_coherence owner verbatim: sibling counts
    # are neither summed in (double-counting) nor carried over.
    assert batch["judgment_finding_counts"] == {"smells": 7}
    assert "mechanical_finding_counts" not in batch
    # Per-dimension personas cannot be represented on one merged batch.
    assert "persona" not in batch


def test_merged_batch_without_design_coherence_drops_sibling_counts() -> None:
    batches = [
        {
            **_batch("type_safety"),
            "persona": "Architect",
            "evidence_collector": "abstractions",
            "evidence_files": ["src/a.py"],
            "judgment_finding_counts": {"shared": 1},
        },
        {
            **_batch("logic_clarity"),
            "persona": "Pragmatist",
            "evidence_collector": "abstractions",
            "evidence_files": ["src/b.py"],
            "judgment_finding_counts": {"shared": 2, "other": 1},
        },
    ]

    merged = _consolidate_batches(batches, {"src/a.py", "src/b.py"})

    assert len(merged) == 1
    assert "judgment_finding_counts" not in merged[0]
    assert "mechanical_finding_counts" not in merged[0]
    assert "persona" not in merged[0]
    assert "concern_signals" not in merged[0]


def test_duplicate_dimension_chunks_are_not_merged() -> None:
    chunk_a = {
        **_batch("type_safety"),
        "evidence_collector": "abstractions",
        "evidence_files": ["src/a.py"],
        "evidence_files_truncated": 1,
    }
    chunk_b = {
        **_batch("type_safety"),
        "evidence_collector": "abstractions",
        "evidence_files": ["src/b.py"],
        "evidence_files_truncated": 2,
    }
    logic = {
        **_batch("logic_clarity"),
        "evidence_collector": "abstractions",
        "evidence_files": ["src/c.py"],
    }

    merged = _consolidate_batches(
        [chunk_a, chunk_b, logic], {"src/a.py", "src/b.py", "src/c.py"}
    )

    assert len(merged) == 3
    chunks = [b for b in merged if b["dimensions"] == ["type_safety"]]
    assert [b["evidence_files"] for b in chunks] == [["src/a.py"], ["src/b.py"]]
    assert [b["evidence_files_truncated"] for b in chunks] == [1, 2]
    assert all("evidence_by_dimension" not in b for b in merged)


def test_family_consolidation_is_deterministic() -> None:
    def _run() -> list[dict]:
        ctx = _context()
        batches = builders.build_investigation_batches(ctx, object())
        builders.attach_evidence_manifest(batches, ctx)
        return _consolidate_batches(batches, _evidence_paths(ctx))

    assert json.dumps(_run(), sort_keys=True) == json.dumps(_run(), sort_keys=True)


def test_merged_batch_blind_packet_retains_per_dimension_evidence() -> None:
    from amussis.intelligence.review.blind_packet import build_blind_packet

    batches = [
        {
            **_batch("type_safety"),
            "persona": "Architect",
            "evidence_collector": "abstractions",
            "evidence_files": ["src/a.py"],
            "judgment_finding_counts": {"smells": 1},
        },
        {
            **_batch("logic_clarity"),
            "persona": "Pragmatist",
            "evidence_collector": "abstractions",
            "evidence_files": ["src/b.py"],
        },
    ]
    merged = _consolidate_batches(batches, {"src/a.py", "src/b.py"})
    blind = build_blind_packet({"investigation_batches": merged})

    blind_batch = blind["investigation_batches"][0]
    assert blind_batch["evidence_by_dimension"] == {
        "type_safety": ["src/a.py"],
        "logic_clarity": ["src/b.py"],
    }
    assert "persona" not in blind_batch
    assert "judgment_finding_counts" not in blind_batch
