"""How one number on screen changes, and what is no change."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

import answer_scans
import helpers

from gamedecon.answers import parse_answers
from gamedecon.track import track

COINS = "0,0,0.5,0.1"
CLOCK = "0.3,0.1,0.7,0.15"


def coins(seconds, value):
    return (seconds, ["Coins %s" % value])


class TrackTest(unittest.TestCase):
    def go(self, *videos, box=COINS, placed=False, **options):
        folder = tempfile.mkdtemp(prefix="gamedecon-track-test-")
        self.addCleanup(shutil.rmtree, folder)
        if placed:
            answer_scans.write_scan(folder, *videos)       # "189 @90,5" says where it stands
        else:
            helpers.write_ocr(videos, os.path.join(folder, "ocr.jsonl"))
        said, noted = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(noted):
            self.code = track(folder, box=box, **options)
        self.noted = noted.getvalue()
        return said.getvalue()

    def changes(self, *videos, **options):
        """[(video, at_s, before, after, why)]"""
        entries = json.loads(self.go(*videos, as_json=True, **options))
        return [(entry["video"], entry["at_s"], entry["before"], entry["after"], entry["why"])
                for entry in entries]

    def test_the_first_frame_of_the_settled_value_counts(self):
        rolling = [coins(0.25, value) for value in (104, 111)] + [coins(0.5, 118)]
        self.assertEqual(self.changes([coins(5, 100)] + rolling + [coins(5, 122)]),
                         [("v1", 6.0, 100, 122, "gain")])
        self.assertIn("2 value(s) on one sample only; 1 value(s) passed", self.noted)

    def test_a_hidden_counter_is_measured(self):
        said = self.go([coins(5, "1,250"), (4, ["LEVEL COMPLETE"]), coins(5, 950)])
        self.assertEqual(said.splitlines()[1].split(),
                         ["v1", "4.75", "9.0", "1250", "950", "-300", "4.25", "s"])

    def test_misreads_are_no_changes(self):
        self.assertEqual(self.changes([coins(5, 1250), coins(0.25, 250), coins(3, 1250),
                                       coins(0.5, 1258), coins(3, 1250)]), [])
        self.assertIn("1 short value(s) between two equal ones", self.noted)

    def test_another_screens_number_is_left_out_and_said(self):
        self.assertEqual(self.changes([coins(5, 5000), (3, []), coins(9, 30), (3, []),
                                       coins(5, 5000), coins(5, 5100)]),
                         [("v1", 25.0, 5000, 5100, "gain")])
        self.assertIn("another screen: 30 from 8.0 to 16.75 s", self.noted)

    def test_small_counts_may_return(self):
        self.assertEqual([change[2:4] for change in self.changes(
            [coins(5, 3), coins(5, 1), coins(5, 3)])], [(3, 1), (1, 3)])

    def test_a_change_between_two_recordings(self):
        said = self.go([coins(5, 100)], [coins(5, 160)])
        self.assertIn("between v1 and v2", said)
        self.assertEqual(self.changes([coins(5, 100)], [coins(5, 160)]),
                         [("v2", 0.0, 100, 160, "between_recordings")])

    def test_only_the_stretch_and_the_box_count(self):
        script = [coins(5, 100), coins(5, 200), coins(5, 300)]
        self.assertEqual(len(self.changes(script, start="6")), 1)
        self.assertEqual(self.changes(script, box="0.5,0.5,1,1"), [])
        self.assertEqual(self.code, 1)

    def test_a_pattern_finds_the_number_with_and_without_a_group(self):
        script = [(3, ["Level 3"]), (3, ["Level 4"])]
        for pattern in ("Level {number}", "Level ({number})"):
            self.assertEqual(len(self.changes(script, box="0,0,1,1", pattern=pattern)), 1)
        with self.assertRaisesRegex(ValueError, "where the number is"):
            self.changes(script, box="0,0,1,1", pattern="Level")

    def test_a_timer_is_told_in_runs(self):
        clock = [(1, ["1:%02d" % second]) for second in range(30, 10, -1)]
        said = self.go(clock + [(4, [])] + [(1, ["2:00"]), (1, ["1:59"])], box=CLOCK, kind="timer")
        runs = said.splitlines()[1:3]
        self.assertEqual([line.split() for line in runs],
                         [["v1", "0.0", "v1", "19.75", "90", "71"],
                          ["v1", "24.0", "v1", "25.75", "120", "119"]])

    def test_timers_of_two_levels_are_two_runs(self):
        """review:tools: the second one starts lower, after a pause without a timer."""
        first = [(1, ["%d:%02d" % divmod(value, 60)]) for value in range(120, 70, -1)]
        second = [(1, ["%d:%02d" % divmod(value, 60)]) for value in range(60, 20, -1)]
        said = self.go(first + [(30, ["LEVEL COMPLETE"])] + second, box=CLOCK, kind="timer")
        self.assertEqual([line.split()[:6] for line in said.splitlines()[1:3]],
                         [["v1", "0.0", "v1", "49.75", "120", "71"],
                          ["v1", "80.0", "v1", "119.75", "60", "21"]])
        self.assertIn("no timer for 30.25 s before", said)

    def test_a_clock_in_the_box_decides_what_a_timer_is(self):
        said = self.go([(5, ["Level 8 @50,12"]), (1, ["1:30 @50,12"]), (1, ["1:29 @50,12"])],
                       box=CLOCK, kind="timer", placed=True)
        self.assertIn("90         89", said)
        self.assertNotIn(" 8 ", said.splitlines()[1])

    def test_billions_and_trillions(self):
        shown = ["985.4M", "1.02B", "15B", "250B", "1.5T"]
        self.assertEqual([change[3] for change in self.changes([(3, ["%s @20,5" % value])
                                                                for value in shown], placed=True)],
                         [1020000000, 15000000000, 250000000000, 1500000000000])

    def test_a_letter_read_for_a_digit_is_said(self):
        self.go([coins(3, "1,250"), coins(3, "1,3O0")], as_json=True)
        self.assertIn('"1,3O0" as 1300', self.noted)

    def test_currency_signs(self):
        shown = ["$0.10", "$0.25", "$ 1.50", "\u20ac1,250.75"]
        self.assertEqual([change[2:4] for change in self.changes(
            [(3, ["%s @20,5" % value]) for value in shown], decimals=True, placed=True)],
            [(0.1, 0.25), (0.25, 1.5), (1.5, 1250.75)])

    def test_money_with_cents_asks_for_decimals(self):
        self.assertIn("use --decimals", self.go([coins(3, "1.25"), coins(3, "1.50")]))

    def test_three_decimals_are_known_from_the_other_values(self):
        shown = ["0.125", "0.250", "1.05", "1.125"]
        self.assertEqual([change[2:4] for change in self.changes(
            [coins(3, value) for value in shown], decimals=True)],
            [(0.125, 0.25), (0.25, 1.05), (1.05, 1.125)])

    def test_three_decimals_that_nothing_explains_are_said(self):
        script = [coins(3, "1.125"), coins(3, "1.250")]
        self.assertIn('NOT CLEAR: "Coins 1.125"', self.go(script, decimals=True))
        self.assertEqual(self.changes(script, decimals=True, places=3)[0][2:4], (1.125, 1.25))

    def test_grouping_marks_stay_with_decimals(self):
        self.assertEqual(self.changes([coins(3, "1,250.50"), coins(3, "1,250")], decimals=True)[0][2:4],
                         (1250.5, 1250))

    def test_a_value_that_stands_still_for_a_moment_is_a_step(self):
        self.assertEqual([change[2:4] for change in self.changes(
            [coins(5, 189), coins(1, 206), coins(5, 222)])], [(189, 206), (206, 222)])

    def test_the_counter_beside_it_is_not_followed(self):
        """The followed number changes while the other one stays the same."""
        script = [(3, ["189 @90,5", "35 @60,5"]), (3, ["35 @60,5", "206 @90,5"]), (2, ["35 @60,5"]),
                  (3, ["222 @90,5", "35 @60,5"])]
        said = self.go(script, box="0.5,0,1,0.1", placed=True)
        self.assertIn("2 change(s)", said)
        self.assertIn('Not followed: 0.60,0.05 ("35")', said)

    def test_a_number_just_outside_the_box_is_said(self):
        said = self.go([(5, ["2810 @80,16"]), (5, ["2829 @80,16"])], box="0.7,0.1,0.9,0.15",
                       placed=True)
        self.assertEqual(self.code, 1)
        self.assertIn('JUST OUTSIDE the box stands a number, with its centre at 0.80,0.16 ("2829"), on '
                      "40 sample(s) without one inside: v1 0.0-9.75 s.", said)

    def test_the_time_of_a_counter_that_stands_elsewhere_is_said(self):
        # The battery (87) is always there; the balance stands lower in the game in the middle.
        low = [(8, ["87 @80,9", "%d @80,16" % value]) for value in (600, 700)]
        said = self.go([(40, ["87 @80,9", "500 @80,14"])] + low + [(40, ["87 @80,9", "700 @80,14"])],
                       box="0.7,0.1,0.9,0.15", placed=True)
        self.assertIn("1 change(s)", said)
        self.assertEqual(said.count("JUST OUTSIDE"), 1)
        self.assertIn('0.80,0.16 ("700"), on 64 sample(s) without one inside: v1 40.0-55.75 s.', said)

    def test_a_mail_address_in_the_box_is_not_printed(self):
        said = self.go([(5, ["ann@mail.example 1.25 @20,5"])], placed=True)
        self.assertNotIn("ann", said)

    def test_a_broken_pattern_is_explained(self):
        with self.assertRaisesRegex(ValueError, "not a valid pattern"):
            self.go([coins(5, 100)], pattern="(")

    def test_the_entries_can_be_pasted(self):
        script = [coins(5, 100), coins(5, 160), coins(5, 100)]
        entries = json.loads(self.go(script, as_json=True, currency="coins"))
        found = parse_answers({"currencies": [{"name": "coins"}], "money": entries},
                              helpers.load_script(script))
        self.assertEqual([(change.before, change.after, change.sure) for change in found.money],
                         [(100, 160, True), (160, 100, False)])
        self.assertIn("say what each one was", self.noted)

    # --- every level ---

    def levels(self, script, levels, **options):
        path = os.path.join(tempfile.mkdtemp(prefix="gamedecon-track-test-"), "answers.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"levels": levels, "ads": [{"start_s": 6, "end_s": 9}]}, handle)
        return self.go(script, levels=True, answers_path=path, placed=True, **options)

    def test_one_table_for_every_level(self):
        def moves(seconds, *shown):
            return seconds, ["%s @20,5" % value for value in shown]
        script = [moves(2, 25), moves(4, 24), moves(3, 777), moves(3, 23), moves(0.5), moves(2, 22),
                  moves(4), moves(3, 30), moves(4)]
        levels = [answer_scans.level(1, 0, 12.5, moves_left=20), answer_scans.level(2, 18.5, 25)]
        said = self.levels(script, levels)
        rows = [line.split() for line in said.splitlines() if line.startswith("levels[")]
        self.assertEqual(rows[0][3:7], ["25", "0.0", "22", "12.5"])
        self.assertIn("answered 20", said)
        self.assertEqual(rows[1][3:7], ["30", "18.5", "30", "18.5"])
        self.assertIn("not read in the last 3.75 s: look", said)
        self.assertEqual(json.loads(self.levels(script, levels, as_json=True)),
                         [{"levels": 0, "moves_start": 25, "moves_left": 22},
                          {"levels": 1, "moves_start": 30, "moves_left": 30}])

    def test_the_levels_of_one_game(self):
        script = [(5, ["25 @20,5"]), (5, ["7 @20,5"]), (5, ["8 @20,5"]), (5, ["19 @20,5"])]
        levels = [answer_scans.level(1, 0, 19.75, game="Tile Trip"),
                  answer_scans.level(1, 5, 9.75, game="Block Trip"),
                  answer_scans.level(2, 10, 14.75, game="Block Trip")]
        said = self.levels(script, levels)
        self.assertIn('SEVERAL GAMES are answered, and a box is right for one: add --game with one of '
                      '"Tile Trip"; "Block Trip".', said)
        self.assertEqual(json.loads(self.levels(script, levels, game="tile", as_json=True)),
                         [{"levels": 0, "moves_start": 25, "moves_left": 19}])
        self.assertEqual([entry["levels"] for entry in json.loads(self.levels(
            script, levels, game="Block Trip", as_json=True))], [1, 2])
        for game, problem in (("trip", "more than one"), ("chess", "none")):
            with self.assertRaisesRegex(ValueError, "names %s of the answered games" % problem):
                self.levels(script, levels, game=game)
        with self.assertRaisesRegex(ValueError, "use it with --levels"):
            self.go(script, game="tile")

    def test_the_timer_of_every_level(self):
        clock = [(1, ["%d:%02d @50,12" % divmod(value, 60)]) for value in range(90, 60, -1)]
        said = self.levels(clock, [answer_scans.level(1, 0, 5), answer_scans.level(2, 10, 20)],
                           box=CLOCK, kind="timer", as_json=True)
        self.assertEqual(json.loads(said), [{"levels": 0, "timer_start": 90, "timer_left": 85},
                                            {"levels": 1, "timer_start": 80, "timer_left": 70}])

    def test_the_box_is_needed(self):
        with self.assertRaisesRegex(ValueError, "needs --box"):
            self.go([coins(5, 100)], box="")


if __name__ == "__main__":
    unittest.main()
