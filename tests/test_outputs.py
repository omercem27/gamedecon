"""The written results: CSV files, report.md, summary.json and the workbook, plus the behaviour
without the optional packages."""
import json
import os
import sys
import unittest
from unittest import mock

from helpers import BuiltFolder

try:
    import openpyxl
except ImportError:
    openpyxl = None

SESSION = [(2, ["PLAY"]), (3, ["Level 1"]), (2, ["WON"]), (2, ["PLAY"]), (3, ["Level 2"]), (2, ["LOST"]),
           (4, ["Loading..."]), (3, ["Level 2"]), (2, ["WON"]), (2, ["Level 3", "=SUM(A1)"])]
ANSWERS = {
    "game": "Test Game",
    "levels": [
        {"level": 1, "start_s": 2, "end_s": 5, "result": "win", "timer_start": 90, "timer_left": 40},
        {"level": 2, "start_s": 9, "end_s": 12, "result": "fail", "difficulty": "Hard",
         "timer_start": 90},
        {"level": 2, "start_s": 18, "end_s": 21, "result": "win", "difficulty": "Hard",
         "timer_start": 90, "timer_left": 25},
        {"level": 3, "start_s": 23, "end_s": 25, "result": "unfinished"}],
    "breaks": [{"start_s": 0, "end_s": 2, "what": "menu"}, {"start_s": 5, "end_s": 9, "what": "result"},
               {"start_s": 12, "end_s": 14, "what": "result"}, {"start_s": 21, "end_s": 23, "what": "result"}],
    "currencies": [{"name": "coins", "first": {"at_s": 0, "value": 1000}}],
    "money": [{"at_s": 6, "currency": "coins", "before": 1000, "after": 1050, "why": "level_reward",
               "level": 0},
              {"at_s": 21, "currency": "coins", "before": 1050, "after": 1100, "why": "level_reward",
               "level": 2}],
    "boosters": [{"name": "Hammer", "type": "Gameplay"}, {"name": "Bomb", "type": "Gameplay"}],
    "booster_uses": []}


