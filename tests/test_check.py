"""check: contradictions are "wrong", doubtful places are questions, correct answers are silent."""
import contextlib
import io
import json
import os
import random
import re
import tempfile
import unittest

from answer_scans import (answers_of, balance, change, level, scan_of, stretch, write_scan)

from gamedecon.check import check, check_boards, check_looked, find_all, settle
from gamedecon.findings import (LOOK, WRONG, Book, all_places_lines, finding_lines,
                                look_command)

# A small game: a hub, levels with a number, coins and a word that always stands there, a
# result screen, and an ad with its own texts.


def play(number, coins):
    return ["Level %d @50,13" % number, "Best score @20,13", "%d @88,7" % coins]


def result(number, coins):
    return play(number, coins) + ["You earned a lot @50,30", "Continue playing @50,78"]


HUB = ["Daily rewards @50,20", "Trophy road @50,60"]
AD = ["Big sale tonight @50,40", "Install @50,80"]

SESSION = [(10, HUB), (30, play(1, 1000)), (5, result(1, 1000)), (20, AD),
           (10, HUB + ["1100 @88,7"]), (30, play(2, 1100)), (5, result(2, 1100)),
           (10, HUB + ["1250 @88,7"]),
           (30, play(3, 1250)), (5, result(3, 1250)), (10, HUB + ["1400 @88,7"])]
# starts: hub 0, L1 10-40, result 40-45, ad 45-65, hub 65-75, L2 75-105, result 105-110,
#         hub 110-120, L3 120-150, result 150-155, hub 155-165


def session_answers(**changes):
    parts = dict(
        levels=[level(1, 10, 40, reward={"coins": 100}), level(2, 75, 105, reward={"coins": 150}),
                level(3, 120, 150, reward={"coins": 150})],
        ads=[stretch(45, 65)],
        breaks=[stretch(0, 10, what="menu"), stretch(40, 45, what="result"),
                stretch(65, 75, what="menu"), stretch(105, 110, what="result"),
                stretch(110, 120, what="menu"), stretch(150, 155, what="result"),
                stretch(155, 165, what="menu")],
        currencies=[balance("coins", (11, 1000), (160, 1400))],
        money=[change(66, 1000, 1100, "level_reward", level=0),
               change(111, 1100, 1250, "level_reward", level=1),
               change(156, 1250, 1400, "level_reward", level=2)])
    parts.update(changes)
    return parts


def found(scan, parts, group=None):
    """The kinds and places of all findings but the one about never having looked."""
    findings = find_all(scan, answers_of(scan, **parts), "out")
    return [one for one in findings if one.kind != "nothing-looked-at"
            and group in (None, one.group)]


def ids(findings):
    return [one.id for one in findings]


class CorrectAnswers(unittest.TestCase):
    def test_correct_answers_raise_nothing(self):
        self.assertEqual(ids(found(scan_of(SESSION), session_answers())), [])

    def test_empty_answers_do_not_crash(self):
        findings = found(scan_of(SESSION), {})
        self.assertIn("unexplained-v1-0-165", ids(findings))
        self.assertIn("level-missed", [one.kind for one in found(scan_of(SESSION), {})])


class Contradictions(unittest.TestCase):
    def setUp(self):
        self.scan = scan_of(SESSION)

    def wrong(self, **changes):
        return ids(found(self.scan, session_answers(**changes), WRONG))

    def test_overlaps(self):
        levels = session_answers()["levels"]
        levels[1]["start_s"] = 35
        kinds = " ".join(self.wrong(levels=levels))
        self.assertIn("levels-overlap-v1-35-40", kinds)
        self.assertIn("ads-overlap-v1-50-60", self.wrong(ads=[stretch(45, 65), stretch(50, 60)]))
        self.assertIn("ad-in-break-v1-40-45", self.wrong(ads=[stretch(38, 65)]))

    def test_playing_without_levels_cannot_lie_inside_a_level(self):
        inside = session_answers()["levels"][0]
        breaks = session_answers().get("breaks", []) + [
            {"what": "play", "start_s": inside["start_s"] + 1, "end_s": inside["end_s"] - 1}]
        self.assertTrue(any("play-in-level" in one for one in self.wrong(breaks=breaks)))
        # ... but for another game, when the level went on after it.
        breaks[-1]["game"] = "Farm"
        self.assertEqual(self.wrong(breaks=breaks), [])

    def test_a_level_cannot_end_in_an_ad_or_in_its_result(self):
        levels = session_answers()["levels"]
        levels[0]["end_s"] = 55
        self.assertIn("level-ends-in-ad-v1-55", self.wrong(levels=levels))
        levels = session_answers()["levels"]
        levels[1]["end_s"], levels[1]["result_s"] = 109, 105.5
        self.assertIn("end-after-result-v1-105.5-109", self.wrong(levels=levels))

    def test_the_money_chain(self):
        money = session_answers()["money"]
        del money[1]
        self.assertIn("money-chain-coins-1100-1250-v1-66-156", self.wrong(money=money))
        money = session_answers()["money"]
        money[2]["after"] = 1410
        self.assertIn("money-chain-coins-1410-1400-v1-156-160", self.wrong(money=money))
        # A popup can promise more than the balance gets, so the level's own number is asked.
        asked = found(self.scan, session_answers(money=money), LOOK)
        self.assertIn("reward-differs-coins-150-160-v1-150-156", ids(asked))

    def test_an_unsure_balance_is_asked_not_called_wrong(self):
        money = session_answers()["money"]
        money[2].update(after=1410, sure=False)
        findings = found(self.scan, session_answers(money=money))
        self.assertEqual([one for one in findings if one.group == WRONG], [])
        self.assertIn("money-chain", [one.kind for one in findings])

    def test_a_first_balance_read_late_fits_the_change_before(self):
        currencies = [balance("coins", (70, 1100), (160, 1400))]
        self.assertEqual(self.wrong(currencies=currencies), [])

    def test_money_and_boosters_belong_to_their_level(self):
        money = session_answers()["money"]
        money[0]["level"] = 1
        self.assertIn("money-outside-level-coins-100-2-v1-66", self.wrong(money=money))
        boosters = [{"name": "Hammer", "type": "Gameplay", "first_level": 2}]
        uses = [{"name": "Hammer", "at_s": 80, "level": 0}]
        self.assertEqual(sorted(self.wrong(boosters=boosters, booster_uses=uses)),
                         ["use-outside-level-hammer-1-v1-80"])
        uses = [{"name": "Hammer", "at_s": 20, "level": 0}]
        self.assertEqual(self.wrong(boosters=boosters, booster_uses=uses),
                         ["use-before-first-level-hammer-1-2-v1-20"])

    def test_a_board_is_counted_in_its_level(self):
        levels = session_answers()["levels"]
        levels[0]["board"] = {"at_s": 50, "cols": 3, "rows": 3, "missing": 5, "empty": 6}
        self.assertEqual(sorted(self.wrong(levels=levels)),
                         ["board-cells-v1-50", "board-in-ad-v1-50", "board-outside-level-v1-50"])


