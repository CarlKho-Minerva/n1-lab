"""Owner-only daily writing. The writable database lives on the OpenHost data volume."""
import datetime as dt
import json
from pathlib import Path
import re
import sqlite3

MAX_BODY = 2_000_000
METRICS = ("typed", "pasted", "deletions", "pauses")


class Conflict(Exception):
    pass


def day_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Invalid journal date")
    dt.date.fromisoformat(value)
    return value


def connect(data):
    folder = Path(data) / "thoughttrace"
    folder.mkdir(mode=0o700, exist_ok=True)
    con = sqlite3.connect(folder / "journal.sqlite", timeout=8)
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS days (day TEXT PRIMARY KEY, rev INTEGER NOT NULL, body TEXT NOT NULL, metrics TEXT NOT NULL, modified TEXT NOT NULL)")
    return con


def empty(day):
    return dict(day=day, rev=0, body="", metrics=dict.fromkeys(METRICS, 0), modified=None)


def unpack(row):
    return {**dict(row), "metrics": json.loads(row["metrics"])}


def read(con, day):
    row = con.execute("SELECT * FROM days WHERE day=?", (day_key(day),)).fetchone()
    return unpack(row) if row else empty(day)


def save(con, payload):
    day = day_key(payload["day"])
    rev, body, metrics = (payload[k] for k in ("rev", "body", "metrics"))
    if type(rev) is not int or rev < 0 or not isinstance(body, str) or len(body.encode("utf-8")) > 450_000:
        raise ValueError("Invalid or oversized entry (450 KB maximum)")
    if not isinstance(metrics, dict) or set(metrics) != set(METRICS) or any(
        type(v) is not int or not 0 <= v <= 2**40 for v in metrics.values()
    ):
        raise ValueError("Invalid writing counts")
    with con:
        con.execute("BEGIN IMMEDIATE")
        old = read(con, day)
        if old["body"] == body and old["metrics"] == metrics:
            return old
        if old["rev"] != rev:
            raise Conflict("Another edit was saved. Your draft is still on this device.")
        modified = dt.datetime.now(dt.timezone.utc).isoformat()
        con.execute("INSERT OR REPLACE INTO days VALUES (?, ?, ?, ?, ?)",
                    (day, rev + 1, body, json.dumps(metrics), modified))
    return dict(day=day, rev=rev + 1, body=body, metrics=metrics, modified=modified)


def export_delta(data, known):
    """Stream only changed entries, from a consistent SQLite snapshot."""
    from contextlib import closing
    with closing(connect(data)) as con:
        count = 0
        for row in con.execute("SELECT day, rev FROM days ORDER BY day"):
            if known.get(row["day"]) != row["rev"]:
                entry = read(con, row["day"])
                print(json.dumps(entry, ensure_ascii=True))
                count += 1
        print(json.dumps({"complete": count}))


if __name__ == "__main__":
    import os
    import sys
    export_delta(os.environ["OPENHOST_APP_DATA_DIR"], json.load(sys.stdin))
