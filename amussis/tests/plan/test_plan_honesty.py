"""Wave C plan-honesty pins.

Three defects, each pinned red against the pre-fix code and locked green by
the fix:

(a) a stored open ID the plan tracks (``queue_order``) that no plan surface
    renders and no truncation/selection note names;
(b) the User-Ordered Queue header counts ``queue_order`` while the body
    renders only execution-queue survivors, so the counts diverge;
(c) CLI help claims ``amussis plan`` prints the "full prioritized markdown"
    while the render is a selection (defect (a) proves IDs can be absent).

Each test asserts the honesty contract, not an implementation detail.
"""

from __future__ import annotations

import contextlib
import io

import pytest

from amussis.engine._plan.schema import empty_plan
from amussis.engine.planning import generate_plan_md
from amussis.engine.planning.render_sections import plan_user_ordered_section

from .test_plan import _issue, _state


def _review_issue(fid, dimension, *, file="src/a.py", status="open"):
    return _issue(
        fid,
        detector="review",
        file=file,
        tier=2,
        confidence="high",
        summary=f"review finding {fid}",
        status=status,
        detail={"dimension": dimension},
    )


def _md(state, plan):
    return generate_plan_md(state, plan)


# ---------------------------------------------------------------------------
# Defect (a): every stored open ID must be reachable or disclosed
# ---------------------------------------------------------------------------


class TestEveryStoredOpenIdReachable:
    def test_no_plan_branch_renders_backlog_open_ids(self):
        """Without a living plan the markdown must still reach every stored
        open ID: the execution partition alone drops backlog items (e.g.
        unassessed subjective review requests)."""
        state = _state(
            [
                _issue("ISS-1"),
                _issue(
                    "subjective_review::naming_quality",
                    detector="review",
                    file="",
                    tier=3,
                    summary="Assess naming quality",
                    detail={"dimension": "naming_quality"},
                ),
            ],
            overall_score=97.1,
            strict_score=97.1,
            stats={"open": 2},
        )
        md = _md(state, plan=None)
        assert "`subjective_review::naming_quality`" in md, (
            "open ID with no living plan is on no plan surface:\n" + md
        )

    def test_queued_synthetic_subjective_id_renders_or_is_disclosed(self):
        """A queued ``subjective::<dim>`` ID with an open request item must
        appear on some plan surface (or be named by a truncation note)."""
        plan = empty_plan()
        plan["queue_order"] = [
            "review::a::r1",
            "subjective::low_level_elegance",
        ]
        state = _state(
            [
                _review_issue("review::a::r1", "logic_clarity"),
                _issue(
                    "subjective_review::low_level_elegance",
                    detector="review",
                    file="",
                    tier=3,
                    summary="Assess low-level elegance",
                    detail={"dimension": "low_level_elegance"},
                ),
            ],
            overall_score=82.8,
            strict_score=82.8,
            stats={"open": 2},
        )
        md = _md(state, plan)
        reachable = "`subjective::low_level_elegance`" in md
        disclosed = "not shown" in md or "1 more" in md or "1 item not shown" in md
        assert reachable or disclosed, (
            "queued open ID subjective::low_level_elegance is on no plan "
            "surface and no truncation note names it:\n" + md
        )

    def test_ghost_queue_order_ids_are_disclosed(self):
        """queue_order IDs absent from state must be named by a note, not
        silently dropped between header count and body rows."""
        plan = empty_plan()
        plan["queue_order"] = ["ISS-1", "ISS-GONE-A", "ISS-GONE-B"]
        state = _state(
            [_issue("ISS-1")],
            overall_score=90.0,
            strict_score=88.0,
            stats={"open": 1},
        )
        md = _md(state, plan)
        disclosed = "ISS-GONE-A" in md or "2 more" in md or "not shown" in md
        assert disclosed, (
            "2 queued IDs vanished with no note:\n" + md
        )


# ---------------------------------------------------------------------------
# Defect (b): header counts must match rendered bodies
# ---------------------------------------------------------------------------


class TestHeaderMatchesBody:
    def test_user_ordered_header_count_equals_body_rows(self):
        plan = empty_plan()
        plan["queue_order"] = ["ISS-1", "ISS-GONE-A", "ISS-GONE-B"]
        state = _state(
            [_issue("ISS-1")],
            overall_score=90.0,
            strict_score=88.0,
            stats={"open": 1},
        )
        md = _md(state, plan)
        header = next(
            line for line in md.splitlines()
            if line.startswith("## User-Ordered Queue")
        )
        section = md.split("## User-Ordered Queue")[1].split("\n## ")[0]
        body_rows = [ln for ln in section.splitlines() if ln.startswith("- [ ]")]
        claimed = int(header.split("(")[1].split(" ")[0])
        # Strict: the header count must equal the rendered body rows. The ghost
        # note excuses absence, never a wrong count.
        assert claimed == len(body_rows), (
            f"header claims {claimed}, body renders {len(body_rows)}:\n{section}"
        )

    def test_plan_user_ordered_section_header_matches_items(self):
        """Direct section-level pin: count = len(rendered rows), never raw
        len(queue_order) when the body renders fewer."""
        plan = empty_plan()
        plan["queue_order"] = ["ISS-1", "ISS-GONE-A"]
        state = _state([_issue("ISS-1")])
        items = [{"id": "ISS-1", "confidence": "high", "summary": "s"}]
        lines = plan_user_ordered_section(items, plan)
        header = lines[1]
        body_rows = [ln for ln in lines if ln.startswith("- [ ]")]
        claimed = int(header.split("(")[1].split(" ")[0])
        assert claimed == len(body_rows), (
            f"header {header!r} vs {len(body_rows)} rows:\n" + "\n".join(lines)
        )


# ---------------------------------------------------------------------------
# Defect (c): no false "full" claim
# ---------------------------------------------------------------------------


class TestNoFalseFullClaim:
    @pytest.mark.parametrize("flag_group", ["description", "epilog"])
    def test_plan_help_does_not_claim_full_markdown(self, flag_group):
        from amussis.app.cli_support.parser import create_parser

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                create_parser(
                    langs=["python"], detector_names=["det"]
                ).parse_args(["plan", "--help"])
            except SystemExit:
                pass
        text = buf.getvalue()
        assert "full prioritized markdown" not in text, (
            f"{flag_group}: help claims 'full prioritized markdown' but the "
            "render is a selection; wording must disclose the rule"
        )
