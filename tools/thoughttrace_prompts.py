"""Load one writing question a day into ThoughtTrace: from Carl's own copy of a guided journal, or a set written for him.

    tools/thoughttrace_prompts.py extract SCAN.pdf --dir DIR          Gemini reads a scan into DIR/raw.json
                                                                      (or write DIR/raw.json yourself: [{n, theme, text}])
    tools/thoughttrace_prompts.py schedule --dir DIR --title T --start YYYY-MM-DD [--expect 365]
                                                                      dates them, one a day, into DIR/prompts.json
    tools/thoughttrace_prompts.py push --dir DIR                      onto the n1 data volume, then read back
    tools/thoughttrace_prompts.py calendar --dir DIR --at HH:MM [--zone FROM:UNTIL:TZ ...] [--dry]
                                                                      one Google Calendar card a day, the question
                                                                      as its title (lifeos/gcal.py upsert, idempotent)

The questions are kept for his private use: DIR stays outside git (for example
~/.local/state/lifeos/thoughttrace/prompts), and the only other copy is the app's data volume.
--zone puts a stretch of days in another time zone (travel), so the card still comes at HH:MM where he is;
days outside every --zone use America/Los_Angeles. The page shows the question of the Los Angeles date, so a
card always carries the question the page will show at the card's own moment: abroad, a 09:10 card in Manila
falls on the evening before in Los Angeles and carries that day's question (2026-12-09, Carl moved his writing
to the morning: "answer each one of them every morning when I start my day"). Every step exits non-zero and
says why when it fails.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import thoughttrace  # noqa: E402

HOME = Path.home()
OH = os.environ.get("OH", str(HOME / ".local/bin/oh"))
GEMINI = HOME / "CODELocalProjects/lifeos/gemini.py"
GCAL = HOME / "CODELocalProjects/lifeos/gcal.py"
CALENDAR_ACCOUNT = "kho@uni.minerva.edu"              # the calendar Carl reads (CLAUDE.md: gcal.py upsert there)
HOME_TZ = "America/Los_Angeles"

ASK = """These pages are a scan of a guided journal that its owner bought, read here for his own private use.
The journal asks one question a day and groups the days under a theme for each month or section.
List every daily question in the order the book gives them. Copy each question's words exactly as printed,
with its own punctuation; join a question that runs over two lines into one line. Leave out the author's
essays, introductions and any page that is not a daily question.
Answer with JSON only, no other text: an array of objects {"n": <the day's number, 1 for the first>,
"theme": "<the month or section theme it falls under, or empty>", "text": "<the question>"}."""


class Fail(Exception):
    pass


def check_list(items, expect=None):
    """Numbered 1..N with no gap, each with text. Returns the items in order."""
    if not isinstance(items, list) or not items:
        raise Fail("no questions found")
    by_n = {}
    for item in items:
        if not isinstance(item, dict) or type(item.get("n")) is not int or not str(item.get("text", "")).strip():
            raise Fail(f"not a numbered question: {item!r}"[:200])
        if item["n"] in by_n:
            raise Fail(f"question {item['n']} appears twice")
        by_n[item["n"]] = {"n": item["n"], "theme": " ".join(str(item.get("theme") or "").split()),
                           "text": " ".join(str(item["text"]).split())}
    want = expect or max(by_n)
    missing = [n for n in range(1, want + 1) if n not in by_n]
    extra = sorted(n for n in by_n if not 1 <= n <= want)
    if missing or extra:
        raise Fail(f"expected questions 1 to {want}; missing {missing[:40]}, out of range {extra[:40]}")
    return [by_n[n] for n in range(1, want + 1)]


def parse_answer(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```\s*$", "", text.strip())
    try:
        return json.loads(text)
    except ValueError as exc:
        raise Fail(f"Gemini's answer is not JSON ({exc})")


def dated(items, title, start):
    first = dt.date.fromisoformat(start)
    prompts = [{"day": (first + dt.timedelta(days=i["n"] - 1)).isoformat(), **i} for i in items]
    return {"title": " ".join(title.split()), "start": start, "prompts": prompts}


def validated_bytes(doc):
    """The file exactly as it will be pushed, after the app's own loader has accepted it."""
    data = (json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode()
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "thoughttrace").mkdir()
        (Path(tmp) / "thoughttrace" / thoughttrace.PROMPTS_FILE).write_bytes(data)
        try:
            loaded = thoughttrace.load_prompts(tmp)
        except ValueError as exc:
            raise Fail(f"the app would refuse this file: {exc}")
    if len(loaded) != len(doc["prompts"]):
        raise Fail("the app reads a different number of prompts than the file holds")
    return data


