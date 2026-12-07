import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import thoughttrace as tt
from tools.thoughttrace_sync import apply_entry


class ThoughtTraceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.con = self.enterContext(contextlib.closing(tt.connect(self.root)))
        self.entry = {**tt.empty("2026-12-01"), "body": "Synthetic notebook 📝"}

    def test_retry_and_conflicting_device(self):
        saved = tt.save(self.con, self.entry)
        self.assertEqual(saved["rev"], 1)
        self.assertEqual(tt.save(self.con, self.entry), saved)
        with self.assertRaises(tt.Conflict):
            tt.save(self.con, {**self.entry, "body": "different device"})
        self.assertEqual(tt.read(self.con, self.entry["day"]), saved)

    def test_changed_days_only(self):
        saved = tt.save(self.con, self.entry)
        for known, count in [({}, 1), ({saved["day"]: 1}, 0)]:
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                tt.export_delta(self.root, known)
            records = [json.loads(line) for line in buffer.getvalue().splitlines()]
            self.assertEqual(records[-1], {"complete": count})
            self.assertEqual(len(records), count + 1)

    def test_obsidian_retry_and_edit(self):
        saved = tt.save(self.con, self.entry)
        known = {}
        apply_entry(self.root, known, saved)
        path = self.root / (saved["day"] + ".md")
        self.assertEqual(path.read_text(encoding="utf8").strip(), saved["body"])
        apply_entry(self.root, {}, saved)  # Crash after writing, before checkpointing.
        path.write_text("An Obsidian edit", encoding="utf8")
        with self.assertRaises(RuntimeError):
            apply_entry(self.root, known, {**saved, "rev": 2, "body": "A later n1 edit"})
        self.assertEqual(path.read_text(), "An Obsidian edit")

    def test_input_validation(self):
        for change in ({"day": "../note"}, {"rev": True}, {"metrics": {}},
                       {"body": "é" * 225001}, {"day": "2026-02-30"}):
            with self.subTest(change=list(change)):
                with self.assertRaises(ValueError):
                    tt.save(self.con, {**self.entry, **change})
