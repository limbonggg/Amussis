"""Tests for Python-specific static test coverage mapping."""

import random
import re
import time
from pathlib import Path

import amussis.languages.python._test_coverage_paths as py_paths
import amussis.languages.python.test_coverage as py_tc
from amussis.languages.python._test_coverage_paths import (
    PY_IMPORT_MODULE_RE,
    _match_production_candidate,
    _ProductionPathIndex,
)
from amussis.languages.python.test_coverage import (
    extract_dynamic_import_specs,
    parse_test_import_specs,
    promote_owner_covered_files,
    resolve_barrel_reexports,
    resolve_import_spec,
)


def test_resolve_import_spec_finds_unique_repository_source_root() -> None:
    production_files = {
        "backend/app/routers/alignment.py",
        "backend/app/services/sync_fix.py",
    }

    assert (
        resolve_import_spec(
            "app.routers.alignment",
            "backend/tests/test_alignment_router.py",
            production_files,
        )
        == "backend/app/routers/alignment.py"
    )
    assert (
        resolve_import_spec(
            "app.services.sync_fix",
            "backend/tests/test_sync_fix_service.py",
            production_files,
        )
        == "backend/app/services/sync_fix.py"
    )


def test_resolve_import_spec_rejects_ambiguous_source_roots() -> None:
    production_files = {
        "backend/app/services/sync_fix.py",
        "legacy/app/services/sync_fix.py",
    }

    assert (
        resolve_import_spec(
            "app.services.sync_fix",
            "tests/test_sync_fix_service.py",
            production_files,
        )
        is None
    )


def test_parse_test_import_specs_finds_dynamic_python_script_targets() -> None:
    content = """
import importlib.util
import runpy
from pathlib import Path

WORKER_PATH = Path(__file__).parents[1] / "cli" / "sync_worker.py"
spec = importlib.util.spec_from_file_location("sync_worker_test", WORKER_PATH)
runpy.run_path(str(Path(__file__).parents[2] / "launch.py"))
"""

    specs = parse_test_import_specs(content, "")

    assert "sync_worker.py" in specs
    assert "launch.py" in specs


def test_parse_test_import_specs_preserves_dynamic_script_path_suffix() -> None:
    content = """
import importlib.util
from pathlib import Path

HELPER_PATH = (
    Path(__file__).parents[2]
    / "backend"
    / "crusoe_runtime"
    / "crusoe_helper.py"
)
spec = importlib.util.spec_from_file_location("helper_test", HELPER_PATH)
"""

    assert (
        "backend/crusoe_runtime/crusoe_helper.py"
        in parse_test_import_specs(content, "")
    )


def test_parse_test_import_specs_credits_every_imported_name() -> None:
    """Every name in a from-import list is credited, not just the first.

    ``from pkg import (alpha, beta)`` used to credit only ``alpha``: the
    single-name pattern stopped at the first entry, so ``pkg/beta.py`` stayed
    untested even though the test imported it.
    """
    content = (
        "from pkg import (alpha, beta)\n"
        "from pkg.mod import Sep, Other\n"
        "from pkg.deep import (\n"
        "    first,\n"
        "    second as renamed,\n"
        ")\n"
    )

    assert parse_test_import_specs(content, "") == [
        "pkg",
        "pkg.alpha",
        "pkg.beta",
        "pkg.mod",
        "pkg.mod.Sep",
        "pkg.mod.Other",
        "pkg.deep",
        "pkg.deep.first",
        "pkg.deep.second",
    ]


def test_resolve_import_spec_finds_unique_dynamic_python_script() -> None:
    production_files = {
        "backend/cli/sync_worker.py",
        "backend/app/services/sync_fix.py",
    }

    assert (
        resolve_import_spec(
            "sync_worker.py",
            "backend/tests/test_sync_worker.py",
            production_files,
        )
        == "backend/cli/sync_worker.py"
    )


def test_resolve_import_spec_prefers_exact_root_script_path() -> None:
    production_files = {
        "qwen.py",
        "backend/app/services/qwen.py",
    }

    assert (
        resolve_import_spec(
            "qwen.py",
            "backend/tests/test_qwen_captioner_scripts.py",
            production_files,
        )
        == "qwen.py"
    )