def zones(specs):
    out = []
    for spec in specs or []:
        try:
            start, until, tz = spec.split(":", 2)
            out.append((dt.date.fromisoformat(start), dt.date.fromisoformat(until), ZoneInfo(tz).key))
        except (ValueError, KeyError) as exc:
            raise Fail(f"--zone {spec!r} is not FROM:UNTIL:TZ ({exc})")
        if out[-1][0] >= out[-1][1]:
            raise Fail(f"--zone {spec!r} ends before it starts")
    for (a0, a1, _), (b0, b1, _) in zip(sorted(out), sorted(out)[1:]):
        if b0 < a1:
            raise Fail(f"--zone ranges overlap around {b0}")
    return out


def zone_on(day, plan):
    """The time zone for the night of `day`: the first --zone whose FROM <= day < UNTIL, else home."""
    d = dt.date.fromisoformat(day)
    return next((tz for start, until, tz in plan if start <= d < until), HOME_TZ)


def card_slot(day, at, plan):
    """(local date, zone) of the card for the question of `day`, a Los Angeles date: the first HH:MM where he is,
    from the day before on, whose moment falls on `day` in Los Angeles, the date the page shows then. None when
    travel skips that question (flying home east, a Los Angeles date can pass with no HH:MM where he is)."""
    d = dt.date.fromisoformat(day)
    hh, mm = (int(x) for x in at.split(":"))
    for k in (-1, 0, 1, 2):
        local = d + dt.timedelta(days=k)
        tz = zone_on(local.isoformat(), plan)
        start = dt.datetime.combine(local, dt.time(hh, mm), ZoneInfo(tz))
        if start.astimezone(ZoneInfo(HOME_TZ)).date() == d:
            return local.isoformat(), tz, start
    return None


def card(prompt, title, count, at, plan, url):
    """The calendar card for one question, or None when travel skips it (see card_slot)."""
    slot = card_slot(prompt["day"], at, plan)
    if slot is None:
        return None
    local, tz, start = slot
    text = prompt["text"]
    summary = "Write: " + (text if len(text) <= 160 else text[:159].rstrip() + "…")
    return {"key": f"thoughttrace-q-{prompt['day']}", "summary": summary, "start": f"{local}T{at}", "tz": tz,
            "at": start,
            "description": f"Today's question, {prompt['n']} of {count}, from {title}:\n\n{text}\n\n"
                           f"Write a little in ThoughtTrace: {url}"}


