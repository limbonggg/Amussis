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

    for key, value in state.items():
        encoded_key = support.encode_index_text(str(key))
        if key == "work_items" and isinstance(value, Mapping):
            present_tables.append("work_items")
            for item_id, item in value.items():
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
                work_item_rows.append(
                    (
                        support.encode_index_text(str(item_id)),
                        *encoded_fields,
                        support.dump_compact(item),
                    )
                )
        elif key == "scan_history" and isinstance(value, list):
            present_tables.append("scan_history")
            for idx, entry in enumerate(value):
                ts = (
                    support.as_optional_str(entry.get("timestamp"))
                    if isinstance(entry, Mapping)
                    else None
                )
                if isinstance(ts, str):
                    ts = support.encode_index_text(ts)
                history_rows.append((idx, ts, support.dump_compact(entry)))
        elif key == "dimension_scores" and isinstance(value, Mapping):
            present_tables.append("dimension_scores")
            for name, entry in value.items():
                if isinstance(entry, Mapping):
                    score = support.as_optional_float(entry.get("score"))
                    strict = support.as_optional_float(
                        entry.get("strict_score", entry.get("strict"))
                    )
                else:
                    score = strict = None
                score_rows.append(
                    (
                        support.encode_index_text(str(name)),
                        score,
                        strict,
                        support.dump_compact(entry),
                    )
                )
        else:
            meta_rows.append((encoded_key, support.dump_compact(value)))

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


def decode_state(conn: sqlite3.Connection, db_path: Path) -> dict[str, Any]:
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
    raw_present = state.pop(support.PRESENT_TABLES_META_KEY, MISSING)
    raw_digest = state.pop(support.CONTENT_SHA256_META_KEY, MISSING)
    if not isinstance(raw_present, list) or any(
        not isinstance(name, str) or name not in support.ALL_NORMALIZED_TABLES
        for name in raw_present
    ):
        raise StateStorageCorruptError(
            f"SQLite state at {db_path} has invalid normalized-table metadata"
        )
    digest = _decode_digest(raw_digest, db_path)
    present_tables = set(raw_present)
    if "work_items" in present_tables and "work_items" not in state:
        state["work_items"] = {}
        for item_id, payload_json in conn.execute(
            "SELECT id, payload_json FROM work_items ORDER BY rowid ASC"
        ):
            if not isinstance(item_id, str) or not isinstance(payload_json, str):
                raise StateStorageCorruptError(
                    f"SQLite state at {db_path} has invalid work item rows"
                )
            decoded_id = support.decode_index_text(item_id)
            if decoded_id in state["work_items"]:
                raise StateStorageCorruptError(
                    f"SQLite state at {db_path} has duplicate work item {decoded_id!r}"
                )
            state["work_items"][decoded_id] = json.loads(payload_json)
    if "scan_history" in present_tables and "scan_history" not in state:
        state["scan_history"] = []
        for (payload_json,) in conn.execute(
            "SELECT payload_json FROM scan_history ORDER BY idx ASC"
        ):
            if not isinstance(payload_json, str):
                raise StateStorageCorruptError(
                    f"SQLite state at {db_path} has invalid scan history rows"
                )
            state["scan_history"].append(json.loads(payload_json))
    if "dimension_scores" in present_tables and "dimension_scores" not in state:
        state["dimension_scores"] = {}
        for name, payload_json in conn.execute(
            "SELECT name, payload_json FROM dimension_scores ORDER BY rowid ASC"
        ):
            if not isinstance(name, str) or not isinstance(payload_json, str):
                raise StateStorageCorruptError(
                    f"SQLite state at {db_path} has invalid dimension score rows"
                )
            decoded_name = support.decode_index_text(name)
            if decoded_name in state["dimension_scores"]:
                raise StateStorageCorruptError(
                    f"SQLite state at {db_path} has duplicate dimension score {decoded_name!r}"
                )
            state["dimension_scores"][decoded_name] = json.loads(payload_json)
    actual_digest = support.state_content_sha256(state)
    if actual_digest != digest:
        raise StateStorageCorruptError(
            f"SQLite state at {db_path} content SHA-256 mismatch"
        )
    return state


__all__ = ["decode_state", "prepare_rows", "verify_integrity"]
