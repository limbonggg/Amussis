"""Trust gate for repository-provided language plugins."""

from __future__ import annotations

import json

from amussis.base.config.trust import trust_all_enabled

_PLUGIN_CONFIG_LOAD_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    UnicodeDecodeError,
    json.JSONDecodeError,
)


def _user_plugins_trusted(*, load_config_fn=None) -> bool:
    """Return whether *any* user plugin may be executed for this project.

    **This function never grants permission on behalf of the scanned
    repository.** It used to read ``trust_plugins`` straight out of
    ``<repo>/.amussis/config.json``, which let a repository hand itself code
    execution on the machine of whoever scanned it.

    This is the coarse gate: environment opt-in or the operator's global
    ``trust_plugins``. Per-file authorisation is
    :func:`amussis.base.config.trust.plugin_trust_decision`, which also checks
    the pinned digest; the loader asks that one for every file.

    A config load failure fails **closed**, and an unexpected error propagates:
    swallowing it would turn "I could not tell" into "run the code".
    """
    if trust_all_enabled():
        return True
    resolved_load_config = load_config_fn
    if resolved_load_config is None:
        from amussis.base.config import load_config

        resolved_load_config = load_config
    try:
        config = resolved_load_config()
    except _PLUGIN_CONFIG_LOAD_ERRORS:
        return False
    return bool(config.get("trust_plugins", False))


__all__ = ["_user_plugins_trusted"]
