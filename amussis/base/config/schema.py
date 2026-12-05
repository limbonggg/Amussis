"""Config schema/defaults and target-score normalization helpers."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from amussis.base.text_utils import is_numeric

MIN_TARGET_STRICT_SCORE = 0
MAX_TARGET_STRICT_SCORE = 100
DEFAULT_TARGET_STRICT_SCORE: float = 85.0


@dataclass(frozen=True)
class ConfigKey:
    type: type
    default: object
    description: str


CONFIG_SCHEMA: dict[str, ConfigKey] = {
    "target_strict_score": ConfigKey(
        int,
        85,
        "North-star strict score target used to prioritize guidance (operator scope)",
    ),
    "review_max_age_days": ConfigKey(
        int, 30, "Days before a file review is considered stale (0 = never)"
    ),
    "review_batch_max_files": ConfigKey(
        int,
        80,
        "Max files assigned to each holistic review batch (0 = unlimited)",
    ),
    "holistic_max_age_days": ConfigKey(
        int, 30, "Days before a holistic review is considered stale (0 = never)"
    ),
    "generate_scorecard": ConfigKey(
        bool, True, "Generate scorecard image after each scan"
    ),
    "badge_path": ConfigKey(
        str, "scorecard.png", "Output path for scorecard image (operator scope)"
    ),
    "exclude": ConfigKey(list, [], "Path patterns to exclude from scanning (operator scope)"),
    "ignore": ConfigKey(list, [], "Issue patterns to suppress (operator scope)"),
    "ignore_metadata": ConfigKey(
        dict, {}, "Ignore metadata {pattern: {note, added_at}} (operator scope)"
    ),
    "zone_overrides": ConfigKey(
        dict,
        {},
        "Manual zone overrides: v2 {version, projects: {project_root: "
        "{rel_path: zone}}, global: {rel_path: zone}}; a project entry applies "
        "only to that resolved checkout and shadows a global entry for the "
        "same path (operator scope)",
    ),
    "bandit_skip_tests": ConfigKey(
        list, [], "Bandit test IDs to skip, e.g. [\"B104\"] (operator scope)"
    ),
    "test_roots": ConfigKey(
        list,
        [],
        "Globs (relative to project root) of test files outside the scan path; "
        "only paths classified as tests by language zone rules count, e.g. "
        "apps/*/__tests__/**; counted as tests by test coverage",
    ),
    "large_files_threshold": ConfigKey(
        int,
        0,
        "Override LOC threshold for large file detection "
        "(0 = use language default) (operator scope)",
    ),
    "props_threshold": ConfigKey(
        int,
        0,
        "Override prop count threshold for bloated interface detection "
        "(0 = default 14) (operator scope)",
    ),
    "issue_noise_budget": ConfigKey(
        int,
        10,
        "Max issues surfaced per detector in show/scan summaries (0 = unlimited)",
    ),
    "issue_noise_global_budget": ConfigKey(
        int,
        0,
        "Global cap for surfaced issues after per-detector budget (0 = unlimited)",
    ),
    "execution_log_max_entries": ConfigKey(
        int, 10000, "Max execution log entries in plan.json (0 = unlimited)"
    ),
    "needs_rescan": ConfigKey(
        bool, False, "Set when config changes may have invalidated cached scores"
    ),
    "languages": ConfigKey(
        dict, {}, "Language-specific settings {lang_name: {key: value}}"
    ),
    "commit_tracking_enabled": ConfigKey(
        bool, True, "Show commit guidance after resolve and enable PR updates"
    ),
    "commit_pr": ConfigKey(
        int, 0, "Target PR number for commit tracking (0 = not set)"
    ),
    "commit_default_branch": ConfigKey(
        str, "", "Default branch for commit tracking (empty = auto-detect)"
    ),
    "commit_message_template": ConfigKey(
        str,
        "amussis: {status} {count} issue(s) — {summary}",
        "Template for suggested commit messages",
    ),
    "trust_plugins": ConfigKey(
        bool,
        False,
        "Allow loading user plugins from .amussis/plugins/ (operator scope; "
        "the scanned repo cannot grant this)",
    ),
    "trusted_plugins": ConfigKey(
        dict,
        {},
        "Operator-approved plugin files pinned by sha256 (operator scope; "
        "written by `amussis plugins trust`)",
    ),
    "transition_messages": ConfigKey(
        dict,
        {},
        "Messages shown to agents at lifecycle phase transitions {phase: message}",
    ),
    "hermes_enabled": ConfigKey(
        bool,
        False,
        "Enable Hermes agent integration (model switching, autoreply, task handoff)",
    ),
    "hermes_models": ConfigKey(
        dict,
        {
            "execute": "openrouter:x-ai/grok-4.20-beta",
            "review": "openrouter:google/gemini-3.1-pro-preview",
        },
        "Phase → provider:model mapping for Hermes model switching",
    ),
}


def default_config() -> dict[str, Any]:
    """Return a config dict with all keys set to their defaults."""
    return {k: copy.deepcopy(v.default) for k, v in CONFIG_SCHEMA.items()}


def _coerce_target_strict_score(value: object) -> tuple[int, bool]:
    """Coerce target strict score and report whether it is in range."""
    try:
        if isinstance(value, bool):
            parsed = int(value)
        elif isinstance(value, (str, bytes, int, float)):
            parsed = int(value)
        else:
            return MIN_TARGET_STRICT_SCORE, False
    except (TypeError, ValueError):
        return MIN_TARGET_STRICT_SCORE, False
    valid = MIN_TARGET_STRICT_SCORE <= parsed <= MAX_TARGET_STRICT_SCORE
    return parsed, valid


def coerce_target_score(
    value: object, *, fallback: float = DEFAULT_TARGET_STRICT_SCORE
) -> float:
    """Normalize target score-like values to a safe [0, 100] float."""
    if isinstance(fallback, bool):
        fallback_value = DEFAULT_TARGET_STRICT_SCORE
    elif isinstance(fallback, int):
        fallback_value = float(max(0, min(100, fallback)))
    elif is_numeric(fallback):
        fallback_value = float(fallback)
    else:
        fallback_value = DEFAULT_TARGET_STRICT_SCORE

    if isinstance(value, bool):
        parsed = fallback_value
    elif isinstance(value, int):
        return float(max(0, min(100, value)))
    elif is_numeric(value):
        parsed = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            parsed = fallback_value
        else:
            try:
                parsed = float(text)
            except ValueError:
                parsed = fallback_value
    else:
        parsed = fallback_value
    return max(0.0, min(100.0, parsed))


def target_strict_score_from_config(
    config: dict | None, *, fallback: float = DEFAULT_TARGET_STRICT_SCORE
) -> float:
    """Read and normalize target strict score from config."""
    if isinstance(config, dict):
        raw = config.get("target_strict_score", fallback)
    else:
        raw = fallback
    return coerce_target_score(raw, fallback=fallback)


def target_strict_for_state(state: object, *, config: dict | None = None) -> float:
    """Resolve the effective target strict score for a state payload.

    Resolution order (first hit wins):

    1. explicit *config* carrying ``target_strict_score`` (operator config.json)
    2. ``state["subjective_integrity"]["target_score"]`` — the derived value
       scan keeps in sync, and the only target that survives config migration
    3. :data:`DEFAULT_TARGET_STRICT_SCORE`

    ``state["config"]`` is never read: migration deletes that key from state
    files, so a reader falling back to it would silently drop the operator's
    configured target.
    """
    if isinstance(config, dict) and "target_strict_score" in config:
        return target_strict_score_from_config(config)

    integrity = state.get("subjective_integrity") if isinstance(state, dict) else None
    if isinstance(integrity, dict):
        raw_target = integrity.get("target_score")
        if isinstance(raw_target, (int, float)) and is_numeric(raw_target):
            return max(0.0, min(100.0, float(raw_target)))
    return DEFAULT_TARGET_STRICT_SCORE


__all__ = [
    "CONFIG_SCHEMA",
    "DEFAULT_TARGET_STRICT_SCORE",
    "MAX_TARGET_STRICT_SCORE",
    "MIN_TARGET_STRICT_SCORE",
    "ConfigKey",
    "_coerce_target_strict_score",
    "coerce_target_score",
    "default_config",
    "target_strict_for_state",
    "target_strict_score_from_config",
]
