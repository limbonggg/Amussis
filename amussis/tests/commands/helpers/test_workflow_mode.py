"""Unit tests for workflow mode resolution and opt-in direct guardrail bypass."""

from __future__ import annotations

import unittest

from amussis.app.commands.helpers.workflow_mode import (
    DEFAULT_WORKFLOW_MODE,
    WORKFLOW_MODE_ENV_VAR,
    is_direct_mode_forced,
    resolve_workflow_mode,
)


class WorkflowModeTests(unittest.TestCase):
    """Tests for opt-in direct mode and the triage guardrail default."""

    def test_default_mode_is_triage(self) -> None:
        self.assertEqual(DEFAULT_WORKFLOW_MODE, "triage")
        self.assertEqual(resolve_workflow_mode(None, env={}), "triage")
        self.assertEqual(resolve_workflow_mode({}, env={}), "triage")
        self.assertFalse(is_direct_mode_forced(env={}))

    def test_env_override_is_case_insensitive_and_whitespace_tolerant(self) -> None:
        for value in ("direct", "DIRECT", "  Direct  "):
            with self.subTest(value=value):
                env = {WORKFLOW_MODE_ENV_VAR: value}
                self.assertEqual(resolve_workflow_mode(env=env), "direct")
                self.assertTrue(is_direct_mode_forced(env=env))
        for value in ("triage", "TRIAGE", "  Triage  "):
            with self.subTest(value=value):
                env = {WORKFLOW_MODE_ENV_VAR: value}
                self.assertEqual(resolve_workflow_mode(env=env), "triage")
                self.assertFalse(is_direct_mode_forced(env=env))

    def test_blank_or_invalid_env_falls_back_to_triage_default(self) -> None:
        for bad_value in ("", "   ", "auto", "invalid", "1"):
            with self.subTest(bad_value=bad_value):
                env = {WORKFLOW_MODE_ENV_VAR: bad_value}
                self.assertEqual(resolve_workflow_mode(env=env), "triage")
                self.assertFalse(is_direct_mode_forced(env=env))

    def test_explicit_triage_remains_triage_even_with_plan_metadata(self) -> None:
        plan = {"epic_triage_meta": {"triaged_ids": ["review::1"]}}
        self.assertEqual(resolve_workflow_mode(plan, env={}), "triage")
        self.assertEqual(
            resolve_workflow_mode(
                plan,
                env={WORKFLOW_MODE_ENV_VAR: "triage"},
            ),
            "triage",
        )
        self.assertEqual(
            resolve_workflow_mode(
                plan,
                env={WORKFLOW_MODE_ENV_VAR: "direct"},
            ),
            "direct",
        )


if __name__ == "__main__":
    unittest.main()
