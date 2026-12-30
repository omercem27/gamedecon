"""answers.json -> workbook: what `gamedecon build` makes of the agent's answers, from
synthetic text (no video needed)."""
import csv
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import write_ocr

from gamedecon.answers import AnswersError
from gamedecon.deliver import deliver

try:
    import openpyxl
except ImportError:
    openpyxl = None

# What is on screen does not matter for the build, only how long it lasts: 60 s and 40 s.
SESSION = [[(60, ["a private message from Ann", "Coins 100"])], [(40, ["Coins 200"])]]
LEVEL_COLUMN = "# Level (Click a level number to view the recorded gameplay)"


def level(number, start, end, result="win", **more):
    return dict({"level": number, "start_s": start, "end_s": end, "result": result}, **more)


class DeliverTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-deliver-")
        self.out = os.path.join(self.folder, "out")
        os.makedirs(self.out)
        write_ocr(SESSION, os.path.join(self.out, "ocr.jsonl"))
        self.said = []

    def tearDown(self):
        shutil.rmtree(self.folder)

    def build(self, **answers):
        self.said = []
        path = os.path.join(self.folder, "answers.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(answers, handle)
        return deliver(self.out, path, "Ann Example", clips="none", say=self.said.append)

    def table(self, name):
        with open(os.path.join(self.out, name), encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    def text(self, name):
        with open(os.path.join(self.out, name), encoding="utf-8") as handle:
            return handle.read()

    # Tries and levels.

    def test_tries_are_counted_and_results_get_the_names_of_the_outputs(self):
        self.build(levels=[level(3, 0, 5, "fail"), level(3, 6, 12, "win", result_s=13),
                           level(4, 14, 20, "quit"), level(4, 50, 60, "unfinished")])
        self.assertEqual([(row["level"], row["try"], row["result"], row["end_reason"])
                          for row in self.table("attempts.csv")],
                         [("3", "1", "fail", ""), ("3", "2", "win", ""),
                          ("4", "1", "unknown", "left_to_menu"),
                          ("4", "2", "open", "recording_ended")])
        rows = self.table("levels.csv")
        self.assertEqual([(row[LEVEL_COLUMN], row["Attempts"], row["Level Play Time (sec)"])
                          for row in rows], [("3", "2", "6"), ("4", "2", "9.8")])
        self.assertNotIn("game", self.table("attempts.csv")[0])
        self.assertNotIn("Game", rows[0])

    def test_a_label_stands_in_for_a_missing_number(self):
        analysis = self.build(levels=[
            {"label": "BOSS/1", "start_s": 0, "end_s": 5, "result": "win"},
            level(7, 6, 9, label="7b")])
        self.assertEqual([(row[LEVEL_COLUMN], row["Shown As"]) for row in self.table("levels.csv")],
                         [("BOSS/1", ""), ("7", "7b")])
        self.assertEqual(analysis.timeline.attempts[0].level, "BOSS/1")
        self.assertEqual([row["shown_as"] for row in self.table("attempts.csv")], ["", "7b"])
        report = self.text("report.md")
        self.assertEqual((report.count("| 7 (7b) |"), report.count("| BOSS/1 |")), (2, 2))
        self.assertIn("7 (7b)", self.text("clips.html"))

    def test_equal_numbers_of_two_games_are_different_levels(self):
        analysis = self.build(
            levels=[level(1, 0, 5, game="Blue"), level(1, 6, 9, game="Red"),
                    level(1, 20, 25, "fail", game="Blue")],
            currencies=[{"name": "coins"}],
            money=[{"at_s": 10, "currency": "coins", "before": 0, "after": 7,
                    "why": "level_reward", "level": 1}])
        self.assertEqual([(row["Game"], row[LEVEL_COLUMN], row["Attempts"])
                          for row in self.table("levels.csv")],
                         [("Blue", "1", "2"), ("Red", "1", "1")])
        self.assertEqual([(row["game"], row["try"]) for row in self.table("attempts.csv")],
                         [("Blue", "1"), ("Red", "1"), ("Blue", "2")])
        self.assertEqual(self.table("economy.csv")[0]["game"], "Red")
        self.assertEqual(list(analysis.summary.levels), ["Blue 1", "Red 1"])
        self.assertEqual(analysis.summary.economy[0].earned_by_level, {"Red 1": 7})
        self.assertIn("play: Red", {row["screen"] for row in self.table("screens.csv")})

    # Time.

    def test_the_time_of_the_session_is_accounted_for_exactly_once(self):
        analysis = self.build(
            levels=[level(1, 5, 25), level(2, 50, 10, end_video="v2")],
            ads=[{"start_s": 10, "end_s": 18, "kind": "forced"},
                 {"start_s": 26, "end_s": 30, "kind": "rewarded"},
                 {"start_s": 30, "end_s": 33, "kind": "rewarded"}],
            breaks=[{"start_s": 16, "end_s": 20, "what": "popup"},
                    {"start_s": 0, "end_s": 5, "what": "menu"},
                    {"start_s": 33, "end_s": 36, "what": "result"},
                    {"start_s": 36, "end_s": 40, "what": "shop"}])
        split = analysis.summary.time_split
        self.assertEqual((split.play, split.ads, split.overlays, split.menus, split.results,
                          split.shop), (30.0, 15.0, 2.0, 5.0, 3.0, 4.0))
        self.assertEqual(split.unrecognised, 41.0)
        self.assertEqual(sum(split.parts()), 100.0)
        self.assertEqual(analysis.timeline.attempts[0].play_ms, 10000)
        # Two ads that touch are two ads: the agent decided it.
        self.assertEqual(analysis.summary.ad_views, 3)
        self.assertEqual(analysis.summary.ads_by_kind, {"forced": 1, "rewarded": 2})
        screens = self.table("screens.csv")
        self.assertEqual(sum(int(row["frames"]) for row in screens), 400)
        self.assertEqual([row["screen"] for row in screens if row["role"] == "ad"],
                         ["ad: forced", "ad: rewarded", "ad: rewarded"])

    def test_a_clip_shows_the_level_and_not_the_ad_before_its_result(self):
        analysis = self.build(levels=[level(1, 5, 10, result_s=22)],
                              ads=[{"start_s": 11, "end_s": 20}])
        self.assertEqual(analysis.timeline.attempts[0].shown, [(5000, 11000), (20000, 22000)])

    def test_the_time_before_a_result_screen_belongs_to_the_result(self):
        analysis = self.build(
            levels=[level(1, 0, 10, result_s=13), level(2, 20, 30, result_s=45)],
            ads=[{"start_s": 31, "end_s": 40, "kind": "forced"}],
            breaks=[{"start_s": 13, "end_s": 20, "what": "result"},
                    {"start_s": 45, "end_s": 60, "what": "result"},
                    {"video": "v2", "start_s": 0, "end_s": 40, "what": "menu"}])
        split = analysis.summary.time_split
        self.assertEqual((split.results, split.ads, split.play, split.unrecognised),
                         (31.0, 9.0, 20.0, 0.0))
        self.assertEqual([(row["start"], row["screen"], row["seconds"])
                          for row in self.table("screens.csv")][:3],
                         [("0:00.0", "play", "10.0"), ("0:10.0", "result", "10.0"),
                          ("0:20.0", "play", "10.0")])

    def test_a_resumed_ad_is_not_counted_again_but_its_time_is(self):
        analysis = self.build(
            currencies=[{"name": "coins"}],
            ads=[{"start_s": 0, "end_s": 10, "kind": "rewarded"},
                 {"start_s": 12, "end_s": 20, "kind": "rewarded", "resumed": True},
                 {"start_s": 20, "end_s": 30, "kind": "forced"}],
            money=[{"at_s": 40, "currency": "coins", "before": 30, "after": 0, "why": "reset"}])
        self.assertEqual((analysis.summary.ad_views, analysis.summary.ads_by_kind,
                          analysis.summary.time_split.ads), (2, {"rewarded": 1, "forced": 1}, 28.0))
        # The Cycles sheet counts the ads that were answered too, also two that touch.
        self.assertEqual([(cycle.ads_watched, cycle.ad_seconds)
                          for cycle in analysis.summary.cycles], [(2, 28.0), (0, 0.0)])

    # Money.

    def test_per_minute_counts_the_play_of_games_without_levels(self):
        analysis = self.build(
            levels=[level(1, 0, 10, game="Blue")],
            breaks=[{"start_s": 10, "end_s": 60, "what": "play", "game": "Farm"}],
            currencies=[{"name": "coins"}],
            money=[{"at_s": 30, "currency": "coins", "before": 0, "after": 100, "why": "gain"}])
        self.assertEqual(analysis.summary.time_split.play, 60.0)
        self.assertEqual(analysis.summary.economy[0].earned_per_play_minute, 100)

    def test_small_amounts_are_not_rounded_away(self):
        cash = {"currency": "cash", "why": "gain"}
        totals = self.build(
            levels=[level(1, 0, 20, "fail"), level(1, 20, 40, "fail"), level(1, 40, 60, "fail")],
            currencies=[{"name": "cash", "first": {"at_s": 0, "value": 0}},
                        {"name": "coins", "first": {"at_s": 0, "value": 1234567}}],
            money=[dict(cash, at_s=10, before=0, after=0.525),
                   dict(cash, at_s=30, before=0.525, after=0.545),
                   dict(cash, at_s=50, before=0.545, after=0.445, why="continue"),
                   {"at_s": 55, "currency": "coins", "before": 1234567, "after": 3000001,
                    "why": "gain"}]).summary.economy
        self.assertEqual((totals[0].earned_per_play_minute, totals[0].spent_per_play_minute,
                          totals[0].spend_per_fail), (0.545, 0.1, 0.0333))
        self.assertEqual(totals[1].earned_per_play_minute, 1765434.0)
        report = self.text("report.md")
        self.assertIn("0 + 0.545 - 0.1 = 0.445; the end balance 0.445 matches", report)
        self.assertIn("| +0.525 | 0.525 |", report)
        self.assertIn("| +1765434 | 3000001 |", report)

    def test_a_sum_says_what_it_rests_on(self):
        keys = {"currency": "keys", "why": "gain", "sure": False}
        analysis = self.build(
            currencies=[{"name": "keys", "last": {"at_s": 5, "value": 0}},
                        {"name": "coins", "last": {"at_s": 50, "value": 9}}],
            money=[dict(keys, at_s=20, before=0, after=2), dict(keys, at_s=30, before=2, after=3),
                   {"at_s": 40, "currency": "coins", "before": 0, "after": 9, "why": "gain"}])
        remarks = ["The balance at the end is added up, not read: the last one in the answers is 0 "
                   "at v1 0:05.0.", "2 of the 2 changes are marked as not sure: +3 in all."]
        self.assertEqual([totals.remarks for totals in analysis.summary.economy], [remarks, None])
        for remark in remarks:
            self.assertIn("- Not certain: %s\n" % remark, self.text("report.md"))
        self.assertEqual(self.text("summary.json").count('"remarks"'), 1)

    def test_a_balance_first_read_after_a_change_is_not_the_start(self):
        def totals(first, last, *changes):
            return self.build(
                currencies=[{"name": "coins", "first": {"at_s": first[0], "value": first[1]},
                             "last": {"at_s": last[0], "value": last[1]}}],
                money=[{"at_s": at, "currency": "coins", "before": before, "after": after,
                        "why": "gain"} for at, before, after in changes]).summary.economy[0]
        for first, last, changes in (
                ((20, 25), (50, 25), [(20, 0, 25)]),        # read with the change
                ((19, 25), (50, 25), [(20, 0, 25)]),        # just before it was entered
                ((11, 10), (50, 25), [(10, 0, 10), (30, 10, 25)]),
                ((0, 0), (30, 10), [(10, 0, 10), (30, 10, 25)]),
                ((0, 0), (31, 10), [(10, 0, 10), (30, 10, 25)])):
            found = totals(first, last, *changes)
            self.assertEqual((found.start_balance, found.end_balance, found.earned,
                              found.unexplained), (0, 25, 25, None), (first, last))
            self.assertIn("0 + 25 - 0 = 25; the end balance 25 matches", self.text("report.md"))
        found = totals((5, 0), (50, 40), (20, 0, 25))       # something is really missing
        self.assertEqual((found.start_balance, found.end_balance, found.unexplained), (0, 40, 15))

    def test_nothing_earned_is_said_only_when_the_answers_say_so(self):
        def earned(currency, **more):
            totals = self.build(currencies=[dict(currency, name="coins")], **more).summary.economy[0]
            return totals.earned, totals.spent, totals.earned_per_play_minute
        first, last = {"at_s": 0, "value": 5}, {"at_s": 50, "value": 5}
        paid = [level(1, 0, 5, reward={"coins": 10})]
        self.assertEqual(earned({}, levels=paid), (None, None, None))
        self.assertEqual(earned({"first": first}), (None, None, None))
        self.assertEqual(earned({"first": first, "last": last}, levels=paid), (None, None, None))
        self.assertEqual(earned({"first": first, "last": last}), (0, 0, None))

    def test_what_paid_and_what_was_bought_are_told_apart(self):
        analysis = self.build(
            currencies=[{"name": "coins", "first": {"at_s": 12, "value": 0}}],
            money=[{"at_s": at, "currency": "coins", "before": before, "after": after, "why": why,
                    "source": source} for at, before, after, why, source in (
                        (12, 0, 100, "gain", "wheel"), (14, 100, 60, "purchase", "new roof"),
                        (16, 60, 90, "gain", ""), (18, 90, 80, "spend", ""),
                        (20, 80, 0, "reset", "cash out"))])
        totals = analysis.summary.economy[0]
        self.assertEqual((totals.earned_by_source, totals.spent_by_source),
                         ({"wheel": 100}, {"new roof": 40}))
        report = self.text("report.md")
        self.assertIn("- Earned through: gain: 130\n", report)
        self.assertIn("- Earned by source: wheel: 100; no source named: 30\n", report)
        self.assertIn("- Spent, and what for: new roof: 40; no source named: 10\n", report)
        self.assertIn("0 at the end (first seen at v1 0:12.0, last at v1 0:20.0)", report)
        self.assertEqual(self.table("economy.csv")[1]["source"], "new roof")

    def test_money_becomes_events_and_totals(self):
        analysis = self.build(
            levels=[level(1, 0, 10, "fail", continues=1), level(1, 20, 30)],
            currencies=[{"name": "coins", "first": {"at_s": 0, "value": 100},
                         "last": {"video": "v2", "at_s": 39, "value": 0}}],
            boosters=[{"name": "Hammer"}], booster_uses=[],
            money=[{"at_s": 5, "currency": "coins", "before": 100, "after": 80,
                    "why": "continue", "level": 0},
                   {"at_s": 25, "currency": "coins", "before": 80, "after": 70, "why": "booster",
                    "booster": "Hammer"},
                   {"at_s": 32, "currency": "coins", "before": 70, "after": 95,
                    "why": "level_reward", "level": 1, "source": "chest"},
                   {"video": "v2", "at_s": 1, "currency": "coins", "before": 95, "after": 120,
                    "why": "between_recordings"},
                   {"video": "v2", "at_s": 9, "currency": "coins", "before": 120, "after": 0,
                    "why": "reset", "sure": False, "note": "cashed out"}])
        rows = self.table("economy.csv")
        self.assertEqual([(row["delta"], row["label"], row["level"], row["attempt"])
                          for row in rows],
                         [("-20", "continue", "1", "1"), ("-10", "booster:Hammer", "1", "2"),
                          ("25", "level_reward", "1", "2"), ("25", "between_recordings", "", ""),
                          ("-120", "reset", "", "")])
        self.assertEqual((rows[4]["confidence"], rows[4]["problems"]),
                         ("low", "marked as not sure: cashed out"))
        totals = analysis.summary.economy[0]
        self.assertEqual((totals.earned, totals.spent, totals.reset, totals.between_recordings,
                          totals.typical_continue_price, totals.spend_per_fail),
                         (25, 30, 120, 25, 20, 20))
        self.assertIsNone(totals.unexplained)
        self.assertEqual(totals.earned_by_source, {"chest": 25})
        row = self.table("levels.csv")[0]
        self.assertEqual((row["Reward (coins)"], row["Hammer"], row["Continues"]),
                         ("25", "TRUE", "1"))
        self.assertIn("the end balance 0 matches", self.text("report.md"))

    def test_a_balance_that_moved_without_an_answer_is_not_called_zero(self):
        analysis = self.build(currencies=[{"name": "stars", "first": {"at_s": 0, "value": 0},
                                           "last": {"at_s": 50, "value": 17}}])
        totals = analysis.summary.economy[0]
        self.assertEqual((totals.earned, totals.unexplained), (None, 17))
        self.assertIn("17 unaccounted (no money entry says why)", self.text("report.md"))

    def test_resets_divide_a_game_without_levels(self):
        analysis = self.build(
            currencies=[{"name": "coins", "first": {"at_s": 0, "value": 0},
                         "last": {"video": "v2", "at_s": 39, "value": 5}}],
            ads=[{"start_s": 5, "end_s": 9, "kind": "rewarded"}],
            money=[{"at_s": 10, "currency": "coins", "before": 0, "after": 30, "why": "ad_reward"},
                   {"at_s": 40, "currency": "coins", "before": 30, "after": 0, "why": "reset"},
                   {"at_s": 50, "currency": "coins", "before": 0, "after": 5, "why": "gain"}])
        self.assertEqual([(cycle.start_balance, cycle.end_balance, cycle.earned["coins"],
                           cycle.ads_watched, cycle.ended_by)
                          for cycle in analysis.summary.cycles],
                         [(0, 30, 30, 1, "reset"), (0, 5, 5, 0, "recording_ended")])

    def test_what_was_exchanged_shows_a_moment_after_the_reset(self):
        for later in (0, 0.25, 4):
            cycles = self.build(
                currencies=[{"name": "coins", "first": {"at_s": 0, "value": 0}},
                            {"name": "cash", "first": {"at_s": 0, "value": 0}}],
                money=[{"at_s": 10, "currency": "coins", "before": 0, "after": 500, "why": "gain"},
                       {"at_s": 30, "currency": "coins", "before": 500, "after": 0, "why": "reset"},
                       {"at_s": 30 + later, "currency": "cash", "before": 0, "after": 0.35,
                        "why": "gain"},
                       {"at_s": 50, "currency": "cash", "before": 0.35, "after": 0.4,
                        "why": "gain"}]).summary.cycles
            self.assertEqual([cycle.earned["cash"] for cycle in cycles], [0.35, 0.05], later)

    # A level that went on after another game was played.

    def test_another_game_inside_a_level_keeps_its_own_time(self):
        analysis = self.build(
            levels=[level(2, 0, 50, game="A"), level(1, 20, 30, game="B", result_s=33)],
            breaks=[{"start_s": 40, "end_s": 45, "what": "play", "game": "C"}],
            currencies=[{"name": "coins"}], boosters=[{"name": "Hammer"}, {"name": "Boost"}],
            booster_uses=[{"name": "Hammer", "at_s": 25}, {"name": "Boost", "at_s": 26, "end_s": 29}],
            money=[{"at_s": 28, "currency": "coins", "before": 10, "after": 5, "why": "continue"},
                   {"at_s": 35, "currency": "coins", "before": 5, "after": 4, "why": "continue"}])
        outer, inner = analysis.timeline.attempts
        self.assertEqual((outer.play_ms, outer.segments, inner.play_ms), (32000, 3, 10000))
        self.assertEqual([(run.screen, run.duration_ms) for run in analysis.timeline.runs[:6]],
                         [("play: A", 20000), ("play: B", 10000), ("result", 3000),
                          ("play: A", 7000), ("play: C", 5000), ("play: A", 5000)])
        self.assertEqual(outer.shown, [(0, 20000), (33000, 40000), (45000, 50000)])
        self.assertEqual([[use.name for use in one.boosters_used] for one in (outer, inner)],
                         [[], ["Hammer", "Boost"]])
        self.assertEqual([event.game for event in analysis.events], ["B", "A"])

    # Boards, blockers, boosters.

    def test_a_board_in_doubt_says_so(self):
        board = {"at_s": 1, "cols": 6, "rows": 7, "blockers": {"Crate": 3}}
        analysis = self.build(
            levels=[level(1, 0, 5, board=dict(board, sure=False, note="half of it is hidden")),
                    level(2, 6, 9, board=dict(board, at_s=7, note="two cells lie under a hand"))],
            blockers=[{"name": "Crate"}, {"name": "Ice"}])
        rows = self.table("levels.csv")
        self.assertEqual([(row["Crate"], row["Ice"]) for row in rows], [("TRUE", ""), ("TRUE", "FALSE")])
        self.assertIn("Blockers not known (Ice): the board of this level is marked as not sure.",
                      rows[0]["Notes"])
        self.assertIn("the board is marked as not sure: half of it is hidden", rows[0]["Notes"])
        self.assertIn("the board: two cells lie under a hand", rows[1]["Notes"])
        self.assertIn("The answer for the board of level 1 is marked as not sure: half of it is "
                      "hidden", self.text("report.md"))
        self.assertEqual(analysis.coverage.stats["answers_not_sure"], 1)
        self.assertEqual(self.table("attempts.csv")[0]["confidence"], "high")

    def test_false_only_where_somebody_looked(self):
        board = {"at_s": 1, "cols": 6, "rows": 7, "missing": 2}
        self.build(
            levels=[level(1, 0, 5, board=dict(board, blockers={"Crate": 3, "Ice": 0})),
                    level(2, 6, 9, board=dict(board, at_s=7)),
                    level(3, 10, 12),
                    level(4, 13, 15, sure=False, note="cut off",
                          board=dict(board, at_s=14, blockers={"Ice": 1}))],
            blockers=[{"name": "Crate"}, {"name": "Ice"}],
            boosters=[{"name": "Hammer"}, {"name": "Bomb"}],
            booster_uses=[{"name": "Hammer", "at_s": 7}])
        rows = self.table("levels.csv")
        self.assertEqual([(row["Crate"], row["Ice"]) for row in rows],
                         [("TRUE", "FALSE"), ("", ""), ("", ""), ("", "TRUE")])
        self.assertEqual([(row["Hammer"], row["Bomb"]) for row in rows],
                         [("FALSE", "FALSE"), ("TRUE", "FALSE"), ("FALSE", "FALSE"), ("", "")])
        self.assertEqual([row["Blocker Count"] for row in rows], ["3", "", "", "1"])
        self.assertIn("Blockers not known (Crate, Ice): they were not counted", rows[1]["Notes"])
        self.assertIn("marked as not sure: cut off", rows[3]["Notes"])
        self.assertEqual(self.table("attempts.csv")[3]["confidence"], "low")

    @mock.patch("gamedecon.deliver.questions", return_value=[])
    def test_blockers_and_pieces_without_a_grid_are_counted(self, _questions):
        self.build(
            levels=[level(1, 0, 5, board={"at_s": 1, "colors": 4, "objects": 30, "empty": 2,
                                          "blockers": {"Gate": 3}}),
                    level(2, 6, 9, board={"at_s": 7, "blockers": {}})],
            blockers=[{"name": "Gate"}, {"name": "Saw"}])
        rows = self.table("levels.csv")
        self.assertEqual([(row["Gate"], row["Saw"], row["Blocker Count"], row["Color Count"],
                           row["Objects"], row["Initial Empty Cells"]) for row in rows],
                         [("TRUE", "FALSE", "3", "4", "30", "2"), ("FALSE", "FALSE", "0", "", "", "")])
        self.assertNotIn("Board Size", rows[0])
        self.assertNotIn("not known", rows[0]["Notes"])
        row = self.table("attempts.csv")[0]
        self.assertEqual((row["grid"], row["color_count"], row["blocker_counts"],
                          row["object_count"]), ("", "4", "Gate=3", "30"))

    def test_a_board_that_was_counted_weighs_more_than_a_first_level(self):
        def board(at, **blockers):
            return {"at_s": at, "cols": 5, "rows": 5, "blockers": blockers}
        self.build(levels=[level(1, 0, 5, board=board(1)), level(2, 6, 9),
                           level(3, 10, 14, board=board(11, Crate=4))],
                   blockers=[{"name": "Crate", "first_level": 1}, {"name": "Ice", "first_level": 2}])
        self.assertEqual([(row["Crate"], row["Ice"]) for row in self.table("levels.csv")],
                         [("FALSE", "FALSE"), ("", "TRUE"), ("TRUE", "FALSE")])

    def test_a_booster_that_lasts_is_one_use_in_several_levels(self):
        analysis = self.build(
            levels=[level(1, 0, 10), level(2, 15, 25), level(3, 30, 40), level(4, 41, 50)],
            boosters=[{"name": "Speed"}, {"name": "Hammer"}, {"name": "Bomb"}],
            booster_uses=[{"name": "Speed", "at_s": 12, "end_s": 41},
                          {"name": "Hammer", "at_s": 5}, {"name": "Hammer", "at_s": 6}])
        rows = self.table("levels.csv")
        self.assertEqual([row["Speed"] for row in rows], ["FALSE", "TRUE", "TRUE", "FALSE"])
        self.assertEqual([row.description.split(". ")[-1] for row in analysis.boosters],
                         ["Used once in this recording.", "Used 2 times in this recording.",
                          "Not used in this recording."])
        self.assertEqual(analysis.boosters[0].first_level_cell(), "2 or earlier")

    def test_without_booster_uses_nothing_is_said_about_them(self):
        self.build(levels=[level(1, 0, 5)], boosters=[{"name": "Hammer"}])
        row = self.table("levels.csv")[0]
        self.assertEqual(row["Hammer"], "")
        self.assertIn('the answers have no "booster_uses"', row["Notes"])
        self.assertEqual(self.table("attempts.csv")[0]["boosters_used"], "unknown")

    def test_the_first_level_is_answered_or_found(self):
        def board(at, **blockers):
            return {"at_s": at, "cols": 5, "rows": 5, "blockers": blockers}
        analysis = self.build(
            levels=[level(1, 0, 5, board=board(1)), level(2, 6, 9, board=board(7, Crate=1)),
                    level(3, 10, 14), level(4, 15, 19, board=board(16, Crate=1, Ice=2)),
                    level(9, 20, 22)],
            blockers=[{"name": "Crate"}, {"name": "Ice"}, {"name": "Stone", "first_level": 9},
                      {"name": "Wood", "first_level": 1, "or_earlier": True}],
            boosters=[{"name": "Hammer"}], booster_uses=[{"name": "Hammer", "at_s": 17}])
        self.assertEqual([row.first_level_cell() for row in analysis.blockers],
                         [2, "4 or earlier", 9, "1 or earlier"])
        self.assertEqual(analysis.boosters[0].first_level_cell(), "4 or earlier")
        self.assertEqual(self.table("levels.csv")[4]["Stone"], "TRUE")

    def test_columns_without_a_value_are_left_out(self):
        self.build(levels=[level(1, 0, 5, moves_start=20, timer_left=3.5)])
        self.assertEqual(list(self.table("levels.csv")[0])[2:],
                         ["Level Play Time (sec)", "Time Remaining at Completion",
                          "Moves at Start", "Attempts", "Fun (1-5)", "Notes"])

    # What is open.

    def test_playing_a_game_without_levels_is_play_time(self):
        analysis = self.build(breaks=[
            {"what": "play", "game": "Farm", "start_s": 0, "end_s": 30},
            {"what": "menu", "start_s": 30, "end_s": 60},
            {"video": "v2", "what": "play", "game": "Cards", "start_s": 0, "end_s": 40}])
        self.assertEqual(analysis.summary.time_split.play, 70.0)
        self.assertEqual(analysis.summary.time_split.menus, 30.0)
        self.assertEqual(analysis.summary.screen_seconds["play: Farm"], 30.0)
        self.assertEqual(self.table("attempts.csv"), [])
        with self.assertRaises(AnswersError):
            self.build(breaks=[{"what": "menu", "game": "Farm", "start_s": 0, "end_s": 30}])

    def test_an_answered_first_level_names_its_game(self):
        analysis = self.build(boosters=[{"name": "Hammer", "game": "Farm", "first_level": 3},
                                        {"name": "Bomb", "first_level": 4}])
        self.assertIn("Farm", str(analysis.boosters[0].first_level))
        self.assertEqual(analysis.boosters[1].first_level, 4)

    def test_the_build_asks_check_itself(self):
        # The answers changed after check ran: the build must not repeat an old, clean result.
        self.build(levels=[level(3, 0, 20), level(4, 10, 30)])
        kinds = [row["kind"] for row in self.table("coverage.csv")]
        self.assertIn("question_open", kinds)
        self.assertNotIn("answers_unchecked", kinds)
        self.assertTrue(any("ATTENTION" in line for line in self.said))

    def _check_result(self, **groups):
        """The answers of the last build, as judged by check afterwards."""
        path = os.path.join(self.out, "check.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(groups, handle)
        later = os.path.getmtime(os.path.join(self.folder, "answers.json")) + 100
        os.utime(path, (later, later))

    @mock.patch("gamedecon.deliver.importlib.util.find_spec", return_value=None)
    def test_without_check_its_last_result_counts_unless_the_answers_are_newer(self, _spec):
        answers = {"levels": [level(1, 0, 5)], "settled": [{"id": "old", "why": "seen"}]}
        self.build(**answers)
        self.assertIn("ATTENTION: The answers were not checked", self.said[-1])
        self._check_result(
            wrong=[{"id": "w1", "text": "It cannot be.", "video": "v2", "start_s": 3}],
            settled=[{"id": "s1", "text": "Is it?", "video": "v1", "start_s": 4, "why": "it is"}])
        self.build(**answers)
        self.assertIn("ATTENTION: 1 question of `gamedecon check` is still open", self.said[-1])
        rows = [(row["kind"], row["severity"], row["frame"], row["detail"])
                for row in self.table("coverage.csv") if row["kind"].startswith("question")]
        self.assertEqual(sorted(rows), [
            ("question_open", "problem", "v2_00003000.jpg", "It cannot be. (w1)"),
            ("question_settled", "info", "",
             'Question "old", no longer asked. Settled: seen'),
            ("question_settled", "info", "v1_00004000.jpg", "Is it? (s1) Settled: it is")])

    def test_check_is_asked_and_its_open_questions_are_said_loudly(self):
        found = [SimpleNamespace(id="a-1", kind="a", severity="problem", text="It cannot be.",
                                 settled_why=""),
                 SimpleNamespace(id="b-2", kind="b", severity="warning", text="Is it?",
                                 settled_why="it is")]
        check = SimpleNamespace(findings=lambda scan, answers, out_dir: found)
        with mock.patch("gamedecon.deliver.importlib.util.find_spec"), \
                mock.patch("gamedecon.deliver.importlib.import_module", return_value=check):
            analysis = self.build(levels=[level(1, 0, 5)])
            self.assertIn("ATTENTION: 1 question", self.said[-1])
            self.assertEqual(analysis.coverage.stats["questions_settled"], 1)
            found.pop(0)
            self.build(levels=[level(1, 0, 5)])
        self.assertFalse(any("ATTENTION" in line for line in self.said))
        self.assertTrue(os.path.exists(os.path.join(self.out, "report.md")))

    def test_doubts_are_listed_with_their_notes(self):
        self.build(levels=[level(1, 0, 5, sure=False, note="the start is hidden")],
                   ads=[{"start_s": 6, "end_s": 9, "sure": False}],
                   breaks=[{"start_s": 10, "end_s": 12, "what": "other", "note": "a phone call"}],
                   boosters=[{"name": "Hammer"}], booster_uses=[{"name": "Hammer", "at_s": 30}])
        details = [row["detail"] for row in self.table("coverage.csv")]
        for expected in ("The answer for level 1 is marked as not sure: the start is hidden",
                         "The answer for the ad at 0:06.0 is marked as not sure.",
                         "Note on the other at 0:10.0: a phone call",
                         'The use of "Hammer" at 0:30.0 lies in no level'):
            self.assertTrue(any(expected in detail for detail in details), expected)

    def test_unsure_entries_of_every_kind_are_shown(self):
        unsure = {"sure": False, "note": "too small to read."}
        analysis = self.build(
            levels=[level(1, 0, 5, **unsure)],
            ads=[dict(unsure, start_s=6, end_s=9)],
            breaks=[dict(unsure, start_s=10, end_s=12, what="menu")],
            currencies=[dict(unsure, name="coins", first=dict(unsure, at_s=0, value=1),
                             last={"at_s": 50, "value": 2, "note": "faded"})],
            money=[dict(unsure, at_s=20, currency="coins", before=1, after=2, why="gain")],
            boosters=[dict(unsure, name="Hammer")], blockers=[dict(unsure, name="Crate"),
                                                              {"name": "Ice", "note": "my name"}],
            booster_uses=[dict(unsure, name="Hammer", at_s=2)])
        report = self.text("report.md")
        for what in ("level 1", "the ad at 0:06.0", "the menu at 0:10.0", "the balance of coins",
                     "the first balance of coins", "the change of coins at 0:20.0",
                     '"Hammer" in the overview', '"Crate" in the overview',
                     'the use of "Hammer" at 0:02.0'):
            self.assertIn("The answer for %s is marked as not sure: too small to read.\n" % what,
                          report)
        self.assertEqual(analysis.coverage.stats["answers_not_sure"], 9)
        self.assertIn("Note on the last balance of coins: faded.", self.text("coverage.csv"))
        self.assertIn("This row is marked as not sure: too small to read.",
                      analysis.blockers[0].description)
        self.assertEqual(analysis.blockers[1].description, "my name.")
        for name in ("report.md", "levels.csv", "coverage.csv"):
            self.assertNotIn("..", self.text(name).replace("...", ""), name)

    def test_the_report_names_what_matters_and_counts_the_notes(self):
        breaks = [{"start_s": at, "end_s": at + 1, "what": "menu", "note": "the map"}
                  for at in range(10, 40)]
        self.build(levels=[level(1, 0, 5)], breaks=breaks,
                   settled=[{"id": "old", "why": "seen"}])
        report = self.text("report.md")
        self.assertNotIn("the map", report)
        self.assertNotIn("[info]", report)
        self.assertIn("Notes and settled questions: 31 (in the Coverage sheet", report)
        self.assertIn('"unexplained" in the Screens sheet): v2 0:00.0 to 0:39.8, '
                      "v1 0:40.0 to 0:59.8, v1 0:05.0 to 0:10.0\n", report)
        self.assertEqual(sum("the map" in row["detail"] for row in self.table("coverage.csv")), 30)

    def test_nothing_from_the_screen_is_quoted(self):
        self.build(levels=[level(1, 0, 5)], currencies=[{"name": "coins"}])
        names = [name for name in os.listdir(self.out)
                 if name.endswith((".csv", ".md", ".json", ".html"))]
        for name in names:
            if name not in ("frames.csv",):      # the raw text, not for sharing (shown.py)
                self.assertNotIn("private", self.text(name), name)
        if openpyxl is not None:
            book = openpyxl.load_workbook(os.path.join(self.out, "deconstruction.xlsx"))
            for sheet in book:
                for row in sheet.iter_rows(values_only=True):
                    self.assertFalse(any("private" in str(value) for value in row), sheet.title)

    # The files.

    def test_empty_answers_and_a_missing_recording_still_give_every_file(self):
        self.build()
        for name in ("attempts.csv", "levels.csv", "summary.json", "report.md", "clips.html"):
            self.assertTrue(os.path.exists(os.path.join(self.out, name)), name)
        self.assertIn("evidence_unavailable", {row["kind"] for row in self.table("coverage.csv")})
        self.assertIn("No currency is listed in the answers.", self.text("report.md"))

    def test_an_unusable_answers_file_is_refused_with_every_problem(self):
        with self.assertRaises(AnswersError) as caught:
            self.build(levels=[{"start_s": 0, "end_s": 5}, level(1, 0, 900)])
        self.assertGreaterEqual(len(caught.exception.problems), 3)

    @unittest.skipIf(openpyxl is None, "openpyxl is not installed")
    def test_the_workbook_has_the_known_sheets(self):
        self.build(game="Example", levels=[level(1, 0, 5, game="Blue", difficulty="Insane"),
                                           level(1, 6, 9, game="Red")])
        book = openpyxl.load_workbook(os.path.join(self.out, "deconstruction.xlsx"))
        self.assertEqual(book.sheetnames, ["Introduction", "Level Design Deconstruction",
                                           "Level Blockers Overview", "Boosters Overview",
                                           "Summary", "Attempts", "Economy", "Screens", "Coverage"])
        self.assertEqual(book["Introduction"]["B2"].value, "Example 2 Level Deconstruction")
        levels = book["Level Design Deconstruction"]
        self.assertEqual(levels.freeze_panes, "D3")
        self.assertEqual(levels.data_validations.dataValidation[0].formula1,
                         '"Normal,Hard,Very Hard,Insane"')
        self.assertIsNone(levels["B4"].value)

    @unittest.skipIf(openpyxl is None, "openpyxl is not installed")
    def test_odd_names_give_a_workbook_that_opens(self):
        self.build(game="=SUM(1)", levels=[level(1, 0, 5, difficulty="Hard\u0007er")],
                   currencies=[{"name": "coins"}],
                   money=[{"at_s": 5, "currency": "coins", "before": 9, "after": 2,
                           "why": "purchase", "source": "a roof"}])
        book = openpyxl.load_workbook(os.path.join(self.out, "deconstruction.xlsx"))
        title = book["Introduction"]["B2"]
        self.assertEqual((title.value, title.data_type), ("=SUM(1) 1 Level Deconstruction", "s"))
        validation = book["Level Design Deconstruction"].data_validations.dataValidation[0]
        self.assertEqual(validation.formula1, '"Normal,Hard,Very Hard,Harder"')
        summary = {row[0]: row[1] for row in book["Summary"].iter_rows(values_only=True)}
        self.assertEqual(summary["coins spent on a roof"], 7)


if __name__ == "__main__":
    unittest.main()