class LevelNumbers(unittest.TestCase):
    def setUp(self):
        self.scan = scan_of(SESSION)

    def asked(self, **changes):
        return found(self.scan, session_answers(**changes), LOOK)

    def test_a_wrong_number_contradicts_the_order_and_the_screen(self):
        levels = session_answers()["levels"]
        levels[2]["level"] = 6
        kinds = [one.kind for one in self.asked(levels=levels)]
        self.assertIn("level-up", kinds)
        self.assertIn("level-label", kinds)

    def test_all_numbers_shifted(self):
        levels = session_answers()["levels"]
        for one in levels:
            one["level"] += 1
        self.assertIn("level-numbers-shifted", [one.kind for one in self.asked(levels=levels)])

    def test_a_missed_level_is_found_by_its_label(self):
        parts = session_answers()
        parts["levels"].pop(1)
        parts["breaks"].append(stretch(75, 105, what="menu"))
        parts["money"][1].update(why="gain")
        del parts["money"][1]["level"]
        parts["money"][2]["level"] = 1
        missed = [one for one in self.asked(**parts) if one.kind == "level-missed"]
        self.assertEqual([one.start_ms for one in missed], [75000])

    def test_what_happens_again_and_again_is_asked_once(self):
        script = [(10, play(1, 1000)) for _ in range(5)]
        levels = [level(1, 10 * n, 10 * n + 9.75) for n in range(5)]
        kinds = [one.kind for one in found(scan_of(script), dict(levels=levels))]
        self.assertEqual(kinds.count("level-repeats"), 1)

    def test_levels_played_between_two_recordings_are_no_jump(self):
        scan = scan_of([(20, play(1, 1000))], [(20, play(5, 1000))])
        levels = [level(1, 0, 20), level(5, 0, 20, video="v2")]
        self.assertEqual(found(scan, dict(levels=levels)), [])


class Values(unittest.TestCase):
    def test_a_misread_balance_is_shown_with_what_the_screen_reads(self):
        parts = session_answers()
        parts["money"][0]["after"] = parts["money"][1]["before"] = 1180
        parts["levels"][0]["reward"] = {"coins": 180}
        parts["levels"][1]["reward"] = {"coins": 70}
        asked = found(scan_of(SESSION), parts)
        self.assertEqual(ids(asked), ["value-differs-coins-1180-1100-v1-66"])
        self.assertIn("reads 1100", asked[0].text)

    def test_a_missed_change_is_seen_at_the_place_of_the_counter(self):
        script = SESSION[:-1] + [(5, HUB + ["1400 @88,7"]), (5, HUB + ["1300 @88,7"]),
                                 (5, HUB + ["1400 @88,7"])]
        asked = found(scan_of(script), session_answers())
        self.assertEqual(ids(asked), ["balance-not-answered-coins-1300-v1-160-165"])

    def test_an_unreadable_counter_is_one_question(self):
        levels = session_answers()["levels"]
        for one in levels:
            one.update(moves_start=20, moves_left=3)
        asked = found(scan_of(SESSION), session_answers(levels=levels))
        self.assertEqual([one.kind for one in asked], ["value-not-read"])
        self.assertIn("6 answered values", asked[0].text)
        self.assertTrue(asked[0].command.endswith("--at 10,40,75,105,120,150"))

    def test_the_first_balance_must_come_before_the_first_win(self):
        parts = session_answers(money=[], currencies=[balance("stars", (78, 1), (160, 3))])
        for one in parts["levels"]:
            del one["reward"]
        self.assertIn("first-balance-late-stars-1-v1-10-15", ids(found(scan_of(SESSION), parts)))


