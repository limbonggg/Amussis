"""Unit tests for runtime AMUSSIS_WORKFLOW_MODE=direct triage guardrail bypass."""

from __future__ import annotations

import io
import os
import unittest
from unittest.mock import patch

from amussis.app.commands.helpers.guardrails import (
    print_triage_guardrail_info,
    print_triage_state_line,
    require_triage_current_or_exit,
    triage_guardrail_messages,
    triage_guardrail_status,
    triage_state_line,
)
from amussis.app.commands.helpers.workflow_mode import (
    WORKFLOW_MODE_ENV_VAR,
    is_direct_mode_forced,
)
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.schema import empty_plan


def _first_cycle_plan() -> dict:
    plan = empty_plan()
    plan["epic_triage_meta"] = {}
    return plan


def _first_cycle_state() -> dict:
    return {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "Imported review issue",
                "detail": {"dimension": "naming"},
            },
        },
    }


def _pending_triage_plan() -> dict:
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 72.0}
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    return plan


def _pending_triage_state() -> dict:
    return {
        "issues": {
            "obj::1": {
                "id": "obj::1",
                "status": "open",
                "detector": "complexity",
                "summary": "Objective work still open",
            },
            "review::old": {
                "id": "review::old",
                "status": "open",
                "detector": "review",
                "summary": "Previously triaged review issue",
                "detail": {"dimension": "naming"},
            },
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "New review issue",
                "detail": {"dimension": "naming"},
            },
        }
    }


class DirectModeForcedTests(unittest.TestCase):
    """Tests for is_direct_mode_forced() environment parsing."""

    def test_unset_returns_false(self) -> None:
        self.assertFalse(is_direct_mode_forced(env={}))
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(WORKFLOW_MODE_ENV_VAR, None)
            self.assertFalse(is_direct_mode_forced())

    def test_explicit_direct_returns_true_case_insensitively(self) -> None:
        self.assertTrue(is_direct_mode_forced(env={WORKFLOW_MODE_ENV_VAR: "direct"}))
        self.assertTrue(is_direct_mode_forced(env={WORKFLOW_MODE_ENV_VAR: "DIRECT"}))
        self.assertTrue(is_direct_mode_forced(env={WORKFLOW_MODE_ENV_VAR: "  Direct  "}))

    def test_triage_and_other_values_return_false(self) -> None:
        for value in ("triage", "TRIAGE", "", "   ", "auto", "1"):
            with self.subTest(value=value):
                self.assertFalse(is_direct_mode_forced(env={WORKFLOW_MODE_ENV_VAR: value}))


class DirectModeGuardrailBypassTests(unittest.TestCase):
    """Tests that AMUSSIS_WORKFLOW_MODE=direct bypasses optional triage gates."""

    def test_direct_mode_bypasses_first_cycle_triage_gate_and_warnings(self) -> None:
        plan = _first_cycle_plan()
        state = _first_cycle_state()

        with patch.dict(os.environ, {WORKFLOW_MODE_ENV_VAR: "direct"}, clear=False):
            status = triage_guardrail_status(plan=plan, state=state)
            self.assertFalse(status.is_stale)
            self.assertEqual(status.new_ids, set())

            self.assertEqual(triage_guardrail_messages(plan=plan, state=state), [])

            info_stream = io.StringIO()
            self.assertFalse(
                print_triage_guardrail_info(plan=plan, state=state, stream=info_stream)
            )
            self.assertEqual(info_stream.getvalue(), "")

            self.assertEqual(triage_state_line(plan=plan, state=state), "")
            tail_stream = io.StringIO()
            self.assertFalse(
                print_triage_state_line(plan=plan, state=state, stream=tail_stream)
            )
            self.assertEqual(tail_stream.getvalue(), "")

            # Must not raise PlanGateBlockedError during resolve in direct mode
            require_triage_current_or_exit(
                state=state,
                plan=plan,
                patterns=["review::new"],
                attest="",
            )

    def test_direct_mode_uppercase_bypasses_pending_triage_gate(self) -> None:
        plan = _pending_triage_plan()
        state = _pending_triage_state()

        with patch.dict(os.environ, {WORKFLOW_MODE_ENV_VAR: "DIRECT"}, clear=False):
            status = triage_guardrail_status(plan=plan, state=state)
            self.assertFalse(status.is_stale)
            self.assertFalse(status.pending_behind_objective_backlog)
            self.assertEqual(status.new_ids, set())
            self.assertEqual(triage_guardrail_messages(plan=plan, state=state), [])
            require_triage_current_or_exit(
                state=state,
                plan=plan,
                patterns=["review::new"],
                attest="",
            )

    def test_unset_env_preserves_normal_triage_gate_behavior(self) -> None:
        plan = _first_cycle_plan()
        state = _first_cycle_state()

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(WORKFLOW_MODE_ENV_VAR, None)

            status = triage_guardrail_status(plan=plan, state=state)
            self.assertTrue(status.is_stale)
            self.assertEqual(status.new_ids, {"review::new"})

            messages = triage_guardrail_messages(plan=plan, state=state)
            self.assertTrue(any("not yet triaged" in msg for msg in messages))
            self.assertIn("not run this cycle", triage_state_line(plan=plan, state=state))

            with self.assertRaises(PlanGateBlockedError) as exc_info:
                require_triage_current_or_exit(
                    state=state,
                    plan=plan,
                    patterns=["review::new"],
                    attest="",
                )
            self.assertEqual(exc_info.exception.exit_code, 3)
            self.assertIn("AMUSSIS_WORKFLOW_MODE=direct", str(exc_info.exception))

    def test_triage_env_preserves_normal_triage_gate_behavior(self) -> None:
        plan = _pending_triage_plan()
        state = _pending_triage_state()

        with patch.dict(os.environ, {WORKFLOW_MODE_ENV_VAR: "triage"}, clear=False):
            status = triage_guardrail_status(plan=plan, state=state)
            self.assertTrue(status.is_stale)
            self.assertTrue(status.pending_behind_objective_backlog)

            with self.assertRaises(PlanGateBlockedError) as exc_info:
                require_triage_current_or_exit(
                    state=state,
                    plan=plan,
                    patterns=["review::new"],
                    attest="",
                )
            self.assertEqual(exc_info.exception.exit_code, 3)
            self.assertIn("AMUSSIS_WORKFLOW_MODE=direct", str(exc_info.exception))


if __name__ == "__main__":
    unittest.main()
