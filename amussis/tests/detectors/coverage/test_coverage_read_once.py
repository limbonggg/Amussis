"""Each physical file is read at most once per ``detect_test_coverage`` pass.

Measured on current code, one coverage pass re-read its population: a no-tests
scan read one scorable production file six times (``loc_count`` in discovery,
``testable_logic``, ``loc_count`` for the potential sum, ``inline_tests``,
``loc_count`` in issue generation, ``runtime_entrypoint``), and a scan with
tests read the production file five to six times plus its test file three
times (import parsing, quality analysis, import parsing again for issue
generation). One pass per scan per language, with n = repository file count,
unbounded, makes every re-read a constant multiplier on the whole tree; the
budget is <= 1 content read per file per pass.

The fix is a pass-scoped read store: active only while ``detect_test_coverage``
runs, keyed by resolved path, holding success and failure results alike. It
lives and dies with the pass, so a file rewritten between sequential passes is
re-read, reads outside a detector pass stay live, and a stored failure still
logs and warns under each context that asks for it.
"""

from __future__ import annotations

import logging
from collections import Counter
from pathlib import Path

import pytest

from amussis.base.discovery.file_paths import rel_to_project
from amussis.engine.contracts.zones import FileZoneMap, Zone, ZoneRule
from amussis.engine.detectors.test_coverage import io as io_mod
from amussis.engine.detectors.test_coverage.detector import detect_test_coverage
from amussis.engine.detectors.test_coverage.io import (
    clear_coverage_read_warning_cache_for_tests,
    read_coverage_file,
    track_coverage_read_loss,
)

PROD_CONTENT = "def main():\n    pass\n" + "# code\n" * 13  # 15 lines


def _make_zone_map(file_list: list[str]) -> FileZoneMap:
    """Mirror the production zone rules; keys are project-relative."""
    rules = [
        ZoneRule(Zone.TEST, ["test_", ".test.", ".spec.", "/tests/", "/__tests__/"])
    ]
    return FileZoneMap(file_list, rules, rel_fn=rel_to_project)


@pytest.fixture(autouse=True)
def _reset_read_warning_cache():
    clear_coverage_read_warning_cache_for_tests()
    yield
    clear_coverage_read_warning_cache_for_tests()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project root the scan does not stand in, like ``amussis --path``."""
    root = tmp_path / "proj"
    root.mkdir(parents=True)
    root = root.resolve()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.chdir(outside)
    return root


@pytest.fixture
def read_counter(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Count every real ``Path.read_text`` call by path; no content is faked."""
    calls: list[str] = []
    real_read_text = Path.read_text

    def counting_read_text(self: Path, *args, **kwargs):
        calls.append(str(self))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    return calls


# ── One pass, one read (detector level) ────────────────────────────────────

def test_a_no_tests_pass_reads_each_production_file_once(
    project: Path, read_counter: list[str]
) -> None:
    """A no-tests scan counted six reads of the same file; the budget is one."""
    (project / "app.py").write_text(PROD_CONTENT, encoding="utf-8")
    zone_map = _make_zone_map(["app.py"])
    graph = {"app.py": {"imports": set(), "importer_count": 0}}

    entries, potential = detect_test_coverage(graph, zone_map, "python")

    app_reads = Counter(read_counter)[str(project / "app.py")]
    assert app_reads == 1, f"expected 1 read of app.py, saw {app_reads}"
    # Results are preserved: the file still scores and reports as untested.
    assert potential == 4
    assert [e["detail"]["kind"] for e in entries] == ["untested_module"]


def test_a_pass_with_tests_reads_production_and_test_files_once_each(
    project: Path, read_counter: list[str]
) -> None:
    """With tests, production counted 5-6 reads and its test file 3; budget one each."""
    (project / "app.py").write_text(PROD_CONTENT, encoding="utf-8")
    (project / "tests").mkdir()
    test_rel = "tests/test_app.py"
    (project / test_rel).write_text(
        "import app\n\n"
        "def test_main():\n"
        "    assert True\n"
        "    assert True\n"
        "    assert True\n",
        encoding="utf-8",
    )
    zone_map = _make_zone_map(["app.py", test_rel])
    graph = {
        "app.py": {"imports": set(), "importer_count": 0},
        test_rel: {"imports": {"app.py"}},
    }

    entries, potential = detect_test_coverage(graph, zone_map, "python")

    counts = Counter(read_counter)
    app_reads = counts[str(project / "app.py")]
    test_reads = counts[str(project / test_rel)]
    assert app_reads == 1, f"expected 1 read of app.py, saw {app_reads}"
    assert test_reads == 1, f"expected 1 read of test_app.py, saw {test_reads}"
    # Results are preserved: the direct test still clears the untested finding.
    assert potential == 4
    assert [
        e for e in entries if e["detail"]["kind"] in ("untested_module", "untested_critical")
    ] == []


