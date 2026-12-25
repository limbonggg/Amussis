"""Direct coverage tests for holistic budget abstraction helpers."""

from __future__ import annotations

from amussis.intelligence.review.context_holistic.budget import (
    axes as axes_mod,
    scan as scan_mod,
)


def test_budget_abstractions_axes_exports_expected_symbols() -> None:
    expected = {
        "_assemble_context",
        "_build_abstraction_leverage_context",
        "_build_definition_directness_context",
        "_build_delegation_density_context",
        "_build_indirection_cost_context",
        "_build_interface_honesty_context",
        "_build_type_discipline_context",
        "_compute_sub_axes",
    }
    assert set(axes_mod.__all__) == expected


def test_budget_abstractions_scan_reuses_axes_helpers() -> None:
    assert scan_mod._assemble_context is axes_mod._assemble_context
    assert scan_mod._compute_sub_axes is axes_mod._compute_sub_axes

    context = scan_mod._abstractions_context({})
    assert set(context) == {"util_files", "summary", "sub_axes"}
    assert set(context["sub_axes"]) == {
        "abstraction_leverage",
        "indirection_cost",
        "interface_honesty",
        "delegation_density",
        "definition_directness",
        "type_discipline",
    }


def test_abstractions_context_reports_enum_bypass_across_files() -> None:
    """Enum values from one file flag raw comparisons in another file."""
    file_contents = {
        "pkg/enums.py": (
            "from enum import StrEnum\n\n"
            "class Color(StrEnum):\n"
            '    RED = "red"\n'
            '    BLUE = "blue"\n\n'
            "def is_red(value):\n"
            '    return value == "red"\n'
        ),
        "pkg/uses.py": (
            "def check(color):\n"
            '    if color == "red":\n'
            "        return 1\n"
            '    if color != "blue":\n'
            "        return 2\n"
            "    return 0\n"
        ),
    }

    context = scan_mod._abstractions_context(file_contents)

    assert context["enum_bypass_patterns"] == [
        {
            "file": "pkg/uses.py",
            "line": 2,
            "enum_name": "Color",
            "member": "RED",
            "raw_value": "'red'",
        },
        {
            "file": "pkg/uses.py",
            "line": 4,
            "enum_name": "Color",
            "member": "BLUE",
            "raw_value": "'blue'",
        },
    ]


def test_budget_abstractions_compute_sub_axes_callable() -> None:
    sub_axes = axes_mod._compute_sub_axes(
        wrapper_rate=0.1,
        util_files=[],
        indirection_hotspots=[],
        wide_param_bags=[],
        one_impl_interfaces=[],
        delegation_classes=[],
        facade_modules=[],
        typed_dict_violation_files=set(),
        total_typed_dict_violations=0,
    )
    assert set(sub_axes) == {
        "abstraction_leverage",
        "indirection_cost",
        "interface_honesty",
        "delegation_density",
        "definition_directness",
        "type_discipline",
    }


def test_budget_abstractions_type_shape_clusters_trimmed_largest_first() -> None:
    # Producer order is largest-first (type_count descending, as the rust
    # hook sorts its type_shapes); the packet keeps the first 20 as-is.
    clusters = [
        {"fields": [f"field_{index}"], "type_count": index}
        for index in range(24, -1, -1)
    ]

    context = axes_mod._build_type_discipline_context(
        typed_dict_violations=[], type_shape_clusters=clusters
    )

    trimmed = context["type_shape_clusters"]
    assert [item["type_count"] for item in trimmed] == list(range(24, 4, -1))

    # No key is dereferenced here, so bare cluster dicts from direct
    # callers trim in producer order too.
    bare = [{"fields": [f"field_{index}"]} for index in range(25)]
    bare_context = axes_mod._build_type_discipline_context(
        typed_dict_violations=[], type_shape_clusters=bare
    )
    assert bare_context["type_shape_clusters"] == bare[:20]
