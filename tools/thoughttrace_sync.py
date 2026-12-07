"""Nightly direct OpenHost pull into a dedicated folder in Carl's Personal vault."""
import argparse
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zoneinfo import ZoneInfo

HOME = Path.home()
DEFAULT_VAULT = HOME / "Library/Mobile Documents/iCloud~md~obsidian/Documents/Personal"
STATE = HOME / ".local/state/lifeos/thoughttrace"


def atomic(path, data, create=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if create:
            os.link(temp, path)
        else:
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


ATTACH_NAME = re.compile(r"[0-9a-f]{16}\.(?:png|jpg|gif|webp)")


def apply_attachments(folder, pictures):
    """Write the day's pictures into ThoughtTrace/attachments before the note that links them. Each name is
    the first 16 hex of the picture's SHA-256, so a picture already there is the same picture and is left
    alone (one Carl edited in Obsidian stays his). Bytes that do not match their name are refused."""
    if not isinstance(pictures, dict):
        raise ValueError("Invalid attachments")
    if not pictures:
        return
    target = folder / "attachments"
    if target.is_symlink():
        raise ValueError("ThoughtTrace/attachments is a symlink")
    target.mkdir(mode=0o700, exist_ok=True)
    for name, encoded in pictures.items():
        if not isinstance(name, str) or not ATTACH_NAME.fullmatch(name) or not isinstance(encoded, str):
            raise ValueError(f"Invalid attachment {name!r}")
        path = target / name
        if path.is_symlink():
            raise ValueError(f"Unexpected link at attachments/{name}")
        if path.exists():
            continue
        data = base64.b64decode(encoded, validate=True)
        if digest(data)[:16] != name.split(".", 1)[0]:
            raise ValueError(f"Attachment {name} does not match its contents")
        try:
            atomic(path, data, create=True)
        except FileExistsError:
            pass


def apply_entry(folder, known, entry):
    day = dt.date.fromisoformat(entry["day"]).isoformat()
    if day != entry["day"] or type(entry["rev"]) is not int or entry["rev"] < 1:
        raise ValueError("Invalid date or revision")
    apply_attachments(folder, entry.get("attachments", {}))
    path = folder / (day + ".md")
    new = (entry["body"] + ("\n" if not entry["body"].endswith("\n") else "")).encode()
    if path.is_symlink():
        raise ValueError(f"Unexpected link at {day}")
    existing = path.read_bytes() if path.exists() else None
    if existing != new:
        prior = known.get(day, {})
        if (existing is None and prior) or (existing is not None and digest(existing) != prior.get("sha256")):
            raise RuntimeError(f"Obsidian copy changed for {day}; both versions retained")
        atomic(path, new, create=existing is None)
    if path.read_bytes() != new:
        raise OSError(f"Readback failed for {day}")
    known[day] = {"rev": entry["rev"], "sha256": digest(new)}


def sync(vault, state_dir, force=False):
    import fcntl
    if not (vault / ".obsidian").is_dir():
        raise RuntimeError("Personal Obsidian vault unavailable")
    folder = vault / "ThoughtTrace"
    if folder.is_symlink():
        raise RuntimeError("ThoughtTrace folder is a symlink")
    folder.mkdir(mode=0o700, exist_ok=True)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state_dir / "sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        checkpoint = state_dir / "checkpoint.json"
        state = json.loads(checkpoint.read_text()) if checkpoint.exists() else {"entries": {}}
        now = dt.datetime.now(ZoneInfo("America/Los_Angeles"))
        cycle = (now.date() if now.hour >= 23 else now.date() - dt.timedelta(days=1)).isoformat()
        if not force and state.get("cycle") == cycle:
            return
        known = state["entries"]
        command = [os.getenv("OH", str(HOME / ".local/bin/oh")), "app", "ssh", "n1",
                   "cd /app && python -m thoughttrace"]
        # Spool only changed days to a private, automatically unlinked temp file. A failed
        # transport never starts the local write phase.
        with tempfile.TemporaryFile() as spool:
            subprocess.run(command, input=json.dumps({k:v["rev"] for k,v in known.items()}).encode(),
                           stdout=spool, check=True, timeout=180)
            spool.seek(0)
            count = 0
            complete = False
            conflicts = []
            for line in spool:
                item = json.loads(line)
                if complete:
                    raise ValueError("Unexpected trailing journal output")
                if "complete" in item:
                    if item["complete"] != count:
                        raise ValueError("Incomplete journal stream")
                    complete = True
                else:
                    try:
                        apply_entry(folder, known, item)
                    except RuntimeError as exc:
                        conflicts.append(str(exc))
                    count += 1
            if not complete:
                raise ValueError("Missing journal completion marker")
            if conflicts:
                atomic(checkpoint, json.dumps(state, sort_keys=True).encode())
                raise RuntimeError(" / ".join(conflicts))
        state["cycle"] = cycle
        atomic(checkpoint, json.dumps(state, sort_keys=True).encode())
        print(f"ThoughtTrace verified {count} updated notes for nightly cycle {cycle}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--now", action="store_true")
    parser.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    args = parser.parse_args()
    sync(args.vault, STATE, args.now)
