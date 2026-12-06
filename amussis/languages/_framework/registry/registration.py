"""Shared language-plugin registration helpers."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar, cast

from . import state
from ..base.types import LangConfig
from .resolution import make_lang_config
from ..structure_validation import validate_lang_structure

ConfigType = TypeVar("ConfigType")

StructureValidator = Callable[[Path, str], None]


def register_lang_class(
    name: str,
    config_cls: type[ConfigType],
    *,
    validate_lang_structure_fn: StructureValidator = validate_lang_structure,
) -> None:
    """Register one language class through canonical framework validation flow.

    ``validate_lang_structure_fn`` is the injectable structure-validation seam:
    it is called with the plugin package directory and the language name.

    Raises:
        ValueError: if the plugin package layout fails structure validation,
            or the instantiated config fails contract validation.
    """
    module = inspect.getmodule(config_cls)
    module_file = getattr(module, "__file__", None)
    if module_file:
        validate_lang_structure_fn(Path(module_file).parent, name)
    if isinstance(config_cls, type) and issubclass(config_cls, LangConfig):
        cfg = make_lang_config(name, config_cls)
        state.register(name, cfg)
        return
    state.register(name, cast(LangConfig, config_cls))


def register_full_plugin(
    name: str,
    config_cls: type[ConfigType],
    *,
    test_coverage: object,
) -> None:
    """Register a full language plugin with uniform hooks + duplicate guard.

    Raises:
        ValueError: if the plugin package layout fails structure validation,
            or the instantiated config fails contract validation.
    """
    state.register_lang_hooks(name, test_coverage=test_coverage)
    if state.is_registered(name):
        return
    register_lang_class(name, config_cls)


__all__ = [
    "register_full_plugin",
    "register_lang_class",
]
