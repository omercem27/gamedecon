"""check: level numbers and played levels that were missed, against the texts on screen."""
import unittest

from answer_scans import answers_of, balance, change, level, scan_of, stretch
from test_check import AD, HUB, found, ids, play, result

from gamedecon.compare import differences
from gamedecon.findings import LOOK, WRONG


def kinds(scan, parts, group=None):
    return [one.kind for one in found(scan, parts, group)]


def board(moves=None):
    """The play of a game that does not name its level."""
    return ["Goals @44,15", "Moves @68,15"] + (["%d @68,19" % moves] if moves is not None else [])


def falling(first, last, seconds=1.5):
    return [(seconds, board(moves)) for moves in range(first, last - 1, -1)]


def length(script):
    return sum(seconds for seconds, _ in script)


class PrivateText(unittest.TestCase):
    """What check says goes into the workbook: it never quotes the screen."""

    def test_no_finding_quotes_the_screen(self):
        name, script, levels, breaks, at = "Anna Miller", [], [], [], 0
        for number in range(1, 7):
            script += [(20, ["Level %d @50,13" % number, name + " @25,6", "Goals @44,15"]),
                       (6, ["Hurray " + name + " @50,30", "Reward @50,50"])]
            levels.append(level(number, at, at + 20, "fail" if number == 6 else "win",
                                result_s=at + 20))
            breaks.append(stretch(at + 20, at + 26, what="result"))
            at += 26
        hidden = dict(levels=levels[:2] + levels[3:],
                      breaks=[stretch(52, 72, what="menu")] + breaks)
        in_ad = dict(levels=levels[:2] + levels[3:], breaks=breaks, ads=[stretch(52, 72)])
        said = []
        for parts in (hidden, in_ad, dict(levels=levels, breaks=breaks)):
            said += found(scan_of(script), parts)
        self.assertLessEqual({"level-missed", "win-text", "ad-shows-game"},
                             {one.kind for one in said})
        for one in said:
            for word in ("anna", "miller", "hurray"):
                self.assertNotIn(word, (one.text + one.id + one.command).lower())

    def test_a_circled_digit_is_no_counter(self):
        # The reader returns such characters; they are digits to Python, but not to int().
        scan = scan_of([(5, HUB + ["\u2460 @20,60"]), (20, ["Level 1 @50,13"]),
                        (10, HUB + ["\u00b2 @20,60"])])
        found(scan, dict(levels=[level(1, 5, 25)], breaks=[stretch(0, 5, what="menu"),
                                                          stretch(25, 35, what="menu")]))


class OtherGameInside(unittest.TestCase):
    """A level is left for another game and goes on later: one entry, with the other inside."""

    def setUp(self):
        self.scan = scan_of([
            (30, play(8, 1000)), (10, HUB), (30, ["Stage 3 @30,20", "Dots @70,20"]), (10, HUB),
            (30, play(8, 1000)), (5, HUB)])
        self.outer = level(8, 0, 110, game="A")
        self.menus = [stretch(30, 40, what="menu"), stretch(70, 80, what="menu"),
                      stretch(110, 115, what="menu")]

    def test_the_levels_of_the_other_game(self):
        parts = dict(levels=[self.outer, level(3, 40, 70, game="B")], breaks=self.menus)
        self.assertEqual(ids(found(self.scan, parts)), [])

    def test_the_other_game_has_no_levels(self):
        scan = scan_of([(30, play(8, 1000)), (10, HUB), (30, ["Score @30,20", "Dots @70,20"]),
                        (10, HUB), (30, play(8, 1000)), (5, HUB)])
        parts = dict(levels=[self.outer],
                     breaks=self.menus + [stretch(40, 70, what="play", game="B")])
        self.assertEqual(ids(found(scan, parts)), [])

    def test_only_another_game_and_only_completely_inside(self):
        inner = level(3, 40, 70, game="A")
        self.assertEqual(kinds(self.scan, dict(levels=[self.outer, inner], breaks=self.menus),
                               WRONG), ["levels-overlap"])
        for start, end, game in ((40, 113, "B"), (40, 70, "A"), (40, 70, "")):
            pause = stretch(start, end, what="play")
            if game:
                pause["game"] = game
            self.assertIn("play-in-level", kinds(self.scan, dict(
                levels=[self.outer], breaks=self.menus[:1] + [pause]), WRONG))

    def test_a_payment_in_the_inner_level_belongs_there(self):
        parts = dict(levels=[self.outer, level(3, 40, 70, game="B", continues=1)],
                     breaks=self.menus, currencies=[balance("gems", (0, 500), (114, 400))],
                     money=[change(73.75, 500, 400, "continue", "gems", level=1)])
        self.assertEqual(kinds(self.scan, parts, WRONG), [])

    def test_compare_agrees_with_itself(self):
        parts = dict(levels=[self.outer, level(3, 40, 70, game="B")], breaks=self.menus)
        same = differences(self.scan, answers_of(self.scan, **parts),
                           answers_of(self.scan, **parts), "out")
        self.assertEqual([one.id for some in same.values() for one in some], [])