class Ads(unittest.TestCase):
    def test_a_level_that_ends_right_after_an_ad(self):
        # The board, an ad over it, the board again for a moment, then the result.
        script = [(30, play(1, 1000)), (20, AD), (2, play(1, 1000)), (5, result(1, 1000)),
                  (20, play(2, 1000))]
        parts = dict(levels=[level(1, 0, 52), level(2, 57, 77)], ads=[stretch(30, 50)],
                     breaks=[stretch(52, 57, what="result")])
        asked = found(scan_of(script), parts)
        self.assertEqual(ids(asked), ["end-after-ad-52-v1-24-30"])
        self.assertIn("at the latest at 30 s", asked[0].text)

    def test_an_ad_in_the_middle_of_a_level_is_fine(self):
        script = [(30, play(1, 1000)), (20, AD), (15, play(1, 1000)), (5, result(1, 1000))]
        parts = dict(levels=[level(1, 0, 65)], ads=[stretch(30, 50)],
                     breaks=[stretch(65, 70, what="result")])
        self.assertEqual(found(scan_of(script), parts), [])

    def test_the_game_between_two_ads_answered_as_one(self):
        script = [(20, play(1, 1000)), (15, AD), (4, result(1, 1000)),
                  (15, ["Paint your wall @40,40"]), (6, result(1, 1000)), (8, HUB)]
        parts = dict(levels=[level(1, 0, 20)], ads=[stretch(20, 54)],
                     breaks=[stretch(54, 60, what="result"), stretch(60, 68, what="menu")])
        self.assertEqual(ids(found(scan_of(script), parts)), ["ad-shows-game-v1-35-39"])

    def test_a_notification_over_an_ad_is_not_the_game(self):
        note = ["Coins are waiting @50,10", "Come back soon @40,12"]
        script = [(20, play(1, 1000) + note), (20, play(1, 1000)), (10, AD), (5, AD + note),
                  (10, AD), (20, play(1, 1000) + note)]
        parts = dict(levels=[level(1, 0, 85)], ads=[stretch(40, 65)])
        self.assertEqual(found(scan_of(script), parts), [])

    def test_a_silent_ad_that_is_answered_too_late(self):
        script = [(30, play(1, 1000)), (7, []), (10, AD), (20, play(1, 1000))]
        parts = dict(levels=[level(1, 0, 67)], ads=[stretch(37, 47)])
        self.assertEqual(ids(found(scan_of(script), parts)), ["ad-start-v1-30-37"])

    def test_an_ad_that_goes_on_after_its_answered_end(self):
        script = [(30, play(1, 1000)), (20, AD), (10, HUB)]
        parts = dict(levels=[level(1, 0, 30)], ads=[stretch(30, 44)],
                     breaks=[stretch(44, 60, what="menu")])
        self.assertIn("ad-end-v1-44-50", ids(found(scan_of(script), parts)))

    def test_something_unanswered_covers_a_level(self):
        script = [(20, play(1, 1000)), (12, ["Another app @50,50"]), (20, play(1, 1000))]
        self.assertEqual(ids(found(scan_of(script), dict(levels=[level(1, 0, 52)]))),
                         ["level-covered-v1-20-32"])

    def test_an_ad_answered_as_a_popup(self):
        parts = session_answers(ads=[])
        parts["breaks"].append(stretch(45, 65, what="popup"))
        self.assertIn("ad-in-break-v1-45-65", ids(found(scan_of(SESSION), parts)))

    def test_an_ad_without_any_known_word_answered_as_a_menu(self):
        script = [part if part[1] is not AD else (20, ["Big sale tonight @50,40"])
                  for part in SESSION]
        parts = session_answers(ads=[])
        parts["breaks"].append(stretch(45, 65, what="menu"))
        self.assertIn("strange-break-v1-45-65", ids(found(scan_of(script), parts)))


class Seen(unittest.TestCase):
    def setUp(self):
        self.scan = scan_of([(60, play(1, 1000))])
        self.answers = answers_of(self.scan, levels=[level(1, 2, 58)])

    def kinds(self, looked):
        book = Book("out", self.scan)
        check_looked(self.answers, self.scan, looked, book)
        return ids(book.finish())

    def test_nothing_was_looked_at_is_said_once(self):
        self.assertEqual(self.kinds(None), ["nothing-looked-at-v1-0"])

    def test_blind_spots_and_edges(self):
        whole = [(ms, True) for ms in range(0, 60000, 5000)]
        self.assertEqual(self.kinds({"v1": whole}),
                         ["edge-not-looked-level-start-v1-2", "edge-not-looked-level-end-v1-58"])
        edges = [(2000, True), (57000, True)]
        self.assertEqual(self.kinds({"v1": whole + edges}), [])
        self.assertEqual(self.kinds({"v1": whole[:4] + whole[9:] + edges}),
                         ["not-looked-v1-15-45"])

    def test_a_cut_out_does_not_show_an_edge(self):
        whole = [(ms, True) for ms in range(0, 60000, 5000)]
        cut_outs = [(2000, False), (58000, False)]
        self.assertEqual(len(self.kinds({"v1": whole + cut_outs})), 2)

    def test_edges_nobody_saw_are_one_command(self):
        book = Book("out", self.scan)
        check_looked(self.answers, self.scan, {"v1": [(ms, True) for ms in range(0, 60000, 5000)]},
                     book)
        lines = finding_lines(book.finish(), "out")
        self.assertEqual(lines[-1].strip(), "gamedecon look --out out --edges unseen")

    def test_boards_are_drawn_as_they_are_answered(self):
        board = {"at_s": 5, "cols": 4, "rows": 5, "box": [0.1, 0.3, 0.9, 0.8]}
        answers = answers_of(self.scan, levels=[level(1, 2, 58, board=board)])

        def kinds(drawn):
            book = Book("out", self.scan)
            check_boards(answers, drawn, book)
            return [one.kind for one in book.finish()]

        self.assertEqual(kinds({}), ["board-not-drawn"])
        same = {"cols": 4, "rows": 5, "box": [0.1, 0.3, 0.9, 0.8]}
        self.assertEqual(kinds({"v1@5000": same}), [])
        self.assertEqual(kinds({"v1@5000": dict(same, rows=6)}), ["board-changed"])

    def test_pieces_without_a_grid_need_no_drawing(self):
        board = {"at_s": 5, "colors": 4, "objects": 30, "empty": 2, "missing": 1}
        answers = answers_of(self.scan, levels=[level(1, 2, 58, board=board)])
        kinds = [one.kind for one in find_all(self.scan, answers, "out")]
        self.assertFalse([kind for kind in kinds if kind.startswith("board")])