def test_a_file_rewritten_between_passes_is_reread(
    project: Path, read_counter: list[str]
) -> None:
    """The store dies with the pass: pass two must see the new content."""
    (project / "app.py").write_text(PROD_CONTENT, encoding="utf-8")
    zone_map = _make_zone_map(["app.py"])
    graph = {"app.py": {"imports": set(), "importer_count": 0}}

    first_entries, first_potential = detect_test_coverage(graph, zone_map, "python")
    first_reads = Counter(read_counter)[str(project / "app.py")]

    (project / "app.py").write_text("def main():\n    pass\n" + "# code\n" * 38, encoding="utf-8")
    read_counter.clear()
    second_entries, second_potential = detect_test_coverage(graph, zone_map, "python")
    second_reads = Counter(read_counter)[str(project / "app.py")]

    assert first_potential == 4
    assert first_reads == 1
    # A fresh store per pass: the rewrite is observed, at the same budget.
    assert second_potential == 6
    assert second_entries[0]["detail"]["loc"] == 40
    assert second_reads == 1, f"expected 1 re-read of app.py, saw {second_reads}"


# ── Failure semantics survive the store ────────────────────────────────────

def test_invalid_utf8_fails_the_pass_and_lowers_read_loss_confidence(
    project: Path, read_counter: list[str]
) -> None:
    """A decode failure is still a failure — never ``errors=replace`` content."""
    (project / "app.py").write_bytes(b"\xff\xfe\x00 not utf-8\n" * 5)
    zone_map = _make_zone_map(["app.py"])
    graph = {"app.py": {"imports": set(), "importer_count": 0}}

    with track_coverage_read_loss() as loss:
        entries, potential = detect_test_coverage(graph, zone_map, "python")

    assert entries == []
    assert potential == 0
    assert loss.failures == {str(project / "app.py"): "UnicodeDecodeError"}
    assert loss.confidence == 0.0
    app_reads = Counter(read_counter)[str(project / "app.py")]
    assert app_reads == 1, f"expected 1 read of app.py, saw {app_reads}"


def test_a_stored_failure_still_logs_and_warns_for_every_context(
    project: Path, read_counter: list[str], caplog, capsys
) -> None:
    """Reusing a stored failure must not silence the per-context diagnostics.

    In one pass the same file is asked for under several contexts (``loc_count``,
    ``testable_logic``, ...). Each ask used to re-read and therefore re-log and
    re-warn under its own context; the stored-failure path must do the same.
    """
    (project / "pkg").mkdir()
    (project / "pkg" / "bad.py").write_bytes(b"\xff\xfe\x00 not utf-8\n")
    bad_rel = "pkg/bad.py"

    from amussis.engine.detectors.test_coverage.io import coverage_read_scope

    with caplog.at_level(
        logging.DEBUG, logger="amussis.engine.detectors.test_coverage.io"
    ):
        with coverage_read_scope():
            first = read_coverage_file(bad_rel, context="loc_count")
            second = read_coverage_file(bad_rel, context="testable_logic")

    assert first.ok is False
    assert first.error_kind == "UnicodeDecodeError"
    assert second.ok is False
    assert second.error_kind == first.error_kind
    assert second.error_message == first.error_message

    messages = [record.getMessage() for record in caplog.records]
    assert any("loc_count read pkg/bad.py" in m for m in messages)
    assert any("testable_logic read pkg/bad.py" in m for m in messages)

    stderr = capsys.readouterr().err
    assert "loc_count" in stderr and "bad.py" in stderr
    assert "testable_logic" in stderr and "bad.py" in stderr

    assert len(read_counter) == 1, "a stored failure must not re-read the file"


