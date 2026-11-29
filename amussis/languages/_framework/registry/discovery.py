"""Language plugin discovery and import error surfacing."""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import sys
from pathlib import Path

from amussis.base.config.trust import (
    plugin_trust_decision,
    trust_all_enabled,
    trusted_plugin_pins,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.fallbacks import log_best_effort_failure

from . import state

logger = logging.getLogger(__name__)

# User-plugin import failures degraded per plugin.  Broader than
# PARSE_INIT_ERRORS: plugin bodies may also raise SyntaxError/TypeError.
# Narrow on purpose -- see ``_BUILTIN_PLUGIN_ERRORS`` for why built-ins differ.
_PLUGIN_IMPORT_ERRORS: tuple[type[Exception], ...] = (
    ImportError, SyntaxError, ValueError, TypeError, RuntimeError, OSError,
)

# Built-in plugins are first-party code, so a failure in one is an install
# defect to degrade around rather than untrusted input to quarantine: catch
# every ``Exception`` and record it, keeping the remaining languages usable
# instead of aborting the whole load (which would strand them as
# "Unknown language").  ``BaseException`` stays excluded so Ctrl-C and
# ``SystemExit`` still propagate.  User plugins keep the narrow set above --
# arbitrary code from the scanned repository must not be able to hide a
# serious fault behind a recorded warning.
_BUILTIN_PLUGIN_ERRORS: tuple[type[Exception], ...] = (Exception,)

_PLUGIN_CONFIG_LOAD_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    UnicodeDecodeError,
    json.JSONDecodeError,
)


def _register_module_entrypoint(module: object) -> None:
    """Run a module-level register() entrypoint when provided."""
    register_fn = getattr(module, "register", None)
    if register_fn is None:
        return
    if not callable(register_fn):
        raise TypeError("Language module register entrypoint must be callable")
    register_fn()


def _missing_dependency_name(exc: BaseException) -> str | None:
    """Return the module a ``ModuleNotFoundError`` names as missing, if any."""
    if not isinstance(exc, ModuleNotFoundError):
        return None
    name = getattr(exc, "name", None)
    return str(name) if name else None


def _failure_is_broken(exc: BaseException) -> bool:
    """Return True when an import failure is a broken install, not an absent extra.

    "Absent" means the module the import named cannot be found at all. That is
    the expected state of a core install, and the capability report says so, so
    it is reported at DEBUG and discovery carries on quietly.

    "Broken" is everything else: a native library that fails to load, a syntax
    error, a missing submodule of a package that *is* installed. Those have to
    be visible, because the alternative is a user with a half-installed
    dependency silently losing every language it provides.

    The test is the exception's own report, not ``find_spec``'s opinion of the
    module being imported. A findable module can still fail to import -- that
    disagreement is exactly what this distinction exists for -- so "findable
    but it did not import" means broken.
    """
    missing = _missing_dependency_name(exc)
    if missing is None:
        return True
    try:
        found = importlib.util.find_spec(missing.split(".", 1)[0]) is not None
    except (ImportError, ValueError):
        # A parent package that is itself missing, or a module already in
        # ``sys.modules`` with no ``__spec__``. Cannot tell, so say "broken":
        # failing loud is the safe direction, since the alternative hides a
        # broken install behind a DEBUG line.
        return True
    return found


def _log_import_failure(module_name: str, exc: BaseException) -> None:
    """Report a plugin import failure at a level that matches its cause."""
    if _failure_is_broken(exc):
        logger.warning(
            "Language plugin %s is present but failed to import: %s: %s. "
            "The languages it provides are unavailable until this is fixed.",
            module_name,
            type(exc).__name__,
            exc,
        )
    else:
        logger.debug(
            "Language plugin %s skipped, optional dependency missing: %s: %s",
            module_name,
            type(exc).__name__,
            exc,
        )


def raise_load_errors() -> None:
    errors = state.get_load_errors()
    if not errors:
        return
    summaries: list[str] = []
    for module_name, ex in sorted(errors.items()):
        _log_import_failure(module_name, ex)
        summaries.append(f"{module_name}: {type(ex).__name__}: {ex}")
    raise ImportError("; ".join(summaries))


def _report_load_errors_for_load_all() -> None:
    """Report every plugin import failure without aborting discovery.

    Discovery continues so command startup proceeds with the languages that did
    load. The level is decided per failure: an absent optional dependency is a
    degraded host (DEBUG), while a plugin that is present and fails to import
    is a broken install (WARNING) and must not disappear into a log nobody
    reads.
    """
    for module_name, ex in sorted(state.get_load_errors().items()):
        _log_import_failure(module_name, ex)


