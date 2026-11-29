"""Parse-cache path resolution for scans whose CWD is not the project root.

Discovery keys handed to the tree-sitter phases are project-root-relative
(``file_paths.rel``). Reading them as process-CWD-relative paths made every
read fail, the failure was swallowed, and every tree-sitter phase reported zero
findings — indistinguishable from a clean file.
"""

from __future__ import annotations

import contextlib

import pytest

from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.app.commands.scan.reporting.integrity_report import (
    _coverage_reduction_warnings,
)
from amussis.base.runtime_state import make_runtime_context, runtime_scope
from amussis.engine._scoring.state_coverage import (
    apply_scan_coverage_to_dimension_scores,
)
from amussis.languages._framework.registry.discovery import load_all
from amussis.languages._framework.treesitter import get_spec, is_available
from amussis.languages._framework.treesitter.analysis.extractors import _get_parser
from amussis.languages._framework.treesitter.imports.cache import (
    CONTAINMENT_REFUSAL_KIND,
    ParseTreeCache,
    current_parse_tree_cache,
    disable_parse_cache,
    enable_parse_cache,
    get_or_parse_tree,
)
from amussis.languages._framework.treesitter.imports.resolvers_scripts import (
    resolve_ruby_import,
)
from amussis.languages._framework.treesitter.phases import make_ast_smells_phase
from amussis.languages.framework import get_lang, make_lang_run

pytestmark = pytest.mark.skipif(
    not is_available(), reason="tree-sitter-language-pack not installed"
)

_JS_SOURCE = "function f() {\n  try { g(); } catch (e) {}\n}\n"
_JS_SPEC = get_spec("javascript")

@contextlib.contextmanager
def _scan(root):
    """Run a scan of ``root`` with the cache bound to the scanned tree."""
    runtime = make_runtime_context()
    runtime.project_root = root
    with runtime_scope(runtime):
        enable_parse_cache(root=root)
        try:
            yield runtime
        finally:
            disable_parse_cache()

def _split_tree(tmp_path, monkeypatch, filenames=("a.js",)):
    """Create a project root, chdir away from it, and return the root."""
    root = tmp_path / "root"
    root.mkdir()
    for name in filenames:
        # The parse cache returns the file's raw bytes; a default-newline write
        # would turn the fixture's LF into CRLF on Windows and every
        # ``== _JS_SOURCE.encode()`` assertion would fail for the fixture's
        # reason, not the cache's.
        (root / name).write_text(_JS_SOURCE, encoding="utf-8", newline="")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    return root

def _lang(files):
    return type(
        "FakeLang",
        (),
        {
            "name": "javascript",
            "file_finder": staticmethod(lambda _path: list(files)),
            "detector_coverage": {},
            "coverage_warnings": [],
            # Required protocol member: the phases read it to reduce the
            # scanned population to production files.
            "zone_map": None,
        },
    )()

def _run_ast_smells(root, lang):
    phase = make_ast_smells_phase(_JS_SPEC)
    with _scan(root):
        return phase.run(root, lang)

# ── Criterion 1: the read resolves against the project root ───

def test_relative_key_is_read_from_project_root_not_cwd(tmp_path, monkeypatch):
    root = _split_tree(tmp_path, monkeypatch)
    parser, _language = _get_parser("javascript")

    with _scan(root):
        parsed = get_or_parse_tree("a.js", parser, "javascript")

        assert parsed is not None
        assert parsed[0] == _JS_SOURCE.encode()
        assert current_parse_tree_cache().read_failures() == {}

def test_absolute_key_still_resolves_against_the_project_root(tmp_path, monkeypatch):
    root = _split_tree(tmp_path, monkeypatch)
    parser, _language = _get_parser("javascript")

    with _scan(root):
        parsed = get_or_parse_tree(str(root / "a.js"), parser, "javascript")

        assert parsed is not None
        assert parsed[0] == _JS_SOURCE.encode()