class Settling(unittest.TestCase):
    def test_ids_do_not_depend_on_other_entries(self):
        scan, parts = scan_of(SESSION), session_answers()
        parts["levels"][2]["level"] = 6
        before = set(ids(found(scan, parts)))
        parts["levels"] = [dict(one) for one in parts["levels"]]
        parts["ads"].insert(0, stretch(41, 41.5))
        self.assertTrue(before <= set(ids(found(scan, parts))))

    def test_settled_silences_a_question_but_nothing_wrong(self):
        scan, parts = scan_of(SESSION), session_answers()
        parts["levels"][2]["level"] = 6
        parts["money"][2]["after"] = 1410
        name = next(one.id for one in found(scan, parts) if one.kind == "level-up")
        parts["settled"] = [{"id": name, "why": "the game skips"},
                            {"id": "money-chain-coins-1410-1400-v1-156-160", "why": "no"},
                            {"id": "ad-start-v1-3", "why": "old"}]
        answers = answers_of(scan, **parts)
        wrong, asked, settled, idle = settle(find_all(scan, answers, "out"), answers)
        self.assertIn("money-chain-coins-1410-1400-v1-156-160", ids(wrong))
        self.assertNotIn(name, ids(asked))
        self.assertEqual([(one.id, why) for one, why in settled], [(name, "the game skips")])
        self.assertEqual(idle, ["money-chain-coins-1410-1400-v1-156-160", "ad-start-v1-3"])

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as folder:
            write_scan(folder, SESSION)
            path = os.path.join(folder, "answers.json")

            def run(parts):
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(parts, handle)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = check(folder, path)
                with open(os.path.join(folder, "check.json"), encoding="utf-8") as handle:
                    return code, output.getvalue(), json.load(handle)

            parts = session_answers()
            code, printed, data = run(parts)
            self.assertEqual((code, [one["id"] for one in data["look"]]),
                             (1, ["nothing-looked-at-v1-0"]))
            parts["settled"] = [{"id": "nothing-looked-at-v1-0", "why": "looked by hand"}]
            code, printed, data = run(parts)
            self.assertEqual((code, data["wrong"], data["look"]), (0, [], []))
            self.assertEqual(data["settled"][0]["why"], "looked by hand")
            parts["money"][2]["after"] = 1410
            code, printed, data = run(parts)
            self.assertEqual(code, 1)
            self.assertIn("Wrong (", printed)
            self.assertIn("gamedecon look --out", data["wrong"][0]["command"])


