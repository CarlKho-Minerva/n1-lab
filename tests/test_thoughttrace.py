import base64
import contextlib
import hashlib
import http.client
import io
import json
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import app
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


class EditorPageTests(unittest.TestCase):
    """The page and its committed editor bundle, as the browser meets them."""

    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.saved = app.DATA
        app.DATA = str(self.data)
        app._GUARD.update(stamp=None, on=False)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        app.DATA = self.saved
        app._GUARD.update(stamp=None, on=False)

    def get(self, path, headers=None):
        con = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        con.request("GET", path, headers=headers or {})
        res = con.getresponse()
        out = res.status, dict(res.getheaders()), res.read()
        con.close()
        return out

    def test_page_allows_only_its_own_scripts(self):
        code, headers, body = self.get("/thoughttrace")
        self.assertEqual(code, 200)
        script_src = next(d for d in headers["Content-Security-Policy"].split(";") if "script-src" in d)
        self.assertNotIn("unsafe-inline", script_src)
        inline = re.findall(rb"<script>(.*?)</script>", body, re.S)
        self.assertEqual(len(inline), 1, "the theme script is the only inline script")
        pin = base64.b64encode(hashlib.sha256(inline[0]).digest()).decode()
        self.assertIn(f"'sha256-{pin}'", script_src)

    def test_page_loads_a_bundle_that_exists(self):
        _, _, body = self.get("/thoughttrace")
        src = re.findall(rb'<script src="(/thoughttrace-assets/editor\.[0-9a-f]{12}\.js)" defer>', body)
        self.assertEqual(len(src), 1, "run `npm run build` in editor/ after changing the editor")
        code, headers, js = self.get(src[0].decode())
        self.assertEqual(code, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertIn("immutable", headers["Cache-Control"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        name = src[0].decode().rsplit("/", 1)[1]
        self.assertEqual(js, (Path(app.TT_ASSETS) / name).read_bytes())

    def test_nothing_else_is_served_from_the_bundle_folder(self):
        for path in ("/thoughttrace-assets/editor.000000000000.js", "/thoughttrace-assets/editor.js",
                     "/thoughttrace-assets/../app.py", "/thoughttrace-assets/"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)

    def test_bundle_stays_behind_the_owner_guard(self):
        (self.data / "owner_guard").write_text("enforce")
        _, _, body = self.get("/thoughttrace", {"X-OpenHost-Is-Owner": "true"})
        src = re.search(rb'src="(/thoughttrace-assets/[^"]+)"', body).group(1).decode()
        self.assertEqual(self.get(src)[0], 403)
        self.assertEqual(self.get(src, {"X-OpenHost-Is-Owner": "true"})[0], 200)
