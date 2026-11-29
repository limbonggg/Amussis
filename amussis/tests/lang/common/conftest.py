"""Shared fixtures for the language-plugin registry tests.

The generic-plugin tests register throwaway languages, detectors and scoring
policies into process-global registries. Without a teardown those entries leak
into every later test in the same process, so the leak only shows up as an
order-dependent failure somewhere else.
"""

from __future__ import annotations

import pytest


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

    # 1. Remove what this test added. unregister_detector cascades to the
    #    scoring policy, which also refreshes the derived views.
    for name in set(lang_state.all_keys()) - set(before_langs):
        lang_state.remove(name)
    for name in set(DETECTORS) - set(before_detectors):
        unregister_detector(name)
    for name in set(DETECTOR_SCORING_POLICIES) - set(before_policies):
        unregister_scoring_policy(name)

    # 2. Restore the values of what it overwrote: membership is not a restore.
    for name, meta in before_detectors.items():
        if DETECTORS.get(name) is not meta:
            register_detector(meta)
    for name, policy in before_policies.items():
        if DETECTOR_SCORING_POLICIES.get(name) is not policy:
            register_scoring_policy(policy)
    for name, cfg in before_langs.items():
        if lang_state.get(name) is not cfg:
            lang_state.register(name, cfg)

    # 3. Hooks: remove() does not clear them, so a removed language would leave
    #    its hooks behind forever. Clearing and replaying the snapshot also
    #    undoes a hook the test overwrote for a language it did not add.
    lang_state.clear_hooks()
    for name, hooks in before_hooks.items():
        for hook_name, hook in hooks.items():
            lang_state.register_hook(name, hook_name, hook)

    # Idempotent; runs even when only values changed.
    _rebuild_derived()
