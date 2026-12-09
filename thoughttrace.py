"""Owner-only daily writing. The writable database lives on the OpenHost data volume."""
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

MAX_BODY = 2_000_000
METRICS = ("typed", "pasted", "deletions", "pauses")

# Pictures. Each is stored once under the first 16 hex of its SHA-256, so the same picture pasted on two
# days is one file, and the day's Markdown links it as ![](attachments/<name>). Obsidian resolves that
# next to the note, which is where the nightly pull puts the file.
ATTACH_MAX = 10 * 1024 * 1024
ATTACH_NAME = re.compile(r"[0-9a-f]{16}\.(?:png|jpg|gif|webp)")
ATTACH_REF = re.compile(r"\]\(attachments/([0-9a-f]{16}\.(?:png|jpg|gif|webp))(?=[\s)])")
ATTACH_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}


# Daily prompts (2026-12-09). One question a night from a book Carl owns, dated in advance. The file lives
# only on the data volume (tools/thoughttrace_prompts.py pushes it over `oh app ssh`): the questions are the
# book's text, for his own use, so they never go into this public repository or the sample data.
#   {"title": "...", "prompts": [{"day": "YYYY-MM-DD", "n": 1, "theme": "...", "text": "..."}, ...]}
PROMPTS_FILE = "prompts.json"
PROMPT_MAX = 2000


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


def load_prompts(data):
    """Every dated prompt by day, or {} when no prompts file has been pushed. A file that is there but
    unreadable raises ValueError, so a broken push shows up as an error instead of a quiet empty page."""
    path = Path(data) / "thoughttrace" / PROMPTS_FILE
    try:
        doc = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    title = doc.get("title") if isinstance(doc, dict) else None
    items = doc.get("prompts") if isinstance(doc, dict) else None
    if not isinstance(title, str) or not isinstance(items, list):
        raise ValueError("Prompts file has no title or no prompt list")
    out = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Prompts file holds something that is not a prompt")
        day, n, text, theme = item.get("day"), item.get("n"), item.get("text"), item.get("theme", "")
        if (type(n) is not int or n < 1 or not isinstance(text, str) or not text.strip()
                or len(text) > PROMPT_MAX or not isinstance(theme, str) or len(theme) > PROMPT_MAX):
            raise ValueError(f"Invalid prompt {n!r}")
        day = day_key(day)
        if day in out:
            raise ValueError(f"Two prompts for {day}")
        out[day] = dict(day=day, n=n, of=len(items), theme=theme.strip(), text=text.strip(), title=title)
    return out


def prompt_for(data, day):
    """The question dated for this day, or None."""
    return load_prompts(data).get(day_key(day))


def note_body(entry, prompt):
    """The Markdown the Obsidian copy of a day holds: the night's question as a callout above what Carl
    wrote, so the answer still makes sense when he reads it a year later. Days without one are unchanged."""
    if not prompt or not entry["body"].strip():
        return entry["body"]
    head = f"{prompt['title']} · {prompt['n']} of {prompt['of']}" + (f" · {prompt['theme']}" if prompt["theme"] else "")
    question = "\n> ".join(prompt["text"].splitlines())
    return f"> [!question] {head}\n> {question}\n\n{entry['body']}"


def sniff(raw):
    """The picture's real type from its first bytes. The client's Content-Type is never trusted, and SVG
    (which can carry script) is not a picture here."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def attachment_dir(data):
    return Path(data) / "thoughttrace" / "attachments"


def attachment_path(data, name):
    if not isinstance(name, str) or not ATTACH_NAME.fullmatch(name):
        raise ValueError("Invalid attachment name")
    return attachment_dir(data) / name


def store_attachment(data, raw):
    """Keep one picture and return its name. Atomic and create-only: a reader never sees half a file."""
    if not raw or len(raw) > ATTACH_MAX:
        raise ValueError("Picture is empty or larger than 10 MB")
    ext = sniff(raw)
    if ext is None:
        raise ValueError("Not a PNG, JPEG, GIF or WebP picture")
    name = f"{hashlib.sha256(raw).hexdigest()[:16]}.{ext}"
    folder = attachment_dir(data)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / name
    if path.exists():
        return name                                   # the same bytes, uploaded before
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.link(temp, path)
    except FileExistsError:
        pass                                          # a second upload of the same picture got there first
    finally:
        temp.unlink(missing_ok=True)
    return name


def referenced(body):
    """Attachment names a day's Markdown links, in order, once each."""
    return list(dict.fromkeys(ATTACH_REF.findall(body)))


def write_entry(out, data, entry):
    """One JSON line per day. Its pictures ride along as base64 under "attachments", written in pieces so
    a day full of photos never sits in memory at once (the container has 128 MB)."""
    line = json.dumps(entry, ensure_ascii=True)
    out.write(line[:-1] + ', "attachments": {')
    first = True
    for name in referenced(entry["body"]):
        try:
            fh = attachment_path(data, name).open("rb")
        except FileNotFoundError:
            continue                                  # linked but never stored: the note keeps the link
        with fh:
            out.write(("" if first else ", ") + json.dumps(name) + ': "')
            while chunk := fh.read(3 * 65536):        # a multiple of 3, so the pieces join into one base64
                out.write(base64.b64encode(chunk).decode("ascii"))
            out.write('"')
        first = False
    out.write("}}\n")


def export_delta(data, known, out=None):
    """Stream only changed entries, from a consistent SQLite snapshot."""
    import sys
    from contextlib import closing
    out = out or sys.stdout
    try:
        prompts = load_prompts(data)
    except (OSError, ValueError) as exc:
        # The question is a decoration on the note; the journal itself must still reach Obsidian. The page
        # says out loud that the question could not load, so a broken file is not silent there.
        print(f"thoughttrace: prompts file unreadable, notes exported without their question: {exc}", file=sys.stderr)
        prompts = {}
    with closing(connect(data)) as con:
        count = 0
        for row in con.execute("SELECT day, rev FROM days ORDER BY day"):
            if known.get(row["day"]) != row["rev"]:
                entry = read(con, row["day"])
                write_entry(out, data, {**entry, "body": note_body(entry, prompts.get(row["day"]))})
                count += 1
        out.write(json.dumps({"complete": count}) + "\n")


if __name__ == "__main__":
    import os
    import sys
    export_delta(os.environ["OPENHOST_APP_DATA_DIR"], json.load(sys.stdin))