class NothingFalse(unittest.TestCase):
    """What can be true in some game is never called wrong, because that cannot be settled."""

    def setUp(self):
        self.scan = scan_of([(200, HUB)])

    def wrong(self, **parts):
        return ids(found(self.scan, parts, WRONG))

    def asked(self, **parts):
        return ids(found(self.scan, parts, LOOK))

    def test_a_booster_in_an_old_level_played_again(self):
        parts = dict(levels=[level(20, 10, 50), level(8, 60, 90)],
                     boosters=[{"name": "Hammer", "first_level": 20}],
                     booster_uses=[{"name": "Hammer", "at_s": 70, "level": 1}])
        self.assertEqual(self.wrong(**parts), [])
        parts["levels"].reverse()
        parts["levels"][0].update(start_s=5, end_s=9.5)
        parts["booster_uses"] = [{"name": "Hammer", "at_s": 7, "level": 0}]
        self.assertEqual(self.wrong(**parts), ["use-before-first-level-hammer-8-20-v1-7"])
        parts["boosters"][0]["or_earlier"] = True
        self.assertEqual(self.wrong(**parts), [])

    def test_a_blocker_in_a_stage_of_an_event(self):
        board = {"at_s": 65, "cols": 5, "rows": 5, "box": [0.1, 0.1, 0.9, 0.9],
                 "blockers": {"Crate": 3}}
        parts = dict(blockers=[{"name": "Crate", "first_level": 40}], levels=[
            level(39, 10, 50), level(2, 60, 90, label="Event 2", board=board)])
        self.assertEqual(self.wrong(**parts), [])

    def test_a_level_that_is_left_ends_in_its_menu(self):
        parts = dict(levels=[level(3, 5, 41, "quit")], breaks=[stretch(35, 51, what="menu")])
        self.assertEqual(self.wrong(**parts), [])
        self.assertIn("level-ends-in-break-v1-41", self.asked(**parts))

    def test_a_first_balance_after_two_quick_changes(self):
        currencies = [balance("coins", (6, 1200), (190, 1200))]
        money = [change(5, 1000, 1100), change(6, 1100, 1200)]
        self.assertEqual(self.wrong(currencies=currencies, money=money), [])

    def test_sums_of_a_script(self):
        money = [change(20, 0.1, 0.1 + 0.2), change(40, 0.3, 0.5)]
        currencies = [balance("cash", (0, 0.1), (190, 0.5))]
        for one in money:
            one["currency"] = "cash"
        self.assertEqual(self.wrong(currencies=currencies, money=money), [])

    def test_shortened_balances(self):
        # Shown as 1.14K, so 1052 were added but only 1051 can be seen.
        script = [(20, ["89 @88,7"]), (10, ["1.14K @88,7"]), (20, ["1.62K @88,7"])]
        parts = dict(levels=[level(1, 0, 19, reward={"coins": 1052}),
                             level(2, 31, 32, reward={"coins": 483})],
                     currencies=[balance("coins", (0, 89), (40, 1620))],
                     money=[change(20, 89, 1140, "level_reward", level=0),
                            change(33, 1140, 1620, "level_reward", level=1)])
        kinds = [one.kind for one in found(scan_of(script), parts)]
        self.assertNotIn("reward-differs", kinds)
        exact = [(seconds, [text.replace("1.14K", "1140").replace("1.62K", "1620")
                            for text in texts]) for seconds, texts in script]
        kinds = [one.kind for one in found(scan_of(exact), parts)]
        self.assertEqual(kinds.count("reward-differs"), 2)

    def test_a_payment_is_wrong_only_in_the_time_of_another_level(self):
        parts = dict(levels=[level(1, 10, 40, continues=1), level(2, 80, 120)],
                     currencies=[balance("coins", (0, 1000), (190, 100))],
                     money=[change(60, 1000, 100, "continue", level=0)])
        self.assertEqual(self.wrong(**parts), [])
        self.assertIn("money-outside-level-coins--900-1-v1-60", self.asked(**parts))
        parts["money"][0]["at_s"] = 90
        self.assertEqual(len(self.wrong(**parts)), 1)


class OtherAnswersOtherQuestions(unittest.TestCase):
    """A settled question must not hide a different mistake at the same place."""

    def test_the_claimed_value_is_in_the_id(self):
        def asked(value):
            parts = session_answers()
            parts["money"][0]["after"] = parts["money"][1]["before"] = value
            return [one.id for one in found(scan_of(SESSION), parts)
                    if one.kind == "value-differs"]

        self.assertEqual(len(asked(1180)), 1)
        self.assertNotEqual(asked(1180), asked(1190))

    def test_a_group_comes_back_when_a_member_is_added(self):
        scan = scan_of([(200, HUB)])

        def asked(numbers):
            levels = [level(number, 10 * n, 10 * n + 9.75) for n, number in enumerate(numbers)]
            return set(one.id for one in found(scan, dict(levels=levels)) if one.kind == "level-up")

        one, three, four = asked([1, 3, 4]), asked([1, 3, 6, 9]), asked([1, 3, 6, 9, 20])
        self.assertEqual([len(ids) for ids in (one, three, four)], [1, 1, 1])
        self.assertEqual(len(one | three | four), 3)
        self.assertNotEqual(three, asked([1, 3, 6, 10]))

    def test_two_questions_never_share_an_id(self):
        def asked(texts):
            book = Book("out", scan_of([(60, HUB)]))
            for text in texts:
                book.add(LOOK, "kind", text, 5000, about="coins", says=(5,))
            return ids(book.finish())

        both = asked(["One.", "Two."])
        self.assertEqual(len(set(both)), 2)
        self.assertEqual(asked(["One.", "One."]), asked(["Two."]))
        # What was settled for one alone is not settled for the other beside it, and back.
        self.assertFalse(set(both) & set(asked(["One."])))


class Results(unittest.TestCase):
    """What follows a level against its answered result."""

    def setUp(self):
        self.script = [(5, HUB)]
        self.levels, self.breaks = [], [stretch(0, 5, what="menu")]
        for number in (7, 8, 9, 10):
            start = 5 + 40 * (number - 7)
            self.script += [(30, play(number, 1000)), (4, result(number, 1000)), (6, HUB)]
            self.levels.append(level(number, start, start + 30))
            self.breaks += [stretch(start + 30, start + 34, what="result"),
                            stretch(start + 34, start + 40, what="menu")]
        self.scan = scan_of(self.script)

    def kinds(self, **more):
        return [one.kind for one in found(self.scan, dict(
            dict(levels=self.levels, breaks=self.breaks), **more))]

    def test_right_answers_raise_nothing(self):
        self.assertEqual(self.kinds(), [])

    def test_a_won_level_answered_as_quit_or_fail(self):
        self.levels[1]["result"] = "quit"
        self.assertEqual(sorted(self.kinds()), ["level-next-after-loss", "win-text"])
        self.levels[1]["result"], self.levels[3]["result"] = "win", "fail"
        self.assertEqual(self.kinds(), ["win-text"])

    def test_a_reward_for_a_level_that_was_not_won(self):
        self.levels[3].update(result="fail", reward={"coins": 100})
        money = [change(156, 1000, 1100, "level_reward", level=3)]
        currencies = [balance("coins", (6, 1000), (160, 1100))]
        self.assertIn("reward-without-win", self.kinds(money=money, currencies=currencies))
        # A game that pays for every lost level is no contradiction.
        for one in self.levels:
            one.update(result="fail", reward={"coins": 100})
        self.assertNotIn("reward-without-win", self.kinds(currencies=currencies))

    def test_a_break_over_the_start_of_the_play(self):
        self.levels[1]["start_s"] += 20
        self.breaks[2]["end_s"] += 20
        asked = [one for one in found(self.scan, dict(levels=self.levels, breaks=self.breaks))]
        self.assertEqual(ids(asked), ["level-start-v1-45-65"])

    def test_a_break_over_the_end_of_the_play(self):
        self.levels[1]["end_s"] -= 20
        self.breaks[3]["start_s"] -= 20
        self.assertEqual(self.kinds(), ["level-end"])

    def test_a_level_that_ends_in_its_result_screen(self):
        self.levels[1]["end_s"] += 4
        del self.breaks[3]
        self.assertEqual(self.kinds(), ["level-end"])


