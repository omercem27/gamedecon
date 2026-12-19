"""Counters, their cleaning, economy events and per-attempt facts (brief item 2)."""
import unittest

from helpers import RULES_CONFIG, make_rules, timeline_of

from gamedecon.counters import counter_changes, read_counters
from gamedecon.economy import build_events, currency_totals
from gamedecon.model import Text
from gamedecon.features import add_price_uses, build_rows, fill_attempts


def coins(value):
    return "Coins %s" % value


def analyse(*videos, **options):
    scan, rules, timeline = timeline_of(*videos, **options)
    readings = read_counters(scan.frames, rules)
    facts = fill_attempts(timeline, scan.frames, readings, rules)
    events = build_events(readings, scan.frames, timeline, scan.videos, facts.booster_uses, rules)
    add_price_uses(timeline.attempts, events, rules.settle_ms)
    return scan, rules, timeline, readings, facts, events


def labels(events):
    return [(event.delta, event.label, event.level, event.attempt_index) for event in events]


class CounterTest(unittest.TestCase):
    def test_a_single_frame_spike_is_removed(self):
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(1250)]), (0.25, ["PLAY", coins(7250)]),
                                      (2, ["PLAY", coins(1250)])])
        readings = read_counters(scan.frames, rules)
        self.assertEqual(counter_changes(readings, scan.frames, rules)["coins"], [])
        self.assertEqual(readings["coins"][8].status, "spike_removed")
        self.assertEqual(readings["coins"][8].value, 1250)

    def test_a_count_up_is_one_change_with_the_final_value(self):
        steps = [(2, ["LEVEL COMPLETE!", coins(1250)])]
        steps += [(0.25, ["LEVEL COMPLETE!", coins(value)]) for value in (1260, 1280, 1300)]
        steps += [(2, ["LEVEL COMPLETE!", coins(1300)])]
        scan, rules, _ = timeline_of(steps)
        readings = read_counters(scan.frames, rules)
        changes = counter_changes(readings, scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(1250, 1300)])
        self.assertEqual(changes[0].first.frame.ms, 2000)
        self.assertEqual(changes[0].settled.frame.ms, 2500)
        self.assertEqual([r.status for r in readings["coins"][8:10]], ["animating", "animating"])

    def test_quick_purchases_in_a_row_stay_separate(self):
        # Five taps on the same upgrade, each taking coins at once.
        steps = [(2, ["PLAY", coins(500)])]
        steps += [(0.25, ["PLAY", coins(value)]) for value in (470, 436, 400, 368)]
        steps += [(2, ["PLAY", coins(332)])]
        scan, rules, _ = timeline_of(steps)
        changes = counter_changes(read_counters(scan.frames, rules), scan.frames, rules)["coins"]
        self.assertEqual([c.after - c.before for c in changes], [-30, -34, -36, -32, -36])

    def test_a_count_down_is_merged_when_the_rules_say_so(self):
        counters = [dict(counter) for counter in RULES_CONFIG["counters"]]
        counters[0]["animation"] = "both"
        steps = [(2, ["PLAY", coins(500)])]
        steps += [(0.25, ["PLAY", coins(value)]) for value in (450, 400, 350)]
        steps += [(2, ["PLAY", coins(300)])]
        scan, rules, _ = timeline_of(steps, rules=make_rules(counters=counters))
        changes = counter_changes(read_counters(scan.frames, rules), scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(500, 300)])

    def test_a_timer_ticking_down_is_never_merged(self):
        steps = [(1, ["Level 1", "0:%02d" % seconds]) for seconds in (10, 9, 8, 7)]
        scan, rules, _ = timeline_of(steps)
        readings = read_counters(scan.frames, rules)
        changes = counter_changes(readings, scan.frames, rules)["timer"]
        self.assertEqual([(c.before, c.after) for c in changes], [(10, 9), (9, 8), (8, 7)])

    def test_a_zero_read_as_the_letter_o_is_zero(self):
        # Vision reads a "0" standing on its own as the letter "O".
        scan, rules, _ = timeline_of([(1, ["Level 1"]), (1, ["Level 1", "x2"])])
        for frame in scan.frames:
            frame.texts.append(Text(s="O", x=0.1, y=0.03, w=0.05, h=0.03, conf=1.0))
        readings = read_counters(scan.frames, rules)
        self.assertEqual({(r.value, r.status) for r in readings["coins"]}, {(0, "repaired")})

    def test_a_letter_o_next_to_other_text_is_not_zero(self):
        scan, rules, _ = timeline_of([(1, ["Level 1"])])
        for frame in scan.frames:
            for word, x in (("O", 0.05), ("Gold", 0.2)):
                frame.texts.append(Text(s=word, x=x, y=0.03, w=0.05, h=0.03, conf=1.0))
        readings = read_counters(scan.frames, rules)
        self.assertEqual({r.value for r in readings["coins"]}, {None})

    def test_unreadable_values_keep_their_text(self):
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(10)]), (1, ["PLAY", "Coins ---"])])
        readings = read_counters(scan.frames, rules)
        self.assertEqual(readings["coins"][-1].status, "unparsed")
        self.assertEqual(readings["coins"][-1].raw_text, "Coins ---")

    def test_a_counter_on_a_screen_that_does_not_show_it_is_hidden(self):
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(10)]), (2, ["ADVERTISEMENT"])])
        readings = read_counters(scan.frames, rules)
        self.assertEqual(readings["coins"][-1].status, "hidden")


