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

PNG = b"\x89PNG\r\n\x1a\n"                                     # enough of a PNG for the type check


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

    def test_pictures_are_checked_and_stored_once(self):
        png = PNG + b"one"
        name = tt.store_attachment(self.root, png)
        self.assertRegex(name, r"^[0-9a-f]{16}\.png$")
        self.assertEqual(tt.store_attachment(self.root, png), name)
        self.assertEqual(len(list(tt.attachment_dir(self.root).iterdir())), 1)
        self.assertEqual(tt.attachment_path(self.root, name).read_bytes(), png)
        for kind, raw in {"jpg": b"\xff\xd8\xff\xe0jpeg", "gif": b"GIF89a....", "webp": b"RIFF\0\0\0\0WEBPVP8 "}.items():
            self.assertTrue(tt.store_attachment(self.root, raw).endswith("." + kind))
        for bad in (b"", b"<svg onload=alert(1)>", b"<html>", b"x" * 64, PNG + b"x" * tt.ATTACH_MAX):
            with self.subTest(bad=bad[:12]):
                with self.assertRaises(ValueError):
                    tt.store_attachment(self.root, bad)
        for bad_name in ("../journal.sqlite", "abc.png", "0123456789abcdef.svg", "0123456789abcdef.png/x"):
            with self.subTest(name=bad_name):
                with self.assertRaises(ValueError):
                    tt.attachment_path(self.root, bad_name)

    def test_pictures_ride_along_to_obsidian(self):
        big = PNG + bytes(range(256)) * 2000                  # about 500 KB: several base64 pieces
        names = [tt.store_attachment(self.root, raw) for raw in (PNG + b"small", big)]
        body = "before\n\n![](attachments/%s) and ![a cat](attachments/%s \"t\")\n\n![](attachments/%s)" % (
            names[0], names[1], "fedcba9876543210.png")            # the last one was never stored
        saved = tt.save(self.con, {**self.entry, "body": body})
        out = io.StringIO()
        tt.export_delta(self.root, {}, out)
        entry, done = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(done, {"complete": 1})
        self.assertEqual(sorted(entry["attachments"]), sorted(names))
        self.assertEqual(base64.b64decode(entry["attachments"][names[1]]), big)
        vault = self.root / "vault"
        vault.mkdir()
        known = {}
        apply_entry(vault, known, entry)
        self.assertEqual((vault / "attachments" / names[1]).read_bytes(), big)
        self.assertEqual((vault / (saved["day"] + ".md")).read_text(encoding="utf8").strip(), body)
        # A picture Carl edited in Obsidian stays his; a later day linking the same picture changes nothing.
        (vault / "attachments" / names[0]).write_bytes(b"edited in Obsidian")
        apply_entry(vault, known, {**entry, "rev": 2, "body": body + "\n\nmore"})
        self.assertEqual((vault / "attachments" / names[0]).read_bytes(), b"edited in Obsidian")
        # Bytes that do not match their name never land.
        with self.assertRaises(ValueError):
            apply_entry(vault, {}, {**entry, "day": "2026-12-02",
                                    "attachments": {"0123456789abcdef.png": base64.b64encode(b"wrong").decode()}})
        self.assertFalse((vault / "attachments" / "0123456789abcdef.png").exists())

    def write_prompts(self, folder, prompts, title="A Synthetic Journal"):
        (Path(folder) / "thoughttrace").mkdir(exist_ok=True)
        (Path(folder) / "thoughttrace" / tt.PROMPTS_FILE).write_text(json.dumps({"title": title, "prompts": prompts}))

    def test_prompts_by_day(self):
        self.assertIsNone(tt.prompt_for(self.root, "2026-12-01"))          # nothing pushed yet: no prompt
        self.write_prompts(self.root, [
            {"day": "2026-12-01", "n": 1, "theme": "Beginnings", "text": " Who taught you to ride a bike? "},
            {"day": "2026-12-02", "n": 2, "text": "What made you laugh this week?"}])
        self.assertEqual(tt.prompt_for(self.root, "2026-12-01"), {
            "day": "2026-12-01", "n": 1, "of": 2, "theme": "Beginnings", "text": "Who taught you to ride a bike?",
            "title": "A Synthetic Journal"})
        self.assertEqual(tt.prompt_for(self.root, "2026-12-02")["theme"], "")
        self.assertIsNone(tt.prompt_for(self.root, "2026-12-03"))
        with self.assertRaises(ValueError):
            tt.prompt_for(self.root, "../prompts")

    def test_a_broken_prompts_file_is_loud(self):
        good = {"day": "2026-12-01", "n": 1, "text": "Q?"}
        for prompts in ([{**good, "day": "2026-02-30"}], [{**good, "text": "  "}], [{**good, "n": "1"}],
                        [good, {**good, "n": 2}], ["Q?"]):
            with self.subTest(prompts=prompts):
                self.write_prompts(self.root, prompts)
                with self.assertRaises(ValueError):
                    tt.load_prompts(self.root)
        (self.root / "thoughttrace" / tt.PROMPTS_FILE).write_text("{not json")
        with self.assertRaises(ValueError):
            tt.load_prompts(self.root)

    def test_the_question_rides_along_to_obsidian(self):
        self.write_prompts(self.root, [{"day": "2026-12-01", "n": 7, "theme": "Courage", "text": "Line one\nline two?"}])
        saved = tt.save(self.con, self.entry)
        tt.save(self.con, {**tt.empty("2026-12-02"), "body": "A day without a question"})
        buffer = io.StringIO()
        tt.export_delta(self.root, {}, buffer)
        records = {r["day"]: r for r in map(json.loads, buffer.getvalue().splitlines()[:-1])}
        self.assertEqual(records["2026-12-01"]["body"],
                         "> [!question] A Synthetic Journal · 7 of 1 · Courage\n> Line one\n> line two?\n\n"
                         + saved["body"])
        self.assertEqual(records["2026-12-02"]["body"], "A day without a question")
        known = {}
        apply_entry(self.root, known, records["2026-12-01"])              # the vault copy holds the question
        self.assertTrue((self.root / "2026-12-01.md").read_text(encoding="utf8").startswith("> [!question]"))
        self.assertEqual(tt.note_body({"body": "  "}, tt.prompt_for(self.root, "2026-12-01")), "  ")

    def test_a_broken_prompts_file_never_stops_the_journal_reaching_obsidian(self):
        saved = tt.save(self.con, self.entry)
        (self.root / "thoughttrace" / tt.PROMPTS_FILE).write_text("{broken")
        buffer, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            tt.export_delta(self.root, {}, buffer)
        records = [json.loads(line) for line in buffer.getvalue().splitlines()]
        self.assertEqual((records[0]["body"], records[-1]), (saved["body"], {"complete": 1}))
        self.assertIn("prompts file unreadable", err.getvalue())

    def test_old_entries_without_pictures_still_sync(self):
        saved = tt.save(self.con, self.entry)
        apply_entry(self.root, {}, saved)                     # no "attachments" key, as an older n1 sends
        self.assertFalse((self.root / "attachments").exists())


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

    def post(self, path, body, headers):
        con = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        con.request("POST", path, body=body, headers=headers)
        res = con.getresponse()
        out = res.status, res.read()
        con.close()
        return out

    def upload(self, raw, ctype="image/png", site="same-origin", length=None):
        headers = {"Content-Type": ctype, "Sec-Fetch-Site": site}
        if length is not None:
            headers["Content-Length"] = str(length)
        return self.post("/api/thoughttrace/attachment", raw, headers)

    def test_page_may_show_its_own_pictures_only(self):
        _, headers, _ = self.get("/thoughttrace")
        self.assertIn("img-src 'self'", headers["Content-Security-Policy"])

    def test_picture_upload_and_serving(self):
        png = PNG + b"from the clipboard"
        code, body = self.upload(png)
        self.assertEqual(code, 200, body)
        src = json.loads(body)["src"]
        self.assertRegex(src, r"^attachments/[0-9a-f]{16}\.png$")
        self.assertEqual(json.loads(self.upload(png)[1])["src"], src)      # the same picture is one file
        code, headers, served = self.get("/thoughttrace-" + src)
        self.assertEqual((code, served, headers["Content-Type"]), (200, png, "image/png"))
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Content-Security-Policy"], "default-src 'none'")
        self.assertIn("immutable", headers["Cache-Control"])
        for path in ("/thoughttrace-attachments/0123456789abcdef.png", "/thoughttrace-attachments/../app.py",
                     "/thoughttrace-attachments/" + src.split("/")[1].replace(".png", ".svg")):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)

    def test_picture_upload_refusals(self):
        cases = {
            "an SVG": (self.upload(b"<svg onload=alert(1)>", "image/svg+xml"), 415),
            "HTML calling itself a PNG": (self.upload(b"<html><script>", "image/png"), 415),
            "not an image type": (self.upload(PNG + b"x", "text/plain"), 403),
            "a cross-site page": (self.upload(PNG + b"x", site="cross-site"), 403),
            "an empty body": (self.upload(b""), 400),
            "a file over 10 MB": (self.upload(PNG + b"x" * 1024, length=tt.ATTACH_MAX + 1), 413),
        }
        for what, ((code, body), want) in cases.items():
            with self.subTest(what=what):
                self.assertEqual(code, want, body)
        self.assertFalse(tt.attachment_dir(self.data).exists() and any(tt.attachment_dir(self.data).iterdir()))

    def test_prompt_endpoint(self):
        self.assertEqual(json.loads(self.get("/api/thoughttrace/prompt?day=2026-12-01")[2]),
                         {"day": "2026-12-01", "text": None})
        (self.data / "thoughttrace").mkdir()
        path = self.data / "thoughttrace" / tt.PROMPTS_FILE
        path.write_text(json.dumps({"title": "T", "prompts": [{"day": "2026-12-01", "n": 1, "text": "<b>Q</b>?"}]}))
        code, headers, body = self.get("/api/thoughttrace/prompt?day=2026-12-01")
        self.assertEqual((code, json.loads(body)["text"], headers["Cache-Control"]), (200, "<b>Q</b>?", "no-store"))
        for query in ("", "?day=", "?day=2026-13-01", "?day=../x"):
            with self.subTest(query=query):
                self.assertEqual(self.get("/api/thoughttrace/prompt" + query)[0], 400)
        path.write_text("{broken")
        self.assertEqual(self.get("/api/thoughttrace/prompt?day=2026-12-01")[0], 500)

    def test_page_writes_the_question_as_text_only(self):
        """The question goes in with textContent, never innerHTML, so the file can't add markup to the page."""
        _, _, body = self.get("/thoughttrace")
        src = re.search(rb'src="/thoughttrace-assets/([^"]+)"', body).group(1).decode()
        self.assertIn("/api/thoughttrace/prompt?day=", (Path(app.TT_ASSETS) / src).read_text(encoding="utf8"))
        self.assertIn(b'<p id="prompt" hidden>', body)
        source = (Path(app.HERE) / "editor" / "src" / "thoughttrace.js").read_text(encoding="utf8")
        shown = source[source.index("async function showPrompt"):source.index("\nshowPrompt()")]
        self.assertIn("textContent", shown)
        self.assertNotIn("innerHTML", shown)

    def test_prompt_stays_behind_the_owner_guard(self):
        (self.data / "owner_guard").write_text("enforce")
        self.assertEqual(self.get("/api/thoughttrace/prompt?day=2026-12-01")[0], 403)
        self.assertEqual(self.get("/api/thoughttrace/prompt?day=2026-12-01", {"X-OpenHost-Is-Owner": "true"})[0], 200)

    def test_pictures_stay_behind_the_owner_guard(self):
        name = tt.store_attachment(self.data, PNG + b"private")
        (self.data / "owner_guard").write_text("enforce")
        self.assertEqual(self.get(f"/thoughttrace-attachments/{name}")[0], 403)
        self.assertEqual(self.upload(PNG + b"y")[0], 403)
        self.assertEqual(self.get(f"/thoughttrace-attachments/{name}", {"X-OpenHost-Is-Owner": "true"})[0], 200)