def test_resolve_import_spec_rejects_ambiguous_dynamic_python_script() -> None:
    production_files = {
        "backend/cli/sync_worker.py",
        "legacy/cli/sync_worker.py",
    }

    assert (
        resolve_import_spec(
            "sync_worker.py",
            "backend/tests/test_sync_worker.py",
            production_files,
        )
        is None
    )

def test_extract_dynamic_specs_rebound_table_between_uses_stays_blind() -> None:
    """A parametrize table rebound after its decorator must not credit rows.

    The decorator runs with the first binding; resolving the table name to
    its latest binding credits a module the parametrize never loaded.
    """
    content = (
        "import importlib\n"
        "import pytest\n"
        "\n"
        "ROWS = [('decoy_module', 'x')]\n"
        "\n"
        "@pytest.mark.parametrize('module_path,attr_name', ROWS)\n"
        "def test_entry_points(module_path, attr_name):\n"
        "    module = importlib.import_module(module_path)\n"
        "    assert hasattr(module, attr_name)\n"
        "\n"
        "ROWS = [('score_update', 'apply_score')]\n"
    )

    assert extract_dynamic_import_specs(content) == []

def test_extract_dynamic_specs_rebound_row_constant_between_uses_stays_blind() -> None:
    """A row constant rebound after the parametrize keeps its earlier rows."""
    content = (
        "import importlib\n"
        "import pytest\n"
        "\n"
        "ROW = ('decoy_module', 'x')\n"
        "\n"
        "@pytest.mark.parametrize('module_path,attr_name', [ROW])\n"
        "def test_entry_points(module_path, attr_name):\n"
        "    module = importlib.import_module(module_path)\n"
        "    assert hasattr(module, attr_name)\n"
        "\n"
        "ROW = ('score_update', 'apply_score')\n"
    )

    assert extract_dynamic_import_specs(content) == []

def test_extract_dynamic_specs_rebound_script_path_between_uses_stays_blind() -> None:
    """A script path rebound after its spec_from_file_location call goes blind."""
    content = (
        "import importlib.util\n"
        "from pathlib import Path\n"
        "\n"
        "SCRIPT = Path('scripts') / 'decoy_script.py'\n"
        "spec = importlib.util.spec_from_file_location('mod', SCRIPT)\n"
        "\n"
        "SCRIPT = Path('scripts') / 'scan_blobs.py'\n"
    )

    assert extract_dynamic_import_specs(content) == []

def test_extract_dynamic_specs_identical_rebindings_still_credit() -> None:
    """Unanimous semantics credit a name every binding agrees on."""
    content = (
        "import importlib\n"
        "\n"
        "MODULE = 'score_update'\n"
        "MODULE = 'score_update'\n"
        "\n"
        "def test_loads():\n"
        "    mod = importlib.import_module(MODULE)\n"
        "    assert mod is not None\n"
    )

    assert extract_dynamic_import_specs(content) == ["score_update"]

def test_resolve_import_spec_rejects_basename_fallback_for_directory_bearing_specs() -> None:
    """Directory-bearing .py specs never fall back to bare-basename matching.

    Otherwise a path like /tmp/evil/scan_blobs.py credits the unrelated
    scripts/scan_blobs.py just because their basenames collide.
    """
    production_files = {"scripts/scan_blobs.py"}

    assert (
        resolve_import_spec(
            "/tmp/evil/scan_blobs.py", "tests/test_scan.py", production_files
        )
        is None
    )
    assert (
        resolve_import_spec(
            "web/evil/scan_blobs.py", "tests/test_scan.py", production_files
        )
        is None
    )

def test_resolve_import_spec_keeps_bare_and_suffixed_script_resolution() -> None:
    """Bare script names keep basename matching; directory specs keep suffix."""
    assert (
        resolve_import_spec(
            "scan_blobs.py", "tests/test_scan.py", {"scripts/scan_blobs.py"}
        )
        == "scripts/scan_blobs.py"
    )
    assert (
        resolve_import_spec(
            "scripts/scan_blobs.py", "tests/test_scan.py", {"app/scripts/scan_blobs.py"}
        )
        == "app/scripts/scan_blobs.py"
    )

