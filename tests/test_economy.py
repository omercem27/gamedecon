"""Counters, their cleaning, economy events and per-attempt facts (brief item 2)."""
import unittest

from helpers import RULES_CONFIG, make_rules, timeline_of

from gamedecon.counters import counter_changes, read_counters, read_one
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

    def test_a_counter_can_sit_elsewhere_on_one_screen(self):
        # GD-09: the coins are top left in play but in the middle of the shop.
        counters = [dict(counter) for counter in RULES_CONFIG["counters"]]
        counters[0]["boxes"] = {"shop": [0.0, 0.4, 1.0, 0.55]}
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(500)]), (2, ["SHOP"])],
                                     rules=make_rules(counters=counters))
        for frame in scan.frames[8:]:
            frame.texts.append(Text(s="420", x=0.45, y=0.5, w=0.1, h=0.03, conf=1.0))
            frame.texts.append(Text(s="Coins 9999", x=0.05, y=0.03, w=0.3, h=0.03, conf=1.0))
        rule = rules.counters[0]
        values = [read_one(frame, rule, rules.min_conf).value for frame in scan.frames[::8]]
        self.assertEqual(values, [500, 420])

    def test_two_rises_with_a_long_hidden_gap_are_two_changes(self):
        # A reward of +46, the counter hidden for 12 s, then another +4.
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(0)]), (0.25, ["PLAY", coins(46)]),
                                      (12, ["ADVERTISEMENT"]), (2, ["PLAY", coins(50)])])
        readings = read_counters(scan.frames, rules)
        changes = counter_changes(readings, scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(0, 46), (46, 50)])

    def test_text_that_does_not_match_the_counter_pattern_is_not_the_counter(self):
        # A sign in the game world passes through the counter's box.
        counters = [dict(counter) for counter in RULES_CONFIG["counters"]]
        counters[0]["pattern"] = "^Coins ({number})$"
        scan, rules, _ = timeline_of([(1, ["PLAY", coins(10)]), (1, ["PLAY", "Coins 12.5"]),
                                      (1, ["PLAY"])], rules=make_rules(counters=counters))
        for frame in scan.frames[8:]:
            frame.texts.append(Text(s="Craft:", x=0.05, y=0.03, w=0.1, h=0.03, conf=1.0))
        rule = rules.counters[0]
        statuses = [read_one(frame, rule, rules.min_conf).status for frame in scan.frames[::4]]
        self.assertEqual(statuses, ["ok", "unparsed", "missing"])

    def test_an_old_balance_shown_when_a_page_opens_is_not_a_spend(self):
        # B06: 52457 was the balance a while ago; the page shows it for a second on opening.
        steps = [(2, ["PLAY", coins(52457)]), (3, ["PLAY", coins(70430)]), (13, ["Level 1"]),
                 (1, ["PLAY", coins(52457)]), (3, ["PLAY", coins(86430)])]
        scan, rules, _ = timeline_of(steps)
        changes = counter_changes(read_counters(scan.frames, rules), scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(52457, 70430), (70430, 86430)])

    def test_a_real_spend_seen_when_a_page_opens_stays(self):
        # The same shape, but the value on opening was never seen before: a real spend.
        steps = [(2, ["PLAY", coins(500)]), (13, ["Level 1"]), (1, ["SHOP", coins(400)]),
                 (3, ["SHOP", coins(300)])]
        scan, rules, _ = timeline_of(steps)
        changes = counter_changes(read_counters(scan.frames, rules), scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(500, 400), (400, 300)])

    def test_a_digit_misread_during_a_count_up_is_removed(self):
        # B01: a sparkle passes over the first digit while the reward counts up.
        steps = [(2, ["PLAY", coins(2744)])]
        steps += [(0.25, ["PLAY", coins(value)]) for value in (2745, 2750, 2753, 3758)]
        steps += [(2, ["PLAY", coins(2760)])]
        scan, rules, _ = timeline_of(steps)
        changes = counter_changes(read_counters(scan.frames, rules), scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(2744, 2760)])

    def test_a_misread_held_for_two_frames_is_removed(self):
        # GD-08: gems 100, "10" for two frames, 100 again.
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(100)]), (0.5, ["PLAY", coins(10)]),
                                      (2, ["PLAY", coins(100)])])
        readings = read_counters(scan.frames, rules)
        self.assertEqual(counter_changes(readings, scan.frames, rules)["coins"], [])

    def test_a_short_value_far_outside_both_neighbours_is_removed(self):
        # GD-08: 171, "4520" for a moment, then 432 (a real +261).
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(171)]), (0.25, ["PLAY", coins(4520)]),
                                      (2, ["PLAY", coins(432)])])
        readings = read_counters(scan.frames, rules)
        changes = counter_changes(readings, scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(171, 432)])

    def test_a_refill_timer_in_the_coin_box_is_not_millions(self):
        # GD-06: "24m" (minutes) used to read as 24,000,000.
        scan, rules, _ = timeline_of([(2, ["PLAY", coins(242)]), (0.25, ["PLAY", "Coins 24m"]),
                                      (2, ["PLAY", coins(2)])])
        readings = read_counters(scan.frames, rules)
        changes = counter_changes(readings, scan.frames, rules)["coins"]
        self.assertEqual([(c.before, c.after) for c in changes], [(242, 2)])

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

    def test_moves_at_the_start_and_on_the_result_screen(self):
        # B03: a "moves" counter had no start or end; the last move shows on the result.
        counters = [dict(counter) for counter in RULES_CONFIG["counters"]]
        counters.append({"name": "moves", "kind": "moves", "box": [0.0, 0.4, 1.0, 0.55],
                         "pattern": "^Moves ({number})$", "screens": ["play"]})
        steps = [(1, ["Level 1", "Moves %d" % moves]) for moves in (20, 15, 10, 7)]
        steps += [(2, ["LEVEL COMPLETE!", "Moves 6"])]
        _, _, timeline, _, _, _ = analyse(steps, rules=make_rules(counters=counters))
        attempt = timeline.attempts[0]
        self.assertEqual((attempt.counters_start["moves"], attempt.counters_end["moves"]), (20, 6))

    def test_a_booster_badge_read_on_few_frames_is_kept_when_its_screens_are_given(self):
        # B07: a small badge read on 1 frame in 5 was thrown away as "not shown here".
        from gamedecon.counters import read_counters as read_all
        boosters = [dict(booster) for booster in RULES_CONFIG["boosters"]]
        steps = []
        for _ in range(4):
            steps += [(0.25, ["Level 1", "x3"]), (1, ["Level 1"])]
        for screens, expected in ((None, set()), (["play"], {3})):
            if screens:
                boosters[0]["screens"] = screens
            scan, rules, _ = timeline_of(steps, rules=make_rules(boosters=boosters))
            series = read_all(scan.frames, rules)["booster:Hammer"]
            self.assertEqual({r.value for r in series if r.status == "ok"}, expected)

    def test_a_continue_paid_where_only_the_offer_shows_the_balance(self):
        # B02: the balance shows on the offer only, and next after the level.
        _, rules, timeline, readings, _, events = analyse([
            (2, ["PLAY", coins(2905)]), (5, ["Level 1"]), (2, ["CONTINUE?", coins(2905)]),
            (30, ["Level 1"]), (2, ["LEVEL COMPLETE!"]), (2, ["PLAY", coins(2005)])])
        self.assertEqual(labels(events), [(-900, "continue", 1, 1)])
        totals = currency_totals(events, readings, timeline, rules)
        self.assertEqual(totals[0].typical_continue_price, 900)

    def test_a_reward_added_on_the_next_menu_is_the_level_reward(self):
        # B08: the win screen shows no balance; the coins fly in on the menu after it.
        _, _, _, _, _, events = analyse([
            (2, ["PLAY", coins(2722)]), (5, ["Level 1"]), (2, ["LEVEL COMPLETE!"]),
            (1, ["PLAY", coins(2722)]), (2, ["PLAY", coins(2744)])])
        self.assertEqual(labels(events), [(22, "level_reward", 1, 1)])
        # Later than 10 s, with the counter hidden in between: still that level's reward.
        _, _, _, _, _, events = analyse([
            (2, ["PLAY", coins(2722)]), (5, ["Level 1"]), (2, ["LEVEL COMPLETE!"]),
            (15, ["SHOP"]), (2, ["PLAY", coins(2744)])])
        self.assertEqual(labels(events), [(22, "level_reward", 1, 1)])

    def test_a_rise_after_an_ad_and_play_is_not_called_an_ad_reward(self):
        # B05: the counter was hidden across play, an ad and more play.
        _, _, _, _, _, events = analyse([
            (2, ["PLAY", coins(105)]), (60, ["Level 1"]), (30, ["ADVERTISEMENT"]),
            (110, ["Level 1"]), (2, ["PLAY", coins(115)])])
        self.assertEqual([e.label for e in events], ["gain"])
        self.assertTrue(any("hidden across an ad" in problem for problem in events[0].problems))

    def test_a_reward_seen_right_after_an_ad_is_still_an_ad_reward(self):
        _, _, _, _, _, events = analyse([
            (2, ["PLAY", coins(100)]), (20, ["ADVERTISEMENT"]), (2, ["PLAY", coins(150)])])
        self.assertEqual([e.label for e in events], ["ad_reward"])
        # Also with a short bonus popup between the ad and the menu.
        _, _, _, _, _, events = analyse([
            (2, ["PLAY", coins(100)]), (20, ["ADVERTISEMENT"]), (1, ["NEW BOOSTER"]),
            (2, ["PLAY", coins(150)])])
        self.assertEqual([e.label for e in events], ["ad_reward"])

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
        self.assertEqual(totals[0].reset, 225)

    def test_a_reset_screen_seen_earlier_does_not_make_a_later_spend_a_reset(self):
        # The prestige panel was looked at, then the player went on and spent coins.
        screens = RULES_CONFIG["screens"] + [
            {"name": "prestige", "text": ["^PRESTIGE$"], "box": [0.0, 0.3, 1.0, 0.7]}]
        counters = [dict(counter) for counter in RULES_CONFIG["counters"]]
        counters[0]["reset_screens"] = ["prestige"]
        rules = make_rules(screens=screens, menu_screens=["home", "prestige"], counters=counters)
        _, _, _, _, _, events = analyse([
            (2, ["PLAY", coins(375)]), (2, ["PRESTIGE"]), (2, ["SHOP"]),
            (2, ["SHOP", coins(375)]), (2, ["SHOP", coins(300)])], rules=rules)
        self.assertEqual([(e.delta, e.label) for e in events], [(-75, "purchase")])

    def test_numbers_in_an_ad_between_two_showings_of_a_result_are_not_booked(self):
        # GD-03: an ad shows its own counter where the coins are.
        _, _, _, _, _, events = analyse([
            (3, ["Level 1", coins(500)]), (2, ["LEVEL COMPLETE!", coins(500)]),
            (2, ["Open Store", coins(699)]), (2, ["Open Store", coins(99)]),
            (2, ["Open Store", coins(699)]), (1, ["LEVEL COMPLETE!", coins(500)]),
            (2, ["PLAY", coins(500)])])
        self.assertEqual(labels(events), [])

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