class OutputTest(BuiltFolder):
    def setUp(self):
        super().setUp()
        self.record(SESSION)

    def book(self):
        return openpyxl.load_workbook(os.path.join(self.out, "deconstruction.xlsx"))

    def test_csv_files_and_report(self):
        analysis = self.build(**ANSWERS)
        rows = self.table("attempts.csv")
        self.assertEqual([(row["level"], row["try"], row["result"]) for row in rows],
                         [("1", "1", "win"), ("2", "1", "fail"), ("2", "2", "win"), ("3", "1", "open")])
        self.assertEqual((rows[2]["timer_end"], rows[2]["difficulty"], rows[0]["start_frame"]),
                         ("25", "Hard", "v1_00002000.jpg"))
        self.assertEqual([(row["delta"], row["label"], row["level"])
                          for row in self.table("economy.csv")],
                         [("50", "level_reward", "1"), ("50", "level_reward", "2")])
        report = self.text("report.md")
        for heading in ("## Where the time went", "## Levels", "## Attempts", "## Economy",
                        "## Coverage"):
            self.assertIn(heading, report)
        self.assertIn("v1 0:14.0 to 0:18.0", report)         # what nobody explained
        summary = json.loads(self.text("summary.json"))
        self.assertEqual((summary["wins"], summary["analysis_id"]),
                         (2, analysis.summary.analysis_id))

    def test_the_columns_and_keys_stay_as_they_are(self):
        """The owner's sheets and scripts count on them, also on those that are always empty."""
        self.build(**ANSWERS)

        def header(name):
            return self.text(name).split("\n")[0]
        self.assertEqual(header("attempts.csv"), (
            "attempt,video,level,try,start,end,play_seconds,segments,result,level_source,end_video,"
            "session_start,session_end,total_seconds,result_time,result_video,end_reason,continues,"
            "difficulty,timer_start,timer_end,boosters_used,blockers,grid,color_count,colors,"
            "blocker_counts,object_count,empty_cells,cleared_cells,audio_confirmed,confidence,problems,"
            "start_frame,result_frame,timer_start_frame,timer_end_frame,difficulty_frame,board_frame,"
            "board_image,schematic,clip,reward: coins"))
        self.assertEqual(header("economy.csv"), (
            "counter,video,time,session_time,frame,settled_video,settled_time,settled_frame,before_frame,"
            "hidden_seconds,delta,before,after,balance,screen,level,attempt,label,confidence,problems"))
        self.assertEqual(header("frames.csv"), (
            "video,ms,time,session_time,frame,observed_screen,screen,observed_level,level,text,problems"))
        self.assertEqual(header("screens.csv"), (
            "video,start,end,end_video,session_start,session_end,seconds,frames,screen,role,level,"
            "inferred_frames,frame"))
        self.assertEqual(header("counters.csv"), (
            "counter,video,ms,time,session_time,frame,raw_text,raw_value,value,status"))
        self.assertEqual(header("coverage.csv"), (
            "kind,severity,video,time,session_time,frame,end_video,end_time,count,level,attempt,detail"))
        summary = json.loads(self.text("summary.json"))
        self.assertEqual(list(summary), [
            "analysis_id", "frames", "videos", "session_seconds", "screen_seconds", "screen_share",
            "time_split", "attempts", "wins", "fails", "unknown", "open", "win_rate", "levels",
            "economy", "coverage", "gamedecon", "ad_views"])
        self.assertEqual(list(summary["coverage"]), [
            "frames_total", "frames_unmatched", "share_unmatched", "frames_failed",
            "gaps_over_threshold", "attempts_total", "attempts_without_result",
            "attempts_low_confidence", "events_low_confidence", "frames_copied",
            "skip_audit_mismatches", "questions_open", "questions_settled", "answers_not_sure"])
        self.assertEqual(list(summary["economy"][0]), [
            "counter", "earned", "spent", "start_balance", "end_balance", "earned_by_level",
            "earned_by_label", "spent_by_label", "spend_per_fail", "typical_continue_price",
            "earned_per_play_minute", "spent_per_play_minute", "reset", "between_recordings"])

    def test_the_coverage_report_names_what_was_not_read(self):
        path = os.path.join(self.out, "ocr.jsonl")
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
        lines[5] = lines[5].replace('"t"', '"err": "could not decode frame", "t"')
        with open(path, "w", encoding="utf-8") as handle:
            handle.writelines(lines[:20] + lines[24:-1])       # a gap of a second, and no end
        analysis = self.build(**ANSWERS)
        stats = analysis.coverage.stats
        self.assertEqual((stats["frames_failed"], stats["gaps_over_threshold"],
                          stats["attempts_without_result"]), (1, 1, 1))
        kinds = {item.kind for item in analysis.coverage.items}
        self.assertLessEqual({"frame_error", "timeline_gap", "scan_incomplete",
                              "evidence_unavailable"}, kinds)
        self.assertIn("Frames that failed to decode or read: 1", self.text("report.md"))

    def test_cents_stay_cents(self):
        self.build(currencies=[{"name": "cash", "first": {"at_s": 0, "value": 1.05}}],
                   money=[{"at_s": 5, "currency": "cash", "before": 1.05, "after": 1.15, "why": "gain"}])
        self.assertIn("1.05 + 0.1 - 0 = 1.15; the end balance 1.15 matches", self.text("report.md"))
        self.assertEqual(self.table("economy.csv")[0]["delta"], "0.1")

    def test_sources_appear_only_where_one_is_named(self):
        self.build(**ANSWERS)
        self.assertNotIn("source", self.table("economy.csv")[0])
        self.assertNotIn("Earned by source", self.text("report.md"))
        self.assertNotIn("earned_by_source", self.text("summary.json"))
        money = [dict(ANSWERS["money"][0], source="lucky wheel"), ANSWERS["money"][1]]
        self.build(**dict(ANSWERS, money=money))
        self.assertEqual([row["source"] for row in self.table("economy.csv")], ["lucky wheel", ""])
        self.assertIn("- Earned by source: lucky wheel: 50; no source named: 50", self.text("report.md"))
        if openpyxl is not None:
            summary = {row[0].value: row[1].value for row in self.book()["Summary"].iter_rows()}
            self.assertEqual(summary["coins earned from lucky wheel"], 50)

    @unittest.skipIf(openpyxl is None, "openpyxl is not installed")
    def test_the_workbook_follows_the_deconstruction_format(self):
        self.build(**ANSWERS)
        book = self.book()
        intro = book["Introduction"]
        self.assertFalse(intro.sheet_view.showGridLines)
        self.assertEqual(intro["B2"].value, "Test Game 3 Level Deconstruction")
        self.assertEqual(intro["B5"].value, "Created by Ann Example")
        self.assertIn("B24:O24", [str(r) for r in intro.merged_cells.ranges])
        levels = book["Level Design Deconstruction"]
        self.assertEqual(levels.freeze_panes, "C3")
        self.assertEqual([cell.value for cell in levels[2]], [
            "# Level (Click a level number to view the recorded gameplay)", "Difficulty",
            "Level Play Time (sec)", "Level Timer (sec)", "Time Remaining at Completion", "Attempts",
            "Reward (coins)", "Fun (1-5)", "Hammer", "Bomb", "Notes"])
        self.assertEqual(sorted(str(r) for r in levels.merged_cells.ranges), ["A1:B1", "C1:H1", "I1:J1"])
        self.assertEqual((levels["C1"].value, levels["I1"].value), ("Level Metrics", "Boosters Used"))
        self.assertEqual(levels["A2"].fill.start_color.rgb[-6:], "999999")
        self.assertTrue(levels["A2"].font.bold)
        self.assertEqual([levels.cell(row=row, column=2).value for row in (3, 4, 5)],
                         [None, "Hard", None])
        self.assertIs(levels["I3"].value, False)         # Hammer: somebody looked, it was not used
        self.assertIsNone(levels["E5"].value)            # open level: no timer at completion
        self.assertEqual((levels["C3"].number_format, levels["H3"].number_format), ("General", "0"))
        validation = levels.data_validations.dataValidation[0]
        self.assertEqual((validation.formula1, str(validation.sqref)),
                         ('"Normal,Hard,Very Hard"', "B3:B5"))
        formats = {str(found.sqref): [rule.type for rule in found.rules]
                   for found in levels.conditional_formatting}
        self.assertEqual((formats["C3:C5"], formats["E3:E5"]),
                         (["colorScale"], ["containsBlanks", "cellIs"]))
        self.assertIn("Not completed in this recording", levels.cell(row=5, column=11).value)
        for name in ("Level Blockers Overview", "Boosters Overview"):
            self.assertEqual(book[name].freeze_panes, "A3")
        self.assertEqual([cell.value for cell in book["Boosters Overview"][2]],
                         ["Booster", "Name", "Type", "First Introduction Level", "Design Purpose"])
        self.assertEqual(book["Coverage"]["A1"].value, "kind")
        self.assertIn("Coverage report", [row[0].value for row in book["Summary"].iter_rows()])

    @unittest.skipIf(openpyxl is None, "openpyxl is not installed")
    def test_text_starting_with_equals_stays_text(self):
        level = dict(ANSWERS["levels"][0], note="=SUM(A1)")
        self.build(**dict(ANSWERS, levels=[level], money=[]))
        cells = [cell for sheet in self.book() for row in sheet.iter_rows() for cell in row]
        self.assertIn("=SUM(A1)", [cell.value for cell in cells])
        self.assertFalse([cell for cell in cells if cell.data_type == "f"])


class MissingPackageTest(BuiltFolder):
    """Without openpyxl or Pillow everything else is still written, and it is said."""

    def without(self, name):
        self.record(SESSION)
        with mock.patch.dict(sys.modules, {name: None}):     # makes "import name" fail
            analysis = self.build(**ANSWERS)
        self.assertTrue(os.path.exists(os.path.join(self.out, "report.md")))
        missing, = [item for item in analysis.coverage.items if item.kind == "missing_dependency"]
        return missing.detail

    def test_without_openpyxl(self):
        self.assertIn("The Excel workbook", self.without("openpyxl"))
        self.assertFalse(os.path.exists(os.path.join(self.out, "deconstruction.xlsx")))
        self.assertTrue(any("pip install --user openpyxl" in line for line in self.said))

    def test_without_pillow(self):
        self.assertIn("pip install --user pillow", self.without("PIL"))


if __name__ == "__main__":
    unittest.main()