def _user_plugins_trusted(*, load_config_fn=None) -> bool:
    """Return whether *any* user plugin may be executed for this project.

    **This function never grants permission on behalf of the scanned
    repository.** It used to read ``trust_plugins`` straight out of
    ``<repo>/.amussis/config.json``, which let a repository hand itself code
    execution on the machine of whoever scanned it (PLAN-D §1.1).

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


_LANGUAGE_BASE_PACKAGE = "amussis.languages"

#: Plugin modules whose import-time registration a reset invalidated.  A reset
#: cannot re-import anything itself (it must stay a clear, executing no plugin),
#: so it records what the next load has to re-execute instead.
_STALE_PLUGIN_MODULES: set[str] = set()


def _language_package_dir() -> Path:
    """Return the directory that holds the language plugin packages."""
    file_dir = Path(__file__).resolve().parent
    if file_dir.name == "registry" and file_dir.parent.name == "_framework":
        return file_dir.parent.parent
    if file_dir.name == "_framework":
        return file_dir.parent
    return file_dir


def _plugin_module_names(lang_dir: Path) -> list[str]:
    """Return the plugin module names to import, relative to the base package.

    Single-file plugins come first by naming convention (``plugin_<name>.py``),
    then package plugins (``languages/<name>/``); private packages are skipped.
    Shared by the loader and by :func:`reset_runtime_state`, so the modules a
    load imports are exactly the modules a reset can invalidate.
    """
    names = [f".{f.stem}" for f in sorted(lang_dir.glob("plugin_*.py"))]
    names.extend(
        f".{d.name}"
        for d in sorted(lang_dir.iterdir())
        if d.is_dir() and (d / "__init__.py").exists() and not d.name.startswith("_")
    )
    return names

def _cached_plugin_module_names() -> set[str]:
    """Return relative names of plugin modules already in ``sys.modules``.

    The clear-listener invalidates what is actually imported rather than the
    on-disk listing -- a module not in ``sys.modules`` cannot hold a spent
    registration body, and deriving the set from ``sys.modules`` keeps the
    mark immune to patched-out filesystem helpers.

    Only modules whose top-level body can register a language count:
    first-level packages (``python``, reached as ``python`` or via a
    submodule such as ``python.detectors`` -- the package entry is always
    imported with its children) and single-file ``plugin_*.py`` modules.
    Private components (``_framework``) and plain modules (``framework``)
    are not plugins and are skipped.
    """
    prefix = _LANGUAGE_BASE_PACKAGE + "."
    names: set[str] = set()
    for module_name in sys.modules:
        if not module_name.startswith(prefix):
            continue
        component = module_name[len(prefix) :].split(".", 1)[0]
        if not component or component.startswith("_"):
            continue
        plugin_module = sys.modules.get(prefix + component)
        if plugin_module is None:
            continue
        if component.startswith("plugin_") or getattr(
            plugin_module, "__path__", None
        ) is not None:
            names.add("." + component)
    return names


def _module_origin_in(module: object, lang_dir: Path) -> bool:
    """Whether *module*'s source lives under *lang_dir*.

    A stale mark names a slot, not the bytes behind it: a sweep over a
    different directory (a test pointing discovery at ``tmp_path``) must not
    re-execute a cached module that came from elsewhere just because the
    names collide -- the reload would bypass whatever importer that sweep is
    exercising.  Origin-less modules (test doubles injected into
    ``sys.modules``) count as in scope: reloading is the only way their body
    can re-run.
    """
    origin = getattr(module, "__file__", None)
    if origin is None:
        search_path = getattr(module, "__path__", None)
        origin = next(iter(search_path), None) if search_path else None
    if origin is None:
        return True
    try:
        return lang_dir in Path(origin).resolve().parents
    except OSError:
        return True


def _import_plugin_module(module_name: str, lang_dir: Path) -> object:
    """Import one plugin module, re-executing a body a reset invalidated.

    A plain import of a cached module is a no-op, which is exactly why a reset
    used to strand the plugins that register from their package body.  For a
    module the reset marked stale the importer is consulted first: a patched
    ``importlib.import_module`` still sees the name -- and may raise or hand
    back a different module, in which case that answer is authoritative --
    and only when it returns the very object already cached (a genuine
    no-op: the body cannot re-fire by itself) does ``importlib.reload``
    force the re-execution.  Reloading keeps the module object itself.  The
    object has to survive: its cached submodules are reached by attribute
    (``languages.python.detectors``), which a fresh module object would not
    carry, and callers hold references across the reload.

    A stale mark whose cached module did not come from *lang_dir* is left
    standing: the sweep the mark belongs to is another directory's, and the
    name is handed to the importer untouched instead of reloading foreign
    code.

    The staleness marker is cleared only once the body has actually run, so a
    reload that raises is retried by the next attempt instead of leaving a
    cached module whose registration never fired.
    """
    full_name = _LANGUAGE_BASE_PACKAGE + module_name
    cached = (
        sys.modules.get(full_name) if module_name in _STALE_PLUGIN_MODULES else None
    )
    if cached is None:
        module = importlib.import_module(module_name, _LANGUAGE_BASE_PACKAGE)
    elif getattr(getattr(cached, "__spec__", None), "_initializing", False):
        # Re-entrant load (a plugin body reaching ``load_all`` through
        # ``get_lang``) while that very module is still initialising:
        # hand back the partial module, exactly as ``import_module``
        # would.  Reloading it here would re-execute its body inside its
        # own execution.
        return cached
    elif not _module_origin_in(cached, lang_dir):
        # The mark is for this name but not this directory's cached module:
        # let the (possibly patched) importer resolve the name, and keep the
        # mark -- the foreign body still owes its re-execution.
        return importlib.import_module(module_name, _LANGUAGE_BASE_PACKAGE)
    else:
        module = importlib.import_module(module_name, _LANGUAGE_BASE_PACKAGE)
        if module is cached:
            module = importlib.reload(cached)
    _STALE_PLUGIN_MODULES.discard(module_name)
    return module


def _import_plugin_into(
    module_name: str, lang_dir: Path, failures: dict[str, BaseException]
) -> bool:
    """Import one built-in plugin and run its entrypoint, recording a failure."""
    try:
        module = _import_plugin_module(module_name, lang_dir)
        _register_module_entrypoint(module)
    except _BUILTIN_PLUGIN_ERRORS as ex:
        failures[module_name] = ex
        return False
    failures.pop(module_name, None)
    return True


def _import_plugin_modules(lang_dir: Path, failures: dict[str, BaseException]) -> None:
    """Import every built-in plugin, degrading per plugin on failure.

    Each plugin's failure costs only that plugin: the rest still load, and the
    error is recorded for reporting rather than aborting the sweep.

    Every plugin that failed gets exactly one second chance *after* the sweep,
    because a plugin body may legitimately fail on state the sweep has not
    produced yet: it can consult the registry itself (``get_lang``, a
    tree-sitter spec lookup, another plugin's markers), and a plugin that sorts
    before its dependency simply is not there yet.  Recording that as a
    permanent failure stranded the language for the rest of the process, under a
    WARNING that blamed a broken install, even though re-importing it once the
    catalogue exists works.  One retry, never a loop: a genuinely broken plugin
    is retried a single time per sweep, so a broken install cannot make every
    load re-execute it.  The retry runs before any user plugin is executed, so
    it only ever revisits built-ins: re-running a plugin that came out of the
    scanned repository is not something to do behind the operator's back.
    """
    for module_name in _plugin_module_names(lang_dir):
        _import_plugin_into(module_name, lang_dir, failures)

    for module_name in sorted(failures):
        if _import_plugin_into(module_name, lang_dir, failures):
            logger.debug(
                "Language plugin %s imported on a second attempt; it depends on "
                "state another plugin registers later in the sweep.",
                module_name,
            )


def reset_runtime_state() -> None:
    """Clear mutable language discovery runtime state behind one boundary.

    Clearing the registry alone strands most languages.  Registration for the
    shipped plugins is an import-time side effect of the package body
    (``generic_tool_lang(...)``), not an explicit ``register()`` entrypoint, so
    the packages stay in ``sys.modules`` with their side effect already fired:
    the next :func:`load_all` re-imports them as a no-op and only the packages
    that expose ``register()`` come back -- 23 of 31 languages went missing.

    So the reset also marks every plugin module stale, which makes the next
    :func:`load_all` reload them (see :func:`_import_plugin_module`) and re-fire
    those side effects.  The re-execution is left to the load: a reset imports
    nothing and therefore executes no (possibly user-supplied) plugin.

    Names are computed before anything is cleared, so an unreadable language
    directory raises with the registry untouched instead of leaving a
    half-reset state behind.
    """
    module_names = _plugin_module_names(_language_package_dir())
    state.clear()
    _STALE_PLUGIN_MODULES.clear()
    _STALE_PLUGIN_MODULES.update(module_names)


def _reloads_pending() -> bool:
    """Whether an invalidation still has plugin bodies left to re-execute.

    Only marks for modules the next sweep would actually import count: a
    mark for a name the current directory no longer lists can never re-fire,
    and must not block the idempotent fast path forever.  An unreadable
    listing cannot prove the marks stale, so it counts as pending -- the
    sweep below surfaces the same error.
    """
    if not _STALE_PLUGIN_MODULES:
        return False
    try:
        expected = set(_plugin_module_names(_language_package_dir()))
    except OSError:
        return True
    return not _STALE_PLUGIN_MODULES.isdisjoint(expected)


def load_all() -> None:
    """Import all language modules to trigger registration.

    Idempotent once a load completes: later calls only re-report the failures
    it recorded -- unless a clear or reset left plugin bodies to re-execute
    (:func:`_reloads_pending`), which forces a real sweep so the
    registrations the clear wiped out come back.  A load that aborts halfway
    rolls the load-attempted marker back so the next call retries instead of
    short-circuiting on a partially populated registry, and keeps the
    failures collected before the abort.
    """
    if (
        state.was_load_attempted()
        and state.all_keys()
        and not _reloads_pending()
    ):
        _report_load_errors_for_load_all()
        return

    # Mark load-attempted early to guard against re-entrancy: if a plugin
    # import transitively triggers load_all() again (e.g. via get_lang()),
    # the was_load_attempted() check above will short-circuit instead of
    # re-importing partially-initialised modules.  The ``finally`` below clears
    # the marker again when the load never reaches completion.
    state.set_load_attempted(True)
    failures: dict[str, BaseException] = {}
    completed = False
    try:
        lang_dir = _language_package_dir()

        # Discover single-file plugins (plugin_<name>.py) and package plugins,
        # each one isolated: a broken plugin costs only itself.
        _import_plugin_modules(lang_dir, failures)

        # Discover user plugins from <active-project-root>/.amussis/plugins/*.py
        # These are arbitrary code from the scan target. Permission must come from
        # the operator -- env, --trust-plugins, the operator config file, or an
        # operator-trusted root that contains this directory (PLAN-D §1).
        try:
            user_plugin_dir = get_project_root() / ".amussis" / "plugins"
            if user_plugin_dir.is_dir():
                _load_user_plugins(user_plugin_dir, failures)
        except OSError as exc:
            log_best_effort_failure(logger, "discover user plugins", exc)

        completed = True
    finally:
        # Preserve whatever was collected, including when the loop aborted, and
        # leave the load-attempted marker set only for a completed load: a
        # partial registry has to stay retryable rather than be mistaken for a
        # finished catalogue whose missing languages are merely "unknown".
        state.set_load_errors(failures)
        state.set_load_attempted(completed)
        _report_load_errors_for_load_all()


def _load_user_plugins(
    user_plugin_dir: Path, failures: dict[str, BaseException]
) -> None:
    """Execute plugins from *user_plugin_dir* if, and only if, the operator allowed it.

    Split out of :func:`load_all` so the trust boundary can be exercised directly
    instead of only through a full language-discovery run.

    Authorisation is **per file**: the coarse gate only answers "did the operator
    opt in globally", while :func:`plugin_trust_decision` also checks that this
    exact resolved path has a matching pinned digest. Trusting a directory would
    let a later commit swap the bytes under an approval that was given for
    different code.
    """
    candidates = sorted(user_plugin_dir.glob("*.py"))
    if not candidates:
        return

    # Evaluate the coarse gate first so an unexpected error inside it propagates
    # instead of being flattened into a quiet "not trusted". A pinned file is an
    # operator approval in its own right, so it satisfies the gate too.
    if not _user_plugins_trusted() and not trusted_plugin_pins():
        logger.warning(
            "Skipping plugins in %s — no operator approval is in effect. Plugins "
            "execute arbitrary code from the scanned repository, so approval has "
            "to come from you, not from the repo's config file. To approve: "
            "`amussis plugins trust %s` (or set AMUSSIS_TRUST_PLUGINS=1 "
            "for this run only).",
            user_plugin_dir,
            user_plugin_dir,
        )
        return

    for f in candidates:
        decision = plugin_trust_decision(f)
        if not decision.allowed:
            logger.warning("%s", decision.message)
            continue
        logger.info("%s", decision.message)
        spec = importlib.util.spec_from_file_location(
            f"amussis_user_plugin_{f.stem}", f
        )
        if spec and spec.loader:
            try:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                _register_module_entrypoint(mod)
            except _PLUGIN_IMPORT_ERRORS as ex:
                failures[f"user:{f.name}"] = ex


def user_plugins_present(project_root: Path | None = None) -> bool:
    """Whether *project_root* ships any user plugin files.

    ``load_all`` executes ``<active project root>/.amussis/plugins/*.py``
    when the operator trusts them, and such a plugin may claim any marker —
    including a built-in one — and win the file-count tie-break.  Callers that
    reason about languages *without* loading plugins need to know that their
    view is incomplete.

    *project_root* names the root to inspect; omitting it inspects the active
    project root, which is the directory :func:`load_all` scans and executes.
    A caller reasoning about a *different* directory has to ask about both
    roots: the active one for what the dynamic path will run, and its own for
    what a plugin there could claim once it is scanned.  Probing only the
    scanned root misses the active root's plugin, and that is the one whose
    execution can change the answer.

    Deliberately broader than the trust check: an untrusted plugin in the
    inspected root only costs a caller its shortcut, never a different answer.
    ``True`` on an unreadable directory is the fail-closed direction for the
    same reason.

    Lives here because this module already owns the plugin directory (and is
    root-sandboxed by the test suite); see :func:`_load_user_plugins`.
    """
    root = get_project_root() if project_root is None else project_root
    try:
        user_plugin_dir = root / ".amussis" / "plugins"
        return user_plugin_dir.is_dir() and any(user_plugin_dir.glob("*.py"))
    except OSError:
        return True


def load_single_plugin(name: str) -> bool:
    """Import and register one package plugin, exactly as :func:`load_all` does.

    Lives here with the other import machinery so ``_BUILTIN_PLUGIN_ERRORS`` and
    ``_register_module_entrypoint`` stay private to this module.

    A failure is swallowed rather than recorded: the caller falls through to
    ``load_all``, which retries the import and reports the error at the level
    its cause deserves (WARNING for a broken install, DEBUG for an absent
    optional extra).  Recording it here too would report it twice, from a
    function that has no business owning that policy.

    Registration is kept, not undone.  It is an import side effect, so the
    plugin would be registered by any later ``load_all`` anyway — but only the
    first import of a module runs its ``register_lang`` call, so undoing the
    registration here would strand that language unregistered for the rest of
    the process (``importlib`` hands back the cached module, whose side effect
    has already fired).  For the same reason this goes through
    :func:`_import_plugin_module`: after a reset the cached body has *not*
    fired against the emptied registry, and only a reload re-registers it.
    Callers that care about order must therefore not depend on registry
    insertion order.

    Only package plugins (``languages/<name>/``) are loaded by name.  A
    single-file ``plugin_<name>.py`` plugin — none exist today — makes the
    import fail, which returns ``False`` and hands the question to
    ``load_all``: correct, just not accelerated.
    """
    try:
        module = _import_plugin_module(f".{name}", _language_package_dir())
        _register_module_entrypoint(module)
    except _BUILTIN_PLUGIN_ERRORS:
        return False
    return state.is_registered(name)


def _on_registry_cleared() -> None:
    """Mark imported plugin modules stale after a bare :func:`state.clear`.

    ``clear()`` empties the registry but cannot un-import the packages whose
    bodies populated it: a plain re-import returns the cached module without
    re-firing ``generic_tool_lang(...)`` / ``declare_treesitter(...)``, so a
    clear followed by :func:`load_all` resurrected only the plugins with a
    ``register()`` entrypoint.  Marking the already-imported plugins makes
    the next load re-execute those bodies -- the same invalidation
    :func:`reset_runtime_state` performs from the on-disk listing, derived
    here from ``sys.modules`` because a clear does not know which directory
    the next sweep will use.

    The marks persist until their module actually re-runs: a sweep over a
    different directory must not spend them, so :func:`load_all` cannot
    discard them wholesale on completion.
    """
    _STALE_PLUGIN_MODULES.update(_cached_plugin_module_names())


state.register_clear_listener(_on_registry_cleared)


__all__ = [
    "load_all",
    "load_single_plugin",
    "raise_load_errors",
    "reset_runtime_state",
    "user_plugins_present",
]
