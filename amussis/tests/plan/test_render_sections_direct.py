"""Contract tests for ``render_plan_item`` (declared ``-> list[str]``).

Batch F, finding F1/M2: the function is annotated ``-> list[str]`` and all three
call sites in the same module do ``lines.extend(render_plan_item(...))``, yet a
``return None`` mutation left the whole suite green. Nothing reached the
function, so nothing could notice the contract breaking.

These tests pin the declared return type *and* the rendered content, so both a
``None`` return and a silently-empty list fail.
"""

from __future__ import annotations

from amussis.engine.planning import render_sections


def test_render_plan_item_returns_list_of_strings() -> None:
    item = {
        "id": "naming::src/a.py::1",
        "confidence": "high",
        "summary": "Untangle the import graph",
    }
    plan = {
        "overrides": {
            "naming::src/a.py::1": {
                "description": "Split the module in two",
                "note": "Deferred from Q1",
            }
        }
    }

    lines = render_sections.render_plan_item(item, plan)

    assert isinstance(lines, list), "render_plan_item is declared -> list[str]"
    assert lines, "a plan item must render at least its headline line"
    assert all(isinstance(line, str) for line in lines)
    assert lines[0] == "- [ ] [high] Untangle the import graph"
    assert "      → Split the module in two" in lines
    assert "      `naming::src/a.py::1`" in lines
    assert "      Note: Deferred from Q1" in lines


def test_render_plan_item_without_annotations_is_exact() -> None:
    """Defaults and optional lines: no description, no note, medium confidence."""
    lines = render_sections.render_plan_item({"id": "naming::src/b.py::2"}, {})

    assert lines == ["- [ ] [medium] ", "      `naming::src/b.py::2`"]


def test_render_plan_item_feeds_the_caller_that_extends_with_it() -> None:
    """The three ``lines.extend(...)`` call sites are the reason for the contract.

    Rendering a real queue section exercises that path: a ``None`` return here
    raises ``TypeError`` instead of producing a section.
    """
    items = [
        {
            "id": "naming::src/a.py::1",
            "confidence": "high",
            "summary": "Untangle the import graph",
        }
    ]
    plan = {
        "queue_order": ["naming::src/a.py::1"],
        "clusters": {"naming_cleanup": {"issue_ids": ["naming::src/a.py::1"]}},
        "skipped": {},
        "overrides": {},
    }

    lines = render_sections.plan_user_ordered_section(items, plan)

    assert "## User-Ordered Queue (1 items)" in lines
    assert "- [ ] [high] Untangle the import graph" in lines
    assert "      `naming::src/a.py::1`" in lines


def test_plan_skipped_section_tolerates_non_object_entries() -> None:
    """A persisted ``skipped`` value that is not an object must not crash.

    ``_plan/schema/normalize.py`` repairs the ``skipped`` CONTAINER but not its
    values (``_OBJECT_ENTRY_LOGS`` deliberately lists only the two log maps), so
    a legacy ``{"id1": null}`` is loadable. The sibling reader of the same map
    (``plan_order.py``) already coerces the entry; this one called ``.get`` on
    the raw value.
    """
    for entry in (None, [], "temporary", 7, {"kind": None}, {"kind": ["x"]}):
        lines = render_sections.plan_skipped_section([], {"skipped": {"id1": entry}})
        assert "## Skipped (1 items)" in lines, f"entry={entry!r} lost the section"


def test_plan_skipped_section_renders_null_inner_fields() -> None:
    """Null ``reason``/``note``/``review_after`` must degrade, not raise."""
    plan = {
        "skipped": {
            "id1": {
                "kind": "temporary",
                "reason": None,
                "note": None,
                "review_after": None,
                "skipped_at_scan": None,
            }
        }
    }

    lines = render_sections.plan_skipped_section([], plan)

    assert "### Skipped Temporarily (1)" in lines
    assert not any("Reason:" in line for line in lines)
    assert not any("Note:" in line for line in lines)
    assert not any("Review after:" in line for line in lines)


def test_plan_skipped_section_renders_a_complete_entry() -> None:
    """The valid shape still renders every optional line."""
    plan = {
        "skipped": {
            "id1": {
                "kind": "temporary",
                "reason": "blocked",
                "note": "see #42",
                "review_after": 5,
                "skipped_at_scan": 3,
            }
        }
    }

    lines = render_sections.plan_skipped_section([], plan)

    assert "      Reason: blocked" in lines
    assert "      Note: see #42" in lines
    assert "      Review after: scan 8" in lines
