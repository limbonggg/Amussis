"""Determinism tests for the remaining non-total detector sorts.

Companion to ``test_detector_ordering_determinism.py``. Detector entries become
issues, and issue order becomes ``state.json`` key insertion order, so a sort on
a non-total key rewrites the state file whenever the tied entries arrive in a
different order.

Three of these sites are worse than key churn — they change *which answer* the
user gets:

* ``test_coverage/discovery.py`` sorts the ``scorable`` **set** by ``-loc`` and
  then slices to ``_MAX_NO_TESTS_ENTRIES``: a different subset of untested
  modules was reported per run.
* ``naming.py`` resolves a majority-convention tie by dict insertion order, so
  *which* convention is called the minority flipped with discovery order.
* ``naming.py`` truncated ``conv_files`` **before** sorting, so *which* ten
  outliers were reported depended on discovery order.

The contract these tests lock in:

* no-tests entries: ``loc`` descending, then path ascending (so the capped
  selection is the ``_MAX_NO_TESTS_ENTRIES`` largest files, ties by path);
* naming: majority = count descending then convention name ascending;
  outliers = the ten lexicographically smallest minority filenames;
  entries = ``minority_count`` descending, then directory, then minority;
* complexity / large / gods / flat-dirs / dupes: the primary key descending,
  then the entry identity ascending.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from amussis.engine.detectors._flat_dirs.entries import sort_entries
from amussis.engine.detectors.base import (
    ClassInfo,
    ComplexitySignal,
    FunctionInfo,
    GodRule,
)
from amussis.engine.detectors.complexity import detect_complexity
from amussis.engine.detectors.dupes import detect_duplicates
from amussis.engine.detectors.gods import detect_gods
from amussis.engine.detectors.large import detect_large_files
from amussis.engine.detectors.naming import detect_naming_inconsistencies
from amussis.engine.detectors.test_coverage import discovery as discovery_mod
from amussis.engine.detectors.test_coverage import (
    _issue_generation as issue_generation_mod,
)
from amussis.languages._framework.issue_factories import make_dupe_issues

REPO_ROOT = Path(__file__).resolve().parents[3]


class _DescendingSet(set[str]):
    """A ``set`` whose iteration order is pinned to descending.

    ``set`` iteration order is arbitrary and changes with ``PYTHONHASHSEED``.
    Pinning it here makes the pre-fix tie reproducible in one process instead of
    leaving the regression test to chance.
    """

    def __iter__(self):
        return iter(sorted(set.__iter__(self), reverse=True))


def _write_lines(path: Path, lines: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"line {i}" for i in range(lines)) + "\n", encoding="utf-8")
    return path


def _run_with_seeds(script: str, fixture_root: Path) -> list[tuple[str, object]]:
    """Run *script* once per hash seed and return ``(seed, parsed stdout)``."""
    outputs = []
    for seed in ("0", "1", "2", "3"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["FIXTURE_ROOT"] = str(fixture_root)
        env["AMUSSIS_ROOT"] = str(fixture_root)
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=REPO_ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        outputs.append((seed, json.loads(result.stdout)))
    return outputs


# ---------------------------------------------------------------------------
# P1: test_coverage/discovery.py — the reported subset, not just its order
# ---------------------------------------------------------------------------


def test_no_tests_selection_is_the_capped_loc_then_path_order(tmp_path) -> None:
    """60 equal-sized files, cap 50: the 50 smallest paths are reported.

    Pre-fix the equal-LOC tie followed set iteration, so the descending-pinned
    set reported the 50 *largest* paths instead — a different subset.
    """
    names = [f"mod_{i:02d}.py" for i in range(60)]
    files = {str(_write_lines(tmp_path / name, 20)) for name in names}
    graph = {path: {"importer_count": 0} for path in files}

    issues = discovery_mod._no_tests_issues(
        _DescendingSet(files), graph, "python"
    )

    # 50 per-file entries, then one tail-charging rollup on the stable
    # always-in-scope ``"."`` anchor (``Path(".").name`` is empty); the
    # tail's largest module is kept in ``tail_anchor``.
    assert len(issues) == discovery_mod._MAX_NO_TESTS_ENTRIES + 1
    assert [Path(issue["file"]).name for issue in issues] == [*names[:50], ""]
    assert issues[-1]["file"] == "."
    assert issues[-1]["detail"]["kind"] == "untested_tail_rollup"
    assert issues[-1]["detail"]["tail_file_count"] == 10
    assert Path(issues[-1]["detail"]["tail_anchor"]).name == "mod_50.py"


def test_no_tests_selection_is_stable_across_hash_seeds(tmp_path) -> None:
    """Same fixture, different ``PYTHONHASHSEED`` values: identical subset.

    ``scorable`` is a real set in production, so the pre-fix tie order was the
    hash-seed order. This is the end-to-end proof that the reported subset no
    longer moves.
    """
    for i in range(60):
        _write_lines(tmp_path / f"mod_{i:02d}.py", 20)

    script = "\n".join(
        [
            "import json, os",
            "from pathlib import Path",
            "from amussis.engine.detectors.test_coverage.discovery import (",
            "    _no_tests_issues,",
            ")",
            "root = Path(os.environ['FIXTURE_ROOT'])",
            "names = [f'mod_{i:02d}.py' for i in range(60)]",
            "scorable = {str(root / name) for name in names}",
            "graph = {path: {'importer_count': 0} for path in scorable}",
            "issues = _no_tests_issues(scorable, graph, 'python')",
            "print(json.dumps([Path(issue['file']).name for issue in issues]))",
        ]
    )

    outputs = _run_with_seeds(script, tmp_path)

    assert len({json.dumps(payload) for _seed, payload in outputs}) == 1, outputs
    # The 51st entry is the rollup; ``Path(".").name`` prints as "".
    assert outputs[0][1] == [*[f"mod_{i:02d}.py" for i in range(50)], ""]


def test_no_tests_issue_set_is_unchanged_by_size_for_distinct_locs(tmp_path) -> None:
    """Ordering fix only: distinct sizes still report every scorable file."""
    files = {
        str(_write_lines(tmp_path / f"mod_{i}.py", loc))
        for i, loc in enumerate((10, 200, 50))
    }
    graph = {path: {"importer_count": 0} for path in files}

    issues = discovery_mod._no_tests_issues(set(files), graph, "python")

    assert {issue["file"] for issue in issues} == files
    assert [issue["detail"]["loc"] for issue in issues] == [200, 50, 10]


# ---------------------------------------------------------------------------
# P1 (primary path): _issue_generation.generate_issues
#
# ``_no_tests_issues`` only runs when a repo has *no* tests at all. Every repo
# that has tests goes through ``generate_issues``, which iterated the
# ``scorable`` set and returned the entries unsorted; issue order becomes
# ``state.json`` key insertion order because persistence writes the document
# without ``sort_keys``.
# ---------------------------------------------------------------------------

_PY_PROD_BODY = "\n".join(["def f(x):"] + ["    return x + 1"] * 20) + "\n"


def _write_primary_path_fixture(root: Path) -> list[str]:
    """Six production modules, one of them directly tested by a test file."""
    files = []
    for letter in "abcdef":
        path = root / "src" / f"mod_{letter}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_PY_PROD_BODY, encoding="utf-8")
        files.append(str(path))
    test = root / "tests" / "test_mod_a.py"
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_text("def test_x():\n    assert 1\n", encoding="utf-8")
    files.append(str(test))
    return files


def test_primary_path_issues_are_identity_sorted(tmp_path) -> None:
    """``generate_issues`` returns entries ordered by path, not set order.

    The scorable set is pinned to descending iteration; pre-fix that is the
    output order.
    """
    files = _write_primary_path_fixture(tmp_path)
    scorable = {path for path in files if Path(path).parent.name == "src"}
    assert len(scorable) == 6
    graph = {path: {"importer_count": 0} for path in files}

    issues = issue_generation_mod.generate_issues(
        _DescendingSet(scorable), set(), set(), {}, graph, "python"
    )

    assert [issue["file"] for issue in issues] == sorted(scorable)
    assert {issue["name"] for issue in issues} == {"untested_module"}


def test_primary_path_detected_set_unchanged(tmp_path) -> None:
    """Ordering-only: the same five untested modules, same payloads."""
    files = _write_primary_path_fixture(tmp_path)
    scorable = {path for path in files if Path(path).parent.name == "src"}
    assert len(scorable) == 6
    graph = {path: {"importer_count": 0} for path in files}

    issues = issue_generation_mod.generate_issues(
        set(scorable), set(), set(), {}, graph, "python"
    )

    assert {issue["file"] for issue in issues} == scorable
    for issue in issues:
        assert issue["name"] == "untested_module"
        assert issue["tier"] == 3
        assert issue["confidence"] == "high"
        assert issue["detail"]["kind"] == "untested_module"
        assert issue["detail"]["loc"] == 21


def test_primary_path_order_is_stable_across_hash_seeds(tmp_path) -> None:
    """End-to-end ``detect_test_coverage``: identical order on every seed.

    This is the path every repo with tests takes. ``scorable`` is a real set
    built by discovery, so pre-fix the entry order followed the hash seed.
    """
    _write_primary_path_fixture(tmp_path)

    script = "\n".join(
        [
            "import json, os",
            "from pathlib import Path",
            "from amussis.base.discovery.file_paths import rel",
            "from amussis.engine.contracts.zones import FileZoneMap, Zone, ZoneRule",
            "from amussis.engine.detectors.test_coverage.detector import (",
            "    detect_test_coverage,",
            ")",
            "root = Path(os.environ['FIXTURE_ROOT'])",
            "files = [str(p) for p in sorted(root.rglob('*.py'))]",
            "rules = [ZoneRule(Zone.TEST, ['test_', '/tests/'])]",
            "zone_map = FileZoneMap(files, rules, rel_fn=rel)",
            "graph = {path: {'imports': set(), 'importers': set(),",
            "               'import_count': 0, 'importer_count': 0}",
            "         for path in files}",
            "entries, _potential = detect_test_coverage(graph, zone_map, 'python')",
            "print(json.dumps([Path(e['file']).name for e in entries]))",
        ]
    )

    outputs = _run_with_seeds(script, tmp_path)

    assert len({json.dumps(payload) for _seed, payload in outputs}) == 1, outputs
    reported = outputs[0][1]
    # ``mod_a`` is directly tested by ``tests/test_mod_a.py``, so it is not an
    # untested module; the other five are, in path order.
    assert reported == [f"mod_{letter}.py" for letter in "bcdef"]


# ---------------------------------------------------------------------------
# P2/P3: naming.py — majority tie and outlier truncation
# ---------------------------------------------------------------------------


def _naming_names(kebab: int, pascal: int) -> list[str]:
    return [f"comp-{i}.tsx" for i in range(kebab)] + [
        f"Comp{i}.tsx" for i in range(pascal)
    ]


def _naming_entries(tmp_path: Path, names: list[str]):
    files = [str(tmp_path / "src" / name) for name in names]
    entries, total = detect_naming_inconsistencies(
        tmp_path, file_finder=lambda _path: files
    )
    return entries, total


def test_naming_majority_tie_breaks_on_convention_name(
    tmp_path, set_project_root
) -> None:
    """6 kebab + 6 Pascal: the majority is PascalCase, not insertion order.

    Files are created in descending name order, so pre-fix ``kebab-case`` was
    inserted into the conventions dict first and won the tie.
    """
    names = _naming_names(6, 6)
    for name in names:
        _write_lines(tmp_path / "src" / name, 1)

    entries, _total = _naming_entries(tmp_path, sorted(names, reverse=True))

    assert len(entries) == 1
    assert entries[0]["majority"] == "PascalCase"
    assert entries[0]["majority_count"] == 6
    assert entries[0]["minority"] == "kebab-case"
    assert entries[0]["minority_count"] == 6


def test_naming_outliers_are_the_sorted_prefix_not_the_discovered_prefix(
    tmp_path, set_project_root
) -> None:
    """30 kebab + 15 Pascal: the ten outliers are the smallest names.

    Pre-fix the first ten discovered files were sorted, so descending discovery
    order reported the ten *largest* names.
    """
    names = _naming_names(30, 15)
    for name in names:
        _write_lines(tmp_path / "src" / name, 1)

    entries, _total = _naming_entries(tmp_path, sorted(names, reverse=True))

    assert len(entries) == 1
    assert entries[0]["majority"] == "kebab-case"
    assert entries[0]["minority"] == "PascalCase"
    assert entries[0]["outliers"] == sorted(f"Comp{i}.tsx" for i in range(15))[:10]


def test_naming_output_is_stable_across_hash_seeds(tmp_path) -> None:
    """Same fixture, different ``PYTHONHASHSEED`` values: identical output.

    The fixture builds the file list from a set, which is what an unsorted
    finder hands the detector. Pre-fix the majority and the outlier window both
    followed that hash-seed order.
    """
    for name in _naming_names(6, 6):
        _write_lines(tmp_path / "src" / name, 1)
    for name in _naming_names(30, 15):
        _write_lines(tmp_path / "src" / "many" / name, 1)

    script = "\n".join(
        [
            "import json, os",
            "from pathlib import Path",
            "from amussis.engine.detectors.naming import (",
            "    detect_naming_inconsistencies,",
            ")",
            "root = Path(os.environ['FIXTURE_ROOT'])",
            "balanced = [f'comp-{i}.tsx' for i in range(6)]",
            "balanced += [f'Comp{i}.tsx' for i in range(6)]",
            "skewed = [f'comp-{i}.tsx' for i in range(30)]",
            "skewed += [f'Comp{i}.tsx' for i in range(15)]",
            "files = {str(root / 'src' / name) for name in balanced}",
            "files |= {str(root / 'src' / 'many' / name) for name in skewed}",
            "entries, _ = detect_naming_inconsistencies(",
            "    root, file_finder=lambda _path: list(files)",
            ")",
            "print(json.dumps([",
            "    [e['directory'], e['majority'], e['minority'],",
            "     e['minority_count'], e['outliers']]",
            "    for e in entries",
            "]))",
        ]
    )

    outputs = _run_with_seeds(script, tmp_path)

    assert len({json.dumps(payload) for _seed, payload in outputs}) == 1, outputs
    entries = outputs[0][1]
    assert len(entries) == 2
    by_directory = {entry[0]: entry for entry in entries}
    assert by_directory["src"] == [
        "src",
        "PascalCase",
        "kebab-case",
        6,
        [f"comp-{i}.tsx" for i in range(6)],
    ]
    assert by_directory["src/many"] == [
        "src/many",
        "kebab-case",
        "PascalCase",
        15,
        sorted(f"Comp{i}.tsx" for i in range(15))[:10],
    ]


def test_naming_entry_order_ties_break_on_directory_then_minority(
    tmp_path, set_project_root
) -> None:
    """Two directories with equal minority counts order by directory name."""
    for directory in ("zeta", "alpha"):
        names = _naming_names(15, 6)
        for name in names:
            _write_lines(tmp_path / directory / name, 1)

    files = [
        str(tmp_path / directory / name)
        for directory in ("zeta", "alpha")
        for name in _naming_names(15, 6)
    ]
    entries, _total = detect_naming_inconsistencies(
        tmp_path, file_finder=lambda _path: files
    )

    assert [entry["directory"] for entry in entries] == ["alpha", "zeta"]
    assert {entry["minority_count"] for entry in entries} == {6}


# ---------------------------------------------------------------------------
# P4: latent single-key sorts
# ---------------------------------------------------------------------------


def test_large_files_equal_size_order_by_path(tmp_path) -> None:
    later = _write_lines(tmp_path / "b_big.py", 600)
    earlier = _write_lines(tmp_path / "a_big.py", 600)

    entries, total = detect_large_files(
        tmp_path, lambda _path: [str(later), str(earlier)], threshold=500
    )

    assert total == 2
    assert {entry["file"] for entry in entries} == {str(later), str(earlier)}
    assert [entry["file"] for entry in entries] == [str(earlier), str(later)]


def test_complexity_equal_score_orders_by_path(tmp_path) -> None:
    content = "".join(["if True:\n"] * 20 + ["x = 1\n"] * 40)
    later = tmp_path / "b_complex.py"
    later.write_text(content, encoding="utf-8")
    earlier = tmp_path / "a_complex.py"
    earlier.write_text(content, encoding="utf-8")

    signals = [
        ComplexitySignal(name="conditionals", pattern=r"^if\b", weight=1, threshold=5)
    ]
    entries, total = detect_complexity(
        tmp_path,
        signals,
        lambda _path: [str(later), str(earlier)],
        threshold=10,
        min_loc=10,
    )

    assert total == 2
    assert [entry["score"] for entry in entries] == [15, 15]
    assert {entry["file"] for entry in entries} == {str(later), str(earlier)}
    assert [entry["file"] for entry in entries] == [str(earlier), str(later)]


def _god_class(name: str, file: str, loc: int = 500) -> ClassInfo:
    methods = [
        FunctionInfo(
            name=f"m_{i}", file=file, line=i, end_line=i + 5, loc=5, body="pass"
        )
        for i in range(12)
    ]
    return ClassInfo(name, file, 1, loc, methods, [], [], {})


def test_gods_equal_size_orders_by_file_then_name() -> None:
    rules = [
        GodRule(
            name="methods",
            description="methods",
            extract=lambda cls: len(cls.methods),
            threshold=10,
        ),
        GodRule(
            name="loc", description="LOC", extract=lambda cls: cls.loc, threshold=300
        ),
    ]
    classes = [
        _god_class("Zeta", "b.py"),
        _god_class("Zeta", "a.py"),
        _god_class("Alpha", "a.py"),
    ]

    entries, total = detect_gods(classes, rules)

    assert total == 3
    assert [(entry["file"], entry["name"]) for entry in entries] == [
        ("a.py", "Alpha"),
        ("a.py", "Zeta"),
        ("b.py", "Zeta"),
    ]

def test_gods_same_name_redefinition_orders_by_declaration_line() -> None:
    """``(file, name)`` is not an identity for a same-name redefinition.

    Two ``class Foo`` in one file at the same ``loc`` tie on ``(-loc, file,
    name)``, so the reported order followed class discovery order. The
    declaration line completes the key.
    """
    rules = [
        GodRule(
            name="methods",
            description="methods",
            extract=lambda cls: len(cls.methods),
            threshold=10,
        ),
        GodRule(
            name="loc", description="LOC", extract=lambda cls: cls.loc, threshold=300
        ),
    ]

    def _foo(line: int, method_count: int) -> ClassInfo:
        methods = [
            FunctionInfo(
                name=f"m_{i}", file="a.py", line=line + i, end_line=line + i + 5,
                loc=5, body="pass",
            )
            for i in range(method_count)
        ]
        return ClassInfo("Foo", "a.py", line, 500, methods, [], [], {})

    earlier = _foo(10, 12)
    later = _foo(400, 13)

    forward, _ = detect_gods([later, earlier], rules)
    backward, _ = detect_gods([earlier, later], rules)

    # The classes are distinguishable by method count, so the reported order is
    # observable. Pre-fix the tie followed input order and these differed.
    assert [entry["reasons"] for entry in forward] == [
        entry["reasons"] for entry in backward
    ]
    assert forward[0]["reasons"] == ["12 methods", "500 LOC"]
    assert forward[1]["reasons"] == ["13 methods", "500 LOC"]


def test_flat_dir_entries_tie_break_on_directory() -> None:
    entry = {
        "file_count": 20,
        "child_dir_count": 3,
        "combined_score": 29,
        "kind": "overload",
    }
    entries = [
        {**entry, "directory": "src/zeta"},
        {**entry, "directory": "src/alpha"},
        {**entry, "directory": "src/mid"},
    ]

    ordered = sort_entries(entries)

    assert [item["directory"] for item in ordered] == [
        "src/alpha",
        "src/mid",
        "src/zeta",
    ]
    assert {item["directory"] for item in ordered} == {
        item["directory"] for item in entries
    }


# ---------------------------------------------------------------------------
# dupes.py — pair orientation, representative choice, entry order
# ---------------------------------------------------------------------------


def _make_fn(
    name: str, file: str, body: str, line: int = 1, loc: int | None = None
) -> FunctionInfo:
    lines = body.strip().splitlines()
    actual_loc = loc if loc is not None else len(lines)
    normalized = "\n".join(line_text.strip() for line_text in lines)
    return FunctionInfo(
        name=name,
        file=file,
        line=line,
        end_line=line + actual_loc,
        loc=actual_loc,
        body=body,
        normalized=normalized,
        body_hash=hashlib.sha256(normalized.encode()).hexdigest(),
    )


def test_dupes_tied_similarity_picks_the_smallest_identity_pair() -> None:
    """Three exact copies tie at 1.0; the reported pair is identity-smallest.

    Pre-fix the first pair the iteration reached won, so ``fn_a``/``fn_b``
    followed the order ``functions`` arrived in.
    """
    body = "x = 1\ny = 2\nreturn x + y"
    forward = [
        _make_fn("foo", "a.py", body),
        _make_fn("foo", "b.py", body),
        _make_fn("foo", "c.py", body),
    ]
    reversed_input = list(reversed(forward))

    chosen = set()
    for functions in (forward, reversed_input):
        entries, total = detect_duplicates(functions)
        assert total == 3
        assert len(entries) == 1
        assert entries[0]["kind"] == "exact"
        assert entries[0]["similarity"] == 1.0
        assert entries[0]["cluster_size"] == 3
        chosen.add(
            (
                entries[0]["fn_a"]["file"],
                entries[0]["fn_a"]["name"],
                entries[0]["fn_b"]["file"],
                entries[0]["fn_b"]["name"],
            )
        )

    assert chosen == {("a.py", "foo", "b.py", "foo")}


def test_dupes_cluster_members_are_identity_ordered() -> None:
    """The reported cluster membership is ordered, not discovery-ordered."""
    body = "x = 1\ny = 2\nreturn x + y"
    functions = [
        _make_fn("foo", "c.py", body),
        _make_fn("foo", "b.py", body),
        _make_fn("foo", "a.py", body),
    ]

    entries, _total = detect_duplicates(functions)

    assert [member["file"] for member in entries[0]["cluster"]] == [
        "a.py",
        "b.py",
        "c.py",
    ]


def test_dupes_near_pair_orientation_is_independent_of_input_order() -> None:
    """Equal-LOC near duplicates: ``fn_a`` is the identity-smaller function.

    The ``large_idx`` sort broke loc ties by input order, which decided which
    member of the pair became ``fn_a``.
    """
    base_lines = [f"    result = compute_value_{i}(x, y, z)" for i in range(20)]
    modified = base_lines.copy()
    modified[19] = "    result = compute_value_19(x, y, w)"
    body_a = "\n".join(base_lines)
    body_b = "\n".join(modified)

    first = _make_fn("foo", "b.py", body_a, loc=20)
    second = _make_fn("bar", "a.py", body_b, loc=20)

    chosen = set()
    for functions in ([first, second], [second, first]):
        entries, _total = detect_duplicates(functions, threshold=0.8)
        assert len(entries) == 1
        assert entries[0]["kind"] == "near-duplicate"
        chosen.add(
            (
                entries[0]["fn_a"]["file"],
                entries[0]["fn_b"]["file"],
                entries[0]["similarity"],
            )
        )

    assert len(chosen) == 1
    assert next(iter(chosen))[:2] == ("a.py", "b.py")


def test_dupes_entry_order_ties_break_on_representative_pair() -> None:
    """Two equally similar, equally sized clusters order by representative.

    Pre-fix the tie followed cluster discovery order, so the ``c.py``/``d.py``
    cluster came first when it was discovered first.
    """
    body_one = "x = 1\ny = 2\nreturn x + y"
    body_two = "a = 10\nb = 20\nreturn a - b"
    functions = [
        _make_fn("foo", "c.py", body_two),
        _make_fn("foo", "d.py", body_two),
        _make_fn("foo", "a.py", body_one),
        _make_fn("foo", "b.py", body_one),
    ]

    entries, total = detect_duplicates(functions)

    assert total == 4
    assert [(entry["fn_a"]["file"], entry["fn_b"]["file"]) for entry in entries] == [
        ("a.py", "b.py"),
        ("c.py", "d.py"),
    ]
    assert {entry["similarity"] for entry in entries} == {1.0}
    assert {entry["cluster_size"] for entry in entries} == {2}

def test_dupe_issue_order_reaches_make_dupe_issues() -> None:
    """The state-facing claim: issue list order follows the entry sort.

    ``phase_dupes`` feeds ``detect_duplicates`` output straight into
    ``make_dupe_issues``, and ``upsert_issues`` inserts keys in that order, so
    this is the order that lands in ``state.json``. Both members are >=10 LOC so
    ``make_dupe_issues`` does not suppress the cluster.
    """
    body_one = "\n".join(f"value_{i} = {i}" for i in range(12))
    body_two = "\n".join(f"other_{i} = {i} * 2" for i in range(12))
    functions = [
        _make_fn("foo", "c.py", body_two),
        _make_fn("foo", "d.py", body_two),
        _make_fn("foo", "a.py", body_one),
        _make_fn("foo", "b.py", body_one),
    ]

    entries, total = detect_duplicates(functions)
    issues = make_dupe_issues(entries, lambda *_args, **_kwargs: None)

    assert total == 4
    assert [issue["file"] for issue in issues] == ["a.py", "c.py"]
    assert len({issue["id"] for issue in issues}) == 2
