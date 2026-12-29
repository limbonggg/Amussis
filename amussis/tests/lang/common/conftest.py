"""Shared fixtures for the language-plugin registry tests.

The generic-plugin tests register throwaway languages, detectors and scoring
policies into process-global registries. Without a teardown those entries leak
into every later test in the same process, so the leak only shows up as an
order-dependent failure somewhere else.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import pytest


def _remove_added_registry_entries(
    current: set[str],
    before: Mapping[str, Any],
    remove: Callable[[str], Any],
) -> None:
    for name in current - set(before):
        remove(name)


def _restore_single_arg_registry(
    before: Mapping[str, Any],
    get: Callable[[str], Any],
    register: Callable[[Any], Any],
) -> None:
    for name, value in before.items():
        if get(name) is not value:
            register(value)


def _restore_named_registry(
    before: Mapping[str, Any],
    get: Callable[[str], Any],
    register: Callable[[str, Any], Any],
) -> None:
    for name, value in before.items():
        if get(name) is not value:
            register(name, value)


def _restore_language_hooks(
    before_hooks: Mapping[str, Mapping[str, Any]],
    clear_hooks: Callable[[], Any],
    register_hook: Callable[[str, str, Any], Any],
) -> None:
    clear_hooks()
    for name, hooks in before_hooks.items():
        for hook_name, hook in hooks.items():
            register_hook(name, hook_name, hook)


@pytest.fixture
def clean_generic_registry():
    """Restore the language, detector, policy and hook registries after a test.

    ``generic_lang()`` writes to four places: the language registry, the
    detector registry, ``DETECTOR_SCORING_POLICIES``, and -- when the plugin
    passes ``test_coverage_module`` -- the language hooks via
    ``register_lang_hooks()``.

    The module-level reset helpers are NOT used: they restore an import-time
    snapshot taken before languages loaded their detectors lazily, so they wipe
    entries such as ``ktlint_violation`` that ``get_lang()`` does not register
    again once the language is already cached. Instead: remove what this test
    added, and put back the *values* of what it overwrote, comparing by identity
    so the untouched built-ins cost one dict lookup each. Membership alone is
    not a restore -- a test that re-registers an existing name under new metadata
    leaves the registry populated but wrong.

    Everything here goes through the public API: ``DETECTORS`` is a
    ``MappingProxyType`` over the private dict, so restoring it by assignment is
    not possible -- and ``register_detector`` / ``register_scoring_policy`` are
    what refresh the derived views and the narrative caches. ``_STATE.hooks`` is
    read directly because ``state.py`` exposes no way to enumerate registered
    hook names; the restore itself uses the public ``clear_hooks()`` /
    ``register_hook()`` pair.

    Deliberately not ``autouse``: the other ~450 tests in this directory never
    write to these registries and would each pay for three dict copies.
    """
    from amussis.base.registry import (
        DETECTORS,
        register_detector,
        unregister_detector,
    )
    from amussis.engine._scoring.policy.core import (
        DETECTOR_SCORING_POLICIES,
        _rebuild_derived,
        register_scoring_policy,
        unregister_scoring_policy,
    )
    from amussis.languages._framework.registry import state as lang_state
    from amussis.languages._framework.registry.discovery import load_all

    load_all()
    before_langs = dict(lang_state.all_items())
    before_detectors = dict(DETECTORS)
    before_policies = dict(DETECTOR_SCORING_POLICIES)
    before_hooks = {
        name: dict(hooks) for name, hooks in lang_state._STATE.hooks.items()
    }
    yield

    _remove_added_registry_entries(
        set(lang_state.all_keys()), before_langs, lang_state.remove
    )
    _remove_added_registry_entries(
        set(DETECTORS), before_detectors, unregister_detector
    )
    _remove_added_registry_entries(
        set(DETECTOR_SCORING_POLICIES),
        before_policies,
        unregister_scoring_policy,
    )

    _restore_single_arg_registry(before_detectors, DETECTORS.get, register_detector)
    _restore_single_arg_registry(
        before_policies,
        DETECTOR_SCORING_POLICIES.get,
        register_scoring_policy,
    )
    _restore_named_registry(before_langs, lang_state.get, lang_state.register)

    _restore_language_hooks(
        before_hooks, lang_state.clear_hooks, lang_state.register_hook
    )

    _rebuild_derived()
