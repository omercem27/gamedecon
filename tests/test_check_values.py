"""check: balances, moves and commands, where the text is quiet, late or somewhere else."""
import unittest

from answer_scans import answers_of, balance, change, level, scan_of, stretch
from test_check import HUB, found, ids, play

from gamedecon.check import check_boards
from gamedecon.findings import Book, finding_lines


def shown(*coins, where="88,7", beside=(), seconds=20):
    """A script: every balance stands for some seconds."""
    return [(seconds, list(beside) + ["%s @%s" % (one, where)]) for one in coins]


def chain(values, seconds=20, **more):
    """Money entries through these balances, one after every stretch."""
    return [change(seconds * n, before, after, "gain" if after > before else "purchase", **more)
            for n, (before, after) in enumerate(zip(values, values[1:]), 1)]


def session(values, end, **more):
    """Answers with nothing but one balance."""
    return dict(dict(breaks=[stretch(0, end, what="menu")],
                     currencies=[balance("coins", (0, values[0]), (end - 1, values[-1]))],
                     money=chain(values)), **more)


class TopOfThePicture(unittest.TestCase):
    """A recording without the phone's status bar has its counter up there."""

    def test_a_counter_at_the_very_top(self):
        values = [1250, 1300, 1350, 1450]
        scan = scan_of(shown(*["Coins %d" % one for one in values], where="80,2", beside=HUB))
        self.assertEqual(ids(found(scan, session(values, 80))), [])
        wrong = [1250, 1300, 1390, 1450]
        self.assertEqual(ids(found(scan, session(wrong, 80))),
                         ["value-differs-coins-1390-1350-v1-40"])

    def test_the_clock_and_the_battery_are_no_balance(self):
        scan = scan_of([(40, HUB + ["12:50 @10,1", "87 @90,1"])])
        for value in (1250, 87):
            asked = found(scan, session([value, value], 40, money=[]))
            self.assertEqual([one.kind for one in asked], ["value-not-read"])


class WrongBalances(unittest.TestCase):
    def test_a_screen_of_numbers_only(self):
        """No text always stands beside the counter, but it is read before and after."""
        right = [1000, 1200, 800, 1400, 1500]
        script = [(20, ["%d @88,7" % coins, "%d:00 @50,13" % (number + 3)])
                  for number, coins in enumerate(right)]
        self.assertEqual(ids(found(scan_of(script), session(right, 100))), [])
        asked = ids(found(scan_of(script), session([1000, 1200, 700, 1400, 1500], 100)))
        self.assertEqual(asked, ["value-differs-coins-700-800-v1-40"])

    def test_a_message_tells_another_balance(self):
        """The sums run through a wrong value from one balance that is read to the next."""
        values = [10000, 12500, 20000, 21000, 30000]
        script = [part for coins in values
                  for part in ((4, ["New balance: %d @40,9" % coins]), (16, HUB))]
        script[-1] = (16, HUB + ["30000 @88,7"])
        self.assertEqual(ids(found(scan_of(script), session(values, 100))), [])
        wrong = [10000, 12500, 20000, 22000, 30000]
        self.assertEqual(ids(found(scan_of(script), session(wrong, 100))),
                         ["value-differs-coins-22000-21000-v1-60"])
        joined = session(values, 100)
        del joined["money"][2]
        joined["money"][2]["before"] = 20000
        self.assertEqual(ids(found(scan_of(script), joined)),
                         ["balance-not-answered-coins-21000-v1-60-64"])

    def test_a_message_over_an_ad_that_comes_late(self):
        ad = "Big sale tonight @50,60"
        script = shown(1000, 1500, 2000, beside=HUB, seconds=20) + [
            (4, [ad, "New balance: 3000 @40,9"]), (4, [ad, "New balance: 2500 @40,9"]), (12, [ad])]
        for index, coins in enumerate((1000, 1500, 2000)):
            script[index] = (20, HUB + ["New balance: %d @40,9" % coins])
        parts = session([1000, 1500, 2000, 3000], 60, ads=[stretch(60, 80)])
        parts["currencies"] = [balance("coins", (0, 1000), (63, 3000))]
        self.assertEqual(ids(found(scan_of(script), parts)), [])
        parts["money"].pop()
        parts["currencies"] = [balance("coins", (0, 1000), (59, 2000))]
        self.assertEqual(ids(found(scan_of(script), parts)),
                         ["balance-not-answered-coins-3000-v1-60-64",
                          "balance-not-answered-coins-2500-v1-64-68"])

    def test_the_last_change_is_missing_and_the_text_beside_it_flickers(self):
        script = shown(1000, 1100, beside=HUB) + [
            (2, ["1200 @88,7"] + (HUB if number % 2 else [])) for number in range(10)]
        parts = session([1000, 1100, 1200], 60)
        self.assertEqual(ids(found(scan_of(script), parts)), [])
        parts["money"].pop()
        parts["currencies"] = [balance("coins", (0, 1000), (39, 1100))]
        self.assertEqual(ids(found(scan_of(script), parts)),
                         ["balance-not-answered-coins-1200-v1-40-60"])

    def test_cents(self):
        script = shown("$0.35", "$0.60", "$0.95", "$1.20", beside=HUB)
        values = [0.35, 0.6, 0.95, 1.2]
        self.assertEqual(ids(found(scan_of(script), session(values, 80))), [])
        self.assertEqual(ids(found(scan_of(script), session([0.35, 0.6, 0.85, 1.2], 80))),
                         ["value-differs-coins-0.85-0.95-v1-40"])


