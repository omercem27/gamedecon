"""End to end: GameDecon must recover the generated demo's script exactly.

Compares demo/out (made by `make demo`) with demo/demo.truth.json, which the demo generator
writes from the same script it draws. Values must be equal; times may differ by one
sampling step (plus the tenth-of-a-second rounding of the CSV times). Skips when the demo
has not been generated.
"""
import csv
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO = os.path.join(ROOT, "demo")
OUT = os.path.join(DEMO, "out")
TRUTH = os.path.join(DEMO, "demo.truth.json")
STEP_MS = 250
ROUNDING_MS = 50
TOLERANCE_MS = STEP_MS + ROUNDING_MS


def table(name):
    with open(os.path.join(OUT, name), encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def ms(text):
    """'1:04.3' -> 64300."""
    minutes, seconds = text.split(":")
    return int(round((int(minutes) * 60 + float(seconds)) * 1000))


def number(text):
    return None if text in ("", "unknown") else float(text)


@unittest.skipUnless(os.path.exists(TRUTH) and os.path.exists(os.path.join(OUT, "attempts.csv")),
                     "the demo has not been generated: run `make demo` first")
class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(TRUTH, encoding="utf-8") as handle:
            cls.truth = json.load(handle)

    def assertClose(self, found, expected, what):
        self.assertLessEqual(abs(found - expected), TOLERANCE_MS,
                             "%s: %d ms instead of %d ms" % (what, found, expected))

    def test_screens(self):
        found = table("screens.csv")
        expected = self.truth["screens"]
        self.assertEqual([(row["screen"], row["role"]) for row in found],
                         [(screen["screen"], screen["role"]) for screen in expected])
        for row, screen in zip(found, expected):
            self.assertEqual(number(row["level"]), screen["level"], row)
            self.assertClose(ms(row["session_start"]), screen["start_ms"], "screen start")

    def test_attempts(self):
        found = table("attempts.csv")
        expected = self.truth["attempts"]
        self.assertEqual(len(found), len(expected))
        for row, attempt in zip(found, expected):
            label = "attempt %s" % row["attempt"]
            self.assertEqual((int(row["level"]), row["level_source"], int(row["try"]),
                              row["result"], row["end_reason"], int(row["continues"])),
                             (attempt["level"], attempt["level_source"], attempt["try"],
                              attempt["result"], attempt["end_reason"], attempt["continues"]),
                             label)
            self.assertClose(ms(row["session_start"]), attempt["start_ms"], label + " start")
            self.assertClose(int(float(row["play_seconds"]) * 1000), attempt["play_ms"],
                             label + " play time")
            self.assertEqual(row["difficulty"], attempt["difficulty"], label)
            self.assertEqual((number(row["timer_start"]), number(row["timer_end"])),
                             (attempt["timer_start"], attempt["timer_end"]), label)
            used = [name for name in row["boosters_used"].split(", ") if name]
            self.assertEqual(used, attempt["boosters_used"], label)
            self.assertEqual(sorted(name for name in row["blockers"].split(", ") if name),
                             attempt["blockers"], label)
            board = attempt["board"]
            self.assertEqual(row["grid"], "%dx%d" % (board["cols"], board["rows"]), label)
            colours = dict(item.split("=") for item in row["colors"].split("; ") if item)
            self.assertEqual({name: int(count) for name, count in colours.items()},
                             board["color_counts"], label)
            self.assertEqual(int(row["object_count"]), board["object_count"], label)
            self.assertEqual(int(row["empty_cells"]), board["empty_cells"], label)
            self.assertEqual(int(row["cleared_cells"]), attempt["cleared_cells"], label)
            if attempt["result_ms"] is not None:
                self.assertEqual(row["audio_confirmed"], "yes", label)

    def test_economy(self):
        found = table("economy.csv")
        expected = self.truth["economy"]
        self.assertEqual([(number(row["delta"]), number(row["after"]), row["label"], row["screen"],
                           number(row["level"]), number(row["attempt"])) for row in found],
                         [(event["delta"], event["after"], event["label"], event["screen"],
                           event["level"], event["attempt"]) for event in expected])
        for row, event in zip(found, expected):
            self.assertClose(ms(row["session_time"]), event["ms"], "event at %s" % row["time"])

    def test_levels_sheet(self):
        found = table("levels.csv")
        by_level = {}
        for attempt in self.truth["attempts"]:
            entry = by_level.setdefault(attempt["level"], {"boosters": set(), "blockers": set()})
            entry["boosters"].update(attempt["boosters_used"])
            entry["blockers"].update(attempt["blockers"])
        level_column = list(found[0])[0]
        self.assertEqual([int(row[level_column]) for row in found], sorted(by_level))
        for row in found:
            level = int(row[level_column])
            for name in ("Hammer", "Shuffle", "Bomb"):
                expected = "TRUE" if name in by_level[level]["boosters"] else "FALSE"
                self.assertEqual(row[name], expected, "level %d %s" % (level, name))
            for name in ("Ice", "Chain"):
                expected = "TRUE" if name in by_level[level]["blockers"] else "FALSE"
                self.assertEqual(row[name], expected, "level %d %s" % (level, name))

    def test_corrections_and_coverage(self):
        frames = table("frames.csv")
        correction = self.truth["corrections"][0]
        corrected = [row for row in frames
                     if correction["start_ms"] <= ms(row["session_time"]) < correction["end_ms"]]
        self.assertTrue(corrected)
        for row in corrected:
            self.assertEqual((row["observed_screen"], row["screen"]),
                             (correction["observed"], correction["corrected"]))
        kinds = {row["kind"] for row in table("coverage.csv")}
        for expected in self.truth["coverage"]:
            self.assertIn(expected["kind"], kinds)
        without_result = [row for row in table("coverage.csv")
                          if row["kind"] == "attempt_without_result"]
        self.assertEqual(sorted(int(row["attempt"]) for row in without_result),
                         sorted(item["attempt"] for item in self.truth["coverage"]
                                if item["kind"] == "attempt_without_result"))

    def test_overview_first_levels(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl is not installed")
        book = openpyxl.load_workbook(os.path.join(OUT, "deconstruction.xlsx"))
        blockers = {row[1].value: row[2].value
                    for row in book["Level Blockers Overview"].iter_rows(min_row=3)}
        self.assertEqual(blockers, {item["name"]: item["first_level"]
                                    for item in self.truth["blockers"]})
        boosters = {row[1].value: row[3].value
                    for row in book["Boosters Overview"].iter_rows(min_row=3)}
        self.assertEqual(boosters, {item["name"]: item["first_level"]
                                    for item in self.truth["boosters"]})


if __name__ == "__main__":
    unittest.main()