# ── Store mechanics ────────────────────────────────────────────────────────

def test_reads_inside_a_pass_scope_hit_the_store(project: Path, read_counter) -> None:
    """One file, several heuristic asks, one physical read."""
    (project / "pkg").mkdir()
    (project / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")

    from amussis.engine.detectors.test_coverage.io import coverage_read_scope

    with coverage_read_scope():
        first = read_coverage_file("pkg/a.py", context="loc_count")
        second = read_coverage_file("pkg/a.py", context="inline_tests")

    assert first.content == second.content == "def a():\n    return 1\n"
    assert Counter(read_counter)[str(project / "pkg" / "a.py")] == 1


def test_reads_outside_a_pass_scope_are_never_cached(project: Path, read_counter) -> None:
    """No process-global cache: call sites outside a detector pass stay live."""
    (project / "pkg").mkdir()
    (project / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")

    read_coverage_file("pkg/a.py", context="loc_count")
    read_coverage_file("pkg/a.py", context="loc_count")

    assert Counter(read_counter)[str(project / "pkg" / "a.py")] == 2
    assert io_mod._ACTIVE_READ_STORE.get() is None


def test_a_nested_pass_scope_does_not_leak_stale_content(
    project: Path, read_counter
) -> None:
    """An inner pass sees fresh content; the outer pass keeps its own store."""
    (project / "pkg").mkdir()
    a_path = project / "pkg" / "a.py"
    a_path.write_text("def a():\n    return 1\n", encoding="utf-8")

    from amussis.engine.detectors.test_coverage.io import coverage_read_scope

    with coverage_read_scope():
        outer_first = read_coverage_file("pkg/a.py", context="loc_count")
        a_path.write_text("def b():\n    return 2\n", encoding="utf-8")
        with coverage_read_scope():
            inner = read_coverage_file("pkg/a.py", context="loc_count")
        outer_after = read_coverage_file("pkg/a.py", context="loc_count")

    assert outer_first.content == outer_after.content == "def a():\n    return 1\n"
    assert "def b()" in inner.content
    assert Counter(read_counter)[str(a_path)] == 2


def test_the_pass_scope_is_released_when_the_body_raises(project: Path) -> None:
    """A crashing pass must not leave a store attached to the process."""
    from amussis.engine.detectors.test_coverage.io import coverage_read_scope

    with pytest.raises(RuntimeError):
        with coverage_read_scope():
            read_coverage_file("pkg/gone.py", context="loc_count")
            raise RuntimeError("pass exploded")

    assert io_mod._ACTIVE_READ_STORE.get() is None

# ── Language hooks must route their reads through the pass ─────────────────

def _reads_of(counts: Counter[str], rel: str) -> int:
    """Count physical reads whose recorded path ends with the relative name."""
    return sum(
        n for path, n in counts.items() if path.replace("\\", "/").endswith(rel)
    )

@pytest.fixture
def project_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project root the scan stands in, so the hooks' raw relative reads
    (``Path(filepath).read_text`` without the store's anchoring) really hit
    the files instead of failing silently on a foreign working directory."""
    root = tmp_path / "proj"
    root.mkdir(parents=True)
    root = root.resolve()
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.chdir(root)
    return root

def test_a_package_import_pass_reads_each_file_once(
    project_cwd: Path, read_counter: list[str]
) -> None:
    """``from pkg.mod import run`` re-read mod.py once per resolved spec.

    Every resolved import spec re-enters the barrel-re-export hook, whose
    direct ``Path.read_text`` bypassed the pass store: four hook reads on top
    of the store's one. The budget is one physical read per file per pass.
    """
    (project_cwd / "pkg").mkdir()
    (project_cwd / "pkg" / "mod.py").write_text(
        "def run():\n    return 1\n\n\ndef helper():\n    return 2\n" + "# code\n" * 10,
        encoding="utf-8",
    )
    (project_cwd / "tests").mkdir()
    test_rel_1 = "tests/test_mod.py"
    test_rel_2 = "tests/test_mod_extra.py"
    (project_cwd / test_rel_1).write_text(
        "import pkg.mod\n\nfrom pkg.mod import run\n\n\ndef test_run():\n    assert True\n",
        encoding="utf-8",
    )
    (project_cwd / test_rel_2).write_text(
        "from pkg.mod import run\nfrom pkg.mod import helper\n\n\ndef test_run():\n    assert True\n",
        encoding="utf-8",
    )
    zone_map = _make_zone_map(["pkg/mod.py", test_rel_1, test_rel_2])
    graph = {
        "pkg/mod.py": {"imports": set(), "importer_count": 0},
        test_rel_1: {"imports": {"pkg/mod.py"}},
        test_rel_2: {"imports": {"pkg/mod.py"}},
    }

    entries, potential = detect_test_coverage(graph, zone_map, "python")

    counts = Counter(read_counter)
    mod_reads = _reads_of(counts, "pkg/mod.py")
    assert mod_reads == 1, f"expected 1 read of pkg/mod.py, saw {mod_reads}"
    assert _reads_of(counts, test_rel_1) == 1
    assert _reads_of(counts, test_rel_2) == 1
    # Results preserved: the import-mapped module still clears the finding.
    assert potential == 4
    assert [
        e for e in entries if e["detail"]["kind"] in ("untested_module", "untested_critical")
    ] == []

def _counting_reader(reads: list[str]):
    def read_text_fn(filepath: str) -> str | None:
        reads.append(filepath)
        return Path(filepath).read_text(encoding="utf-8")

    return read_text_fn

def test_cxx_header_symbols_are_reread_after_rewrite(tmp_path: Path) -> None:
    """The ``@cache`` on the cxx helpers served stale symbols across passes."""
    from amussis.languages.cxx import test_coverage as cxx_tc

    header = tmp_path / "widget.h"
    header.write_text("struct Alpha;\n", encoding="utf-8")
    assert "Alpha" in cxx_tc._declared_header_symbols(str(header))

    header.write_text("struct Beta;\n", encoding="utf-8")
    symbols = cxx_tc._declared_header_symbols(str(header))
    assert "Beta" in symbols, "a rewritten header must be re-read"
    assert "Alpha" not in symbols

def test_cxx_resolve_import_spec_routes_through_injected_reader(
    tmp_path: Path,
) -> None:
    from amussis.languages.cxx import test_coverage as cxx_tc

    header = tmp_path / "widget.h"
    header.write_text("void alpha(void);\n", encoding="utf-8")
    test_file = tmp_path / "test_widget.c"
    test_file.write_text(
        '#include "widget.h"\n\nint main(void) {\n    alpha();\n    return 0;\n}\n',
        encoding="utf-8",
    )
    reads: list[str] = []

    resolved = cxx_tc.resolve_import_spec(
        "widget.h",
        str(test_file),
        {str(header), str(tmp_path / "widget.c")},
        read_text_fn=_counting_reader(reads),
    )

    assert resolved is not None
    assert sorted(reads) == sorted({str(header), str(test_file)})

def test_rust_expand_direct_targets_routes_through_injected_reader(
    tmp_path: Path,
) -> None:
    from amussis.languages.rust import test_coverage as rust_tc

    (tmp_path / "a.rs").write_text('include!("b.rs");\n', encoding="utf-8")
    (tmp_path / "b.rs").write_text("pub fn b() {}\n", encoding="utf-8")
    reads: list[str] = []

    expanded = rust_tc.expand_direct_test_targets(
        {str(tmp_path / "a.rs")},
        {str(tmp_path / "a.rs"), str(tmp_path / "b.rs")},
        read_text_fn=_counting_reader(reads),
    )

    assert any(str(p).endswith("b.rs") for p in expanded)
    assert Counter(reads)[str(tmp_path / "a.rs")] == 1
    assert Counter(reads)[str(tmp_path / "b.rs")] == 1

def test_rust_barrel_reexports_routes_through_injected_reader(
    tmp_path: Path,
) -> None:
    from amussis.languages.rust import test_coverage as rust_tc

    lib = tmp_path / "lib.rs"
    lib.write_text("pub mod foo;\n", encoding="utf-8")
    reads: list[str] = []

    rust_tc.resolve_barrel_reexports(
        str(lib),
        {str(lib), str(tmp_path / "foo.rs")},
        read_text_fn=_counting_reader(reads),
    )

    assert reads == [str(lib)]

def test_dart_barrel_reexports_routes_through_injected_reader(
    tmp_path: Path,
) -> None:
    from amussis.languages.dart import test_coverage as dart_tc

    (tmp_path / "pubspec.yaml").write_text("name: demo\n", encoding="utf-8")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "foo.dart").write_text("class Foo {}\n", encoding="utf-8")
    barrel = tmp_path / "lib" / "barrel.dart"
    barrel.write_text("export 'foo.dart';\n", encoding="utf-8")
    reads: list[str] = []

    targets = dart_tc.resolve_barrel_reexports(
        str(barrel),
        {str(tmp_path / "lib" / "foo.dart")},
        read_text_fn=_counting_reader(reads),
    )

    assert any(str(p).endswith("foo.dart") for p in targets)
    assert reads == [str(barrel)]

def test_javascript_barrel_reexports_routes_through_injected_reader(
    project: Path,
) -> None:
    from amussis.languages.javascript import test_coverage as js_tc

    (project / "src").mkdir()
    (project / "src" / "foo.js").write_text("export default 1;\n", encoding="utf-8")
    barrel = project / "src" / "barrel.js"
    barrel.write_text('export * from "./foo.js";\n', encoding="utf-8")
    reads: list[str] = []

    targets = js_tc.resolve_barrel_reexports(
        str(barrel),
        {str(project / "src" / "foo.js")},
        read_text_fn=_counting_reader(reads),
    )

    assert [Path(p).name for p in targets] == ["foo.js"]
    assert reads == [str(barrel)]

def test_typescript_barrel_reexports_routes_through_injected_reader(
    project: Path,
) -> None:
    from amussis.languages.typescript import test_coverage as ts_tc

    (project / "src").mkdir()
    (project / "src" / "foo.ts").write_text("export default 1;\n", encoding="utf-8")
    barrel = project / "src" / "barrel.ts"
    barrel.write_text('export * from "./foo";\n', encoding="utf-8")
    reads: list[str] = []

    targets = ts_tc.resolve_barrel_reexports(
        str(barrel),
        {str(project / "src" / "foo.ts")},
        read_text_fn=_counting_reader(reads),
    )

    assert [Path(p).name for p in targets] == ["foo.ts"]
    assert reads == [str(barrel)]

def test_gdscript_barrel_reexports_routes_through_injected_reader(
    tmp_path: Path,
) -> None:
    from amussis.languages.gdscript import test_coverage as gds_tc

    (tmp_path / "foo.gd").write_text("extends Node\n", encoding="utf-8")
    barrel = tmp_path / "barrel.gd"
    barrel.write_text('const Foo = preload("res://foo.gd")\n', encoding="utf-8")
    reads: list[str] = []

    targets = gds_tc.resolve_barrel_reexports(
        str(barrel),
        {str(tmp_path / "foo.gd")},
        read_text_fn=_counting_reader(reads),
    )

    assert [Path(p).name for p in targets] == ["foo.gd"]
    assert reads == [str(barrel)]

def test_gdscript_class_index_is_scoped_to_the_injected_reader(
    tmp_path: Path,
) -> None:
    """One reader = one pass: the index is memoized per pass, never across."""
    from amussis.languages.gdscript import test_coverage as gds_tc

    hero = tmp_path / "hero.gd"
    hero.write_text("class_name Hero\nextends Node\n", encoding="utf-8")
    production = {str(hero)}

    reads_one: list[str] = []
    reader_one = _counting_reader(reads_one)
    resolved = gds_tc.resolve_import_spec(
        "Hero",
        str(tmp_path / "test_hero.gd"),
        production,
        read_text_fn=reader_one,
    )
    assert resolved == str(hero)
    assert reads_one == [str(hero)]

    # Same reader (same pass): the index holds, the file is not re-read.
    gds_tc.resolve_import_spec(
        "Hero",
        str(tmp_path / "test_hero.gd"),
        production,
        read_text_fn=reader_one,
    )
    assert reads_one == [str(hero)]

    # A new reader (new pass) re-reads: a rewritten class_name is observed.
    hero.write_text("class_name Villain\nextends Node\n", encoding="utf-8")
    reads_two: list[str] = []
    resolved = gds_tc.resolve_import_spec(
        "Hero",
        str(tmp_path / "test_hero.gd"),
        production,
        read_text_fn=_counting_reader(reads_two),
    )
    assert resolved is None
    assert reads_two == [str(hero)]