def test_parse_test_import_specs_resolves_relative_imports_against_test_package() -> None:
    """Relative imports resolve against the importing test file's directory."""
    content = "from . import helper\nfrom .sub import mod\n"

    assert parse_test_import_specs(content, "pkg/tests/test_point.py") == [
        "pkg.tests",
        "pkg.tests.helper",
        "pkg.tests.sub",
        "pkg.tests.sub.mod",
    ]

def test_parse_test_import_specs_relative_overwalk_stays_blind() -> None:
    """Dots walking past the path top (or no test path) emit nothing."""
    assert (
        parse_test_import_specs("from ... import helper\n", "pkg/tests/test_point.py")
        == []
    )
    assert (
        parse_test_import_specs("from .. import helper\n", "pkg/test_point.py") == []
    )
    assert parse_test_import_specs("from . import helper\n", "test_point.py") == []
    assert parse_test_import_specs("from . import helper\n", "") == []

def test_parse_test_import_specs_level_two_walk_emits_clean_specs() -> None:
    """Level-2 dots walk up one directory without doubling or leaking dots.

    The dots-only ``from`` module must never emit a bare-dot or
    dot-prefixed spec (``"."`` / ``"..helper"``): counting dots on such a
    string would walk out of the test package and false-credit a parent
    directory's module.
    """
    assert (
        parse_test_import_specs("from .. import up\n", "pkg/tests/test_point.py")
        == ["pkg", "pkg.up"]
    )
    assert (
        parse_test_import_specs("from ..sub import mod\n", "pkg/tests/test_point.py")
        == ["pkg.sub", "pkg.sub.mod"]
    )

def test_relative_import_specs_resolve_to_production_files() -> None:
    """Parsed relative specs flow through the ordinary spec resolution."""
    content = "from . import helper\nfrom .sub import mod\n"
    production_files = {
        "pkg/tests/helper.py",
        "pkg/tests/sub/mod.py",
    }
    specs = parse_test_import_specs(content, "pkg/tests/test_point.py")

    assert (
        resolve_import_spec(specs[1], "pkg/tests/test_point.py", production_files)
        == "pkg/tests/helper.py"
    )
    assert (
        resolve_import_spec(specs[3], "pkg/tests/test_point.py", production_files)
        == "pkg/tests/sub/mod.py"
    )

def test_promote_owner_skips_candidates_outside_transitive_set(tmp_path) -> None:
    """Only already-transitive candidates promote: no graph-disconnected jumps.

    The hook resolves owners' import specs itself; without the
    ``resolved not in transitively_tested`` guard, any descendant a tested
    package owner mentions would jump untested -> directly tested, silently
    suppressing its coverage finding (empty related_tests yields no quality
    issue). A package owner is the shape where the guard is the only thing
    preventing the promotion.
    """
    owner = tmp_path / "pkg/__init__.py"
    owner.parent.mkdir(parents=True)
    owner.write_text("from pkg.loose_helper import anything\n")
    loose = tmp_path / "pkg/loose_helper.py"
    loose.write_text("def anything():\n    pass\n")
    production_files = {str(loose)}

    promoted = promote_owner_covered_files(
        {str(owner)},
        set(),
        production_files,
        read_text_fn=lambda source: Path(source).read_text(),
    )

    assert promoted == set()

def test_extract_dynamic_specs_ignores_calls_under_literal_false_guard() -> None:
    """Literal-false ``if`` bodies never execute, so they credit nothing.

    Crediting a module named only in dead code mints a false test credit;
    ``not`` of a truthy literal is equally provable.
    """
    content = (
        "import importlib\n"
        "from pathlib import Path\n"
        "\n"
        "if False:\n"
        "    decoy = importlib.import_module('dead_module')\n"
        "    spec = importlib.util.spec_from_file_location(\n"
        "        'mod', Path('scripts') / 'dead_script.py'\n"
        "    )\n"
        "\n"
        "if not True:\n"
        "    other = importlib.import_module('also_dead')\n"
    )

    assert extract_dynamic_import_specs(content) == []


def test_extract_dynamic_specs_credits_live_else_of_literal_false_guard() -> None:
    """The else branch of ``if False:`` always runs and stays credited."""
    content = (
        "import importlib\n"
        "\n"
        "if False:\n"
        "    decoy = importlib.import_module('dead_module')\n"
        "else:\n"
        "    live = importlib.import_module('live_else')\n"
    )

    assert extract_dynamic_import_specs(content) == ["live_else"]