class OtherScreens(unittest.TestCase):
    """The same balance stands elsewhere on another screen, and something else at its place."""

    def setUp(self):
        self.script = shown(41, 40, 39, 38, where="70,8", beside=HUB)
        self.parts = session([41, 40, 39, 38], 100)

    def asked(self, *texts):
        self.parts["breaks"] = [stretch(0, 80 + 20 * bool(texts), what="menu")]
        return ids(found(scan_of(self.script + ([(20, HUB + list(texts))] if texts else [])),
                         dict(self.parts, currencies=[balance("coins", (0, 41), (79, 38))])))

    def test_another_value_with_another_word(self):
        self.assertEqual(self.asked("ATK 62 @70,8"), [])

    def test_another_value_while_the_balance_stands_elsewhere(self):
        self.assertEqual(self.asked("62 @70,8", "38 @20,30"), [])
        self.assertEqual(self.asked("62 @70,8", "38/50 @20,95"), [])
        self.assertEqual(self.asked("62 @70,8"), ["balance-not-answered-coins-62-v1-80-100"])

    def test_a_new_balance_that_shows_elsewhere_first(self):
        script = shown(75, 95, beside=HUB) + [(9, ["55 @14,13", "Wheel @50,14"])] \
            + shown(55, 70, beside=HUB)
        parts = session([75, 95, 55, 70], 89)
        parts["money"][2]["at_s"] = 69
        self.assertEqual(ids(found(scan_of(script), parts)), [])
        script[2] = (9, ["Wheel @50,14"])
        self.assertEqual(ids(found(scan_of(script), parts)), ["change-early-coins-95-55-v1-40-49"])

    def test_a_message_that_tells_the_amount_first(self):
        script = shown(1000, 1100, beside=HUB) + [(5, ["+500 @24,11"]), (8, ["Dots @50,50"])] \
            + shown(1600, beside=HUB)
        parts = session([1000, 1100, 1600], 73)
        self.assertEqual(ids(found(scan_of(script), parts)), [])
        # The counter stands there and shows the old balance: the change came later.
        script[2] = (5, ["+500 @24,11", "1100 @88,7"])
        self.assertEqual(ids(found(scan_of(script), parts)),
                         ["change-early-coins-1100-1600-v1-40-53"])


