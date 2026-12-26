"""Characterization tests for parametrize-driven dynamic import specs."""

from __future__ import annotations

from amussis.languages.python.test_coverage import extract_dynamic_import_specs


def test_parametrize_rows_keep_decorator_and_row_order() -> None:
    content = (
        "import importlib\n"
        "import pytest\n"
        "\n"
        "ROWS = [('first_mod', 'attr'), ('second_mod', 'attr')]\n"
        "\n"
        "@pytest.mark.parametrize('module_path, attr_name', ROWS)\n"
        "def test_multi(module_path, attr_name):\n"
        "    importlib.import_module(module_path)\n"
        "\n"
        "@pytest.mark.parametrize(\n"
        "    'module_path',\n"
        "    ['solo_mod', ('tuple_mod', 'ignored'), ['list_mod']],\n"
        ")\n"
        "def test_single(module_path):\n"
        "    importlib.import_module(module_path)\n"
    )

    assert extract_dynamic_import_specs(content) == [
        "first_mod",
        "second_mod",
        "solo_mod",
        "tuple_mod",
        "list_mod",
    ]


def test_parametrize_grouped_rows_and_concatenated_tables_stay_visible() -> None:
    content = (
        "import importlib\n"
        "import pytest\n"
        "\n"
        "HEAD_ROWS = [('head_mod', 'x')]\n"
        "ROW = ('grouped_mod', 'y')\n"
        "TAIL_ROWS = [ROW]\n"
        "ROWS = HEAD_ROWS + TAIL_ROWS\n"
        "\n"
        "@pytest.mark.parametrize('module_path, attr_name', ROWS)\n"
        "def test_entry(module_path, attr_name):\n"
        "    __import__(module_path)\n"
    )

    assert extract_dynamic_import_specs(content) == ["head_mod", "grouped_mod"]


def test_parametrize_blind_fallbacks_emit_nothing() -> None:
    content = (
        "import importlib\n"
        "import pytest\n"
        "\n"
        "COMPUTED = build_rows()\n"
        "ROW = compute_row('computed_mod')\n"
        "\n"
        "@pytest.mark.parametrize('module_path', COMPUTED)\n"
        "def test_computed_table(module_path):\n"
        "    importlib.import_module(module_path)\n"
        "\n"
        "@pytest.mark.parametrize('module_path', [ROW])\n"
        "def test_computed_row(module_path):\n"
        "    importlib.import_module(module_path)\n"
        "\n"
        "@pytest.mark.parametrize('module_path', ['indirect_mod'])\n"
        "def test_indirect_argument(module_path):\n"
        "    importlib.import_module(module_path + '.sub')\n"
        "    helper = {'p': module_path}\n"
        "    importlib.import_module(helper['p'])\n"
        "\n"
        "@pytest.mark.parametrize('module_path')\n"
        "def test_missing_rows(module_path):\n"
        "    importlib.import_module(module_path)\n"
        "\n"
        "@pytest.mark.parametrize('module_path', ['decoy_mod'])\n"
        "def test_param_not_forwarded(module_path):\n"
        "    importlib.import_module('other_mod')\n"
        "    return module_path\n"
    )

    assert extract_dynamic_import_specs(content) == ["other_mod"]