def test_extract_dynamic_specs_ignores_else_of_literal_true_guard() -> None:
    """The else branch of ``if True:`` never runs; the body stays credited."""
    content = (
        "import importlib\n"
        "\n"
        "if True:\n"
        "    live = importlib.import_module('live_body')\n"
        "else:\n"
        "    decoy = importlib.import_module('dead_else')\n"
    )

    assert extract_dynamic_import_specs(content) == ["live_body"]


def test_extract_dynamic_specs_credits_never_called_literal_helper() -> None:
    """A helper never called in its own file may still run via external wiring.

    Test frameworks and fixture registration invoke functions the static
    reader never sees; treating that as dead would create false untested
    findings, which is why no call-graph inference is attempted.
    """
    content = (
        "import importlib\n"
        "\n"
        "def _load_score_module():\n"
        "    return importlib.import_module('score_update')\n"
    )

    assert extract_dynamic_import_specs(content) == ["score_update"]


def test_extract_dynamic_specs_ignores_parametrize_call_in_literal_false_branch() -> None:
    """A parametrize row feeding a call in dead code credits nothing."""
    content = (
        "import importlib\n"
        "import pytest\n"
        "\n"
        "@pytest.mark.parametrize('module_path', [('score_update',)])\n"
        "def test_entry_points(module_path):\n"
        "    if False:\n"
        "        module = importlib.import_module(module_path)\n"
        "        assert module is not None\n"
    )

    assert extract_dynamic_import_specs(content) == []


def test_extract_dynamic_specs_ignores_parametrize_def_in_literal_false_branch() -> None:
    """A test function defined under ``if False:`` never registers or runs."""
    content = (
        "import importlib\n"
        "import pytest\n"
        "\n"
        "if not True:\n"
        "\n"
        "    @pytest.mark.parametrize('module_path', [('score_update',)])\n"
        "    def test_entry_points(module_path):\n"
        "        module = importlib.import_module(module_path)\n"
        "        assert module is not None\n"
    )

    assert extract_dynamic_import_specs(content) == []


_LEGACY_IMPORT_MODULE_RE = re.compile(
    r"(?P<name>\w+)\s*=\s*import_module\(\s*['\"](?P<spec>[\w.]+)['\"]\s*\)"
)


def _legacy_match_production_candidate(
    candidate: str, production_files: set[str]
) -> str | None:
    """The pre-index matcher this module used to run per candidate."""
    normalized_candidate = candidate.replace("\\", "/").lstrip("/")
    exact_matches = [
        prod
        for prod in production_files
        if prod.replace("\\", "/").lstrip("/") == normalized_candidate
    ]
    if len(exact_matches) == 1:
        return exact_matches[0]
    suffix = f"/{normalized_candidate}"
    suffix_matches = [
        prod for prod in production_files if prod.replace("\\", "/").endswith(suffix)
    ]
    if len(suffix_matches) == 1:
        return suffix_matches[0]
    return None


def test_import_module_regex_keeps_legacy_semantics() -> None:
    """The possessive run and start-of-word guard only remove retries."""
    rng = random.Random(20261221)
    alphabet = "ab_1 ='\"()import_module.x\\\né"
    for _ in range(400):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randrange(120)))
        assert [
            (match.span(), match.groupdict())
            for match in PY_IMPORT_MODULE_RE.finditer(text)
        ] == [
            (match.span(), match.groupdict())
            for match in _LEGACY_IMPORT_MODULE_RE.finditer(text)
        ]

    crafted = [
        "alias = import_module('pkg.mod')",
        "x=import_module(\"a.b\")",
        "prefix_alias  =  import_module( 'pkg.sub' )",
        "name = import_module('unterminated",
        "名 = import_module('pkg.模块')",
        "a" * 5000,
    ]
    for text in crafted:
        assert PY_IMPORT_MODULE_RE.findall(text) == _LEGACY_IMPORT_MODULE_RE.findall(
            text
        )


def test_import_module_regex_stays_fast_on_long_word_runs() -> None:
    """A 64k word run must not re-attempt from every position (~24 s before)."""
    text = "a" * 65536
    start = time.perf_counter()
    assert PY_IMPORT_MODULE_RE.findall(text) == []
    assert time.perf_counter() - start < 0.5


