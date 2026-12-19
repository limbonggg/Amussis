"""Trust gate for repository-provided language plugins."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from amussis.base.config.trust import trust_all_enabled

_PLUGIN_CONFIG_LOAD_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    UnicodeDecodeError,
    json.JSONDecodeError,
)


def _user_plugins_trusted(
    config: Mapping[str, object] | None = None,
    *,
    read_only: bool = False,
    load_config_fn: Callable[[], Mapping[str, object]] | None = None,
) -> bool:
    """Return whether *any* user plugin may be executed for this project.

    **This function never grants permission on behalf of the scanned
    repository.** It used to read ``trust_plugins`` straight out of
    ``<repo>/.amussis/config.json``, which let a repository hand itself code
    execution on the machine of whoever scanned it.

    This is the coarse gate: environment opt-in or the operator's global
    ``trust_plugins``. Per-file authorisation is
    :func:`amussis.base.config.trust.plugin_trust_decision`, which also checks
    the pinned digest; the loader asks that one for every file.

    *config*, when supplied, is an already-loaded configuration mapping;
    otherwise ``load_config`` is consulted.  *read_only* asks that loader not
    to create or migrate ``config.json``; operator-approved decisions still
    apply.  *load_config_fn* injects a loader for failure-path tests.

    A config load failure fails **closed**, and an unexpected error propagates:
    swallowing it would turn "I could not tell" into "run the code".
    """
    if trust_all_enabled():
        return True
    if config is None:
        loader = load_config_fn
        if loader is None:
            from amussis.base.config import load_config

            def _load_config() -> Mapping[str, object]:
                if read_only:
                    return load_config(read_only=True)
                return load_config()

            loader = _load_config
        try:
            config = loader()
        except _PLUGIN_CONFIG_LOAD_ERRORS:
            return False
    return bool(config.get("trust_plugins", False))


__all__ = ["_user_plugins_trusted"]