class FewLevels(unittest.TestCase):
    def test_the_number_of_a_single_level(self):
        script = scan_of([(30, play(7, 1000))])
        self.assertEqual(ids(found(script, dict(levels=[level(5, 0, 30)]))),
                         ["level-label-5-7-v1-0-29.5"])
        self.assertEqual(found(script, dict(levels=[level(7, 0, 30)])), [])
        script = scan_of([(30, play(7, 1000)), (30, play(8, 1000))])
        asked = found(script, dict(levels=[level(5, 0, 30), level(6, 30, 60)]))
        self.assertEqual([one.kind for one in asked], ["level-label", "level-label"])


class OneCounter(unittest.TestCase):
    def test_a_single_value_near_its_time_is_enough(self):
        scan = scan_of([(30, play(1, 1000) + ["25 @20,20"])])
        self.assertEqual(found(scan, dict(levels=[level(1, 0, 30, moves_start=25)])), [])
        kinds = [one.kind for one in found(scan, dict(levels=[level(1, 0, 30, moves_start=24)]))]
        self.assertEqual(kinds, ["value-not-read"])


class Counters(unittest.TestCase):
    """Moves run from 30 to 10, one in 1.5 seconds."""

    def setUp(self):
        self.script, self.levels = [], []
        for number in range(1, 6):
            start = sum(seconds for seconds, _ in self.script)
            self.script += [(1.5, ["Level %d @50,13" % number, "%d @80,13" % moves])
                            for moves in range(30, 9, -1)] + [(5, HUB)]
            self.levels.append(level(number, start, start + 30.5, moves_start=30, moves_left=10))

    def asked(self):
        breaks = [stretch(one["end_s"], one["end_s"] + 6, what="menu") for one in self.levels]
        return [one.id for one in found(scan_of(self.script), dict(levels=self.levels,
                                                                   breaks=breaks))]

    def test_right_values_raise_nothing(self):
        self.assertEqual(self.asked(), [])

    def test_a_value_from_the_middle_is_not_the_last_or_the_first(self):
        self.levels[1]["moves_left"] = 13
        self.levels[2]["moves_start"] = 26
        self.assertEqual(self.asked(), ["value-differs-moves-last-13-10-v1-67",
                                        "value-differs-moves-first-26-30-v1-73"])

    def test_a_counter_that_appears_later_than_the_level(self):
        self.script[0] = (1.5, ["Level 1 @50,13"])
        self.script[1:1] = [(7.5, ["Level 1 @50,13"]), (1.5, ["Level 1 @50,13", "30 @80,13"])]
        for one in self.levels:
            one["end_s"] += 9
            one["start_s"] += 9 if one is not self.levels[0] else 0
        self.assertEqual(self.asked(), [])

    def test_a_last_value_that_was_not_read(self):
        self.script[20] = (1.5, ["Level 1 @50,13"])
        asked = self.asked()
        self.assertEqual(asked, ["value-not-read-moves-10-v1-30.5"])

    def test_an_unsure_level_is_not_asked(self):
        self.levels[1].update(moves_left=7, sure=False)
        self.assertEqual(self.asked(), [])


class Balances(unittest.TestCase):
    """The counter shows 1000, 1100 ... 1400, 20 seconds each."""

    def setUp(self):
        self.scan = scan_of([(20, HUB + ["%d @88,7" % coins]) for coins in range(1000, 1500, 100)])
        self.money = [change(20 * n, 900 + 100 * n, 1000 + 100 * n) for n in range(1, 5)]
        self.currency = balance("coins", (0, 1000), (99, 1400))
        self.breaks = [stretch(0, 100, what="menu")]

    def asked(self):
        return [one.kind for one in found(self.scan, dict(
            breaks=self.breaks, currencies=[self.currency], money=self.money))]

    def test_right_answers_raise_nothing(self):
        self.assertEqual(self.asked(), [])

    def test_a_last_balance_before_later_changes(self):
        self.currency["last"] = {"at_s": 45, "value": 1200}
        self.assertEqual(self.asked(), ["last-balance-early"])

    def test_a_wrong_balance_before_the_first_change(self):
        del self.currency["first"]
        self.money[0]["before"] = 900
        self.assertEqual(sorted(self.asked()), ["balance-missing", "value-differs"])

    def test_missed_changes_after_a_single_one(self):
        del self.money[1:]
        del self.currency["last"]
        self.assertEqual(sorted(set(self.asked())), ["balance-missing", "balance-not-answered"])

    def test_a_currency_without_any_balance(self):
        self.currency, self.money = {"name": "coins"}, []
        self.assertEqual(self.asked(), ["balance-missing"])
        self.currency["sure"] = False
        self.assertEqual(self.asked(), [])

    def test_a_change_answered_too_early(self):
        self.money[1]["at_s"] = 30
        self.assertEqual(self.asked(), ["change-early"])

    def test_balances_the_text_does_not_show(self):
        """A message tells only the amount; the sums fit the next balance on screen."""
        self.money[1:2] = [change(35, 1100, 1150), change(40, 1150, 1200)]
        self.assertEqual(self.asked(), [])

    def test_a_payment_whose_balance_shows_later(self):
        script = [(20, HUB + ["2905 @88,7"]), (30, play(1, 1000)[:2]), (20, HUB + ["2005 @88,7"])]
        parts = dict(levels=[level(1, 20, 50, continues=1)], breaks=[
            stretch(0, 20, what="menu"), stretch(50, 70, what="menu")],
            currencies=[balance("coins", (0, 2905), (69, 2005))],
            money=[change(40, 2905, 2005, "continue", level=0)])
        self.assertEqual(found(scan_of(script), parts), [])