def run(cmd, data=None, timeout=300):
    r = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise Fail(f"{Path(str(cmd[0])).name} exited {r.returncode}: {r.stderr.decode(errors='replace').strip()[-400:]}")
    return r.stdout


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("scan", type=Path)
    e.add_argument("--model", help="a gemini.py model, e.g. gemini-4-hydrogen when Neon is rate-limited")
    s = sub.add_parser("schedule")
    s.add_argument("--title", required=True)
    s.add_argument("--start", required=True)
    s.add_argument("--expect", type=int, default=365)
    sub.add_parser("push")
    c = sub.add_parser("calendar")
    c.add_argument("--at", required=True, help="HH:MM, local to each night's zone")
    c.add_argument("--zone", action="append")
    c.add_argument("--dry", action="store_true")
    c.add_argument("--night-ok", action="store_true",
                   help="keep the popup after 21:30, Carl's night (only on his word: it buzzes his phone)")
    c.add_argument("--url", default="https://n1.carl.selfhost.imbue.com/thoughttrace")
    for q in (e, s, sub.choices["push"], c):
        q.add_argument("--dir", type=Path, required=True)
    a = p.parse_args(argv)
    a.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    raw, final = a.dir / "raw.json", a.dir / "prompts.json"

    if a.cmd == "extract":
        out = json.loads(run([sys.executable, str(GEMINI), "ask", "--file", str(a.scan), "--thinking", "low",
                              "--max-tokens", "65536", "--json", "-o", str(a.dir / "gemini-answer.md")]
                             + (["--model", a.model] if a.model else []) + [ASK], timeout=900))
        items = parse_answer(out["text"])
        try:
            check_list(items)
        except Fail:
            (a.dir / "raw.unchecked.json").write_text(json.dumps(items, ensure_ascii=False, indent=1) + "\n")
            raise                                     # a checked raw.json from an earlier run stays as it was
        raw.write_text(json.dumps(items, ensure_ascii=False, indent=1) + "\n")
        print(f"{len(items)} questions in {raw} (${out.get('usd', 0):.2f}). Check them against the scan, then schedule.")
    elif a.cmd == "schedule":
        dt.date.fromisoformat(a.start)
        doc = dated(check_list(json.loads(raw.read_text()), a.expect), a.title, a.start)
        final.write_bytes(validated_bytes(doc))
        print(f"{len(doc['prompts'])} nights, {doc['prompts'][0]['day']} to {doc['prompts'][-1]['day']}, in {final}")
    elif a.cmd == "push":
        doc = json.loads(final.read_text())
        data = validated_bytes(doc)
        want = hashlib.sha256(data).hexdigest()
        got = run([OH, "app", "ssh", "n1",
                   f"set -e; d=\"$OPENHOST_APP_DATA_DIR/thoughttrace\"; mkdir -p \"$d\"; cat > \"$d/prompts.json.new\"; "
                   f"mv \"$d/prompts.json.new\" \"$d/prompts.json\"; sha256sum \"$d/prompts.json\""], data)
        if want not in got.decode():
            raise Fail(f"the copy on n1 does not match what was sent ({got.decode().strip()[:120]})")
        # Ask the app's own code, in the app's own data folder, for the first night: proof the page will see it.
        first = doc["prompts"][0]
        seen = run([OH, "app", "ssh", "n1", "cd /app && python -c 'import json, os, sys, thoughttrace; "
                    "print(json.dumps(thoughttrace.prompt_for(os.environ[\"OPENHOST_APP_DATA_DIR\"], sys.argv[1])))' "
                    + first["day"]])
        lines = seen.decode(errors="replace").strip().splitlines()
        try:
            read = json.loads(lines[-1]) if lines else None
        except ValueError:
            read = None
        if not isinstance(read, dict) or read.get("text") != first["text"]:
            raise Fail(f"the app does not read the pushed file ({' '.join(lines)[:160]})")
        print(f"pushed {len(data)} bytes to n1 (sha256 {want[:16]}); the app reads night 1, {first['day']}")
    elif a.cmd == "calendar":
        doc = json.loads(final.read_text())
        plan = zones(a.zone)
        if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", a.at):
            raise Fail("--at must be HH:MM")
        now = dt.datetime.now(ZoneInfo(HOME_TZ))
        done = muted = 0
        skipped = []
        for prompt in doc["prompts"]:
            ev = card(prompt, doc["title"], len(doc["prompts"]), a.at, plan, a.url)
            if ev is None:
                skipped.append(prompt["day"])
                continue
            if ev["at"] <= now:
                continue
            cmd = [str(GCAL), "upsert", "--account", CALENDAR_ACCOUNT, "--calendar", "primary", "--key", ev["key"],
                   "--summary", ev["summary"], "--start", ev["start"], "--tz", ev["tz"], "--duration", "15",
                   "--remind", "0", "--url", a.url, "--description", ev["description"]]
            if a.night_ok:
                cmd.append("--night-ok")
            if a.dry:
                print(ev["start"], ev["tz"], ev["summary"])
            else:
                said = run(cmd, timeout=120).decode(errors="replace")
                # gcal.py drops the popup of a card inside Carl's night unless --night-ok; say so, never quietly.
                for line in said.splitlines():
                    if "popup" in line.lower():
                        muted += 1
                        if muted <= 3:
                            print(f"{prompt['day']}: {line.strip()}")
            done += 1
        print(f"{'would write' if a.dry else 'wrote'} {done} calendar cards at {a.at}"
              + (f"; {muted} of them said something about their popup (see above)" if muted else ""))
        if skipped:
            print(f"no card for {', '.join(skipped)}: travel skips that Los Angeles date at {a.at} where he is; "
                  "the page still shows its question that day")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Fail, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"thoughttrace_prompts: FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
