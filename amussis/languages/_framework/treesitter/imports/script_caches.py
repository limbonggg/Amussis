"""Bounded cache primitives for script import resolvers.

Caps follow the sibling ``resolver_cache`` module (512/32 entry ``lru_cache``
caps); byte accounting is unnecessary -- keys and values are short path
strings, except Luau module indexes which are capped by scan count.
"""

from __future__ import annotations

from collections import OrderedDict

_MAX_PHP_FILE_CACHE_ENTRIES = 512
_MAX_PHP_COMPOSER_CACHE_ENTRIES = 32
_MAX_LUAU_CACHE_ENTRIES = 32


def bounded_put(cache: OrderedDict, key, value, cap: int) -> None:
    """Store ``value`` under ``key``, evicting least-recently-used past ``cap``."""
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > cap:
        cache.popitem(last=False)


def touch(cache: OrderedDict, key) -> None:
    """Mark ``key`` most-recently-used (no-op when absent)."""
    if key in cache:
        cache.move_to_end(key)


_PHP_FILE_CACHE: OrderedDict[tuple[str, str], str | None] = OrderedDict()
_PHP_COMPOSER_CACHE: OrderedDict[str, dict[str, str | list[str]]] = OrderedDict()
_LUAU_ALIAS_CACHE: OrderedDict[str, dict[str, str]] = OrderedDict()
_LUAU_MODULE_INDEX_CACHE: OrderedDict[str, dict[str, list[str]]] = OrderedDict()