class Rewards(unittest.TestCase):
    def test_a_reward_multiplied_by_an_ad(self):
        parts = session_answers()
        parts["money"][1]["why"] = "ad_reward"
        self.assertEqual(found(scan_of(SESSION), parts), [])

    def test_a_reward_that_is_never_booked(self):
        script = [(10, HUB + ["1000 @88,7"]), (30, play(1, 1000)), (5, HUB + ["1100 @88,7"]),
                  (30, play(2, 1100)), (10, AD)]
        parts = dict(levels=[level(1, 10, 40, reward={"coins": 100}),
                             level(2, 45, 75, reward={"coins": 50})], ads=[stretch(75, 85)],
                     breaks=[stretch(0, 10, what="menu"), stretch(40, 45, what="menu")],
                     currencies=[balance("coins", (0, 1000), (74, 1100))],
                     money=[change(40.5, 1000, 1100, "level_reward", level=0)])
        self.assertEqual(found(scan_of(script), parts), [])
        parts["currencies"] = [balance("coins", (0, 1000), (84, 1100))]
        self.assertIn("reward-not-in-money", [one.kind for one in found(scan_of(script), parts)])

    def test_continues_and_their_payments(self):
        parts = session_answers()
        parts["levels"][0]["continues"] = 1
        self.assertIn("continues", [one.kind for one in found(scan_of(SESSION), parts)])
        parts["levels"][0]["continues"] = 0
        parts["money"].insert(0, change(30, 1000, 900, "continue", level=0))
        self.assertIn("continues", [one.kind for one in found(scan_of(SESSION), parts)])


class ThingsThatLast(unittest.TestCase):
    def setUp(self):
        self.scan = scan_of([(200, HUB)])
        self.parts = dict(levels=[level(1, 10, 40), level(2, 50, 80), level(3, 90, 120)],
                          boosters=[{"name": "Speed"}])

    def kinds(self, *uses):
        findings = found(self.scan, dict(self.parts, booster_uses=[
            dict({"name": "Speed"}, **use) for use in uses]))
        return [one.kind for one in findings if one.kind.startswith("use")]

    def test_a_booster_that_runs_through_levels(self):
        self.assertEqual(self.kinds({"at_s": 45, "end_s": 85, "level": 1}), [])
        self.assertEqual(self.kinds({"at_s": 5, "end_s": 85, "level": 2}), ["use-outside-level"])
        self.assertEqual(self.kinds({"at_s": 130, "end_s": 150}), ["use-without-level"])
        self.assertEqual(self.kinds({"at_s": 5, "end_s": 85}, {"at_s": 50, "level": 1}),
                         ["use-in-use"])

    def test_the_first_level_of_a_blocker_that_is_not_there(self):
        for one, count in zip(self.parts["levels"], ({}, {}, {"Crate": 4})):
            one["board"] = {"at_s": one["start_s"] + 1, "colors": 3, "blockers": count}
        self.parts["blockers"] = [{"name": "Crate", "first_level": 1}]
        kinds = [one.kind for one in found(self.scan, self.parts)]
        self.assertIn("blocker-first-level", kinds)
        self.parts["blockers"][0]["first_level"] = 3
        self.assertNotIn("blocker-first-level",
                         [one.kind for one in found(self.scan, self.parts)])


class ResumedAds(unittest.TestCase):
    def kinds(self, ads, levels=()):
        return [one.kind for one in found(scan_of([(600, HUB)]), dict(
            ads=ads, levels=list(levels))) if one.kind == "resumed"]

    def test_an_ad_goes_on_only_after_another(self):
        on = stretch(60, 80, resumed=True)
        self.assertEqual(self.kinds([stretch(20, 50), on]), [])
        self.assertEqual(self.kinds([on]), ["resumed"])
        self.assertEqual(self.kinds([stretch(20, 50), stretch(400, 420, resumed=True)]),
                         ["resumed"])
        self.assertEqual(self.kinds([stretch(20, 30), on], [level(1, 32, 58)]), ["resumed"])

    def test_a_gap_beside_an_ad(self):
        kinds = [one.kind for one in found(scan_of([(60, HUB)]), dict(
            ads=[stretch(26, 40)], breaks=[stretch(0, 20, what="menu"),
                                           stretch(40, 60, what="menu")]))]
        self.assertIn("gap-at-ad", kinds)


