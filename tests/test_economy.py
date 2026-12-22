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


def hub_rules(coins_rule=None, **changes):
    """Rules of an app without levels: BOARD is a game being played, PLAY the app's page."""
    counters = [dict(RULES_CONFIG["counters"][0], **(coins_rule or {}))]
    screens = [{"name": "play", "text": ["^BOARD$"], "box": [0.0, 0.3, 1.0, 0.7]},
               {"name": "thanks", "text": ["^THANKS$"], "box": [0.0, 0.3, 1.0, 0.7]},
               {"name": "wheel", "text": ["^YOU WON$"], "box": [0.0, 0.3, 1.0, 0.7]}]
    options = dict(level={"none": True}, counters=counters, boosters=[],
                   screens=screens + RULES_CONFIG["screens"],
                   overlay_screens=["tutorial", "thanks", "wheel"])
    options.update(changes)
    return make_rules(**options)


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

    def test_how_long_an_old_balance_may_show_is_set_per_counter(self):
        # The page shows the balance of the last visit for 4 s; the in-game message was newer.
        def deltas(seconds, *spend, **coins_rule):
            steps = [(2, ["PLAY", coins(38250)]), (20, ["BOARD", coins(55750)]), (5, ["BOARD"]),
                     (seconds, ["PLAY", coins(38250)]), (4, ["PLAY", coins(255750)])]
            if spend:       # the same balance bought down to: it stays, nothing follows it
                steps[-1:] = [(4, ["PLAY", coins(38250)])]
            _, _, _, _, _, events = analyse(steps, rules=hub_rules(coins_rule))
            return [event.delta for event in events]
        self.assertEqual(deltas(4, stale_ms=4000), [17500, 200000])
        self.assertEqual(deltas(4.25, stale_ms=4000), [17500, -17500, 217500])
        # Without the key: 1.5 s, as before.
        self.assertEqual(deltas(1.5), [17500, 200000])
        self.assertEqual(deltas(2), [17500, -17500, 217500])
        # The page counts up from the old balance to the one the message showed.
        steps = [(2, ["PLAY", coins(38250)]), (20, ["BOARD", coins(55750)]), (5, ["BOARD"]),
                 (2, ["PLAY", coins(38250)]), (0.5, ["PLAY", coins(47000)]),
                 (4, ["PLAY", coins(55750)])]
        for key, expected in (({"stale_ms": 4000}, [17500]), ({}, [17500, -17500, 17500])):
            _, _, _, _, _, events = analyse(steps, rules=hub_rules(key))
            self.assertEqual([event.delta for event in events], expected)
        # A real spend back to an earlier balance is kept, also with the key.
        self.assertEqual(deltas(2, True, stale_ms=4000), [17500, -17500])

    def test_a_late_message_is_no_spend_of_a_counter_that_only_rises(self):
        steps = [(2, ["BOARD", coins(1200850)]), (3, ["BOARD"]), (2, ["BOARD", coins(1227850)]),
                 (1, ["BOARD"]), (4, ["BOARD", coins(1202850)]), (30, ["BOARD"]),
                 (3, ["BOARD", coins(1229850)])]
        for only_rises, expected in ((True, [27000, 2000]), (False, [27000, -25000, 27000])):
            _, _, _, readings, _, events = analyse(
                steps, rules=hub_rules({"only_rises": only_rises, "screens": ["play"]}))
            self.assertEqual([event.delta for event in events], expected)
            late = [r for r in readings["coins"] if r.status == "out_of_order"]
            self.assertEqual(len(late), 16 if only_rises else 0)
        # Also when the late message is the last thing seen.
        _, rules, timeline, readings, _, events = analyse(
            steps[:5], rules=hub_rules({"only_rises": True, "screens": ["play"]}))
        self.assertEqual([event.delta for event in events], [27000])
        self.assertEqual(currency_totals(events, readings, timeline, rules)[0].end_balance, 1227850)

    def test_a_counter_that_only_rises_still_falls_on_a_reset(self):
        steps = [(2, ["BOARD", coins(5000)]), (2, ["BOARD", coins(9000)]), (2, ["SHOP"]),
                 (2, ["PLAY", coins(100)]), (2, ["PLAY", coins(300)]), (3, ["BOARD"]),
                 (2, ["BOARD", coins(200)]), (2, ["BOARD", coins(700)])]
        _, rules, timeline, readings, _, events = analyse(steps, rules=hub_rules(
            {"only_rises": True, "reset_screens": ["shop"]}))
        self.assertEqual([(e.delta, e.label) for e in events],
                         [(4000, "gain"), (-8900, "reset"), (200, "gain"), (400, "gain")])
        totals = currency_totals(events, readings, timeline, rules)[0]
        self.assertEqual((totals.earned, totals.spent, totals.reset), (4600, 0, 8900))

    def test_a_short_zero_after_a_reset_is_not_an_old_balance(self):
        # The counter is hidden on the reset screen, 0 was seen at the start, and the next reward
        # is above (or exactly) the balance from before the reset.
        for seconds, after, keys in ((1, 500, {}), (4, 500, {"stale_ms": 5000}),
                                     (4, 500, {"stale_ms": 5000, "only_rises": True}),
                                     (4, 300, {"stale_ms": 5000})):
            steps = [(3, ["PLAY", coins(0)]), (5, ["PLAY", coins(300)]), (3, ["THANKS"]),
                     (seconds, ["PLAY", coins(0)]), (5, ["PLAY", coins(after)])]
            _, rules, timeline, readings, _, events = analyse(
                steps, rules=hub_rules(dict(keys, reset_screens=["thanks"])))
            self.assertEqual([(e.delta, e.label) for e in events],
                             [(300, "gain"), (-300, "reset"), (after, "gain")])
            totals = currency_totals(events, readings, timeline, rules)[0]
            self.assertEqual((totals.earned, totals.reset), (300 + after, 300))

    def test_a_short_lower_balance_in_the_next_recording_is_not_an_old_one(self):
        steps = [(2, ["PLAY", coins(0)]), (3, ["PLAY", coins(300)])]
        _, _, _, _, _, events = analyse(
            steps, [(2, ["BOARD"]), (1, ["PLAY", coins(0)]), (3, ["PLAY", coins(500)])],
            rules=hub_rules(), recorded=["2026-01-01T10:00:00Z", "2026-01-01T15:00:00Z"])
        self.assertEqual([(e.delta, e.label) for e in events],
                         [(300, "gain"), (-300, "between_recordings"), (500, "gain")])

    def only_rising(self, *steps):
        _, rules, timeline, readings, _, events = analyse(
            [(seconds, ["PLAY", coins(value)]) for seconds, value in steps],
            rules=hub_rules({"only_rises": True}))
        totals = currency_totals(events, readings, timeline, rules)[0]
        return ([event.delta for event in events], totals.start_balance, totals.end_balance,
                sum(reading.status == "out_of_order" for reading in readings["coins"]))

    def test_a_high_misread_of_a_counter_that_only_rises_does_not_stop_it(self):
        # A digit too many for longer than a spike, or on the very first frame.
        self.assertEqual(self.only_rising((5, 1250), (1.5, 12500), (5, 1250), (5, 1300), (5, 1400)),
                         ([50, 100], 1250, 1400, 6))
        self.assertEqual(self.only_rising((0.25, 12500), (5, 1250), (5, 1300), (5, 1400)),
                         ([50, 100], 1250, 1400, 1))
        # Also when the balance is far above the misread value much later.
        self.assertEqual(self.only_rising((5, 1250), (1.5, 12500), (5, 1300), (5, 1400),
                                          (5, 40000))[0], [50, 100, 38600])

    def test_late_messages_do_not_make_the_newest_balance_a_misread(self):
        # Two late messages in a row; the balance then goes on from the newest one.
        self.assertEqual(self.only_rising((2, 9000), (2, 9900), (4, 9300), (4, 9500), (3, 9950)),
                         ([900, 50], 9000, 9950, 32))
        # A page that counts up from an old balance, and one late message at the very end.
        self.assertEqual(self.only_rising((2, 9000), (2, 9900), (0.5, 9300), (0.5, 9500),
                                          (0.5, 9700))[0], [900])
        self.assertEqual(self.only_rising((2, 9000), (2, 9900), (4, 9300))[0], [900])

    def test_a_counter_that_only_rises_may_be_lower_in_the_next_recording(self):
        # Hours lie between the files: a reset in between was not recorded.
        rules = hub_rules({"only_rises": True})
        _, _, _, _, _, events = analyse(
            [(2, ["PLAY", coins(9000)])], [(2, ["PLAY", coins(100)]), (2, ["PLAY", coins(300)])],
            rules=rules, recorded=["2026-01-01T10:00:00Z", "2026-01-01T15:00:00Z"])
        self.assertEqual([(e.delta, e.label) for e in events],
                         [(-8900, "between_recordings"), (200, "gain")])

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


