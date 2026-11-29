"""Language runtime-option parsing helpers."""

from __future__ import annotations


class LangRuntimeOptionsError(ValueError):
    """Raised when --lang-opt values cannot be parsed or normalized."""

    def __init__(self, message: str, *, supported_options: list[str] | None = None):
        super().__init__(message)
        self.supported_options = supported_options or []

    def render(self, *, lang_name: str) -> str:
        """The full user-facing text: the error plus the supported-options hint.

        The CLI funnel prints ``str(exc)`` once, so the hint has to travel with
        the exception.  Printing the hint separately here and again through the
        funnel produced the same error line twice, the second time without the
        hint.
        """
        hint = ", ".join(self.supported_options) if self.supported_options else "(none)"
        return f"{self}\n  Supported {lang_name} runtime options: {hint}"


def parse_lang_opt_assignments(raw_values: list[str] | None) -> dict[str, str]:
    """Parse repeated KEY=VALUE --lang-opt inputs."""
    values = raw_values or []
    parsed: dict[str, str] = {}
    for raw in values:
        text = (raw or "").strip()
        if not text:
            continue
        if "=" not in text:
            raise ValueError(f"Invalid --lang-opt '{raw}'. Expected KEY=VALUE.")
        key, value = text.split("=", 1)
        key = key.strip().replace("-", "_")
        if not key:
            raise ValueError(f"Invalid --lang-opt '{raw}'. Missing option key.")
        parsed[key] = value.strip()
    return parsed


def resolve_lang_runtime_options(args, lang) -> dict[str, object]:
    """Resolve runtime options from generic --lang-opt inputs."""
    try:
        options = parse_lang_opt_assignments(getattr(args, "lang_opt", None))
    except ValueError as exc:
        raise LangRuntimeOptionsError(str(exc)) from exc

    try:
        return lang.normalize_runtime_options(options, strict=True)
    except KeyError as exc:
        supported = sorted((lang.runtime_option_specs or {}).keys())
        raise LangRuntimeOptionsError(
            str(exc),
            supported_options=supported,
        ) from exc


__all__ = [
    "LangRuntimeOptionsError",
    "parse_lang_opt_assignments",
    "resolve_lang_runtime_options",
]