class NoAdAtAll(unittest.TestCase):
    """Screens that once looked like an ad to check, and are none."""

    def test_the_phone_before_the_game_is_opened(self):
        script = [(8, ["Some other game @50,40", "Install @80,40"]), (10, HUB),
                  (30, play(1, 1000)), (10, HUB)]
        parts = dict(levels=[level(1, 18, 48)], breaks=[
            stretch(0, 8, what="other"), stretch(8, 18, what="menu"),
            stretch(48, 58, what="menu")])
        self.assertEqual(found(scan_of(script), parts), [])

    def test_a_page_with_the_tabs_of_the_hub(self):
        tabs = ["Home @25,97", "Rewards @75,97"]
        script = [(10, HUB + tabs), (30, play(1, 1000)), (10, HUB + tabs),
                  (15, ["Terms and conditions @50,40"] + tabs), (10, HUB + tabs)]
        parts = dict(levels=[level(1, 10, 40)], breaks=[
            stretch(0, 10, what="menu"), stretch(40, 75, what="menu")])
        self.assertEqual(found(scan_of(script), parts), [])

    def test_a_game_that_shows_only_a_score(self):
        script = [(10, HUB), (15, ["380 @50,20"]), (10, HUB)]
        parts = dict(breaks=[stretch(0, 10, what="menu"),
                             stretch(10, 25, what="play", game="Blocks"),
                             stretch(25, 35, what="menu")])
        self.assertEqual(found(scan_of(script), parts), [])

    def test_splinters_over_the_texts_of_a_level(self):
        script = [(20, play(1, 1000))]
        for _ in range(8):
            script += [(1.5, ["OO @30,40"]), (0.5, play(1, 1000))]
        script += [(20, play(1, 1000))]
        self.assertEqual(found(scan_of(script), dict(levels=[level(1, 0, 56)])), [])

    def test_a_balance_that_is_told_only_in_messages(self):
        script = [(5, HUB), (30, play(1, 1000)), (10, HUB + ["You now have 1,026 gems! @50,10"]),
                  (20, HUB)]
        parts = dict(levels=[level(1, 5, 35)], breaks=[
            stretch(0, 5, what="menu"), stretch(35, 65, what="menu")],
                     currencies=[balance("gems", (36, 1026), (36, 1026))])
        self.assertEqual(found(scan_of(script), parts), [])


class RandomSessions(unittest.TestCase):
    """Right answers of made-up sessions: nothing is wrong, and every id is there once."""

    def test_nothing_is_wrong(self):
        for seed in range(40):
            rng = random.Random(seed)
            at, coins = 0.0, rng.choice((0, 40, 990, 250000))
            parts = dict(levels=[], ads=[], breaks=[], money=[])
            script = []
            first = coins
            for number in range(rng.randint(1, 7)):
                length = rng.randint(4, 40)
                result = rng.choice(("win", "win", "fail", "quit"))
                try_ = level(rng.randint(1, 30), at, at + length, result)
                script.append((length, play(try_["level"], coins)))
                if length > 20 and rng.random() < 0.5:
                    coins -= 1
                    try_["continues"] = 1
                    parts["money"].append(change(at + 10, coins + 1, coins, "continue",
                                                 level=number))
                at += length
                if rng.random() < 0.5:
                    parts["ads"].append(stretch(at, at + 12))
                    script.append((12, AD))
                    at += 12
                if result == "win":
                    try_["reward"] = {"coins": 25}
                    parts["money"].append(change(at, coins, coins + 25, "level_reward",
                                                 level=number))
                    coins += 25
                parts["levels"].append(try_)
                parts["breaks"].append(stretch(at, at + 6, what="menu"))
                script.append((6, HUB + ["%d @88,7" % coins]))
                at += 6
            parts["currencies"] = [balance("coins", (0, first), (at, coins))]
            with self.subTest(seed=seed):
                findings = found(scan_of(script), parts)
                self.assertEqual([one.text for one in findings if one.group == WRONG], [])
                self.assertEqual(len(set(ids(findings))), len(findings))


class Commands(unittest.TestCase):
    def test_a_look_command_fits_one_sheet(self):
        for length in (0, 3000, 27500, 200000):
            command = look_command("my out", "v1", 1000, 1000 + length)
            self.assertIn("--out 'my out' --video v1 --from 1 --to", command)
            step = float(re.search(r"--step ([\d.]+)", command).group(1))
            self.assertLessEqual(length / 1000 / step, 24)

    def test_many_places_with_one_thing_to_say_are_one_paragraph(self):
        book = Book("out", scan_of([(60, HUB)]))
        for at in range(0, 50000, 10000):
            book.add(LOOK, "edge", "The start has no picture.", at, moments=(at,),
                     together="Starts without a picture.")
        lines = finding_lines(book.finish(), "out")
        self.assertEqual(len(lines), 4)
        self.assertIn("--at 0,10,20,30,40", lines[-1])

    def test_many_stretches_are_shown_by_one_command(self):
        book = Book("out", scan_of([(100, HUB)]))
        for at in range(10000, 60000, 20000):
            book.add(LOOK, "break", "An ad?", at, at + 5000, together="Ads?")
        command = "gamedecon look --out out --video v1 --ranges 8.5-16.5/0.5,28.5-36.5/0.5," \
            "48.5-56.5/0.5"
        self.assertEqual(finding_lines(book.finish(), "out")[-1].strip(), command)
        self.assertEqual(all_places_lines(book.finish(), "out"), ["      " + command])


if __name__ == "__main__":
    unittest.main()
