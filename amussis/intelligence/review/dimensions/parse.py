"""Shared helpers for review subcommands."""

from __future__ import annotations

from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import format_name_list
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import scored_dimensions_for_lang

def parse_dimension_list(args: object) -> list[str] | None:
    """Parse ``--dimensions`` into a list in the order the CLI named them.

    The order is part of the contract: it drives the packet's dimension list,
    the rendered prompts, the batch assignment and the ``--dimensions`` value
    echoed in ``next_command``. Returning a ``set`` made every one of those
    hash-order dependent, so two identical invocations in different processes
    emitted different packets.

    Duplicates are dropped (first occurrence wins) so ``--dimensions a,a,b``
    and ``--dimensions a,b`` produce the same packet.

    Every name is normalised to canonical snake_case (``normalize_dimension_name``)
    before dedup: language data must ship canonical names (enforced at payload
    load), so the packet's dimension list, the prompt lookup and the scored-set
    comparison all use the identical spelling no matter how the operator typed
    the flag.
    """
    raw = getattr(args, "dimensions", None)
    if not isinstance(raw, str) or not raw.strip():
        return None
    dimensions: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        dimension = normalize_dimension_name(part)
        if not dimension or dimension in seen:
            continue
        seen.add(dimension)
        dimensions.append(dimension)
    return dimensions or None

def parse_dimensions(args: object) -> set[str] | None:
    """Parse ``--dimensions`` into a set, or ``None`` if absent.

    Membership-only callers (preflight gating, dimension validation) want a
    set; anything that persists or renders the dimensions in order must call
    :func:`parse_dimension_list` instead.
    """
    dimensions = parse_dimension_list(args)
    return set(dimensions) if dimensions else None

def validate_requested_dimensions(
    dimensions: list[str] | None,
    *,
    lang_name: str,
) -> None:
    """Refuse a requested dimension the language does not score.

    A dimension outside the scored set cannot be recorded: the scorecard and
    the subjective pool both work from the scored list, so a score for it
    would never be counted. Some unscored names still carry a rubric, which
    is what makes them dangerous -- a reviewer grades them and the score is
    dropped silently. The refusal names the offending dimensions and the
    valid set, so the operator can fix the flag without reading the source.

    Inputs arrive canonical: ``parse_dimension_list`` normalises every name
    and language data is enforced canonical at payload load, so this compares
    spellings that already agree. Both checks below are belt-and-braces for
    callers that build a list directly (tests, future config wiring): a
    non-canonical spelling is refused even when its canonical form is scored,
    because the packet would key the prompt lookup on the raw spelling and
    build a batch with no rubric; and a name outside the scored set is refused
    because no scoring path would ever read its score.
    """
    if not dimensions:
        return
    valid = scored_dimensions_for_lang(lang_name)
    if not valid:
        # Reachable only for a blank or non-str language name: an unknown
        # name still resolves to the shared base dimension set, so this
        # guard fires exactly when there is no language to validate against.
        return
    valid_set = {normalize_dimension_name(dim) for dim in valid}
    invalid = sorted(
        {
            dim
            for dim in dimensions
            if dim != normalize_dimension_name(dim)
            or normalize_dimension_name(dim) not in valid_set
        }
    )
    if not invalid:
        return
    raise UsageError(
        f"Invalid dimensions for language '{lang_name}': {format_name_list(invalid)}. "
        f"Valid dimensions: {', '.join(sorted(valid_set))}"
    )