class ShortScreenTest(unittest.TestCase):
    """A screen seen for a moment inside unrecognised time decides no label (rule T2)."""

    def test_an_ad_blip_does_not_take_the_reward_from_its_level(self):
        *_, events = analyse([(10, ["Level 5", coins(100)]), (2, ["LEVEL COMPLETE!"]),
                              (8, ["abc"]), (0.25, ["ADVERTISEMENT"]), (3, ["abc"]),
                              (3, ["PLAY", coins(150)])])
        self.assertEqual(labels(events), [(50, "level_reward", 5, 1)])

    def test_a_shop_blip_after_a_continue_offer_does_not_hide_the_continue(self):
        *_, events = analyse([(5, ["Level 1"]), (2, ["CONTINUE?", coins(1000)]), (1, ["abc"]),
                              (0.5, ["SHOP"]), (1, ["abc"]), (5, ["Level 1", coins(100)])])
        self.assertEqual(labels(events), [(-900, "continue", 1, 1)])

    def test_shop_blips_do_not_hide_the_balance_of_the_real_shop(self):
        blips = [(1, ["abc"]), (0.75, ["SHOP"])] * 3 + [(1, ["abc"])]
        steps = [(3, ["PLAY", coins(500)]), (0.5, ["SHOP", coins(500)]),
                 (0.5, ["SHOP", coins(300)]), (3, ["PLAY", coins(300)])] + blips
        for rules in (make_rules(), hub_rules()):
            *_, events = analyse(steps, rules=rules)
            self.assertEqual([(e.delta, e.label) for e in events], [(-200, "purchase")])

    def test_without_levels_an_ad_blip_makes_no_ad_reward(self):
        for shown in ([(0.5, ["ADVERTISEMENT"]), (1, ["abc"]), (3, ["PLAY", coins(150)])],
                      [(0.5, ["PLAY", "ADVERTISEMENT", coins(150)]), (1, ["abc"])]):
            *_, timeline, _, _, events = analyse(
                [(3, ["PLAY", coins(100)]), (2, ["ADVERTISEMENT", coins(100)]),
                 (10, ["PLAY", coins(100)]), (1, ["abc"])] + shown, rules=hub_rules())
            self.assertIn(True, [run.restored for run in timeline.runs])
            self.assertEqual([(e.delta, e.label) for e in events], [(50, "gain")])

    def test_without_levels_the_counter_of_a_short_known_screen_is_read(self):
        # The balance shows for half a second on a page seen well elsewhere.
        *_, events = analyse(
            [(3, ["PLAY", coins(100)]), (1, ["abc"]), (0.5, ["PLAY", coins(150)]), (1, ["abc"]),
             (3, ["PLAY", coins(170)])], rules=hub_rules())
        self.assertEqual([e.delta for e in events], [50, 20])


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

    def test_a_reward_added_just_before_the_win_banner_is_the_level_reward(self):
        # The game adds the coins at the last move; the banner can be read 0.5 s later.
        _, _, _, _, _, events = analyse([
            (2.5, ["Level 1", coins(1000)]), (0.5, ["Level 1", coins(1020)]),
            (2, ["LEVEL COMPLETE!"]), (2, ["PLAY", coins(1020)])])
        self.assertEqual(labels(events), [(20, "level_reward", 1, 1)])
        # The banner comes in over an unrecognised frame.
        _, _, _, _, _, events = analyse([
            (2.5, ["Level 1", coins(1000)]), (0.5, ["Level 1", coins(1020)]), (0.25, ["LEV"]),
            (2, ["LEVEL COMPLETE!"])], rules=make_rules(flicker_ms=0))
        self.assertEqual(labels(events), [(20, "level_reward", 1, 1)])

    def test_a_pickup_in_the_last_second_is_not_the_reward_when_the_win_screen_pays(self):
        level = [(5, ["Level 1", coins(100)]), (1, ["Level 1", coins(110)])]
        for rest in ([(2, ["LEVEL COMPLETE!", coins(110)]), (3, ["LEVEL COMPLETE!", coins(130)])],
                     [(2, ["LEVEL COMPLETE!"]), (1, ["PLAY", coins(110)]),
                      (3, ["PLAY", coins(130)])]):
            _, _, _, _, _, events = analyse(level + rest)
            self.assertEqual(labels(events),
                             [(10, "gain", 1, 1), (20, "level_reward", 1, 1)])
        # An ad after the win pays for itself, and a later level pays for its own win.
        _, _, _, _, _, events = analyse(level + [
            (2, ["LEVEL COMPLETE!", coins(110)]), (5, ["ADVERTISEMENT"]),
            (3, ["PLAY", coins(130)])])
        self.assertEqual([e.label for e in events], ["level_reward", "ad_reward"])
        _, _, _, _, _, events = analyse(level + [
            (2, ["LEVEL COMPLETE!"]), (3, ["Level 2", coins(110)]),
            (3, ["LEVEL COMPLETE!", coins(130)])])
        self.assertEqual(labels(events), [(10, "level_reward", 1, 1), (20, "level_reward", 2, 2)])

    def test_the_reward_of_a_level_won_by_the_opening_of_the_next_one(self):
        def events_of(won, *steps):
            level = dict(RULES_CONFIG["level"], next_level_is_win=won)
            _, _, _, _, _, events = analyse(list(steps), rules=make_rules(level=level))
            return events
        end = (2, ["LEVEL COMPLETE!", coins(140)])
        on_opening = [(5, ["Level 1", coins(100)]), (5, ["Level 2", coins(120)]),
                      (5, ["Level 3", coins(140)]), end]
        events = events_of(True, *on_opening)
        self.assertEqual(labels(events), [(20, "level_reward", 1, 1), (20, "level_reward", 2, 2)])
        self.assertEqual({e.confidence for e in events}, {"medium"})
        # Without the key nothing changes.
        self.assertEqual(labels(events_of(False, *on_opening)),
                         [(20, "gain", 2, 2), (20, "gain", 3, 3)])
        # Added at the last move; or picked up earlier or later in the levels.
        level2 = [(5, ["Level 2", coins(140)]), end]
        self.assertEqual(labels(events_of(True, (5, ["Level 1", coins(100)]),
                                          (0.5, ["Level 1", coins(140)]), *level2)),
                         [(40, "level_reward", 1, 1)])
        self.assertEqual(labels(events_of(True, (5, ["Level 1", coins(100)]),
                                          (3, ["Level 1", coins(140)]), *level2)),
                         [(40, "gain", 1, 1)])
        self.assertEqual(labels(events_of(True, (5, ["Level 1", coins(100)]),
                                          (2, ["Level 2", coins(100)]), *level2)),
                         [(40, "gain", 2, 2)])
        # A pickup just before the reward stays a pickup.
        self.assertEqual(labels(events_of(True, (5, ["Level 1", coins(100)]),
                                          (1, ["Level 1", coins(105)]), *level2)),
                         [(5, "gain", 1, 1), (35, "level_reward", 1, 1)])

    def test_a_coin_collected_earlier_in_the_level_is_not_the_level_reward(self):
        def label(*rest):
            _, _, _, _, _, events = analyse(
                [(2.5, ["Level 1", coins(1000)]), (1, ["Level 1", coins(1020)])] + list(rest))
            return [event.label for event in events]
        self.assertEqual(label((4, ["Level 1", coins(1020)]), (2, ["LEVEL COMPLETE!"])), ["gain"])
        # The level is not won, or something else comes before the win.
        self.assertEqual(label((2, ["LEVEL FAILED"])), ["gain"])
        self.assertEqual(label((2, ["LEVEL COMPLETE!", coins(1000)])), ["gain", "in_level_spend"])
        self.assertEqual(label((2, ["CONTINUE?"]), (2, ["Level 1"]), (2, ["LEVEL COMPLETE!"])),
                         ["gain"])

    def test_play_before_an_ad_with_the_counter_hidden_may_have_earned_the_coins(self):
        _, _, _, _, _, events = analyse([
            (3, ["PLAY", coins(5000)]), (120, ["BOARD"]), (20, ["ADVERTISEMENT"]),
            (3, ["PLAY", coins(417500)])], rules=hub_rules())
        self.assertEqual([e.label for e in events], ["gain"])
        self.assertTrue(any("hidden across an ad" in problem for problem in events[0].problems))
        # The same when the counter shows over the ad itself.
        _, _, _, _, _, events = analyse([
            (3, ["PLAY", coins(5000)]), (120, ["BOARD"]), (2, ["ADVERTISEMENT"]),
            (3, ["ADVERTISEMENT", coins(417500)])], rules=hub_rules())
        self.assertEqual([e.label for e in events], ["gain"])
        self.assertTrue(any("hidden across an ad" in problem for problem in events[0].problems))
        # A few seconds of play, or play with the balance in view, change nothing.
        for play in ([(3, ["BOARD"])], [(60, ["BOARD", coins(5000)])]):
            _, _, _, _, _, events = analyse(
                [(3, ["PLAY", coins(5000)])] + play + [(20, ["ADVERTISEMENT"]),
                                                      (3, ["PLAY", coins(17500)])],
                rules=hub_rules())
            self.assertEqual([e.label for e in events], ["ad_reward"])

    def test_an_old_balance_on_the_page_before_the_ad_does_not_hide_the_play(self):
        # The page still shows the balance from before two minutes of play when the ad starts.
        for seconds, stale_ms, label in ((0.5, None, "gain"), (4, None, "ad_reward"),
                                         (2.5, 4000, "gain")):
            _, _, _, _, _, events = analyse([
                (3, ["PLAY", coins(5000)]), (120, ["BOARD"]), (seconds, ["PLAY", coins(5000)]),
                (20, ["ADVERTISEMENT"]), (3, ["PLAY", coins(417500)])],
                rules=hub_rules({"stale_ms": stale_ms}))
            self.assertEqual([e.label for e in events], [label])

    def test_money_changed_into_another_currency_after_an_ad_is_no_ad_reward(self):
        points = {"name": "points", "box": [0.3, 0.1, 0.7, 0.15], "kind": "currency",
                  "pattern": "^0:({number})$"}
        counters = [RULES_CONFIG["counters"][0], points]
        _, _, _, _, _, events = analyse([
            (3, ["PLAY", coins(10), "0:90"]), (20, ["ADVERTISEMENT"]),
            (1, ["PLAY", coins(10), "0:90"]), (3, ["PLAY", coins(16), "0:00"])],
            rules=hub_rules(counters=counters))
        self.assertEqual(sorted((e.counter, e.label) for e in events),
                         [("coins", "gain"), ("points", "spend")])

    def test_an_ad_reward_that_first_shows_the_old_balance(self):
        def last(*steps):
            _, _, _, _, _, events = analyse(list(steps), rules=hub_rules())
            return events[-1]
        before, ad = (3, ["PLAY", coins(20000)]), (20, ["ADVERTISEMENT"])
        window = [(1, ["THANKS"]), (1, ["THANKS", coins(20000)]), (2, ["THANKS", coins(40000)])]
        self.assertEqual(last(before, ad, *window).label, "ad_reward")
        self.assertEqual(last(ad, *window).label, "ad_reward")
        self.assertEqual(last(before, ad, (1, ["PLAY", coins(20000)]),
                              (2, ["PLAY", coins(40000)])).label, "ad_reward")
        # Later than 5 s after the ad, on another screen, or in play: it may come from anything.
        self.assertEqual(last(before, ad, (6, ["THANKS", coins(20000)]), window[-1]).label, "gain")
        self.assertEqual(last(before, ad, (1, ["THANKS", coins(20000)]),
                              (2, ["PLAY", coins(40000)])).label, "gain")
        self.assertEqual(last(before, ad, (1, ["BOARD", coins(20000)]),
                              (2, ["BOARD", coins(40000)])).label, "gain")
        # A second rise in the same window is not that reward again.
        self.assertEqual(last(before, ad, *window, (2, ["THANKS", coins(40500)])).label, "gain")
        # Played for two minutes before the ad: the page may only now show those coins.
        event = last(before, (120, ["BOARD"]), ad, *window)
        self.assertEqual((event.label, event.confidence), ("gain", "medium"))
        self.assertTrue(any("after an ad" in problem for problem in event.problems))

    def test_an_ad_at_the_end_of_another_recording_pays_nothing(self):
        first = [(3, ["Level 1"]), (2, ["LEVEL FAILED"]), (6, ["ADVERTISEMENT"])]
        second = [(1, ["PLAY", coins(100)]), (4, ["PLAY", coins(150)])]
        for recorded in (["2026-01-01T10:00:00Z", "2026-01-02T10:00:00Z"], None):
            _, _, _, _, _, events = analyse(first, second, recorded=recorded)
            self.assertEqual([(e.label, e.confidence) for e in events], [("gain", "high")])
        _, _, _, _, _, events = analyse(first + second)
        self.assertEqual([e.label for e in events], ["ad_reward"])

    def test_a_level_reward_on_the_screen_after_an_ad_stays(self):
        # An ad between the level and its summary, or between the level and the menu.
        for after in ("LEVEL COMPLETE!", "PLAY"):
            _, _, _, _, _, events = analyse([
                (3, ["Level 1", coins(100)]), (2, ["LEVEL COMPLETE!", coins(100)]),
                (5, ["ADVERTISEMENT"]), (1, [after, coins(100)]), (2, [after, coins(150)])])
            self.assertEqual(labels(events), [(50, "level_reward", 1, 1)])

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

    REWARD = {"counter": "coins", "source": "wheel", "pattern": "^\\+({number})$",
              "box": [0.0, 0.5, 1.0, 0.6]}

    def _rewarded(self, reward, *steps, coins_rule=None):
        rules = hub_rules(coins_rule)
        if reward is not None:
            screens = [{"name": "play", "text": ["^BOARD$"], "box": [0.0, 0.3, 1.0, 0.7]},
                       {"name": "wheel", "text": ["^YOU WON$"], "box": [0.0, 0.3, 1.0, 0.7],
                        "reward": reward}] + RULES_CONFIG["screens"]
            rules = hub_rules(coins_rule, screens=screens, overlay_screens=["tutorial", "wheel"])
        script = [(seconds, [text for text in texts if not text.startswith("+")])
                  for seconds, texts in steps]
        scan, rules, timeline = timeline_of(script, rules=rules)
        number = 0
        for seconds, texts in steps:            # the amount stands under the popup's title
            for frame in scan.frames[number:number + int(seconds * 4)]:
                frame.texts += [Text(s=text, x=0.4, y=0.54, w=0.2, h=0.03, conf=1.0)
                                for text in texts if text.startswith("+")]
            number += int(seconds * 4)
        readings = read_counters(scan.frames, rules)
        events = build_events(readings, scan.frames, timeline, scan.videos, [], rules)
        self.notes = [problem for event in events for problem in event.problems
                      if "reward popup" in problem]
        return ([(e.delta, e.label, e.source) for e in events],
                currency_totals(events, readings, timeline, rules)[0].earned_by_source)

    def test_a_reward_popup_names_the_source_of_the_next_rise(self):
        steps = [(3, ["PLAY", coins(100000)]), (2, ["YOU WON", "+50,000"]),
                 (3, ["PLAY", coins(150000)]), (3, ["PLAY", coins(200000)])]
        self.assertEqual(self._rewarded(self.REWARD, *steps),
                         ([(50000, "gain", "wheel"), (50000, "gain", "")], {"wheel": 50000}))
        # The key is opt-in and changes no label.
        self.assertEqual(self._rewarded(None, *steps),
                         ([(50000, "gain", ""), (50000, "gain", "")], None))
        # With a box and no pattern, "+50,000" is read as well.
        self.assertEqual(self._rewarded({"counter": "coins", "source": "wheel",
                                         "box": self.REWARD["box"]}, *steps)[1], {"wheel": 50000})

    def test_a_rise_of_another_amount_is_not_the_reward(self):
        steps = [(3, ["PLAY", coins(100000)]), (2, ["YOU WON", "+50,000"]),
                 (2, ["PLAY", coins(102500)]), (3, ["PLAY", coins(152500)])]
        self.assertEqual(self._rewarded(self.REWARD, *steps),
                         ([(2500, "gain", ""), (50000, "gain", "wheel")], {"wheel": 50000}))
        steps[-1] = (3, ["PLAY", coins(172500)])
        self.assertEqual(self._rewarded(self.REWARD, *steps)[1], {"wheel": 0})

    def test_a_reward_amount_is_read_with_the_suffixes_of_its_counter(self):
        steps = [(3, ["PLAY", coins("1m")]), (3, ["YOU WON", "+1.5m"]),
                 (1, ["PLAY", coins("1.1m")]), (6, ["PLAY", coins("2.6m")])]
        events, sources = self._rewarded(self.REWARD, *steps, coins_rule={"suffixes": "KMkm"})
        self.assertEqual(([event[2] for event in events], sources),
                         (["", "wheel"], {"wheel": 1500000}))
        # A counter without suffixes: the popup may still use the usual ones.
        self.assertEqual(self._rewarded(
            self.REWARD, (3, ["PLAY", coins(100)]), (3, ["YOU WON", "+5K"]),
            (3, ["PLAY", coins(5100)]), coins_rule={"suffixes": ""})[1], {"wheel": 5000})

    def test_a_reward_amount_that_cannot_be_read_names_no_source(self):
        events, sources = self._rewarded(
            self.REWARD, (3, ["PLAY", coins(1000)]), (3, ["YOU WON", "+1.5"]),
            (1, ["PLAY", coins(1100)]), (6, ["PLAY", coins(2600)]))
        self.assertEqual(([event[2] for event in events], sources), (["", ""], {"wheel": 0}))
        self.assertEqual(len(self.notes), 1)

    def test_a_reward_popup_that_comes_back_explains_one_rise(self):
        popup, paid = (3, ["YOU WON", "+500"]), (5, ["PLAY", coins(600)])
        before, ad = (3, ["PLAY", coins(100)]), (10, ["ADVERTISEMENT"])
        later = [(30, ["BOARD"]), (5, ["PLAY", coins(1100)])]
        self.assertEqual(self._rewarded(self.REWARD, before, popup, ad, popup, paid, *later)[1],
                         {"wheel": 500})
        # A second popup after the first one was paid, or after another game, is a new one.
        self.assertEqual(self._rewarded(self.REWARD, before, popup, paid, popup, *later)[1],
                         {"wheel": 1000})
        self.assertEqual(self._rewarded(self.REWARD, before, popup, (5, ["BOARD"]), popup, paid,
                                        *later)[1], {"wheel": 1000})
        reward = {"counter": "coins", "source": "wheel"}
        self.assertEqual(self._rewarded(
            reward, before, (3, ["YOU WON"]), (1, ["huh"]), (1, ["YOU WON"]),
            (1, ["PLAY", coins(600)]), (3, ["PLAY", coins(620)]))[1], {"wheel": 500})

    def test_a_reward_popup_without_an_amount_names_only_a_rise_right_after_it(self):
        reward = {"counter": "coins", "source": "wheel"}
        popup = [(3, ["PLAY", coins(100)]), (2, ["YOU WON"])]
        self.assertEqual(self._rewarded(reward, *popup, (3, ["PLAY", coins(150)]))[1],
                         {"wheel": 50})
        self.assertEqual(self._rewarded(reward, *popup, (15, ["PLAY", coins(100)]),
                                        (3, ["PLAY", coins(150)]))[1], {"wheel": 0})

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
    def test_the_balances_of_a_level_leave_out_rejected_readings(self):
        metrics = [{"header": name, "source": "counter_%s:coins" % name}
                   for name in ("start", "end", "delta")]
        def row(steps, **coins_rule):
            counters = [dict(RULES_CONFIG["counters"][0], **coins_rule)]
            _, rules, timeline, _, facts, _ = analyse(steps, rules=make_rules(
                counters=counters, level_metrics=metrics, boosters=[]))
            return list(build_rows(timeline, facts, rules)[0][0].metrics.values())
        # A late message on the win screen.
        self.assertEqual(row([(3, ["PLAY", coins(500)]), (8, ["Level 1", coins(800)]),
                              (3, ["LEVEL COMPLETE", coins(700)]), (3, ["PLAY", coins(820)])],
                             only_rises=True), [800, 800, 0])
        # The level opens with the balance of an earlier visit.
        opening = [(3, ["PLAY", coins(500)]), (5, ["PLAY", coins(800)]), (5, ["HUH"]),
                   (3, ["Level 1", coins(500)]), (5, ["Level 1", coins(810)]),
                   (3, ["LEVEL COMPLETE", coins(830)])]
        self.assertEqual(row(opening, stale_ms=4000), [800, 830, 30])
        # Without the key that balance counts, and a count-up at the end is kept as shown.
        self.assertEqual(row(opening), [500, 830, 330])
        self.assertEqual(row([(5, ["Level 1", coins(100)]), (2, ["LEVEL COMPLETE", coins(100)]),
                              (0.25, ["LEVEL COMPLETE", coins(110)]), (0.25, ["PLAY", coins(120)]),
                              (3, ["PLAY", coins(130)])]), [100, 110, 10])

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

    def booster_row(self, *levels, **changes):
        """The overview row of the Hammer, whose count is expected on play frames, after levels
        with these texts were won one after the other; and the doubts about first levels."""
        boosters = [dict(RULES_CONFIG["boosters"][0], screens=["play"])]
        steps = []
        for number, texts in enumerate(levels, 1):
            if isinstance(texts, str):
                texts = [(3, ["Level %d" % number] + texts.split())]
            steps += texts
            steps += [(1, ["LEVEL COMPLETE!"])]
        _, rules, timeline, _, facts, _ = analyse(
            steps, rules=make_rules(boosters=boosters, **changes))
        doubts = [item for item in facts.items if "first level of the booster" in item.detail]
        return build_rows(timeline, facts, rules)[2][0], doubts

    def workbook_cell(self, blockers=(), boosters=()):
        """What the First Introduction Level column says for one row."""
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl is not installed")
        from gamedecon.workbook import build_overview
        sheet = openpyxl.Workbook().active
        build_overview(sheet, "Title", ["Icon", "Name", "A", "B", "C"], blockers or boosters,
                       bool(boosters), "", False)
        return sheet.cell(row=3, column=4 if boosters else 3).value

    def test_a_booster_first_read_after_unread_levels_has_no_exact_first_level(self):
        # B04: the badge was on screen from level 1 but first read in level 3, printed as 3.
        row, doubts = self.booster_row("", "", "x3", "x3")
        self.assertEqual(self.workbook_cell(boosters=[row]), "3 or earlier")
        self.assertEqual([(item.kind, item.severity, item.frame.ms) for item in doubts],
                         [("counter_unreadable", "info", 0)])
        self.assertIn("not available yet", doubts[0].detail)

    def test_a_booster_read_in_the_first_level_keeps_the_plain_number(self):
        # One readable frame is enough, and later unread levels change nothing.
        for levels in (("x3", "", "x3"), ([(3, ["Level 1"]), (0.5, ["Level 1", "x3"])], "")):
            row, doubts = self.booster_row(*levels)
            self.assertEqual((self.workbook_cell(boosters=[row]), doubts), (1, []))
        row, doubts = self.booster_row("", "")
        self.assertEqual((self.workbook_cell(boosters=[row]), doubts), (None, []))

    def test_an_unread_first_try_of_the_same_level_leaves_no_doubt(self):
        row, doubts = self.booster_row(
            [(3, ["Level 1"]), (1, ["LEVEL FAILED"]), (3, ["Level 1", "x3"])])
        self.assertEqual((self.workbook_cell(boosters=[row]), doubts), (1, []))

    def test_a_booster_not_expected_in_earlier_levels_keeps_the_plain_number(self):
        # Levels played on a screen that does not show the count say nothing about it.
        screens = [{"name": "tour", "text": ["^TOUR$"]}] + RULES_CONFIG["screens"]
        row, doubts = self.booster_row("TOUR", "TOUR", "x3", screens=screens,
                                       play_screens=["play", "tour"])
        self.assertEqual((self.workbook_cell(boosters=[row]), doubts), (3, []))

    def test_a_popup_settles_the_first_level_of_a_booster(self):
        popup = [(2, ["Level 3", "NEW BOOSTER", "Hammer!"]), (3, ["Level 3", "x3"])]
        row, doubts = self.booster_row("", "", popup, tutorial={"screens": ["tutorial"]})
        self.assertEqual((self.workbook_cell(boosters=[row]), doubts), (3, []))

    def blocker_row(self, board_levels=(), popup=("NEW BLOCKER", "Ice! New Item Unlocked!")):
        """The overview row of the blocker "Ice": three levels, the popup in level 6, and
        boards that show the blocker in `board_levels`."""
        steps = []
        for level in (5, 6, 7):
            steps += [(2, ["Level 6"] + list(popup))] if level == 6 and popup else []
            steps += [(3, ["Level %d" % level]), (1, ["LEVEL COMPLETE!"])]
        _, rules, timeline, _, facts, _ = analyse(steps, rules=make_rules(
            blockers=[{"name": "Ice"}, {"name": "Rope"}], tutorial={"screens": ["tutorial"]}))
        for attempt in timeline.attempts:
            if attempt.level in board_levels:
                attempt.blockers = ["Ice"]
                attempt.evidence["blocker:Ice"] = attempt.start
        return build_rows(timeline, facts, rules)[1][0], timeline

    def test_a_popup_gives_the_first_level_of_its_blocker(self):
        # B07: the popup was read and linked to the blocker, but without a board the first
        # level stayed empty.
        for board_levels in ((), (7,)):
            row, _ = self.blocker_row(board_levels)
            self.assertEqual(self.workbook_cell(blockers=[row]), 6)
            self.assertEqual(row.first_frame.ms, 4000)

    def test_a_board_seen_before_the_popup_keeps_its_level(self):
        for board_levels, expected in (((5, 6), 5), ((6,), 6)):
            row, timeline = self.blocker_row(board_levels)
            self.assertEqual(self.workbook_cell(blockers=[row]), expected)
            self.assertEqual(row.first_frame, timeline.attempts[expected - 5].start)

    def test_a_level_row_agrees_with_the_popup_and_does_not_guess_without_an_icon(self):
        # Every board is read and shows no blocker. "Ice" has a popup in level 6; "Rope" has no
        # icon, so an empty board says nothing about it; "Box" has one, so it was not there.
        steps = []
        for level in (5, 6):
            steps += [(2, ["Level 6", "NEW BLOCKER", "Ice! New Item Unlocked!"])] * (level == 6)
            steps += [(3, ["Level %d" % level]), (1, ["LEVEL COMPLETE!"])]
        _, rules, timeline, _, facts, _ = analyse(steps, rules=make_rules(
            blockers=[{"name": "Ice"}, {"name": "Rope"}, {"name": "Box"}],
            tutorial={"screens": ["tutorial"]}))
        rules.blockers[2].icon = "box.png"
        for attempt in timeline.attempts:
            attempt.blockers = []
        rows = build_rows(timeline, facts, rules)[0]
        self.assertEqual([row.blockers for row in rows], [
            {"Ice": None, "Rope": None, "Box": False}, {"Ice": True, "Rope": None, "Box": False}])
        self.assertIn("Blockers not checked (Rope): the rules give no icon to look for.",
                      rows[1].notes)

    def test_a_popup_that_names_no_single_blocker_gives_no_level(self):
        for popup in ((), ("NEW BLOCKER", "Ice and Rope !"), ("NEW BLOCKER", "Something!")):
            row, _ = self.blocker_row(popup=popup)
            self.assertIsNone(row.first_level)

    def test_a_level_row_uses_the_winning_attempt(self):
        _, rules, timeline, _, facts, _ = analyse([
            (2, ["Level 1", "x3"]), (1, ["LEVEL FAILED"]), (4, ["Level 1", "x3"]),
            (1, ["LEVEL COMPLETE!"])])
        levels, _, _, _ = build_rows(timeline, facts, rules)
        self.assertEqual(len(levels), 1)
        self.assertEqual(levels[0].attempts, 2)
        self.assertEqual(levels[0].final_attempt.try_number, 2)
        self.assertTrue(levels[0].notes.startswith("Attempts: fail at v1 0:00.0, win at v1 0:03.0."))

    def test_the_note_does_not_deny_a_level_whose_successor_opened(self):
        # The next level opened without a result screen: whether it was won is not known.
        claim = "Not completed in this recording."
        for steps, denied in (([(6, ["Level 1"]), (6, ["Level 2"])], False),
                              ([(6, ["Level 1"]), (6, ["Level 3"])], True),
                              ([(6, ["Level 1"]), (3, ["PLAY"]), (6, ["Level 2"])], True),
                              ([(6, ["Level 1"]), (1, ["LEVEL FAILED"]), (6, ["Level 2"])], True)):
            _, rules, timeline, _, facts, _ = analyse([(2, ["PLAY"])] + steps)
            levels, _, _, _ = build_rows(timeline, facts, rules)
            self.assertEqual(claim in levels[0].notes, denied, levels[0].notes)
            self.assertEqual("the next level opened" in levels[0].notes, not denied)
            self.assertIn(claim, levels[1].notes)        # still running at the end

    def test_facts_of_a_level_won_by_the_next_level_opening_stay_with_it(self):
        # Level 1: hard, a paid booster, a paid continue, no win screen. Level 2: a normal win.
        level_rule = dict(RULES_CONFIG["level"], next_level_is_win=True)
        _, rules, timeline, _, facts, events = analyse([
            (2, ["PLAY", coins(1000)]), (2, ["Level 1", "HARD", coins(1000)]),
            (4, ["Level 1", coins(900)]), (2, ["CONTINUE?", coins(900)]),
            (1, ["CONTINUE?", coins(650)]), (4, ["Level 1", coins(650)]), (1, ["abc"]),
            (6, ["Level 2", coins(650)]), (2, ["LEVEL COMPLETE!", coins(700)])],
            rules=make_rules(level=level_rule))
        self.assertEqual([(a.level, a.result, a.continues, a.difficulty)
                          for a in timeline.attempts], [(1, "win", 1, "Hard"), (2, "win", 0, "Normal")])
        self.assertEqual(labels(events), [(-100, "booster:Bomb", 1, 1), (-250, "continue", 1, 1),
                                          (50, "level_reward", 2, 2)])
        self.assertEqual([a.counters_start["coins"] for a in timeline.attempts], [1000, 650])
        levels, _, _, _ = build_rows(timeline, facts, rules)
        self.assertEqual([row.boosters["Bomb"] for row in levels], [True, False])
        self.assertNotIn("ompleted", levels[0].notes)
        self.assertIn("the next level opened", levels[0].notes)


if __name__ == "__main__":
    unittest.main()
