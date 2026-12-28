"""Row encoding/decoding for the SQLite state backend.

Keeps surrogate-safe index text, payload JSON and canonical digest validation
together, separate from the store transaction/connection code.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.base.exception_sets import StateStorageCorruptError
from amussis.engine._state import sqlite_support as support

MISSING = object()


def _work_item_row(item_id: object, item: object) -> tuple[Any, ...]:
    fields: tuple[Any, ...] = (
        (
            support.as_optional_str(item.get("status")),
            support.as_optional_str(item.get("detector")),
            support.as_optional_str(item.get("file")),
            support.as_optional_int(item.get("tier")),
            support.as_optional_str(item.get("confidence")),
        )
        if isinstance(item, Mapping)
        else (None, None, None, None, None)
    )
    encoded_fields = tuple(
        support.encode_index_text(field) if isinstance(field, str) else field
        for field in fields
    )
    return (
        support.encode_index_text(str(item_id)),
        *encoded_fields,
        support.dump_compact(item),
    )


def _history_row(idx: int, entry: object) -> tuple[int, str | None, str]:
    ts = (
        support.as_optional_str(entry.get("timestamp"))
        if isinstance(entry, Mapping)
        else None
    )
    if isinstance(ts, str):
        ts = support.encode_index_text(ts)
    return (idx, ts, support.dump_compact(entry))


def _dimension_score_row(
    name: object, entry: object
) -> tuple[str, float | None, float | None, str]:
    if isinstance(entry, Mapping):
        score = support.as_optional_float(entry.get("score"))
        strict = support.as_optional_float(
            entry.get("strict_score", entry.get("strict"))
        )
    else:
        score = strict = None
    return (support.encode_index_text(str(name)), score, strict, support.dump_compact(entry))


def _work_item_rows_for(value: object) -> list[tuple[Any, ...]] | None:
    if not isinstance(value, Mapping):
        return None
    return [_work_item_row(item_id, item) for item_id, item in value.items()]


def _history_rows_for(value: object) -> list[tuple[int, str | None, str]] | None:
    if not isinstance(value, list):
        return None
    return [_history_row(idx, entry) for idx, entry in enumerate(value)]


def _dimension_score_rows_for(
    value: object,
) -> list[tuple[str, float | None, float | None, str]] | None:
    if not isinstance(value, Mapping):
        return None
    return [_dimension_score_row(name, entry) for name, entry in value.items()]


_SECTION_ROW_BUILDERS = {
    "work_items": _work_item_rows_for,
    "scan_history": _history_rows_for,
    "dimension_scores": _dimension_score_rows_for,
}


def prepare_rows(
    state: Mapping[str, Any], content_sha256: str | None
) -> tuple[
    list[tuple[str, str]],
    list[tuple[Any, ...]],
    list[tuple[int, str | None, str]],
    list[tuple[str, float | None, float | None, str]],
]:
    support.reject_reserved_keys(state)
    digest = support.state_content_sha256(state)
    if content_sha256 is not None and content_sha256 != digest:
        raise ValueError("content_sha256 must match the canonical state digest")
    meta_rows: list[tuple[str, str]] = []
    work_item_rows: list[tuple[Any, ...]] = []
    history_rows: list[tuple[int, str | None, str]] = []
    score_rows: list[tuple[str, float | None, float | None, str]] = []
    present_tables: list[str] = []
    all_tables = support.ALL_NORMALIZED_TABLES
    rows_by_table: dict[str, list[Any]] = {
        "work_items": work_item_rows,
        "scan_history": history_rows,
        "dimension_scores": score_rows,
    }

    for key, value in state.items():
        encoded_key = support.encode_index_text(str(key))
        builder = _SECTION_ROW_BUILDERS.get(key)
        section_rows = builder(value) if builder is not None else None
        if section_rows is None:
            meta_rows.append((encoded_key, support.dump_compact(value)))
            continue
        present_tables.append(key)
        rows_by_table[key].extend(section_rows)

    assert all(name in all_tables for name in present_tables)
    meta_rows.append(
        (support.PRESENT_TABLES_META_KEY, support.dump_compact(present_tables))
    )
    meta_rows.append((support.CONTENT_SHA256_META_KEY, support.dump_compact(digest)))
    return meta_rows, work_item_rows, history_rows, score_rows


def verify_integrity(conn: sqlite3.Connection, db_path: Path) -> None:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    if rows != [("ok",)]:
        details = "; ".join(str(row[0]) for row in rows[:5])
        raise StateStorageCorruptError(
            f"SQLite integrity check failed for {db_path}: {details or 'no result'}"
        )


def _decode_digest(raw_digest: object, db_path: Path) -> str:
    if not (
        isinstance(raw_digest, str)
        and len(raw_digest) == 64
        and all(char in "0123456789abcdef" for char in raw_digest)
    ):
        raise StateStorageCorruptError(
            f"SQLite state at {db_path} has missing or invalid content SHA-256"
        )
    return raw_digest


def _decode_meta_rows(conn: sqlite3.Connection, db_path: Path) -> dict[str, Any]:
    state: dict[str, Any] = {}
    for key, value_json in conn.execute(
        "SELECT key, value_json FROM state_meta ORDER BY rowid ASC"
    ):
        if not isinstance(key, str) or not isinstance(value_json, str):
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} has invalid metadata rows"
            )
        decoded_key = support.decode_index_text(key)
        if decoded_key in state:
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} has duplicate metadata key {decoded_key!r}"
            )
        state[decoded_key] = json.loads(value_json)
    return state


def _valid_present_table_name(name: object) -> bool:
    return isinstance(name, str) and name in support.ALL_NORMALIZED_TABLES


def _validate_present_tables(raw_present: object, db_path: Path) -> list[str]:
    if not isinstance(raw_present, list) or not all(
        _valid_present_table_name(name) for name in raw_present
    ):
        raise StateStorageCorruptError(
            f"SQLite state at {db_path} has invalid normalized-table metadata"
        )
    return raw_present


def _decode_work_items(
    conn: sqlite3.Connection, db_path: Path, state: dict[str, Any]
) -> None:
    state["work_items"] = {}
    work_items: dict[str, Any] = state["work_items"]
    for item_id, payload_json in conn.execute(
        "SELECT id, payload_json FROM work_items ORDER BY rowid ASC"
    ):
        if not isinstance(item_id, str) or not isinstance(payload_json, str):
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} has invalid work item rows"
            )
        decoded_id = support.decode_index_text(item_id)
        if decoded_id in work_items:
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} has duplicate work item {decoded_id!r}"
            )
        work_items[decoded_id] = json.loads(payload_json)


def _decode_scan_history(
    conn: sqlite3.Connection, db_path: Path, state: dict[str, Any]
) -> None:
    state["scan_history"] = []
    scan_history: list[Any] = state["scan_history"]
    for (payload_json,) in conn.execute(
        "SELECT payload_json FROM scan_history ORDER BY idx ASC"
    ):
        if not isinstance(payload_json, str):
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} has invalid scan history rows"
            )
        scan_history.append(json.loads(payload_json))


def _decode_dimension_scores(
    conn: sqlite3.Connection, db_path: Path, state: dict[str, Any]
) -> None:
    state["dimension_scores"] = {}
    dimension_scores: dict[str, Any] = state["dimension_scores"]
    for name, payload_json in conn.execute(
        "SELECT name, payload_json FROM dimension_scores ORDER BY rowid ASC"
    ):
        if not isinstance(name, str) or not isinstance(payload_json, str):
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} has invalid dimension score rows"
            )
        decoded_name = support.decode_index_text(name)
        if decoded_name in dimension_scores:
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} has duplicate dimension score {decoded_name!r}"
            )
        dimension_scores[decoded_name] = json.loads(payload_json)


def decode_state(conn: sqlite3.Connection, db_path: Path) -> dict[str, Any]:
    state = _decode_meta_rows(conn, db_path)
    raw_present = state.pop(support.PRESENT_TABLES_META_KEY, MISSING)
    raw_digest = state.pop(support.CONTENT_SHA256_META_KEY, MISSING)
    validated_tables = _validate_present_tables(raw_present, db_path)
    digest = _decode_digest(raw_digest, db_path)
    present_tables = set(validated_tables)
    if "work_items" in present_tables and "work_items" not in state:
        _decode_work_items(conn, db_path, state)
    if "scan_history" in present_tables and "scan_history" not in state:
        _decode_scan_history(conn, db_path, state)
    if "dimension_scores" in present_tables and "dimension_scores" not in state:
        _decode_dimension_scores(conn, db_path, state)
    actual_digest = support.state_content_sha256(state)
    if actual_digest != digest:
        raise StateStorageCorruptError(
            f"SQLite state at {db_path} content SHA-256 mismatch"
        )
    return state


__all__ = ["decode_state", "prepare_rows", "verify_integrity"]