class HiddenLevels(unittest.TestCase):
    """A played level that is answered as a menu."""

    def setUp(self):
        self.script, self.levels, self.breaks = [], [], []
        for number in range(11, 15):
            self.script.append((8, HUB))
            self.breaks.append(stretch(length(self.script) - 8, length(self.script), what="menu"))
            start = length(self.script)
            self.script += falling(20, 6)
            self.levels.append(level(number, start, length(self.script)))
        self.script.append((8, HUB))
        self.breaks.append(stretch(length(self.script) - 8, length(self.script), what="menu"))
        self.scan = scan_of(self.script)

    def hide(self, *numbers):
        hidden = [one for one in self.levels if one["level"] in numbers]
        return dict(levels=[one for one in self.levels if one not in hidden], breaks=self.breaks
                    + [stretch(one["start_s"], one["end_s"], what="menu") for one in hidden])

    def test_right_answers_raise_nothing(self):
        self.assertEqual(ids(found(self.scan, self.hide())), [])

    def test_words_that_stand_everywhere_tell_nothing(self):
        script = [(seconds, texts + ["Recorded by me @50,55", "Coins @80,7"])
                  for seconds, texts in self.script]
        self.assertEqual(ids(found(scan_of(script), self.hide())), [])
        self.assertEqual(ids(found(scan_of(script), self.hide(14))), ["level-missed-v1-99.5-122"])

    def test_the_last_level_is_missed_by_the_texts_of_the_play(self):
        self.assertEqual(ids(found(self.scan, self.hide(14))), ["level-missed-v1-99.5-122"])

    def test_the_first_level_of_a_second_recording(self):
        scan = scan_of(self.script, self.script[:16])
        parts = self.hide()
        parts["breaks"] += [stretch(0, 30.5, video="v2", what="menu")]
        self.assertEqual(ids(found(scan, parts)), ["level-missed-v2-8-30.5"])

    def test_no_level_at_all_is_noticed_by_the_falling_moves(self):
        asked = found(self.scan, self.hide(11, 12, 13, 14))
        self.assertEqual([one.kind for one in asked], ["level-missed"] * 4)
        self.assertIn("falls from 20 to 6", asked[0].text)

    def test_a_clock_is_no_counter_of_moves(self):
        scan = scan_of([(1, HUB + ["%d @68,19" % left]) for left in range(30, 5, -1)])
        self.assertEqual(ids(found(scan, dict(breaks=[stretch(0, 25, what="menu")]))), [])

    def test_a_game_without_levels_may_count_down(self):
        scan = scan_of([(4, HUB)] + falling(20, 6))
        parts = dict(breaks=[stretch(0, 4, what="menu"), stretch(4, 26.5, what="play")])
        self.assertEqual(ids(found(scan, parts)), [])

    def test_the_play_stays_a_while_behind_the_result_and_an_ad(self):
        script = self.script[:16] + [(1, board()), (20, AD), (10, board())] + self.script[16:]
        for one in self.levels[1:] + self.breaks[1:]:
            one["start_s"] += 31
            one["end_s"] += 31
        self.breaks.append(stretch(51.5, 61.5, what="result"))
        parts = dict(self.hide(), ads=[stretch(31.5, 51.5)])
        self.assertEqual(ids(found(scan_of(script), parts)), [])