class MovesAtTheEnd(unittest.TestCase):
    """Moves fall from 30 to 10; after the last one the pieces go on falling."""

    def setUp(self):
        self.script, self.levels = [], []
        for number in range(1, 5):
            start = sum(seconds for seconds, _ in self.script)
            self.script += [(1.5, ["Level %d @50,13" % number, "%d @80,13" % moves])
                            for moves in range(30, 9, -1)] + [
                                (5, ["Level %d @50,13" % number]), (4.5, HUB)]
            self.levels.append(level(number, start, start + 30, moves_start=30, moves_left=10))

    def asked(self, **more):
        breaks = [stretch(one["end_s"], after["start_s"], what="result")
                  for one, after in zip(self.levels, self.levels[1:] + [{"start_s": 164}])]
        return ids(found(scan_of(self.script), dict(more, levels=self.levels, breaks=breaks)))

    def test_the_level_ends_when_the_counter_falls(self):
        self.assertEqual(self.asked(), [])

    def test_a_value_that_stands_for_less_than_a_second_after_the_end(self):
        for index in (20, 43, 66, 89):
            self.script[index] = (0.75, self.script[index][1])
            self.script[index + 1] = (5.75, self.script[index + 1][1])
        self.assertEqual(self.asked(), [])

    def test_an_end_seconds_after_the_last_move(self):
        self.levels[1]["end_s"] += 5
        self.assertEqual(self.asked(), ["end-after-last-move-10-v1-71-76"])

    def test_a_booster_needs_no_move(self):
        self.levels[1]["end_s"] += 5
        self.assertEqual(self.asked(boosters=[{"name": "Hammer"}], booster_uses=[
            {"name": "Hammer", "at_s": 75, "level": 1}]), [])


class Questions(unittest.TestCase):
    """What a question says and shows, and when it comes back."""

    def test_a_place_in_another_recording_is_named_and_shown(self):
        scan = scan_of(shown(2025, 2020, beside=HUB), shown(2020, 2025, 2030, beside=HUB))
        parts = dict(breaks=[stretch(0, 40, what="menu"), stretch(0, 60, video="v2", what="menu")],
                     currencies=[{"name": "coins", "first": {"at_s": 0, "value": 2025},
                                  "last": {"video": "v2", "at_s": 59, "value": 2030}}],
                     money=[change(20, 2025, 2020, "purchase"),
                            change(40, 2025, 2030, video="v2")])
        broken = found(scan, parts)[0]
        self.assertEqual(broken.kind, "money-chain")
        self.assertIn("at 40 s of v2", broken.text)
        self.assertTrue(broken.command.endswith("--video v1 --at 20,v2:40"))
        del parts["money"][:]
        self.assertTrue(found(scan, parts)[0].command.endswith("--video v1 --at 0,v2:59"))

    def test_a_joint_question_does_not_come_back_when_a_time_is_corrected(self):
        scan = scan_of([(100, HUB)])

        def asked(shift, left):
            levels = [level(number, 20 * number, 20 * number + 10 + shift, moves_left=left)
                      for number in range(1, 4)]
            return [one for one in ids(found(scan, dict(levels=levels)))
                    if one.startswith("value-not-read")]

        self.assertEqual(asked(0, 5), asked(0.25, 5))
        self.assertNotEqual(asked(0, 5), asked(0, 6))

    def test_boards_that_were_never_drawn_are_one_line(self):
        scan = scan_of([(100, HUB)])
        levels = [level(number, 20 * number, 20 * number + 10, board={
            "at_s": 20 * number + 1, "cols": 4, "rows": 5, "box": [0.1, 0.3, 0.9, 0.8]})
                  for number in range(1, 4)]
        book = Book("out", scan)
        check_boards(answers_of(scan, levels=levels), {}, book)
        self.assertEqual(len(book.finish()), 1)
        lines = finding_lines(book.finish(), "out")
        self.assertIn("3 counted grids were never drawn over their pictures: at v1 21 s", lines[1])
        self.assertTrue(lines[-1].strip().startswith("gamedecon boards"))

    def test_a_reward_shown_just_before_the_recording_ends(self):
        script = [(10, HUB + ["1000 @88,7"]), (30, play(1, 1000)), (4, ["1000 @88,7"]),
                  (20, ["Big sale @50,40", "Install @50,80"])]
        parts = dict(levels=[level(1, 10, 40, reward={"coins": 50}, result_s=43)],
                     ads=[stretch(44, 64)], breaks=[stretch(0, 10, what="menu"),
                                                    stretch(40, 44, what="result")],
                     currencies=[balance("coins", (0, 1000), (43.5, 1000))])
        self.assertEqual(ids(found(scan_of(script), parts)), [])


if __name__ == "__main__":
    unittest.main()