def test_cache_resolves_against_its_own_runtime_not_the_ambient_one(
    tmp_path, monkeypatch
):
    """A cache handed to an explicit runtime must not borrow the ambient root."""
    root = _split_tree(tmp_path, monkeypatch)
    parser, _language = _get_parser("javascript")
    ambient = make_runtime_context()
    explicit = make_runtime_context()
    explicit.project_root = root

    with runtime_scope(ambient):
        cache = current_parse_tree_cache(runtime=explicit)
        cache.enable()
        try:
            parsed = cache.get_or_parse("a.js", parser, "javascript")
        finally:
            cache.disable()

    assert parsed is not None
    assert parsed[0] == _JS_SOURCE.encode()

# ── Criterion 2: a real parse finds real findings ─────────────

def test_phase_finds_findings_when_cwd_is_not_project_root(tmp_path, monkeypatch):
    root = _split_tree(tmp_path, monkeypatch)
    lang = _lang(["a.js"])

    issues, _potentials = _run_ast_smells(root, lang)

    assert len(issues) == 1
    assert issues[0]["detector"] == "smells"
    assert "empty_catch::2" in issues[0]["id"]

# ── Cache key: one file means one parse ───────────────────────

def test_absolute_and_relative_spellings_share_one_parse(tmp_path, monkeypatch):
    root = _split_tree(tmp_path, monkeypatch)
    parser, _language = _get_parser("javascript")

    with _scan(root):
        cache = current_parse_tree_cache()
        relative = cache.get_or_parse("a.js", parser, "javascript")
        absolute = cache.get_or_parse(str(root / "a.js"), parser, "javascript")

        assert relative is not None
        assert absolute is not None
        assert relative[1] is absolute[1]
        assert len(cache._trees) == 1

def test_symlink_and_real_path_share_one_parse(tmp_path, monkeypatch):
    root = _split_tree(tmp_path, monkeypatch)
    (root / "link.js").symlink_to(root / "a.js")
    parser, _language = _get_parser("javascript")

    with _scan(root):
        cache = current_parse_tree_cache()
        direct = cache.get_or_parse("a.js", parser, "javascript")
        via_link = cache.get_or_parse("link.js", parser, "javascript")

        assert direct is not None
        assert via_link is not None
        assert direct[1] is via_link[1]
        assert len(cache._trees) == 1

def test_distinct_grammars_still_parse_separately(tmp_path, monkeypatch):
    """Normalising the key must not collapse different grammars of one file."""
    root = _split_tree(tmp_path, monkeypatch)
    js_parser, _language = _get_parser("javascript")
    ts_parser, _language = _get_parser("typescript")

    with _scan(root):
        cache = current_parse_tree_cache()
        cache.get_or_parse("a.js", js_parser, "javascript")
        cache.get_or_parse("a.js", ts_parser, "typescript")

        assert len(cache._trees) == 2

# ── Criterion 3: an unreadable file is not a clean file ───────

def test_unreadable_file_becomes_a_coverage_gap_in_persisted_state(
    tmp_path, monkeypatch
):
    root = _split_tree(tmp_path, monkeypatch)
    lang = _lang(["missing.js"])

    issues, _potentials = _run_ast_smells(root, lang)

    assert issues == []
    record = lang.detector_coverage["treesitter_parse"]
    assert record["status"] == "reduced"
    assert record["reason"] == "unreadable_file"
    assert "1 file could not be read" in record["summary"]
    assert str(root / "missing.js") in record["summary"]

    state: dict = {}
    persist_scan_coverage(state, lang)

    coverage = state["scan_coverage"]["javascript"]
    assert coverage["status"] == "reduced"
    assert coverage["confidence"] == 0.5
    assert coverage["detectors"]["treesitter_parse"]["reason"] == "unreadable_file"
    assert coverage["warnings"][0]["reason"] == "unreadable_file"
    reported = _coverage_reduction_warnings(state, lang)
    assert any("treesitter_parse" in line and "missing.js" in line for line in reported)

def test_real_lang_run_carries_the_gap_into_persisted_state(tmp_path, monkeypatch):
    """The production runtime object, not a stub, must carry the record."""
    root = _split_tree(tmp_path, monkeypatch)
    load_all()
    lang = make_lang_run(get_lang("javascript"))
    lang.file_finder = lambda _path: ["missing.js"]

    with _scan(root):
        issues, _potentials = make_ast_smells_phase(_JS_SPEC).run(root, lang)

    assert issues == []
    assert lang.detector_coverage["treesitter_parse"]["reason"] == "unreadable_file"
    assert lang.coverage_warnings[0]["detector"] == "treesitter_parse"

    state: dict = {}
    persist_scan_coverage(state, lang)

    coverage = state["scan_coverage"]["javascript"]
    assert coverage["detectors"]["treesitter_parse"]["status"] == "reduced"
    assert coverage["warnings"][0]["reason"] == "unreadable_file"

