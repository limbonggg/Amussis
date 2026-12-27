"""Row-filter predicates for disappearance verification in ``merge_issues``.

These helpers keep the public merge doors and resolution helpers focused on
operator-disposition precedence while classifying one persisted work item
against a scan pass.
"""


def _semantic_correction_skip(
    issue_id: str,
    semantic_correction_ids: set[str] | None,
) -> bool:
    return bool(
        semantic_correction_ids and issue_id in semantic_correction_ids
    )


def _absent_row_eligible(
    issue_id: str,
    status_allowed: bool,
    stranded_scan_excluded: bool,
    current_ids: set[str],
) -> bool:
    return issue_id not in current_ids and (
        status_allowed or stranded_scan_excluded
    )


def _row_skips_lang(previous: dict, lang: str | None) -> bool:
    return bool(lang and previous.get("lang") != lang)


def _row_outside_scoped_files(
    previous_file: str,
    scoped_files: frozenset[str] | None,
) -> bool:
    return scoped_files is not None and (
        previous_file.replace("\\", "/").removeprefix("./") not in scoped_files
    )


