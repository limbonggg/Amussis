"""Project-wide + language-specific config (.amussis/config.json).

Pure facade: the implementation lives in the sibling modules — ``paths``
(location), ``settings`` (writes and value setters), ``load`` (reads,
corruption recovery, scope enforcement), ``scope_migration`` (operator-scope
migration reporting), plus the pre-existing ``schema``, ``operator``,
``migration``, ``trust`` and ``zone_scope``. Import the public names from
here; monkeypatch seams belong to the sibling that looks the name up.
"""

from __future__ import annotations

from .certification_policy import (
    CERTIFICATION_POLICIES,
    DEFAULT_CERTIFICATION_POLICY,
    MECHANICAL_ONLY_CERTIFICATION_POLICY,
    is_certification_policy,
    resolve_certification_policy,
    resolve_target_strict_score,
    validate_certification_policy,
)
from .load import (
    _ignore_operator_scope_keys,
    _load_config_payload,
    _migrate_from_state_files,
    clear_corrupt_config_warning_cache_for_tests,
    clear_operator_scope_warning_cache_for_tests,
    config_for_query,
    load_config,
)
from .operator import (
    MIGRATION_REFUSED_KEYS,
    OPERATOR_SCOPE_KEYS,
    OperatorConfigInTreeError,
    REMOVED_AGENT_STEERING_KEYS,
    clear_removed_agent_steering_note_cache_for_tests,
    drop_removed_agent_steering_keys,
    load_operator_config,
    mutate_operator_config,
    operator_config_path,
    operator_scope_overrides,
    operator_zone_override_view,
    require_out_of_tree_operator_config,
    save_operator_config,
)
from .paths import _default_config_file
from .schema import (
    CONFIG_SCHEMA,
    ConfigView,
    DEFAULT_TARGET_STRICT_SCORE,
    MAX_TARGET_STRICT_SCORE,
    MIN_TARGET_STRICT_SCORE,
    coerce_target_score,
    default_config,
    target_strict_for_state,
    target_strict_score_from_config,
)
from .scope_migration import migrate_operator_scope
from .settings import (
    add_exclude_pattern,
    add_ignore_pattern,
    save_config,
    set_config_value,
    set_ignore_metadata,
    unset_config_value,
)

__all__ = [
    "CERTIFICATION_POLICIES",
    "CONFIG_SCHEMA",
    "ConfigView",
    "DEFAULT_CERTIFICATION_POLICY",
    "DEFAULT_TARGET_STRICT_SCORE",
    "MECHANICAL_ONLY_CERTIFICATION_POLICY",
    "MAX_TARGET_STRICT_SCORE",
    "MIGRATION_REFUSED_KEYS",
    "MIN_TARGET_STRICT_SCORE",
    "OPERATOR_SCOPE_KEYS",
    "OperatorConfigInTreeError",
    "REMOVED_AGENT_STEERING_KEYS",
    "clear_removed_agent_steering_note_cache_for_tests",
    "drop_removed_agent_steering_keys",
    "add_exclude_pattern",
    "add_ignore_pattern",
    "clear_corrupt_config_warning_cache_for_tests",
    "clear_operator_scope_warning_cache_for_tests",
    "coerce_target_score",
    "config_for_query",
    "default_config",
    "is_certification_policy",
    "load_config",
    "load_operator_config",
    "migrate_operator_scope",
    "mutate_operator_config",
    "operator_config_path",
    "resolve_certification_policy",
    "resolve_target_strict_score",
    "operator_zone_override_view",
    "require_out_of_tree_operator_config",
    "save_config",
    "save_operator_config",
    "set_config_value",
    "set_ignore_metadata",
    "target_strict_for_state",
    "target_strict_score_from_config",
    "unset_config_value",
    "validate_certification_policy",
]
