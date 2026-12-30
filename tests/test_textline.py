"""The text timeline: a line where something changes, and nothing for noise."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

import answer_scans
import helpers

from gamedecon.textline import CLOSE_UP, OVERVIEW, follow, lines_of, text_changes


def told(script, detail=OVERVIEW):
    """[(seconds, texts that appeared, numbers that changed)] of a script."""
    frames = helpers.load_script(script).frames
    threads = [thread for thread in follow(frames, detail.away_ms) if thread.samples >= 2]
    return [(line.ms / 1000.0, sorted(event.thread.text() for event in line.new),
             [(event.before, event.after) for event in line.changed])
            for line in lines_of("v1", threads, detail)[0]]


class LinesTest(unittest.TestCase):
    def test_a_screen_makes_one_line_however_long_it_stays(self):
        self.assertEqual(told([(20, ["PLAY"]), (30, ["Level 1"]), (5, ["LEVEL COMPLETE"])]),
                         [(0.0, ["PLAY"], []), (20.0, ["Level 1"], []),
                          (50.0, ["LEVEL COMPLETE"], [])])

    def test_a_flash_and_a_short_gap_are_no_change(self):
        self.assertEqual(len(told([(5, ["PLAY"]), (0.25, ["PLXY QQ"]), (5, ["PLAY"])])), 1)

    def test_a_screen_that_comes_back_makes_a_line_again(self):
        self.assertEqual([line[0] for line in told([(5, ["PLAY"]), (20, ["SHOP"]), (5, ["PLAY"])])],
                         [0.0, 5.0, 25.0])

    def test_readings_of_the_same_text_are_one_text_in_its_most_frequent_spelling(self):
        script = [(1, ["LEVEL C0MPLETE"]), (3, ["LEVEL COMPLETE"]), (1, ["LEVEL COMPLETF"])]
        self.assertEqual(told([(1, ["LEVEL COMPLETF"]), (3, ["LEVEL COMPLETE"])]),
                         [(0.0, ["LEVEL COMPLETE"], [])])
        self.assertEqual(len(told(script)), 1)

    def test_a_running_clock_makes_no_line(self):
        clock = [(1, ["1:%02d" % second]) for second in range(59, 0, -1)]
        self.assertEqual(len(told(clock)), 1)
        self.assertEqual(len(told(clock, CLOSE_UP)), 1)

    def test_a_clock_that_jumps_is_news(self):
        lines = told([(3, ["1:00"]), (3, ["1:30"])], CLOSE_UP)
        self.assertEqual(lines[1], (3.0, [], [("1:00", "1:30")]))

    def test_a_balance_is_told_once_it_stands_still(self):
        rolling = [(0.25, ["Coins %d" % value]) for value in (104, 111, 117)]
        lines = told([(10, ["Coins 100"])] + rolling + [(10, ["Coins 122"])])
        self.assertEqual(lines, [(0.0, ["Coins 100"], []),
                                 (10.75, [], [("Coins 100", "Coins 122")])])

    def test_numbers_that_change_right_after_a_line_get_their_own_when_nothing_follows(self):
        lines = told([(1, ["PLAY"]), (1, ["Coins 5"]), (20, ["Coins 9"]), (5, ["SHOP"])])
        self.assertEqual([line[0] for line in lines], [0.0, 2.0, 22.0])

    def test_a_counter_that_stays_is_news_and_a_number_passing_by_is_not(self):
        self.assertEqual([line[0] for line in told([(5, ["PLAY"]), (2, ["37"]), (4, []),
                                                    (15, ["41"]), (5, ["SHOP"])])],
                         [0.0, 11.0, 26.0])

    def test_changes_at_the_very_end_are_not_lost(self):
        script = [(5, ["PLAY", "x9"]), (2, ["PLAY", "x8"])]
        self.assertEqual(told(script)[-1], (5.0, [], [("x9", "x8")]))

    def test_the_next_level_in_the_same_place_is_news(self):
        self.assertEqual(told([(5, ["Level 1"]), (6, ["Level 2"])])[1],
                         (5.0, [], [("Level 1", "Level 2")]))

    def test_levels_that_follow_each_other_within_a_second_are_no_clock(self):
        """review:tools: the second one was hidden, and with it the start of a try."""
        for word in ("STAGE", "Moves", "LEVEL"):
            lines = told([(5, ["%s 3" % word]), (1, ["%s 4" % word]), (1, ["%s 5" % word]),
                          (1, ["%s 6" % word]), (5, ["%s 7" % word])], CLOSE_UP)
            self.assertEqual([line[0] for line in lines], [0.0, 5.0, 6.0, 7.0, 8.0], word)

    def test_two_steps_of_a_bare_number_are_no_clock(self):
        lines = told([(1, ["25"]), (1, ["24"]), (3, ["23"])], CLOSE_UP)
        self.assertEqual([line[2] for line in lines[1:]], [[("25", "24")], [("24", "23")]])


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="gamedecon-text-test-")
        self.addCleanup(shutil.rmtree, self.out)
        screens = [(4, ["Level %d" % (number // 2)] if number % 2 else ["PLAY", "x%d" % number])
                   for number in range(60)]
        helpers.write_ocr([screens, [(5, ["SHOP"])]], os.path.join(self.out, "ocr.jsonl"))

    def text(self, **options):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = text_changes(self.out, **options)
        return code, said.getvalue().splitlines()

    def test_the_limit_says_how_much_is_left_and_how_to_go_on(self):
        _, everything = self.text(limit=1000)
        _, some = self.text(limit=10)
        self.assertEqual(some[:10], everything[:10])
        left = [line for line in some if "were not printed" in line]
        self.assertEqual(len(left), 1)
        self.assertIn("--from v1:40.0 --to v2:5.0", left[0])

    def test_find_shows_places_and_until_when(self):
        code, lines = self.text(find="^shop$")
        self.assertEqual(code, 0)
        self.assertIn("SHOP @0.50,0.48 (to 4.75)", lines[0])
        self.assertTrue(lines[0].startswith("v2"))

    def test_the_box_leaves_out_everything_else(self):
        code, lines = self.text(box="0.7,0,1,0.1", end="20")
        self.assertEqual(code, 0)
        self.assertNotIn("PLAY", "\n".join(lines))
        self.assertEqual(self.text(box="0,0.9,1,1")[0], 1)

    def test_a_broken_pattern_is_explained(self):
        with self.assertRaisesRegex(ValueError, "not a valid pattern"):
            self.text(find="(")



class ToldTest(unittest.TestCase):
    """What the command prints, for recordings whose texts say where they stand."""

    def text(self, script, answers=None, **options):
        folder = tempfile.mkdtemp(prefix="gamedecon-text-test-")
        self.addCleanup(shutil.rmtree, folder)
        answer_scans.write_scan(folder, script)
        path = os.path.join(folder, "answers.json")
        if answers is not None:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(answers, handle)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            text_changes(folder, answers_path=path, **options)
        return said.getvalue()

    def test_a_clock_shows_its_last_value(self):
        said = self.text([(1, ["1:%02d" % second]) for second in range(59, 30, -1)])
        self.assertIn("1:59 ... 1:31 (to 28.75)", said)
        said = self.text([(1, ["Skip in %d" % second]) for second in range(9, 2, -1)])
        self.assertIn("Skip in 9 ... Skip in 3", said)

    def test_a_countdown_with_units_makes_no_line(self):
        said = self.text([(3, ["Next gift in: 1h %dm %ds" % (10 + number, 50 - number)])
                          for number in range(20)])
        self.assertEqual(said.count("Next gift"), 2)

    def test_words_that_begin_like_minutes_are_no_countdown(self):
        for words in ("20 Moves", "1200 Monedas", "3 Hits", "LEVEL 3 Moon", "5 Mo"):
            number = words.split()[0] if words[0].isdigit() else "3"
            later = words.replace(number, str(int(number) + 30))
            said = self.text([(20, [words]), (20, [later])])
            self.assertRegex(said, r" 20\.0  \[%s > %s" % (words, later))
        said = self.text([(3, ["08M %dS" % (50 - 3 * number)]) for number in range(9)])
        self.assertIn("08M 50S ... 08M 26S", said)

    def banner(self, turns):
        return [(4, ["LEVEL 7 @50,5", "Half price today @50,95"] if number % 2 else
                 ["LEVEL 7 @50,5", "www.a-shop.example @50,96"]) for number in range(turns)]

    def test_a_banner_that_takes_turns_is_told_once(self):
        said = self.text(self.banner(60))
        self.assertEqual((said.count("Half price"), said.count("www.")), (1, 1))
        self.assertIn("Half price today (30 times, to ~239)", said)
        self.assertIn("58 text(s) that came back to their place", said)
        self.assertEqual(self.text(self.banner(60), everything=True).count("Half price"), 30)
        self.assertEqual(self.text(self.banner(60), find="half").count("Half price"), 30)

    def test_a_result_or_another_number_that_comes_back_is_news(self):
        said = self.text([part for number in range(9) for part in (
            (4, ["Stage complete @50,40", "You earned %d @50,50" % (100 + number)]),
            (4, ["Tap to throw @50,80"]))])
        self.assertEqual((said.count("Stage complete"), said.count("You earned")), (9, 9))
        self.assertIn("Tap to throw (9 times, to 71.75)", said)

    def test_mail_addresses_are_never_printed(self):
        for text in ("Account: ann.example@mail.example", "ann\u00a0@mail.example", "ann@mail",
                     "ann@mail. example"):
            for options in ({}, {"find": "mail"}, {"everything": True}):
                said = self.text([(5, [text]), (5, [text + " 5"]), (5, [text + " 7"])], **options)
                self.assertIn("(an address)", said, text)
                self.assertNotRegex(said, "ann|mail", text)
        self.assertIn("by\u00a0@studio", self.text([(5, ["by\u00a0@studio"])]))

    def doubtful(self):
        folder = tempfile.mkdtemp(prefix="gamedecon-text-test-")
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(answer_scans.write_scan(folder, [(5, ["PLAY", "LEVEL 12 @50,20"])]),
                            "ocr.jsonl")
        with open(path, encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle]
        for line in lines:
            for text in line.get("t", []):
                text[5] = 0.3 if text[0] == "LEVEL 12" else 1.0
        with open(path, "w", encoding="utf-8") as handle:
            handle.writelines(json.dumps(line) + "\n" for line in lines)
        return folder

    def test_what_was_read_with_low_confidence_is_counted_and_can_be_found(self):
        folder = self.doubtful()
        for options, words in (({}, "1 text(s) that were read with low confidence"),
                               ({"find": "level"}, "LEVEL 12 @0.50,0.20 (to 4.75) (doubtful reading)"),
                               ({"box": "0,0.1,1,0.3"}, "(doubtful reading)")):
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                text_changes(folder, **options)
            self.assertIn(words, said.getvalue())

    def test_a_balance_that_was_seen_once_is_shown(self):
        def now(value):
            return "You now have %s coins!" % value
        script = [(2, [now("1,026")]), (5, ["PLAY"]), (0.25, ["w have 4,720 coins!"]),
                  (5, ["SHOP"]), (2, [now("5,324")]), (5, ["PLAY"]), (2, [now("6,540")]),
                  (0.25, ["PLXY 77"]), (5, ["SHOP"])]
        said = self.text(script)
        self.assertIn("4,720 coins! (seen once)", said)
        self.assertNotIn("PLXY", said)
        self.assertIn("1 text(s) that showed on one sample only", said)

    def test_find_shows_what_was_seen_once(self):
        said = self.text([(5, ["PLAY"]), (0.25, ["Stage 9"]), (5, ["SHOP"])], find="stage")
        self.assertIn("Stage 9 @0.50,0.45 (seen once)", said)

    def test_answered_ads_are_left_out(self):
        script = [(5, ["PLAY"]), (5, ["INSTALL NOW"]), (5, ["SHOP"])]
        ads = {"ads": [{"start_s": 5, "end_s": 10}]}
        said = self.text(script, ads)
        self.assertNotIn("INSTALL", said)
        self.assertIn("1 answered ad(s), 5.0 s in all. --all shows them", said)
        self.assertIn("INSTALL", self.text(script, ads, everything=True))
        self.assertIn("INSTALL", self.text(script))
        self.assertIn("cannot be read yet", self.text(script, {"adds": []}))

    def busy(self):
        """A store that scrolls, then a level."""
        store = [(2, ["%s%s offer @50,%d" % (letter * 4, other * 4, place) for place, other in
                      ((20, "k"), (35, "l"), (50, "m"), (65, "n"), (80, "p"))])
                 for letter in "abcdefgh"]
        return [(5, ["PLAY"])] + store + [(200, ["Level 3"])]

    def test_a_stretch_of_quick_changes_is_one_line(self):
        said = self.text(self.busy())
        self.assertEqual(said.count("offer"), 9)
        self.assertRegex(said, r"~\d+-19  ")
        self.assertRegex(said, r"~21  Level 3")
        self.assertIn("lines were condensed", said)
        self.assertGreater(self.text(self.busy(), everything=True).count("offer"), 30)

    def test_coarse_times_cannot_be_taken_for_exact_ones(self):
        said = self.text([(5.75, ["PLAY"]), (200, ["SHOP"])])
        self.assertIn("  ~5  SHOP", said)
        self.assertNotIn("5.75", said)
        self.assertIn("Do not copy it into answers.json", said)
        self.assertIn("  5.75  SHOP", self.text([(5.75, ["PLAY"]), (100, ["SHOP"])]))

    def test_a_single_moment_shows_its_frame(self):
        self.assertIn("SHOP", self.text([(5, ["PLAY"]), (5, ["SHOP"])], start="6.1", end="6.1"))

if __name__ == "__main__":
    unittest.main()