def test_gap_reaches_the_score_integrity_surface(tmp_path, monkeypatch):
    """`score_confidence` is what the scan prints as reduced confidence."""
    root = _split_tree(tmp_path, monkeypatch)
    lang = _lang(["missing.js"])

    _run_ast_smells(root, lang)
    state: dict = {}
    persist_scan_coverage(state, lang)
    apply_scan_coverage_to_dimension_scores(
        state, dimension_scores={"AST smells": {"detectors": {"smells": {}}}}
    )

    confidence = state["score_confidence"]
    assert confidence["status"] == "reduced"
    assert confidence["confidence"] == 0.5
    assert [entry["detector"] for entry in confidence["detectors"]] == [
        "treesitter_parse"
    ]

def test_readable_scan_records_no_coverage_gap(tmp_path, monkeypatch):
    root = _split_tree(tmp_path, monkeypatch)
    lang = _lang(["a.js"])

    _run_ast_smells(root, lang)

    assert lang.detector_coverage == {}

def test_repeated_phase_run_does_not_double_count_the_same_file(
    tmp_path, monkeypatch
):
    root = _split_tree(tmp_path, monkeypatch)
    lang = _lang(["missing.js"])

    _run_ast_smells(root, lang)
    _run_ast_smells(root, lang)

    summary = lang.detector_coverage["treesitter_parse"]["summary"]
    assert summary.count("could not be read") == 1
    assert summary.count("missing.js") == 1

def test_a_later_drain_keeps_its_own_batch(tmp_path, monkeypatch):
    root = _split_tree(tmp_path, monkeypatch)

    files = ["missing_one.js"]
    lang = _lang(files)
    _run_ast_smells(root, lang)
    files[:] = ["missing_two.js"]
    _run_ast_smells(root, lang)

    # Each phase drains the failures recorded since the previous drain; the
    # merged record must name both files rather than drop the second batch.
    merged = lang.detector_coverage["treesitter_parse"]
    assert "missing_one.js" in merged["summary"]
    assert "missing_two.js" in merged["summary"]

def test_cache_records_the_error_kind_and_take_clears_it(tmp_path):
    # A cache reads inside the project root it resolves against; root it here so
    # the missing file reaches the read and exercises the OSError channel rather
    # than the containment refusal.
    runtime = make_runtime_context()
    runtime.project_root = tmp_path
    cache = ParseTreeCache(runtime)
    cache.enable()
    parser, _language = _get_parser("javascript")
    missing = str((tmp_path / "gone.js").resolve())

    assert cache.get_or_parse(missing, parser, "javascript") is None
    assert cache.read_failures() == {missing: "FileNotFoundError"}

    assert cache.take_read_failures() == {missing: "FileNotFoundError"}
    assert cache.read_failures() == {}

# ── Containment: resolver output cannot leave the scanned tree ───
#
# Import text is repository-controlled, so a resolver can answer with a path
# outside the scanned tree (``require_relative "../../../x"``) or an absolute
# one (``require "/somewhere/else.rb"``). Before the cache guarded the read,
# either spelling made the scanner open arbitrary readable files on the
# operator's machine, and the file was counted as an analysed file.

def _ruby_tree_with_an_outside_module(tmp_path):
    root = tmp_path / "root"
    (root / "lib").mkdir(parents=True)
    (root / "lib" / "main.rb").write_text("require_relative './helpers'\n")
    (root / "lib" / "helpers.rb").write_text("def helper\n  1\nend\n")
    outside = tmp_path / "outside" / "evil.rb"
    outside.parent.mkdir()
    outside.write_text("def evil\n  system('id')\nend\n")
    return root, outside

