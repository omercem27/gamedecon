"""The written results: CSVs, report.md, the coverage report and the workbook, made by
`analyze` from synthetic text (no video), plus the behaviour without optional packages."""
import csv
import json
import os
import shutil
import sys
import tempfile
import unittest

from helpers import RULES_CONFIG, write_ocr

from gamedecon.pipeline import analyze

try:
    import openpyxl
except ImportError:
    openpyxl = None

SESSION = [
    (2, ["PLAY", "Coins 1000"]),
    (3, ["Level 1", "Coins 1000", "1:30", "x3"]), (2, ["LEVEL COMPLETE!", "Coins 1050"]),
    (2, ["PLAY", "Coins 1050"]),
    (3, ["Level 2", "HARD", "Coins 1050", "1:30", "x3"]), (2, ["LEVEL FAILED", "Coins 1050"]),
    (4, ["Loading..."]),
    (3, ["Level 2", "HARD", "Coins 1050", "0:25", "x3"]), (2, ["LEVEL COMPLETE!", "Coins 1100"]),
    (2, ["Level 3", "=SUM(A1)", "Coins 1100"]),
]


def quiet(_line: str) -> None:
    """Swallow progress lines in tests."""


class OutputTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-out-")
        self.rules = os.path.join(self.folder, "rules.json")
        config = dict(RULES_CONFIG, author="Test Author", level_metrics=[
            {"header": "Level Play Time (sec)", "source": "play_seconds"},
            {"header": "Time Remaining at Completion", "source": "timer_end",
             "highlight_at_or_below": 30},
            {"header": "Attempts", "source": "attempts"}])
        with open(self.rules, "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        write_ocr([SESSION], os.path.join(self.folder, "ocr.jsonl"))

    def tearDown(self):
        shutil.rmtree(self.folder)

    def path(self, name):
        return os.path.join(self.folder, name)

    def test_csv_files_and_report(self):
        analysis = analyze(self.folder, self.rules, say=quiet)
        with open(self.path("attempts.csv"), encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([(row["level"], row["try"], row["result"]) for row in rows],
                         [("1", "1", "win"), ("2", "1", "fail"), ("2", "2", "win"), ("3", "1", "open")])
        self.assertEqual(list(rows[0])[:9], ["attempt", "video", "level", "try", "start", "end",
                                             "play_seconds", "segments", "result"])
        self.assertEqual(rows[2]["timer_end"], "25")
        self.assertEqual(rows[2]["difficulty"], "Hard")
        self.assertEqual(rows[0]["start_frame"], "v1_00002000.jpg")
        with open(self.path("economy.csv"), encoding="utf-8") as handle:
            events = list(csv.DictReader(handle))
        self.assertEqual([(e["delta"], e["label"], e["level"]) for e in events],
                         [("50", "level_reward", "1"), ("50", "level_reward", "2")])
        with open(self.path("report.md"), encoding="utf-8") as handle:
            report = handle.read()
        for heading in ("## Where the time went", "## Levels", "## Attempts", "## Economy",
                        "## Coverage"):
            self.assertIn(heading, report)
        self.assertIn("Time that matched no screen", report)
        self.assertIn("Loading...", report)
        with open(self.path("summary.json"), encoding="utf-8") as handle:
            summary = json.load(handle)
        self.assertEqual(summary["wins"], 2)
        self.assertEqual(summary["analysis_id"], analysis.summary.analysis_id)

    def test_the_coverage_report_names_the_five_numbers_even_when_zero(self):
        analysis = analyze(self.folder, self.rules, say=quiet)
        stats = analysis.coverage.stats
        self.assertEqual(stats["attempts_without_result"], 1)
        self.assertEqual(stats["gaps_over_threshold"], 1)
        self.assertEqual(stats["frames_failed"], 0)
        kinds = {item.kind for item in analysis.coverage.items}
        self.assertTrue({"unmatched_frames", "attempt_without_result",
                         "evidence_unavailable"} <= kinds)

    @unittest.skipIf(openpyxl is None, "openpyxl is not installed")
    def test_the_workbook_follows_the_deconstruction_format(self):
        analyze(self.folder, self.rules, say=quiet)
        book = openpyxl.load_workbook(self.path("deconstruction.xlsx"))
        self.assertEqual(book.sheetnames, ["Introduction", "Level Design Deconstruction",
                                           "Level Blockers Overview", "Boosters Overview",
                                           "Summary", "Attempts", "Economy", "Screens", "Coverage"])
        intro = book["Introduction"]
        self.assertFalse(intro.sheet_view.showGridLines)
        self.assertEqual(intro["B2"].value, "Test Game 3 Level Deconstruction")
        self.assertEqual(intro["B5"].value, "Created by Test Author")
        self.assertIn("B24:O24", [str(r) for r in intro.merged_cells.ranges])
        levels = book["Level Design Deconstruction"]
        self.assertEqual(levels.freeze_panes, "C3")
        merged = sorted(str(r) for r in levels.merged_cells.ranges)
        self.assertEqual(merged, ["A1:B1", "C1:E1", "F1:G1"])
        self.assertEqual(levels["F1"].value, "Boosters Used")
        self.assertEqual([c.value for c in levels[2]][:3],
                         ["# Level (Click a level number to view the recorded gameplay)",
                          "Difficulty", "Level Play Time (sec)"])
        self.assertEqual(levels["A2"].fill.start_color.rgb[-6:], "999999")
        self.assertTrue(levels["A2"].font.bold)
        self.assertEqual([levels.cell(row=r, column=2).value for r in (3, 4, 5)],
                         ["Normal", "Hard", "Normal"])
        self.assertEqual(levels["F3"].value, False)     # Hammer readable and not used
        self.assertEqual(levels["G3"].value, False)     # Bomb: its price was never paid
        validation = levels.data_validations.dataValidation[0]
        self.assertEqual(validation.formula1, '"Normal,Hard,Very Hard"')
        self.assertEqual(str(validation.sqref), "B3:B5")
        rules = {str(r.sqref): [rule.type for rule in r.rules]
                 for r in levels.conditional_formatting}
        self.assertEqual(rules["C3:C5"], ["colorScale"])
        self.assertEqual(rules["D3:D5"], ["containsBlanks", "cellIs"])
        self.assertIsNone(levels["D5"].value)            # open level: no timer at completion
        for name in ("Level Blockers Overview", "Boosters Overview"):
            self.assertEqual(book[name].freeze_panes, "A3")
        self.assertEqual([c.value for c in book["Boosters Overview"][2]],
                         ["Booster", "Name", "Type", "First Introduction Level", "Design Purpose"])
        notes = levels.cell(row=5, column=levels.max_column).value
        self.assertIn("Not completed in this recording", notes)
        coverage = book["Coverage"]
        self.assertEqual(coverage["A1"].value, "kind")
        summary_text = [row[0].value for row in book["Summary"].iter_rows()]
        self.assertIn("Coverage report", summary_text)

    @unittest.skipIf(openpyxl is None, "openpyxl is not installed")
    def test_text_starting_with_equals_stays_text(self):
        analyze(self.folder, self.rules, say=quiet)
        frames = openpyxl.load_workbook(self.path("deconstruction.xlsx"))["Attempts"]
        self.assertTrue(all(cell.data_type != "f" for row in frames.iter_rows() for cell in row))


    def _analyze_with_popup(self, reward):
        popup = {"name": "wheel", "text": ["^YOU WON$"], "box": [0.0, 0.3, 1.0, 0.7]}
        if reward:
            popup["reward"] = {"counter": "coins", "source": "lucky wheel",
                               "pattern": "^\\+({number})$", "box": [0.0, 0.3, 1.0, 0.7]}
        with open(self.rules, "w", encoding="utf-8") as handle:
            json.dump(dict(RULES_CONFIG, screens=[popup] + RULES_CONFIG["screens"]), handle)
        write_ocr([[(2, ["PLAY", "Coins 1000"]), (2, ["YOU WON", "+250"]),
                    (2, ["PLAY", "Coins 1250"]), (2, ["PLAY", "Coins 1300"])]],
                  self.path("ocr.jsonl"))
        analyze(self.folder, self.rules, say=quiet)
        with open(self.path("economy.csv"), encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        with open(self.path("report.md"), encoding="utf-8") as handle:
            report = handle.read()
        with open(self.path("summary.json"), encoding="utf-8") as handle:
            totals = json.load(handle)["economy"][0]
        return rows, report, totals

    def test_the_source_a_popup_names_is_in_every_output(self):
        rows, report, totals = self._analyze_with_popup(True)
        self.assertEqual([(row["delta"], row["label"], row["source"]) for row in rows],
                         [("250", "gain", "lucky wheel"), ("50", "gain", "")])
        self.assertIn("- Earned by source named on a popup: lucky wheel: 250; no source named: 50",
                      report)
        self.assertEqual(totals["earned_by_source"], {"lucky wheel": 250})
        if openpyxl is not None:
            book = openpyxl.load_workbook(self.path("deconstruction.xlsx"))
            summary = {row[0].value: row[1].value for row in book["Summary"].iter_rows()}
            self.assertEqual(summary["coins earned from lucky wheel"], 250)

    def test_without_reward_popups_the_outputs_do_not_mention_sources(self):
        rows, report, totals = self._analyze_with_popup(False)
        self.assertEqual(len(rows), 2)
        self.assertNotIn("source", rows[0])
        self.assertNotIn("Earned by source", report)
        self.assertNotIn("earned_by_source", totals)


class MissingPackageTest(unittest.TestCase):
    """Without openpyxl, numpy or Pillow everything else is still written, and it is said."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-missing-")
        self.rules = os.path.join(self.folder, "rules.json")
        with open(self.rules, "w", encoding="utf-8") as handle:
            json.dump(RULES_CONFIG, handle)
        write_ocr([SESSION], os.path.join(self.folder, "ocr.jsonl"))
        self.saved = {name: sys.modules.get(name) for name in ("openpyxl", "numpy", "PIL")}

    def tearDown(self):
        for name, module in self.saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        shutil.rmtree(self.folder)

    def block(self, name):
        sys.modules[name] = None  # makes "import name" raise ImportError

    def run_without(self, name):
        self.block(name)
        lines = []
        analysis = analyze(self.folder, self.rules, say=lines.append)
        missing = [item for item in analysis.coverage.items if item.kind == "missing_dependency"]
        return analysis, missing, lines

    def test_without_openpyxl(self):
        _, missing, lines = self.run_without("openpyxl")
        self.assertFalse(os.path.exists(os.path.join(self.folder, "deconstruction.xlsx")))
        self.assertTrue(os.path.exists(os.path.join(self.folder, "attempts.csv")))
        self.assertEqual(len(missing), 1)
        self.assertIn("pip install --user openpyxl", lines[-1])

    def test_without_pillow(self):
        _, missing, _ = self.run_without("PIL")
        self.assertEqual(len(missing), 1)
        self.assertIn("pillow", missing[0].detail)
        self.assertTrue(os.path.exists(os.path.join(self.folder, "report.md")))


if __name__ == "__main__":
    unittest.main()


class SummaryNumbersTest(unittest.TestCase):
    """B01, B02, B04, B11 from a rewarded-app recording."""

    def test_cents_are_shown_as_cents(self):
        from gamedecon.report import _money
        self.assertEqual([_money(v) for v in (1.05, 1.15, 2.0, 1250, 12.5, None)],
                         ["1.05", "1.15", "2", "1250", "12.5", "-"])

    def test_recognised_screens_without_a_role_are_not_unrecognised(self):
        from helpers import RULES_CONFIG, make_rules, timeline_of
        from gamedecon.summary import time_split
        screens = RULES_CONFIG["screens"] + [
            {"name": "bonus_room", "text": ["^BONUS$"], "box": [0.0, 0.3, 1.0, 0.7]}]
        rules = make_rules(screens=screens)
        _, _, timeline = timeline_of([(60, ["BONUS"]), (10, ["???"])], rules=rules)
        split = time_split(timeline, rules.default)
        self.assertEqual((split.other, split.unrecognised), (70.0, 10.0))

    def test_ad_screens_in_a_row_are_one_ad_view(self):
        from helpers import RULES_CONFIG, make_rules, timeline_of
        from gamedecon.summary import ad_views
        screens = RULES_CONFIG["screens"] + [
            {"name": "ad_endcard", "text": ["^INSTALL$"], "box": [0.0, 0.3, 1.0, 0.7]}]
        rules = make_rules(screens=screens, ad_screens=["ad", "ad_endcard"])
        _, _, timeline = timeline_of([(30, ["Level 1"]), (20, ["ADVERTISEMENT"]), (2, ["???"]),
                                      (3, ["INSTALL"]), (30, ["Level 1"]),
                                      (15, ["ADVERTISEMENT"])], rules=rules)
        self.assertEqual(ad_views(timeline, rules.default), 2)

    def test_a_clock_with_unit_letters_is_read_only_when_chosen(self):
        from gamedecon.numbers import parse_timer
        self.assertEqual(parse_timer("0h:14m:30s", timer_format="h:m:s").value, 870)
        self.assertEqual(parse_timer("Oh:4m:2s", timer_format="h:m:s").value, 242)
        self.assertEqual(parse_timer("1h:2m:3s", timer_format="h:m:s").value, 3723)
        self.assertIsNone(parse_timer("0h:14m:30s", timer_format="m:ss").value)
