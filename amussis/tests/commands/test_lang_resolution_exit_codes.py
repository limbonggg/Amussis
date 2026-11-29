"""Exit-code contract for language resolution (backlog item 52).

``--lang <unknown>`` is bad invocation input (exit 2); a registered plugin whose
config fails to instantiate or validate is an install defect the caller cannot
fix by changing the invocation (exit 1).  The two both surface as a
``ValueError`` from ``get_lang``, so the discriminator is the registry's
load-error table, not the exception type.
"""

from __future__ import annotations

import pytest

import amussis.app.commands.helpers.lang as lang_helpers
from amussis.app.commands.helpers.lang import (
    LangResolutionError,
    load_lang_config,
    load_lang_config_metadata,
)
from amussis.base.exception_sets import EXIT_FAILURE, EXIT_USAGE


def _raise_unknown(name: str):
    raise ValueError(f"Unknown language: {name!r}. Available: python")


def _install_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lang_helpers.lang_api, "get_lang", _raise_unknown)
    monkeypatch.setattr(lang_helpers.lang_api, "available_langs", lambda: ["python"])
    monkeypatch.setattr(
        lang_helpers.lang_api.registry_state, "get_load_errors", lambda: {}
    )


def test_unknown_lang_is_usage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_unknown(monkeypatch)

    with pytest.raises(LangResolutionError) as excinfo:
        load_lang_config("bogus")

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "Hint: use --lang" in excinfo.value.message


def test_broken_plugin_is_failure_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A registered-then-failing plugin is exit 1, not the unknown-name hint.

    Registration validates before storing, so a broken plugin is left
    unregistered and ``load_all`` records the failure under the plugin's module
    key.  The hint "use --lang to select manually" would be actively false: the
    name *is* the plugin the caller asked for.
    """
    monkeypatch.setattr(lang_helpers.lang_api, "get_lang", _raise_unknown)
    monkeypatch.setattr(lang_helpers.lang_api, "available_langs", lambda: ["python"])
    monkeypatch.setattr(
        lang_helpers.lang_api.registry_state,
        "get_load_errors",
        lambda: {".broken": RuntimeError("boom")},
    )

    with pytest.raises(LangResolutionError) as excinfo:
        load_lang_config("broken")

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "failed to load" in excinfo.value.message
    assert "Hint: use --lang" not in excinfo.value.message


def test_single_file_plugin_failure_key_is_recognised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``plugin_<name>.py`` records its failure under ``.<stem>``."""
    monkeypatch.setattr(lang_helpers.lang_api, "get_lang", _raise_unknown)
    monkeypatch.setattr(lang_helpers.lang_api, "available_langs", lambda: ["python"])
    monkeypatch.setattr(
        lang_helpers.lang_api.registry_state,
        "get_load_errors",
        lambda: {".plugin_rust": RuntimeError("boom")},
    )

    with pytest.raises(LangResolutionError) as excinfo:
        load_lang_config("rust")

    assert excinfo.value.exit_code == EXIT_FAILURE


def test_metadata_returns_none_for_broken_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lang_helpers.lang_api, "get_lang", _raise_unknown)
    monkeypatch.setattr(lang_helpers.lang_api, "available_langs", lambda: ["python"])
    monkeypatch.setattr(
        lang_helpers.lang_api.registry_state,
        "get_load_errors",
        lambda: {".broken": RuntimeError("boom")},
    )

    assert load_lang_config_metadata("broken") is None


def test_unknown_lang_real_registry_is_usage_error() -> None:
    """End-to-end against the real registry: a bogus name is exit 2."""
    with pytest.raises(LangResolutionError) as excinfo:
        load_lang_config("definitely-not-a-language")

    assert excinfo.value.exit_code == EXIT_USAGE