@pytest.mark.parametrize("style", ["relative", "absolute"])
def test_import_text_that_leaves_the_tree_is_refused_and_recorded(tmp_path, style):
    root, outside = _ruby_tree_with_an_outside_module(tmp_path)
    parser, _language = _get_parser("ruby")
    import_text = "../../outside/evil.rb" if style == "relative" else str(outside)

    # The resolver's job is to answer; the containment decision belongs to the
    # single read choke point, so the resolver still returns the escape path.
    resolved = resolve_ruby_import(import_text, str(root / "lib" / "main.rb"), str(root))
    assert resolved == str(outside.resolve())

    with _scan(root):
        parsed = get_or_parse_tree(resolved, parser, "ruby")
        failures = current_parse_tree_cache().read_failures()

    assert parsed is None, "the escape target's bytes must not be read"
    assert failures == {str(outside.resolve()): CONTAINMENT_REFUSAL_KIND}

def test_in_tree_relative_and_absolute_imports_still_resolve(tmp_path):
    root, _outside = _ruby_tree_with_an_outside_module(tmp_path)
    parser, _language = _get_parser("ruby")
    relative = resolve_ruby_import("./helpers", str(root / "lib" / "main.rb"), str(root))
    absolute = resolve_ruby_import(
        str(root / "lib" / "helpers.rb"), str(root / "lib" / "main.rb"), str(root)
    )

    with _scan(root):
        relative_parsed = get_or_parse_tree(relative, parser, "ruby")
        absolute_parsed = get_or_parse_tree(absolute, parser, "ruby")
        failures = current_parse_tree_cache().read_failures()

    expected = (root / "lib" / "helpers.rb").read_bytes()
    assert relative_parsed is not None
    assert absolute_parsed is not None
    assert relative_parsed[0] == expected
    assert absolute_parsed[0] == expected
    assert failures == {}

def test_project_root_reached_through_a_symlink_is_not_refused(tmp_path):
    """Containment is judged on resolved paths, so a linked root still reads."""
    root, _outside = _ruby_tree_with_an_outside_module(tmp_path)
    linked_root = tmp_path / "linked-root"
    linked_root.symlink_to(root, target_is_directory=True)
    parser, _language = _get_parser("ruby")

    with _scan(linked_root):
        parsed = get_or_parse_tree("lib/helpers.rb", parser, "ruby")
        failures = current_parse_tree_cache().read_failures()

    assert parsed is not None
    assert parsed[0] == (root / "lib" / "helpers.rb").read_bytes()
    assert failures == {}

def test_bound_scan_root_wins_over_the_process_root(tmp_path):
    """A scan of another tree must not be judged against the operator's checkout.

    ``scan --path /tmp/fixture`` run from a checkout leaves the process root at
    the checkout. Binding ``runtime.path`` at ``enable_parse_cache`` makes the
    boundary the tree read; without it, every fixture file is refused.
    """
    root, outside = _ruby_tree_with_an_outside_module(tmp_path)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    parser, _language = _get_parser("ruby")

    runtime = make_runtime_context()
    runtime.project_root = checkout
    with runtime_scope(runtime):
        enable_parse_cache(root=root)
        try:
            inside = get_or_parse_tree(
                str(root / "lib" / "helpers.rb"), parser, "ruby"
            )
            escaped = get_or_parse_tree(str(outside), parser, "ruby")
            failures = current_parse_tree_cache().read_failures()
        finally:
            disable_parse_cache()

    assert inside is not None
    assert inside[0] == (root / "lib" / "helpers.rb").read_bytes()
    assert escaped is None
    assert failures == {str(outside.resolve()): CONTAINMENT_REFUSAL_KIND}


def test_phase_publishes_the_refusal_as_a_coverage_gap(tmp_path):
    """A refused read is "not analysed", never a clean file, and it is reported."""
    root, outside = _ruby_tree_with_an_outside_module(tmp_path)
    lang = _lang(["../outside/evil.rb"])

    issues, potentials = _run_ast_smells(root, lang)

    assert issues == []
    # The refused file charges no check: the denominator is the parsed
    # population, not the length of the file list.
    assert potentials == {}
    record = lang.detector_coverage["treesitter_parse"]
    assert record["status"] == "reduced"
    assert record["reason"] == "unreadable_file"
    assert CONTAINMENT_REFUSAL_KIND in record["summary"]
    assert str(outside.resolve()) in record["summary"]
    assert lang.coverage_warnings[0]["detector"] == "treesitter_parse"