class ShiftedNumbers(unittest.TestCase):
    """All numbers of a game are wrong by one."""

    def session(self, during=(), after=(), before=()):
        """Four levels, 5 to 8, with the texts of each: "%d" is its number."""
        def texts(some, number):
            return [text % number if "%d" in text else text for text in some]

        script, levels, breaks = [], [], []
        for number in range(5, 9):
            for seconds, shown in ((5, ["Shelf @50,60"] + texts(before, number)),
                                   (20, ["Board @50,40"] + texts(during, number)),
                                   (3, ["Bravo @50,40"] + texts(after, number))):
                start = length(script)
                script.append((seconds, shown))
                if seconds == 20:
                    levels.append(level(number, start, start + 20))
                else:
                    breaks.append(stretch(start, start + seconds, what="menu"))
        return script, dict(levels=levels, breaks=breaks)

    def asked(self, by, **texts):
        script, parts = self.session(**texts)
        for one in parts["levels"]:
            one["level"] += by
        return ids(found(scan_of(script), parts, LOOK))

    def test_a_counter_that_runs_along_does_not_hide_the_label(self):
        stars = "Level %d @50,13"
        script, parts = self.session(during=[stars])
        for seconds, shown in script:
            for text in list(shown):
                if text.startswith("Level"):
                    shown.append("%d @90,10" % (int(text.split()[1]) - 1))
        self.assertEqual(ids(found(scan_of(script), parts)), [])
        for one in parts["levels"]:
            one["level"] -= 1
        self.assertEqual(ids(found(scan_of(script), parts)), ["level-numbers-shifted-1-4-v1-5"])

    def test_the_win_screens_name_the_level_just_won(self):
        win = dict(after=["Level %d @50,20"])
        self.assertEqual(self.asked(0, **win), [])
        self.assertEqual(self.asked(1, **win), ["level-numbers-shifted--1-6-v1-5"])

    def test_the_button_names_the_next_level(self):
        button = dict(before=["Level %d @50,82"])
        self.assertEqual(self.asked(0, **button), [])
        self.assertEqual(self.asked(1, **button), ["level-label-6-5-v1-4.75-5"])
        self.assertIn("level-numbers-shifted-1-4-v1-5", self.asked(-1, **button))

    def test_the_button_of_the_game_before_names_its_own_level(self):
        script = [(20, ["Level 7 @50,13", "Shelf @20,20"]), (8, ["Level 8 @50,82", "Yard @50,60"]),
                  (20, ["Board @50,40"]), (5, HUB)]
        parts = dict(levels=[level(7, 0, 20, game="A"), level(1, 28, 48, game="B")],
                     breaks=[stretch(20, 28, what="menu"), stretch(48, 53, what="menu")])
        self.assertEqual(ids(found(scan_of(script), parts)), [])
        script[1] = (8, ["Level 3 @50,82", "Yard @50,60"])
        self.assertEqual(ids(found(scan_of(script), parts)), ["level-label-1-3-v1-27.75-28"])

    def test_the_second_recording_goes_on_with_a_wrong_number(self):
        button = dict(before=["Level %d @50,82"])
        script, parts = self.session(**button)
        for one in parts["levels"][2:]:
            one.update(video="v2", start_s=one["start_s"] - 56, end_s=one["end_s"] - 56)
        parts["breaks"] = [dict(one, video="v2", start_s=one["start_s"] - 56, end_s=one["end_s"]
                                - 56) if one["start_s"] >= 56 else one for one in parts["breaks"]]
        scan = scan_of(script[:6], script[6:])
        self.assertEqual(ids(found(scan, parts)), [])
        for one in parts["levels"][2:]:
            one["level"] += 1
        self.assertEqual(ids(found(scan, parts)), ["level-missed-7-v2-0-4.75"])


class HeroLevels(unittest.TestCase):
    """A game without levels, answered as play."""

    def asked(self, text):
        script = [(30, [text % number, "Forest @50,30"]) for number in range(1, 5)]
        return ids(found(scan_of(script), dict(
            breaks=[stretch(0, 120, what="play", game="Heroes")])))

    def test_a_hero_has_levels_too(self):
        self.assertEqual(self.asked("Lv.%d @15,7"), [])

    def test_the_game_names_its_levels(self):
        self.assertEqual(self.asked("Level %d @50,7"), ["play-with-levels-heroes-v1-0-119.75"])


