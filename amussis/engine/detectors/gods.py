"""God class/component detection via configurable rule-based analysis."""

from __future__ import annotations


def detect_gods(classes, rules, min_reasons: int = 2) -> tuple[list[dict], int]:
    """Find god classes/components — entities with too many responsibilities."""
    keyed: list[tuple[tuple[int, str, str, int], dict]] = []
    for cls in classes:
        reasons = []
        for rule in rules:
            value = rule.extract(cls)
            if value >= rule.threshold:
                reasons.append(f"{value} {rule.description}")

        if len(reasons) >= min_reasons:
            keyed.append(
                (
                    (-cls.loc, cls.file, cls.name, cls.line),
                    {
                        "file": cls.file,
                        "name": cls.name,
                        "loc": cls.loc,
                        "reasons": reasons,
                        "signal_text": f"{cls.name} ({', '.join(reasons[:2])})",
                        "detail": {**cls.metrics, "name": cls.name},
                    },
                )
            )
    # ``-loc`` alone is not total: equal-sized classes tie and the tie follows
    # class discovery order. ``(file, name)`` still ties for a legal same-name
    # redefinition in one file, so the declaration line completes the identity.
    keyed.sort(key=lambda item: item[0])
    return [entry for _key, entry in keyed], len(classes)


__all__ = ["detect_gods"]
