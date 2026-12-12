"""Config schema/defaults and target-score normalization helpers."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Self, cast

from amussis.base.text_utils import is_numeric

logger = logging.getLogger(__name__)

# Typed accessors are read per file during scans; warn once per distinct
# (key, invalid value) so a single bad config entry cannot flood stderr.
_TYPED_FALLBACK_WARNED: set[tuple[str, str]] = set()


def _warn_typed_fallback(
    key: str, value: object, fmt: str, *args: object
) -> None:
    fingerprint = (key, repr(value))
    if fingerprint in _TYPED_FALLBACK_WARNED:
        return
    _TYPED_FALLBACK_WARNED.add(fingerprint)
    logger.warning(fmt, key, value, *args)


def _reset_typed_fallback_warnings_for_tests() -> None:
    _TYPED_FALLBACK_WARNED.clear()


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
    "respect_gitignore": ConfigKey(
        bool,
        True,
        "Exclude gitignored files from discovery when the scan root is inside "
        "a git worktree (project scope; tracked files are never excluded)",
    ),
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
}


def default_config() -> dict[str, Any]:
    """Return a config dict with all keys set to their defaults."""
    return {k: copy.deepcopy(v.default) for k, v in CONFIG_SCHEMA.items()}


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_str(value: object) -> bool:
    return isinstance(value, str)


def _is_str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_dict(value: object) -> bool:
    return isinstance(value, dict)


@dataclass(frozen=True)
class ConfigView(Mapping[str, Any]):
    """Read-only typed view over a config mapping.

    ``from_mapping`` starts from :func:`default_config`, overlays every known
    provided key verbatim (deep-copied, without type filtering so raw values
    such as ``"96"`` survive for downstream coercion), and drops unknown keys.
    Typed properties return the stored value when its runtime type matches.
    An int-typed key stored as a numeric string (``"1200"``) is coerced with
    ``int()`` instead -- a saved JSON string used to reach the language
    runtime, which accepted it, so silently degrading it to the schema
    default would quietly override the operator's setting. Non-coercible
    strings still fall back to the default.

    The view is read-only by contract, not by deep immutability: container
    values (lists/dicts) are shared, so callers must not mutate them. They
    are per-load snapshots, never persisted by the view itself.
    """

    _values: Mapping[str, Any]

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any] | None = None) -> Self:
        merged = default_config()
        if values is not None:
            for key, value in values.items():
                if key in CONFIG_SCHEMA:
                    merged[key] = copy.deepcopy(value)
        return cls(_values=merged)

    @staticmethod
    def _egress(value: Any) -> Any:
        """Return a detached copy of mutable containers; scalars pass through."""
        if isinstance(value, (dict, list, set)):
            return copy.deepcopy(value)
        return value

    def __getitem__(self, key: str) -> Any:
        return self._egress(self._values[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def as_mapping(self) -> dict[str, Any]:
        """Return a detached plain dict copy for serializers and packet builders."""
        return copy.deepcopy(dict(self._values))

    def _typed(self, key: str, matches: Callable[[object], bool]) -> Any:
        value = self._values[key]
        if matches(value):
            return self._egress(value)
        if CONFIG_SCHEMA[key].type is int and isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                _warn_typed_fallback(
                    key,
                    value,
                    "Config key %r has non-coercible value %r; using schema default %r",
                    CONFIG_SCHEMA[key].default,
                )
                return copy.deepcopy(CONFIG_SCHEMA[key].default)
        _warn_typed_fallback(
            key,
            value,
            "Config key %r has invalid value %r (expected %s); using schema default %r",
            CONFIG_SCHEMA[key].type.__name__,
            CONFIG_SCHEMA[key].default,
        )
        return copy.deepcopy(CONFIG_SCHEMA[key].default)

    @property
    def target_strict_score(self) -> int:
        return cast(int, self._typed("target_strict_score", _is_int))

    @property
    def review_max_age_days(self) -> int:
        return cast(int, self._typed("review_max_age_days", _is_int))

    @property
    def review_batch_max_files(self) -> int:
        return cast(int, self._typed("review_batch_max_files", _is_int))

    @property
    def holistic_max_age_days(self) -> int:
        return cast(int, self._typed("holistic_max_age_days", _is_int))

    @property
    def generate_scorecard(self) -> bool:
        return cast(bool, self._typed("generate_scorecard", _is_bool))

    @property
    def badge_path(self) -> str:
        return cast(str, self._typed("badge_path", _is_str))

    @property
    def exclude(self) -> list[str]:
        return cast(list[str], self._typed("exclude", _is_str_list))

    @property
    def respect_gitignore(self) -> bool:
        return cast(bool, self._typed("respect_gitignore", _is_bool))

    @property
    def ignore(self) -> list[str]:
        return cast(list[str], self._typed("ignore", _is_str_list))

    @property
    def ignore_metadata(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._typed("ignore_metadata", _is_dict))

    @property
    def zone_overrides(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._typed("zone_overrides", _is_dict))

    @property
    def bandit_skip_tests(self) -> list[str]:
        return cast(list[str], self._typed("bandit_skip_tests", _is_str_list))

    @property
    def test_roots(self) -> list[str]:
        return cast(list[str], self._typed("test_roots", _is_str_list))

    @property
    def large_files_threshold(self) -> int:
        return cast(int, self._typed("large_files_threshold", _is_int))

    @property
    def props_threshold(self) -> int:
        return cast(int, self._typed("props_threshold", _is_int))

    @property
    def issue_noise_budget(self) -> int:
        return cast(int, self._typed("issue_noise_budget", _is_int))

    @property
    def issue_noise_global_budget(self) -> int:
        return cast(int, self._typed("issue_noise_global_budget", _is_int))

    @property
    def execution_log_max_entries(self) -> int:
        return cast(int, self._typed("execution_log_max_entries", _is_int))

    @property
    def needs_rescan(self) -> bool:
        return cast(bool, self._typed("needs_rescan", _is_bool))

    @property
    def languages(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._typed("languages", _is_dict))

    @property
    def commit_tracking_enabled(self) -> bool:
        return cast(bool, self._typed("commit_tracking_enabled", _is_bool))

    @property
    def commit_pr(self) -> int:
        return cast(int, self._typed("commit_pr", _is_int))

    @property
    def commit_default_branch(self) -> str:
        return cast(str, self._typed("commit_default_branch", _is_str))

    @property
    def commit_message_template(self) -> str:
        return cast(str, self._typed("commit_message_template", _is_str))

    @property
    def trust_plugins(self) -> bool:
        return cast(bool, self._typed("trust_plugins", _is_bool))

    @property
    def trusted_plugins(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._typed("trusted_plugins", _is_dict))


def _coerce_target_strict_score(value: object) -> tuple[int, bool]:
    """Coerce target strict score and report whether it is in range."""
    try:
        if isinstance(value, bool):
            parsed = int(value)
        elif isinstance(value, (str, bytes, int, float)):
            parsed = int(value)
        else:
            if value is not None:
                logger.debug(
                    "Discarding target_strict_score value %r: unsupported type %s; "
                    "falling back to %r",
                    value,
                    type(value).__name__,
                    MIN_TARGET_STRICT_SCORE,
                )
            return MIN_TARGET_STRICT_SCORE, False
    except (TypeError, ValueError):
        logger.debug(
            "Discarding target_strict_score value %r: not coercible to int; "
            "falling back to %r",
            value,
            MIN_TARGET_STRICT_SCORE,
        )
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
        logger.debug(
            "Discarding target_strict_score value %r: bool is not a score; "
            "falling back to %r",
            value,
            fallback_value,
        )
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
                logger.debug(
                    "Discarding target_strict_score value %r: not numeric; "
                    "falling back to %r",
                    value,
                    fallback_value,
                )
                parsed = fallback_value
    else:
        if value is not None:
            logger.debug(
                "Discarding target_strict_score value %r: unsupported type %s; "
                "falling back to %r",
                value,
                type(value).__name__,
                fallback_value,
            )
        parsed = fallback_value
    return max(0.0, min(100.0, parsed))


def target_strict_score_from_config(
    config: Mapping[str, Any] | None,
    *,
    fallback: float = DEFAULT_TARGET_STRICT_SCORE,
) -> float:
    """Read and normalize target strict score from config."""
    if isinstance(config, Mapping):
        raw = config.get("target_strict_score", fallback)
    else:
        raw = fallback
    return coerce_target_score(raw, fallback=fallback)


def target_strict_for_state(
    state: object, *, config: Mapping[str, Any] | None = None
) -> float:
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
    if isinstance(config, Mapping) and "target_strict_score" in config:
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
    "ConfigView",
    "_coerce_target_strict_score",
    "coerce_target_score",
    "default_config",
    "target_strict_for_state",
    "target_strict_score_from_config",
]
