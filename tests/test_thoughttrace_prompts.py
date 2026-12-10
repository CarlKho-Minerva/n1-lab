import json
import tempfile
import unittest
from pathlib import Path

import thoughttrace as tt
from tools import thoughttrace_prompts as tp


def items(n):
    return [{"n": i, "theme": "Synthetic", "text": f"Synthetic question {i}?"} for i in range(1, n + 1)]


class PromptLoaderTests(unittest.TestCase):
    def test_numbered_without_gaps(self):
        self.assertEqual([i["n"] for i in tp.check_list(list(reversed(items(5))), 5)], [1, 2, 3, 4, 5])
        self.assertEqual(tp.check_list([{"n": 1, "text": " Two\n lines? "}])[0], {"n": 1, "theme": "", "text": "Two lines?"})
        for bad, expect in ((items(4), 5), (items(5) + [items(5)[0]], 5), (items(5) + [{"n": 9, "text": "x"}], 5),
                            ([{"n": "1", "text": "x"}], None), ([{"n": 1, "text": " "}], None), ([], None)):
            with self.subTest(bad=bad, expect=expect):
                with self.assertRaises(tp.Fail):
                    tp.check_list(bad, expect)

    def test_one_question_a_night_from_the_start(self):
        doc = tp.dated(tp.check_list(items(3)), "A Synthetic Journal", "2026-12-30")
        self.assertEqual([p["day"] for p in doc["prompts"]], ["2026-12-30", "2026-12-31", "2027-01-01"])
        data = tp.validated_bytes(doc)                      # the app's own loader accepts what gets pushed
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "thoughttrace").mkdir()
            (Path(tmp) / "thoughttrace" / tt.PROMPTS_FILE).write_bytes(data)
            self.assertEqual(tt.prompt_for(tmp, "2027-01-01")["n"], 3)

    def test_gemini_answer_in_a_code_fence(self):
        self.assertEqual(tp.parse_answer('```json\n[{"n": 1, "text": "Q?"}]\n```'), [{"n": 1, "text": "Q?"}])
        with self.assertRaises(tp.Fail):
            tp.parse_answer("Here are the questions: 1. Q?")

    def test_cards_follow_the_zone_he_is_in(self):
        plan = tp.zones(["2026-12-16:2027-01-07:Asia/Manila", "2027-01-07:2027-01-17:Asia/Seoul"])
        self.assertEqual(tp.zone_on("2026-12-15", plan), "America/Los_Angeles")
        self.assertEqual(tp.zone_on("2026-12-16", plan), "Asia/Manila")
        self.assertEqual(tp.zone_on("2027-01-07", plan), "Asia/Seoul")      # FROM is inclusive, UNTIL is not
        self.assertEqual(tp.zone_on("2027-01-17", plan), "America/Los_Angeles")
        for specs in (["2026-12-16:Asia/Manila"], ["2026-12-16:2027-01-07:Mars/Olympus"],
                      ["2027-01-07:2026-12-16:Asia/Manila"],
                      ["2026-12-16:2027-01-08:Asia/Manila", "2027-01-07:2027-01-17:Asia/Seoul"]):
            with self.subTest(specs=specs):
                with self.assertRaises(tp.Fail):
                    tp.zones(specs)

    def test_newlines_never_reach_the_callout_header(self):
        doc = tp.dated(tp.check_list([{"n": 1, "theme": "Two\nlines", "text": "Q?"}]), "A\nTitle", "2026-12-30")
        self.assertEqual((doc["title"], doc["prompts"][0]["theme"]), ("A Title", "Two lines"))

    def test_card(self):
        prompt = {"day": "2026-12-20", "n": 11, "theme": "", "text": "Q" * 200}
        ev = tp.card(prompt, "A Synthetic Journal", 365, "21:00", tp.zones(["2026-12-16:2027-01-07:Asia/Manila"]), "u")
        self.assertEqual((ev["key"], ev["start"], ev["tz"]), ("thoughttrace-q-2026-12-20", "2026-12-20T21:00", "Asia/Manila"))
        self.assertLessEqual(len(ev["summary"]), 7 + 160)
        self.assertIn("Q" * 200, ev["description"])
        self.assertIn("11 of 365", ev["description"])

    def test_a_morning_card_abroad_carries_the_question_the_page_shows(self):
        # The page shows the question of the Los Angeles date. 09:10 in Manila is 17:10 the evening before in
        # Los Angeles, so the card for that morning carries the question of the day before.
        plan = tp.zones(["2026-12-17:2027-02-03:Asia/Manila"])
        def slot(day):
            ev = tp.card({"day": day, "n": 1, "theme": "", "text": "Q?"}, "T", 365, "09:10", plan, "u")
            return ev and (ev["start"], ev["tz"])
        self.assertEqual(slot("2026-12-15"), ("2026-12-15T09:10", "America/Los_Angeles"))
        self.assertEqual(slot("2026-12-16"), ("2026-12-16T09:10", "America/Los_Angeles"))   # flies out that afternoon
        self.assertEqual(slot("2026-12-17"), ("2026-12-18T09:10", "Asia/Manila"))           # the 17th: in the air
        self.assertEqual(slot("2027-02-01"), ("2027-02-02T09:10", "Asia/Manila"))
        self.assertIsNone(slot("2027-02-02"))                                               # flying home east
        self.assertEqual(slot("2027-02-03"), ("2027-02-03T09:10", "America/Los_Angeles"))

    def test_every_card_lands_on_its_own_morning_and_its_own_day(self):
        la = tp.ZoneInfo(tp.HOME_TZ)
        for at in ("09:10", "21:00", "00:30"):
            plan = tp.zones(["2026-12-17:2027-01-08:Asia/Manila", "2027-01-08:2027-01-18:Asia/Tokyo",
                             "2027-01-18:2027-02-03:Asia/Manila"])
            seen = set()
            day = tp.dt.date(2026, 12, 1)
            while day < tp.dt.date(2027, 3, 1):
                ev = tp.card({"day": day.isoformat(), "n": 1, "theme": "", "text": "Q?"}, "T", 365, at, plan, "u")
                if ev:
                    with self.subTest(at=at, day=day):
                        self.assertEqual(ev["at"].astimezone(la).date(), day)
                        self.assertEqual(ev["start"][11:], at)
                        self.assertEqual(ev["tz"], tp.zone_on(ev["start"][:10], plan))
                        self.assertNotIn(ev["start"], seen)
                    seen.add(ev["start"])
                day += tp.dt.timedelta(days=1)
            self.assertGreaterEqual(len(seen), 88)       # at most a travel day or two without a card


if __name__ == "__main__":
    unittest.main()