class LastLevelLost(unittest.TestCase):
    """The last level of a game has no next one that contradicts a wrong result."""

    def session(self, after_win):
        script, levels, breaks = [(5, HUB)], [], [stretch(0, 5, what="menu")]
        for number in range(7, 11):
            start = length(script)
            script += [(20, play(number, 1000))] + [(seconds, [text % (number + 1) if "%d" in text
                                                               else text for text in texts])
                                                    for seconds, texts in after_win]
            levels.append(level(number, start, start + 20))
            breaks.append(stretch(start + 20, length(script), what="result"))
        return scan_of(script), dict(levels=levels, breaks=breaks)

    def test_the_next_number_shows_after_it(self):
        scan, parts = self.session([(4, ["Hooray @50,30"]), (17, HUB + ["Level %d @50,82"])])
        self.assertEqual(ids(found(scan, parts)), [])
        parts["levels"][-1]["result"] = "fail"
        self.assertIn("win-text-10-fail", " ".join(ids(found(scan, parts))))

    def test_the_next_number_among_other_levels(self):
        after = [(4, ["Hooray @50,30"]), (17, HUB + ["Level %d @50,82", "Level 2 @20,90"])]
        scan, parts = self.session(after)
        self.assertEqual(ids(found(scan, parts)), [])
        parts["levels"][-1]["result"] = "fail"
        self.assertIn("win-text-10-fail", " ".join(ids(found(scan, parts))))

    def test_the_last_level_of_a_first_recording(self):
        after = [(4, HUB + ["Level %d @50,82"])]
        scan, parts = self.session(after)
        with_next = scan_of([(5, HUB)] + [part for number in range(7, 11) for part in (
            (20, play(number, 1000)), (4, HUB + ["Level %d @50,82" % (number + 1)]))],
            [(20, play(11, 1000))])
        parts["levels"].append(level(11, 0, 20, video="v2"))
        self.assertEqual(ids(found(with_next, parts)), [])
        parts["levels"][3]["result"] = "quit"
        self.assertEqual(ids(found(with_next, parts)), ["win-text-10-quit-v1-97-100.75"])

    def test_a_reward_that_comes_after_a_logo(self):
        after = [(5, []), (5, ["Reward @50,40", "Tap to skip @50,80"]), (12, HUB)]
        scan, parts = self.session(after)
        self.assertEqual(ids(found(scan, parts)), [])
        parts["levels"][-1]["result"] = "fail"
        self.assertEqual(ids(found(scan, parts)), ["win-text-10-fail-v1-151-160.75"])
        parts["levels"][-1]["result"] = "win"
        # ... and a level that is said to end only there.
        parts["levels"][1]["end_s"] += 10
        parts["breaks"][2]["start_s"] += 10
        self.assertIn("level-end-v1-72-77", ids(found(scan, parts)))

    def test_a_loss_shows_the_way_home_as_well(self):
        after = [(3, ["Hooray @50,30"]), (20, HUB)]
        script = [(5, HUB)]
        levels, breaks = [], [stretch(0, 5, what="menu")]
        for number, end in ((7, "win"), (8, "win"), (9, "win"), (10, "fail")):
            start = length(script)
            script += [(20, play(number, 1000)), (3, after[0][1] if end == "win" else
                                                  ["Try again @50,30"]), after[1]]
            levels.append(level(number, start, start + 20, end))
            breaks.append(stretch(start + 20, length(script), what="result"))
        self.assertEqual(ids(found(scan_of(script), dict(levels=levels, breaks=breaks))), [])


class StoresAndAds(unittest.TestCase):
    """An ad's store page answered as another app, a shop or a loading screen."""

    def asked(self, answered, ads=()):
        script = [(10, HUB), (30, play(1, 1000)), (20, AD), (10, HUB), (30, play(2, 1000)),
                  (20, ["Another sale @50,40", "Download @50,80"]), (10, HUB), (30, play(3, 1000)),
                  (20, AD), (10, HUB)]
        parts = dict(levels=[level(1, 10, 40), level(2, 70, 100), level(3, 130, 160)],
                     ads=[], breaks=[stretch(start, start + 10, what="menu")
                                     for start in (0, 60, 120, 180)])
        for start in (40, 100, 160):
            if start in ads:
                parts["ads"].append(stretch(start, start + 20))
            else:
                parts["breaks"].append(stretch(start, start + 20, what=answered))
        return found(scan_of(script), parts)

    def test_all_of_them_are_one_question_with_one_command(self):
        for what in ("other_app", "shop", "loading"):
            asked = self.asked(what)
            self.assertEqual([one.kind for one in asked], ["ad-as-other-app"])
            self.assertIn("3 breaks", asked[0].text)
            self.assertIn("--ranges 38.5-61.5/1,98.5-121.5/1,158.5-181.5/1", asked[0].command)

    def test_a_single_one_among_answered_ads(self):
        self.assertEqual([one.kind for one in self.asked("other_app", ads=(40, 160))],
                         ["ad-as-other-app"])
        self.assertEqual(self.asked("other_app", ads=(40, 100, 160)), [])


if __name__ == "__main__":
    unittest.main()
