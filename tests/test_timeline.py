"""The timeline: screen runs, attempts and the state machine (docs/DESIGN_RULES.md, T1-T8)."""
import os
import unittest

from helpers import RULES_CONFIG, ROOT, load_script, make_rules, results, timeline_of

from gamedecon.classify import classify_frames
from gamedecon.rules import load_rules
from gamedecon.summary import ad_views
from gamedecon.timeline import build_timeline

def play(level: int, coins: int = 0):
    texts = ["Level %d" % level]
    if coins:
        texts.append("Coins %d" % coins)
    return texts


class TimelineTest(unittest.TestCase):
    def test_win_fail_retry(self):
        _, _, timeline = timeline_of([
            (2, ["PLAY"]), (5, play(1)), (1, ["LEVEL COMPLETE!"]),
            (4, play(2)), (1, ["LEVEL FAILED"]), (3, play(2)), (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(1, 1, "win"), (2, 1, "fail"), (2, 2, "win")])
        self.assertEqual(timeline.attempts[0].play_ms, 5000)
        self.assertEqual(timeline.attempts[0].total_ms, 5000)

    def test_durations_add_up_to_the_scanned_time(self):
        scan, _, timeline = timeline_of([(2, ["PLAY"]), (3.25, play(1)), (1, ["LEVEL FAILED"])])
        self.assertEqual(sum(run.duration_ms for run in timeline.runs), 6250)
        self.assertEqual(sum(frame.duration_ms for frame in scan.frames), 6250)

    def test_one_unreadable_frame_does_not_split_an_attempt(self):
        _, _, timeline = timeline_of([(3, play(4)), (0.5, ["Lvl 4 ("]), (3, play(4)),
                                      (1, ["OUT OF MOVES"])])
        self.assertEqual(results(timeline), [(4, 1, "fail")])
        self.assertEqual(len(timeline.corrections), 1)
        self.assertEqual(timeline.corrections[0].corrected, "play")

    def test_quit_to_menu_ends_the_attempt_without_a_result(self):
        _, _, timeline = timeline_of([(4, play(5)), (3, ["PLAY"]), (4, play(5)),
                                      (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(5, 1, "unknown"), (5, 2, "win")])
        self.assertEqual(timeline.attempts[0].end_reason, "left_to_menu")

    def test_short_menu_flicker_does_not_end_the_attempt(self):
        _, _, timeline = timeline_of([(4, play(5)), (0.5, ["PLAY"]), (4, play(5)),
                                      (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(5, 1, "win")])

    def test_another_level_number_ends_the_attempt(self):
        _, _, timeline = timeline_of([(4, play(2)), (4, play(3)), (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(2, 1, "unknown"), (3, 1, "win")])
        self.assertEqual(timeline.attempts[0].end_reason, "level_changed")

    def test_an_overlay_does_not_end_the_attempt(self):
        _, _, timeline = timeline_of([(3, play(2)), (2, ["NEW BLOCKER", "Level 2"]),
                                      (3, play(2)), (1, ["LEVEL FAILED"])])
        self.assertEqual(results(timeline), [(2, 1, "fail")])
        self.assertEqual(timeline.attempts[0].play_ms, 6000)
        self.assertEqual(timeline.attempts[0].segments, 2)

    def test_a_paid_continue_is_counted(self):
        _, _, timeline = timeline_of([(3, play(4)), (2, ["CONTINUE?"]), (3, play(4)),
                                      (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(4, 1, "win")])
        self.assertEqual(timeline.attempts[0].continues, 1)

    def test_a_declined_continue_is_a_fail(self):
        _, _, timeline = timeline_of([(3, play(4)), (2, ["CONTINUE?"]), (3, ["PLAY"])])
        self.assertEqual(results(timeline), [(4, 1, "fail")])
        self.assertEqual(timeline.attempts[0].end_reason, "continue_declined")

    def test_the_end_of_the_recording_leaves_the_attempt_open(self):
        _, _, timeline = timeline_of([(2, ["PLAY"]), (4, play(6))])
        self.assertEqual(results(timeline), [(6, 1, "open")])
        self.assertEqual(timeline.attempts[0].end_reason, "recording_ended")

    def test_a_short_play_stretch_is_reported_not_dropped(self):
        # Between two different screens, so it is not smoothed away as a misread.
        _, _, timeline = timeline_of([(2, ["PLAY"]), (0.5, play(1)), (2, ["SHOP"])])
        self.assertEqual(timeline.attempts, [])
        self.assertEqual([item.kind for item in timeline.items], ["short_play_ignored"])

    def test_a_result_seen_on_one_line_still_counts(self):
        _, _, timeline = timeline_of([(4, play(3)), (0.25, ["LEVEL COMPLETE!"]), (2, ["PLAY"])])
        self.assertEqual(results(timeline), [(3, 1, "win")])
        self.assertEqual(timeline.attempts[0].confidence, "medium")


class NoLevelsTest(unittest.TestCase):
    def test_a_game_without_levels_has_play_time_but_no_attempts(self):
        # B03: a hub app whose games are play screens; without "none" every game session
        # became "level 1, try N".
        from helpers import RULES_CONFIG, make_rules
        screens = RULES_CONFIG["screens"] + [
            {"name": "game", "text": ["^SCORE$"], "box": [0.0, 0.3, 1.0, 0.7]}]
        rules = make_rules(level={"none": True}, screens=screens, play_screens=["game"])
        steps = [(5, ["PLAY"]), (60, ["SCORE"]), (5, ["PLAY"]), (30, ["SCORE"])]
        _, _, timeline = timeline_of(steps, rules=rules)
        self.assertEqual(timeline.attempts, [])
        play = sum(run.duration_ms for run in timeline.runs if run.role == "play")
        self.assertEqual(play, 90000)

    def test_without_the_setting_the_same_recording_still_has_attempts(self):
        steps = [(5, ["PLAY"]), (60, ["Level 1"]), (5, ["PLAY"]), (30, ["Level 1"])]
        _, _, timeline = timeline_of(steps)
        self.assertEqual(len(timeline.attempts), 2)


class ResultShownAgainTest(unittest.TestCase):
    def test_a_result_shown_again_after_unrecognised_screens_is_the_same_result(self):
        # GD-02: win, 20 s of an ad that no rule names, the same win again, then level 2.
        _, _, timeline = timeline_of([(5, play(1)), (2, ["LEVEL COMPLETE!"]),
                                      (20, ["Install now"]), (1, ["LEVEL COMPLETE!"]),
                                      (5, play(2)), (1, ["LEVEL FAILED"])])
        self.assertEqual(results(timeline), [(1, 1, "win"), (2, 1, "fail")])
        self.assertLessEqual(timeline.attempts[0].play_ms, 5000)
        self.assertTrue(any("shown again" in item.detail for item in timeline.items))

    def test_the_gap_becomes_the_ad_screen_when_the_rules_have_one(self):
        _, _, timeline = timeline_of([(5, play(1)), (2, ["LEVEL COMPLETE!"]),
                                      (20, ["Install now"]), (1, ["LEVEL COMPLETE!"])])
        self.assertIn("ad", [run.screen for run in timeline.runs])

    def test_a_real_retry_with_play_in_between_still_counts(self):
        _, _, timeline = timeline_of([(5, play(1)), (1, ["LEVEL FAILED"]), (5, play(1)),
                                      (1, ["LEVEL FAILED"])])
        self.assertEqual(results(timeline), [(1, 1, "fail"), (1, 2, "fail")])


class LevelFlickerTest(unittest.TestCase):
    def test_a_level_label_misread_for_one_frame_does_not_hang_or_split(self):
        # GD-01: 13, 13, 15, 13, 13 on the same play screen used to loop forever.
        _, _, timeline = timeline_of([(2, play(13)), (0.25, play(15)), (2, play(13)),
                                      (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(13, 1, "win")])
        self.assertTrue(any("level label of 15" in item.detail for item in timeline.items))


class RecognisedAmongUnmatchedTest(unittest.TestCase):
    """In a game without levels a short screen that a rule recognised is not renamed to "no rule
    matched"; it only never decides anything. A levelled game smooths it away."""

    def screens(self, middle, seconds=0.75, **changes):
        changes.setdefault("level", {"none": True})
        _, _, timeline = timeline_of([(3, ["SHOP"]), (1, ["abc"]), (seconds, middle),
                                      (1, ["abc"]), (3, ["SHOP"])], rules=make_rules(**changes))
        return [(run.screen, run.duration_ms) for run in timeline.runs], timeline

    def test_a_short_ad_between_unmatched_stretches_keeps_its_time_and_is_marked(self):
        runs, timeline = self.screens(["ADVERTISEMENT"])
        self.assertEqual(runs, [("shop", 3000), ("other", 1000), ("ad", 750), ("other", 1000),
                                ("shop", 3000)])
        self.assertEqual([run.restored for run in timeline.runs],
                         [False, False, True, False, False])
        self.assertEqual((timeline.corrections, timeline.items), ([], []))

    def test_a_short_menu_stays_as_well_but_play_does_not(self):
        self.assertEqual(self.screens(["PLAY"])[0][2], ("home", 750))
        board = [{"name": "play", "text": ["^BOARD$"]}] + RULES_CONFIG["screens"]
        runs, timeline = self.screens(["BOARD"], screens=board)
        self.assertEqual(runs, [("shop", 3000), ("other", 2750), ("shop", 3000)])
        self.assertEqual(len(timeline.corrections), 1)

    def test_a_levelled_game_smooths_every_short_screen(self):
        for middle in (["ADVERTISEMENT"], ["PLAY"], ["CONTINUE?"], ["NEW BLOCKER"], play(2)):
            runs, timeline = self.screens(middle, level=RULES_CONFIG["level"])
            self.assertEqual(runs, [("shop", 3000), ("other", 2750), ("shop", 3000)])
            self.assertEqual(len(timeline.corrections), 1)

    def test_an_ad_blip_starts_no_ad_view(self):
        steps = [(1, ["PLAY"]), (3, ["abc"]), (0.5, ["ADVERTISEMENT"]), (3, ["abc"]),
                 (0.5, ["ADVERTISEMENT"]), (3, ["abc"]), (1, ["PLAY"])]
        real = [(1, ["PLAY"]), (10, ["ADVERTISEMENT"]), (1, ["abc"]), (0.5, ["SHOP"]),
                (1, ["abc"]), (10, ["ADVERTISEMENT"]), (1, ["PLAY"])]
        for level in ({"none": True}, RULES_CONFIG["level"]):
            for script, expected in ((steps, 0), (real, 1)):
                _, rules, timeline = timeline_of(script, rules=make_rules(level=level))
                self.assertEqual(ad_views(timeline, rules.default), expected)

    def test_a_short_screen_between_two_real_screens_is_still_smoothed(self):
        _, _, timeline = timeline_of([(3, ["PLAY"]), (0.75, ["ADVERTISEMENT"]), (3, ["PLAY"])],
                                     rules=make_rules(level={"none": True}))
        self.assertEqual([run.screen for run in timeline.runs], ["home"])

    def test_a_default_screen_the_rules_name_themselves_is_a_real_screen(self):
        # The author named the default screen by a rule, or gave it a role: it means something.
        named = RULES_CONFIG["screens"] + [{"name": "game", "text": ["^abc$"]}]
        for changes in ({"default": "game", "screens": named},
                        {"default": "game", "play_screens": ["play", "game"]}):
            runs, _ = self.screens(["ADVERTISEMENT"], **changes)
            self.assertEqual(runs, [("shop", 3000), ("game", 2750), ("shop", 3000)])


class NextLevelIsWinTest(unittest.TestCase):
    """The rules key "level": {"next_level_is_win": true}."""

    def rules(self, **changes):
        return make_rules(level=dict(RULES_CONFIG["level"], next_level_is_win=True), **changes)

    def test_the_next_level_opening_is_a_win_only_when_the_rules_say_so(self):
        steps = [(2, ["PLAY"]), (6, play(1)), (20, play(2)), (1, ["LEVEL COMPLETE!"])]
        _, _, timeline = timeline_of(steps, rules=self.rules())
        self.assertEqual(results(timeline), [(1, 1, "win"), (2, 1, "win")])
        first, second = timeline.attempts
        self.assertEqual((first.confidence, first.end_reason), ("medium", "next_level_opened"))
        self.assertIn("the next level opened", first.problems[0])
        self.assertIsNone(first.result_frame)
        self.assertEqual((second.confidence, second.problems), ("high", []))
        _, _, timeline = timeline_of(steps)
        self.assertEqual(results(timeline), [(1, 1, "unknown"), (2, 1, "win")])
        self.assertEqual((timeline.attempts[0].confidence, timeline.attempts[0].end_reason),
                         ("high", "level_changed"))

    def test_the_next_level_may_open_after_an_unrecognised_transition(self):
        _, _, timeline = timeline_of([(2, ["PLAY"]), (6, play(1)), (1, ["abc"]), (6, play(2)),
                                      (1, ["LEVEL FAILED"])], rules=self.rules())
        self.assertEqual(results(timeline), [(1, 1, "win"), (2, 1, "fail")])

    def test_a_jump_a_fall_a_menu_and_the_end_are_not_wins(self):
        for steps, expected in (
                ([(6, play(1)), (6, play(3))], [(1, 1, "unknown"), (3, 1, "open")]),
                ([(6, play(4)), (6, play(3))], [(4, 1, "unknown"), (3, 1, "open")]),
                ([(6, play(1)), (3, ["PLAY"]), (6, play(2))], [(1, 1, "unknown"), (2, 1, "open")]),
                ([(6, play(1)), (1, ["LEVEL FAILED"]), (6, play(2))],
                 [(1, 1, "fail"), (2, 1, "open")])):
            _, _, timeline = timeline_of([(2, ["PLAY"])] + steps, rules=self.rules())
            self.assertEqual(results(timeline), expected)

    def test_a_number_seen_too_briefly_or_taken_back_does_not_prove_a_win(self):
        # A label misread for a moment, or for longer than a flicker: the old level goes on.
        _, _, timeline = timeline_of([(2, ["PLAY"]), (6, play(1)), (0.5, play(2)),
                                      (3, ["PLAY"])], rules=self.rules())
        self.assertEqual(results(timeline), [(1, 1, "unknown")])
        _, _, timeline = timeline_of([(2, ["PLAY"]), (6, play(5)), (1, play(6)), (6, play(5)),
                                      (1, ["LEVEL FAILED"])], rules=self.rules())
        self.assertEqual(results(timeline), [(5, 1, "unknown"), (6, 1, "unknown"), (5, 2, "fail")])

    def test_a_misread_number_just_before_the_level_ends_is_not_a_win(self):
        # Level 5 is read as 6 for its last second, then failed or left, and played again.
        for ending, result in (([(1, ["LEVEL FAILED"])], "fail"), ([(3, ["PLAY"])], "unknown")):
            _, _, timeline = timeline_of(
                [(2, ["PLAY"]), (10, play(5)), (1, play(6))] + ending
                + [(10, play(5)), (1, ["LEVEL FAILED"])], rules=self.rules())
            self.assertEqual(results(timeline),
                             [(5, 1, "unknown"), (6, 1, result), (5, 2, "fail")])

    def test_an_older_level_replayed_after_the_next_one_was_won_keeps_its_win(self):
        _, _, timeline = timeline_of(
            [(2, ["PLAY"]), (10, play(5)), (10, play(6)), (1, ["LEVEL COMPLETE!"]),
             (3, ["PLAY"]), (10, play(5)), (1, ["LEVEL FAILED"])], rules=self.rules())
        self.assertEqual(results(timeline), [(5, 1, "win"), (6, 1, "win"), (5, 2, "fail")])

    def test_an_open_continue_offer_before_the_next_level_is_not_a_win(self):
        _, _, timeline = timeline_of([(2, ["PLAY"]), (6, play(1)), (2, ["CONTINUE?"]),
                                      (6, play(2)), (1, ["LEVEL COMPLETE!"])], rules=self.rules())
        self.assertEqual(results(timeline), [(1, 1, "unknown"), (2, 1, "win")])

    def test_a_level_number_that_was_only_assumed_proves_nothing(self):
        # The second level shows its number for a moment only; its attempt has none.
        screens = make_rules_screens_with_timer()
        _, _, timeline = timeline_of([(2, ["PLAY"]), (6, play(1)), (0.5, play(2)),
                                      (3, ["PLAY"]), (6, ["1:30"]), (1, ["LEVEL COMPLETE!"])],
                                     rules=self.rules(screens=screens))
        self.assertEqual([a.result for a in timeline.attempts], ["unknown", "win"])

    def test_the_next_level_starts_its_own_window(self):
        # What was seen in the won level (a banner, a booster) is not part of the next one.
        _, _, timeline = timeline_of([(2, ["PLAY"]), (6, play(1)), (1, ["abc"]), (6, play(2)),
                                      (1, ["LEVEL COMPLETE!"])], rules=self.rules())
        self.assertEqual([a.window_start.ms for a in timeline.attempts], [2000, 8000])


class ResultAfterAdTest(unittest.TestCase):
    def test_a_result_seen_again_after_an_ad_does_not_stretch_the_attempt(self):
        # The win screen, a long ad, the same win screen again.
        _, _, timeline = timeline_of([(5, play(34)), (2, ["LEVEL COMPLETE!"]),
                                      (60, ["ADVERTISEMENT"]), (2, ["LEVEL COMPLETE!"]),
                                      (2, ["PLAY"]), (4, play(35)), (1, ["LEVEL FAILED"])])
        self.assertEqual(results(timeline), [(34, 1, "win"), (35, 1, "fail")])
        first = timeline.attempts[0]
        self.assertLess(first.result_end.session_ms, 7500)

    def test_a_banner_read_twice_in_a_row_still_extends_the_result(self):
        _, _, timeline = timeline_of([(5, play(34)), (2, ["LEVEL COMPLETE!"]),
                                      (0.5, ["LEVEL COMPLETE"]), (2, ["LEVEL COMPLETE!"])])
        self.assertEqual(len(timeline.attempts), 1)
        self.assertGreaterEqual(timeline.attempts[0].result_end.session_ms, 9000)


class RecordingEdgeTest(unittest.TestCase):
    def test_a_recording_that_starts_mid_level_flags_the_first_attempt(self):
        _, _, timeline = timeline_of([(3, play(34)), (1, ["LEVEL COMPLETE!"]), (2, ["PLAY"]),
                                      (4, play(35)), (1, ["LEVEL FAILED"])])
        self.assertEqual(results(timeline), [(34, 1, "win"), (35, 1, "fail")])
        self.assertEqual(timeline.attempts[0].confidence, "medium")
        self.assertIn("starts in the middle", timeline.attempts[0].problems[0])
        self.assertEqual(timeline.attempts[1].confidence, "high")
        self.assertEqual([item.kind for item in timeline.items], ["attempt_cut_by_recording"])

    def test_a_recording_that_starts_on_a_menu_flags_nothing(self):
        _, _, timeline = timeline_of([(2, ["PLAY"]), (3, play(34)), (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(timeline.attempts[0].confidence, "high")
        self.assertEqual(timeline.items, [])


class StateMachineTest(unittest.TestCase):
    def test_impossible_win_right_after_a_fail_is_rejected(self):
        _, _, timeline = timeline_of([(4, play(2)), (1, ["LEVEL FAILED"]), (1, ["ADVERTISEMENT"]),
                                      (0.5, ["LEVEL COMPLETE!"]), (1, ["ADVERTISEMENT"]),
                                      (4, play(2)), (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(2, 1, "fail"), (2, 2, "win")])
        correction = [c for c in timeline.corrections if c.observed == "complete"]
        self.assertEqual(len(correction), 1)
        self.assertEqual(correction[0].corrected, "ad")
        self.assertEqual(correction[0].start.ms, 6000)
        kinds = [(item.kind, item.severity) for item in timeline.items]
        self.assertIn(("state_correction", "problem"), kinds)

    def test_the_same_banner_read_twice_is_one_result(self):
        _, _, timeline = timeline_of([(4, play(2)), (1, ["LEVEL COMPLETE!"]), (0.5, ["???"]),
                                      (1, ["LEVEL COMPLETE!"]), (2, ["PLAY"])])
        self.assertEqual(results(timeline), [(2, 1, "win")])
        self.assertEqual(timeline.attempts[0].result_end.ms, 6250)

    def test_unreadable_play_before_a_result_is_kept_as_an_attempt(self):
        _, _, timeline = timeline_of([(2, ["PLAY"]), (3, ["?!"]), (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(1, 1, "win")])
        self.assertEqual(timeline.attempts[0].play_ms, 3000)
        self.assertEqual(timeline.attempts[0].level_source, "counted")

    def test_a_result_with_nothing_before_it_is_kept_with_low_confidence(self):
        _, _, timeline = timeline_of([(1, ["LEVEL COMPLETE!"]), (2, ["PLAY"])])
        self.assertEqual(len(timeline.attempts), 1)
        self.assertEqual(timeline.attempts[0].result, "win")
        self.assertEqual(timeline.attempts[0].play_ms, 0)
        self.assertEqual(timeline.attempts[0].confidence, "low")
        self.assertIn("result_without_play", [item.kind for item in timeline.items])


class LevelTest(unittest.TestCase):
    def test_levels_are_carried_when_the_label_is_missing(self):
        play_without_label = ["1:30"]
        rules = make_rules(screens=make_rules_screens_with_timer())
        _, _, timeline = timeline_of([
            (3, play(3)), (1, ["LEVEL COMPLETE!"]), (2, ["PLAY"]),
            (3, play_without_label), (1, ["LEVEL FAILED"]), (2, ["PLAY"]),
            (3, play_without_label), (1, ["LEVEL COMPLETE!"])], rules=rules)
        self.assertEqual(results(timeline), [(3, 1, "win"), (4, 1, "fail"), (4, 2, "win")])
        self.assertEqual([a.level_source for a in timeline.attempts], ["label", "carried", "carried"])

    def test_levels_are_counted_by_wins_when_no_label_is_ever_shown(self):
        rules = make_rules(screens=make_rules_screens_with_timer(), level={"first_level": 1})
        no_label = ["1:30"]
        _, _, timeline = timeline_of([
            (3, no_label), (1, ["LEVEL COMPLETE!"]), (2, ["PLAY"]),
            (3, no_label), (1, ["LEVEL FAILED"]), (2, ["PLAY"]),
            (3, no_label), (1, ["LEVEL COMPLETE!"]), (2, ["PLAY"]),
            (3, no_label), (1, ["LEVEL COMPLETE!"])], rules=rules)
        self.assertEqual([a.level for a in timeline.attempts], [1, 2, 2, 3])
        self.assertEqual({a.level_source for a in timeline.attempts}, {"counted"})

    def test_a_repaired_level_label_lowers_confidence(self):
        _, _, timeline = timeline_of([(3, ["Level 1O"]), (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(10, 1, "win")])
        self.assertEqual(timeline.attempts[0].confidence, "medium")


class SessionTest(unittest.TestCase):
    def test_an_attempt_continues_across_contiguous_files(self):
        _, _, timeline = timeline_of(
            [(2, ["PLAY"]), (3, play(2))], [(3, play(2)), (1, ["LEVEL COMPLETE!"])],
            recorded=["2026-01-15T12:00:00Z", "2026-01-15T12:00:05Z"])
        self.assertEqual(results(timeline), [(2, 1, "win")])
        self.assertEqual(timeline.attempts[0].play_ms, 6000)
        self.assertEqual(timeline.attempts[0].end.video, "v2")
        boundary = [item for item in timeline.items if item.kind == "recording_boundary"]
        self.assertEqual(len(boundary), 1)
        # home, play in v1, play in v2, result: runs never span files
        self.assertEqual(len(timeline.runs), 4)

    def test_a_long_pause_between_files_ends_the_attempt(self):
        _, _, timeline = timeline_of(
            [(2, ["PLAY"]), (3, play(2))], [(3, play(2)), (1, ["LEVEL COMPLETE!"])],
            recorded=["2026-01-15T12:00:00Z", "2026-01-15T12:10:00Z"])
        self.assertEqual(results(timeline), [(2, 1, "open"), (2, 2, "win")])

    def test_an_unknown_pause_keeps_the_attempt_but_lowers_confidence(self):
        _, _, timeline = timeline_of([(2, ["PLAY"]), (3, play(2))],
                                     [(3, play(2)), (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(results(timeline), [(2, 1, "win")])
        self.assertEqual(timeline.attempts[0].confidence, "medium")


class WindowTest(unittest.TestCase):
    def test_the_window_starts_after_the_last_menu(self):
        _, _, timeline = timeline_of([(2, ["PLAY"]), (1, ["SHOP"]), (2, ["PLAY"]),
                                      (1, ["NEW BOOSTER", "Level 1"]), (3, play(1)),
                                      (1, ["LEVEL COMPLETE!"])])
        self.assertEqual(timeline.attempts[0].window_start.ms, 5000)


def make_rules_screens_with_timer():
    """The test screens plus a play rule that recognises play by its timer."""
    screens = [dict(screen) for screen in RULES_CONFIG["screens"]]
    screens.append({"name": "play", "text": ["^\\d:\\d\\d$"], "box": [0.3, 0.1, 0.7, 0.15]})
    return screens


class ClassicRulesTest(unittest.TestCase):
    """The 0.1.0 rules file must still work, with the same results as 0.1.0."""

    def test_classic_script(self):
        rules = load_rules(os.path.join(ROOT, "tests", "fixtures", "classic", "rules.json"))
        scan = load_script([(2, ["PLAY"]), (5, ["Level 1"]), (1, ["LEVEL COMPLETE!", "Level 1"]),
                            (4, ["Level 2"]), (1, ["LEVEL FAILED"]), (3, ["Level 2"]),
                            (1, ["LEVEL COMPLETE!"])], step_ms=500)
        classify_frames(scan.frames, rules)
        timeline = build_timeline(scan, rules)
        self.assertEqual(results(timeline), [(1, 1, "win"), (2, 1, "fail"), (2, 2, "win")])
        self.assertEqual(timeline.attempts[0].play_ms, 5000)


if __name__ == "__main__":
    unittest.main()
