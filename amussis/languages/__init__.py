"""Language registration API focused on canonical framework boundaries.

Runtime code should prefer ``amussis.languages.framework`` for framework
access; this module stays limited to registration and language lookup.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from amussis.languages.framework import (
    LangConfig,
    auto_detect_lang,
    available_langs,
    get_lang,
    make_lang_config,
)
from amussis.languages._framework.contract_validation import validate_lang_contract
from amussis.languages._framework.policy import REQUIRED_DIRS, REQUIRED_FILES
from amussis.languages._framework.registry.registration import (
    register_lang_class,
)
from amussis.languages._framework.registry.state import register
from amussis.languages._framework.structure_validation import validate_lang_structure

T = TypeVar("T")


def register_lang(name: str) -> Callable[[T], T]:
    """Decorator to register a language config class.

    Validates structure, instantiates the class, validates the contract,
    and stores the *instance* in the registry.

    Raises:
        ValueError: if the plugin package layout fails structure validation,
            or the instantiated config fails contract validation.
    """

    def decorator(cls: T) -> T:
        register_lang_class(
            name,
            cls,
            validate_lang_structure_fn=validate_lang_structure,
        )
        return cls

    return decorator


def register_generic_lang(name: str, cfg: LangConfig) -> None:
    """Register a pre-built language plugin instance (no package structure required).

    Raises:
        ValueError: if *cfg* fails :func:`validate_lang_contract` validation.
    """
    validate_lang_contract(name, cfg)
    register(name, cfg)

__all__ = [
    "REQUIRED_FILES",
    "REQUIRED_DIRS",
    "register_lang",
    "register_generic_lang",
    "get_lang",
    "available_langs",
    "auto_detect_lang",
    "make_lang_config",
    "validate_lang_structure",
    "validate_lang_contract",
]
