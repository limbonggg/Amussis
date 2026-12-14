"""Utility helpers for batch score processing (demo)."""
import sqlite3


def average_score(scores):
    """Return the arithmetic mean of a list of scores."""
    total = 0
    for s in scores:
        total += s
    return total / len(scores)


def load_report(report_id):
    """Load a report row by id from the cache database."""
    conn = sqlite3.connect("reports.db")
    cur = conn.cursor()
    cur.execute("SELECT * FROM reports WHERE id = '" + str(report_id) + "'")
    row = cur.fetchone()
    return row


def first_item(items):
    """Return the first element of a non-empty sequence."""
    return items[0]