class EconomyTest(unittest.TestCase):
    def test_labels_come_from_the_screen_roles(self):
        _, _, timeline, _, _, events = analyse([
            (2, ["PLAY", coins(1000)]),
            (3, ["Level 1", coins(1000)]), (2, ["LEVEL COMPLETE!", coins(1000)]),
            (2, ["LEVEL COMPLETE!", coins(1050)]), (2, ["PLAY", coins(1050)]),
            (2, ["SHOP", coins(1050)]), (2, ["SHOP", coins(550)]), (2, ["PLAY", coins(550)]),
            (3, ["Level 2", coins(550)]), (2, ["CONTINUE?", coins(550)]),
            (2, ["CONTINUE?", coins(350)]), (3, ["Level 2", coins(350)]),
            (3, ["Level 2", coins(250)]), (2, ["LEVEL FAILED", coins(250)])])
        self.assertEqual(labels(events), [
            (50, "level_reward", 1, 1), (-500, "purchase", None, None),
            (-200, "continue", 2, 2), (-100, "booster:Bomb", 2, 2)])
        self.assertEqual([use.name for use in timeline.attempts[1].boosters_used], ["Bomb"])

    def test_a_change_while_hidden_is_less_certain(self):
        _, _, _, _, _, events = analyse([
            (2, ["PLAY", coins(100)]), (5, ["ADVERTISEMENT"]), (2, ["PLAY", coins(130)])])
        self.assertEqual(labels(events), [(30, "ad_reward", None, None)])
        self.assertEqual(events[0].confidence, "medium")
        self.assertEqual(events[0].hidden_ms, 5000)

    def test_a_fall_on_a_reset_screen_is_a_reset_not_a_spend(self):
        # A prestige reset takes coins from 375 to 150 without buying anything.
        screens = RULES_CONFIG["screens"] + [
            {"name": "prestige", "text": ["^PRESTIGE$"], "box": [0.0, 0.3, 1.0, 0.7]}]
        rules = make_rules(screens=screens, menu_screens=["home", "prestige"],
                           reset_screens=["prestige"])
        _, _, timeline, readings, _, events = analyse([
            (2, ["PLAY", coins(375)]), (2, ["PRESTIGE", coins(375)]),
            (2, ["PRESTIGE", coins(150)]), (2, ["SHOP", coins(150)]), (2, ["SHOP", coins(100)])],
            rules=rules)
        self.assertEqual([(e.delta, e.label) for e in events], [(-225, "reset"), (-50, "purchase")])
        totals = currency_totals(events, readings, timeline, rules)
        self.assertEqual(totals[0].spent, 50)

    def test_totals(self):
        _, rules, timeline, readings, _, events = analyse([
            (1, ["PLAY", coins(1000)]), (4, ["Level 1", coins(1000)]),
            (2, ["LEVEL FAILED", coins(1000)]), (2, ["CONTINUE?", coins(1000)]),
            (1, ["CONTINUE?", coins(900)]), (2, ["PLAY", coins(900)])])
        totals = currency_totals(events, readings, timeline, rules)[0]
        self.assertEqual((totals.earned, totals.spent), (0, 100))
        self.assertEqual(totals.typical_continue_price, 100)
        self.assertEqual((totals.start_balance, totals.end_balance), (1000, 900))


class FeatureTest(unittest.TestCase):
    def test_difficulty_timer_and_boosters_of_an_attempt(self):
        _, rules, timeline, _, facts, _ = analyse([
            (2, ["PLAY"]),
            (1, ["Level 3", "VERY HARD", "1:30", "x3"]), (1, ["Level 3", "VERY HARD", "1:29", "x3"]),
            (1, ["Level 3", "VERY HARD", "1:28", "x2", "HAMMER!"]),
            (1, ["Level 3", "VERY HARD", "1:27", "x2"]), (1, ["LEVEL COMPLETE!"])])
        attempt = timeline.attempts[0]
        self.assertEqual(attempt.difficulty, "Very Hard")
        self.assertEqual((attempt.timer_start, attempt.timer_end), (90, 87))
        self.assertEqual([(use.name, use.evidence) for use in attempt.boosters_used],
                         [("Hammer", "count_drop+overlay")])
        levels, blockers, boosters, columns = build_rows(timeline, facts, rules)
        self.assertEqual(levels[0].boosters, {"Hammer": True, "Bomb": False})
        self.assertEqual(levels[0].blockers, {})
        self.assertEqual(levels[0].difficulty, "Very Hard")

    def test_an_unreadable_booster_count_is_unknown_not_false(self):
        _, rules, timeline, _, facts, _ = analyse([(3, ["Level 1", "1:30"]),
                                                   (1, ["LEVEL COMPLETE!"])])
        levels, _, _, _ = build_rows(timeline, facts, rules)
        self.assertEqual(levels[0].boosters, {"Hammer": None, "Bomb": False})
        self.assertIn("Booster use not checked (Hammer)", levels[0].notes)

    def test_a_level_row_uses_the_winning_attempt(self):
        _, rules, timeline, _, facts, _ = analyse([
            (2, ["Level 1", "x3"]), (1, ["LEVEL FAILED"]), (4, ["Level 1", "x3"]),
            (1, ["LEVEL COMPLETE!"])])
        levels, _, _, _ = build_rows(timeline, facts, rules)
        self.assertEqual(len(levels), 1)
        self.assertEqual(levels[0].attempts, 2)
        self.assertEqual(levels[0].final_attempt.try_number, 2)
        self.assertTrue(levels[0].notes.startswith("Attempts: fail at v1 0:00.0, win at v1 0:03.0."))


if __name__ == "__main__":
    unittest.main()