def test_production_path_index_matches_legacy_scan() -> None:
    production_files = {
        "/repo/src/app/models/user.py",
        "src/app/models/user.py",
        "src/app/models/account.py",
        "src/app/services/user.py",
        "src\\app\\services\\billing.py",
        "tests/user.py",
        "pkg/__init__.py",
        "other/pkg/__init__.py",
    }
    index = _ProductionPathIndex(production_files)
    candidates = [
        "/repo/src/app/models/user.py",
        "repo/src/app/models/user.py",
        "src/app/models/user.py",
        "app/models/user.py",
        "models/user.py",
        "user.py",
        "src/app/services/billing.py",
        "src/app/services/user.py",
        "pkg/__init__.py",
        "__init__.py",
        "src\\app\\models\\account.py",
        "",
        "src",
        "missing.py",
    ]
    for candidate in candidates:
        assert _match_production_candidate(
            candidate, production_files, path_index=index
        ) == _legacy_match_production_candidate(candidate, production_files)


def test_production_path_index_agrees_with_legacy_scan_on_generated_sets() -> None:
    rng = random.Random(7)
    directories = ["", "src", "src/pkg", "lib", "lib/pkg", "pkg", "other/pkg"]
    basenames = ["mod.py", "__init__.py", "util.py", "x.py"]
    for _ in range(40):
        production_files = {
            f"{directory}/{basename}".replace("//", "/")
            for directory in rng.sample(directories, rng.randrange(1, 5))
            for basename in rng.sample(basenames, rng.randrange(1, 4))
        }
        if rng.random() < 0.3 and production_files:
            production_files.add(
                "\\".join(sorted(production_files)[0].split("/"))
            )
        index = _ProductionPathIndex(production_files)
        for _ in range(20):
            parts = rng.sample(
                ["src", "pkg", "lib", "other", "models", "user", "__init__.py"],
                rng.randrange(1, 4),
            )
            candidate = "/".join(parts)
            assert _match_production_candidate(
                candidate, production_files, path_index=index
            ) == _legacy_match_production_candidate(candidate, production_files)


def test_production_path_index_lookups_do_not_rescan_production(monkeypatch) -> None:
    production_files = {f"pkg/mod_{i}.py" for i in range(2000)}
    index = _ProductionPathIndex(production_files)
    normalized: list[str] = []
    real = py_paths._normalized_path

    def counting(path: str) -> str:
        normalized.append(path)
        return real(path)

    monkeypatch.setattr(py_paths, "_normalized_path", counting)
    for candidate in ("pkg/mod_1.py", "pkg/mod_2", "mod_999"):
        _match_production_candidate(candidate, production_files, path_index=index)

    assert len(normalized) == 3


def test_barrel_expansion_memoized_per_scan(tmp_path) -> None:
    barrel = tmp_path / "__init__.py"
    barrel.write_text(
        "from . import child\n__all__ = child.__all__\n", encoding="utf-8"
    )
    child = tmp_path / "child.py"
    child.write_text("value = 1\n", encoding="utf-8")
    production = {str(barrel), str(child)}
    reads: list[str] = []

    def reader(filepath: str) -> str | None:
        reads.append(filepath)
        return barrel.read_text(encoding="utf-8")

    memo: dict[object, object] = {}
    first = resolve_barrel_reexports(
        str(barrel), production, read_text_fn=reader, memo=memo
    )
    second = resolve_barrel_reexports(
        str(barrel), production, read_text_fn=reader, memo=memo
    )

    assert first == second == {str(child)}
    assert reads == [str(barrel)]


def test_identity_alias_targets_memoized_by_file_content(monkeypatch) -> None:
    content = (
        "from importlib import import_module\n"
        "alias = import_module('pkg.mod')\n"
        "sys.modules[__name__] = alias\n"
    )
    calls: list[str] = []
    real = py_paths._identity_alias_targets

    def counting(text: str) -> tuple[str, ...]:
        calls.append(text)
        return real(text)

    monkeypatch.setattr(py_paths, "_identity_alias_targets", counting)
    memo: dict[object, object] = {}
    for _ in range(3):
        assert py_paths._memoized_identity_alias_targets(content, memo) == ("pkg.mod",)

    assert calls == [content]
