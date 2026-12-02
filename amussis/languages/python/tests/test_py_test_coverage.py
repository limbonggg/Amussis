"""Tests for Python-specific static test coverage mapping."""

from pathlib import Path

import pytest

from amussis.languages.python.test_coverage import (
    extract_dynamic_import_specs,
    parse_test_import_specs,
    promote_owner_covered_files,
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
        resolve_import_spec(
            "pkg.tests.helper", "pkg/tests/test_point.py", production_files
        )
        == "pkg/tests/helper.py"
    )
    assert (
        resolve_import_spec(
            "pkg.tests.sub.mod", "pkg/tests/test_point.py", production_files
        )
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
