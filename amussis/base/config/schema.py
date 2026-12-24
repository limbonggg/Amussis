"""Config schema/defaults and target-score normalization helpers."""

from __future__ import annotations

import copy
import logging
import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Self, cast

from .target_score import (  # noqa: F401  (re-exported: one identity)
    DEFAULT_TARGET_STRICT_SCORE,
    MAX_TARGET_STRICT_SCORE,
    MIN_TARGET_STRICT_SCORE,
    _coerce_target_strict_score,
    coerce_target_score,
    target_strict_for_state,
    target_strict_score_from_config,
)

logger = logging.getLogger(__name__)

# Typed accessors are read per file during scans; warn once per distinct
# (key, invalid value) so a single bad config entry cannot flood stderr.
_TYPED_FALLBACK_WARNED: set[tuple[str, str]] = set()
_UNKNOWN_CONFIG_KEY_WARNED: set[str] = set()


def _warn_typed_fallback(
    key: str, value: object, fmt: str, *args: object
) -> None:
    fingerprint = (key, repr(value))
    if fingerprint in _TYPED_FALLBACK_WARNED:
        return
    _TYPED_FALLBACK_WARNED.add(fingerprint)
    logger.warning(fmt, key, value, *args)


def _reset_typed_fallback_warnings_for_tests() -> None:
    """Reset both once-per-key warning caches (typed fallback, unknown key)."""
    _TYPED_FALLBACK_WARNED.clear()
    _UNKNOWN_CONFIG_KEY_WARNED.clear()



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
    "trusted_dimension_overlays": ConfigKey(
        dict,
        {},
        "Operator-approved project dimension overlay files pinned by sha256 "
        "(operator scope; written by `amussis review --trust-dimensions`)",
    ),
    "allow_jscpd_npx": ConfigKey(
        bool,
        False,
        "Allow the pinned npx jscpd fallback (operator scope; "
        "deny by default -- the scanned repo cannot grant this)",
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


_TYPE_MATCHERS: dict[type, Callable[[object], bool]] = {
    int: _is_int,
    bool: _is_bool,
    str: _is_str,
    list: _is_str_list,
    dict: _is_dict,
}


def _coerce_stored_value(
    key: str, value: object, matches: Callable[[object], bool]
) -> tuple[Any, bool]:
    """Return ``(value consumers see, stored value usable)`` for one key.

    A usable value is returned as stored -- except a numeric string for an
    int key, which ``int()`` coerces because the language runtime accepted
    the saved spelling. An unusable value falls back to the schema default
    with one warning per distinct ``(key, value)``.
    """
    schema = CONFIG_SCHEMA[key]
    if matches(value):
        return value, True
    if schema.type is int and isinstance(value, str):
        try:
            return int(value), True
        except ValueError:
            _warn_typed_fallback(
                key,
                value,
                "Config key %r has non-coercible value %r; using schema default %r",
                schema.default,
            )
            return copy.deepcopy(schema.default), False
    _warn_typed_fallback(
        key,
        value,
        "Config key %r has invalid value %r (expected %s); using schema default %r",
        schema.type.__name__,
        schema.default,
    )
    return copy.deepcopy(schema.default), False


def _target_strict_score_effective(value: object) -> tuple[float, bool, bool]:
    """Coerce ``target_strict_score`` exactly as its consumers do.

    Consumers pass the stored value through :func:`coerce_target_score`:
    ints, finite floats, and decimal strings are clamped to [0, 100], while
    booleans, non-finite numbers, and non-numeric spellings fall back to the
    default. Returns ``(effective, usable, clamped)``: *clamped* is true when
    consumers clamp the numeric value to a bound, false for a default fallback.
    """
    if isinstance(value, bool):
        return coerce_target_score(value), False, False
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return coerce_target_score(value), False, False
        clamped = not (MIN_TARGET_STRICT_SCORE <= value <= MAX_TARGET_STRICT_SCORE)
        return coerce_target_score(value), not clamped, clamped
    if isinstance(value, str):
        try:
            parsed = float(value.strip())
        except ValueError:
            return coerce_target_score(value), False, False
        clamped = not math.isfinite(parsed) or not (
            MIN_TARGET_STRICT_SCORE <= parsed <= MAX_TARGET_STRICT_SCORE
        )
        return coerce_target_score(value), not clamped, clamped
    return coerce_target_score(value), False, False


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
                elif key not in _UNKNOWN_CONFIG_KEY_WARNED:
                    _UNKNOWN_CONFIG_KEY_WARNED.add(key)
                    logger.warning(
                        "Ignoring unknown config key %r; "
                        "`amussis config show` lists the known keys",
                        key,
                    )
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
        value, usable = _coerce_stored_value(key, self._values[key], matches)
        return self._egress(value) if usable else value

    def effective(self, key: str) -> tuple[Any, bool, bool]:
        """Return ``(value consumers see, stored usable, clamped)`` for *key*.

        Consumers coerce a numeric string for an int key and otherwise fall
        back to the schema default; this exposes that same resolution so
        ``config show`` can display the effective value and flag a stored one
        that was ignored. *clamped* marks a numeric score outside the range
        that consumers clamp instead of falling back to the default.
        """
        if key == "target_strict_score":
            return _target_strict_score_effective(self._values[key])
        value, usable = _coerce_stored_value(
            key, self._values[key], _TYPE_MATCHERS[CONFIG_SCHEMA[key].type]
        )
        return self._egress(value), usable, False

    @property
    def target_strict_score(self) -> float:
        return cast(float, self.effective("target_strict_score")[0])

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

    @property
    def trusted_dimension_overlays(self) -> dict[str, Any]:
        return cast(
            dict[str, Any], self._typed("trusted_dimension_overlays", _is_dict)
        )

    @property
    def allow_jscpd_npx(self) -> bool:
        return cast(bool, self._typed("allow_jscpd_npx", _is_bool))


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
