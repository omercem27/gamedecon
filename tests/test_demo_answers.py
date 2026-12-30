"""tools/demo_answers.py and tools/check_answers.py: the proof of `make check` must itself be right.
Here on a truth file of a few seconds, without a video."""
import copy
import os
import sys
import unittest

import answer_scans
from helpers import ROOT

from gamedecon.answers import parse_answers

sys.path.insert(0, os.path.join(ROOT, "tools"))
from check_answers import Comparison, compare_attempts, compare_money  # noqa: E402
from demo_answers import answers_from  # noqa: E402

BOARD = {"cols": 6, "rows": 6, "color_counts": {"red": 20, "blue": 10}, "object_count": 9,
         "empty_cells": 3, "blocker_counts": {"Ice": 3}}


def screen(role, start, end):
    return {"role": role, "screen": role, "start_ms": start, "end_ms": end}


TRUTH = {
    "video": {"width": 540, "height": 1170, "duration_ms": 20000, "parts": [
        {"file": "a.mp4", "start_ms": 0, "end_ms": 10000},
        {"file": "b.mp4", "start_ms": 10000, "end_ms": 20000}]},
    "screens": [screen("menu", 0, 1000), screen("overlay", 1000, 3000), screen("play", 3000, 12100),
                screen("win", 12100, 15000), screen("ad", 15000, 20000)],
    "attempts": [{"index": 1, "level": 4, "level_source": "carried", "try": 1, "result": "win",
                  "end_reason": "", "start_ms": 3000, "end_ms": 12100, "result_ms": 12100,
                  "play_ms": 9100, "difficulty": "Hard", "timer_start": 30, "timer_end": 21,
                  "continues": 0, "boosters_used": ["Hammer"], "board": BOARD}],
    "economy": [{"counter": "coins", "before": 10, "after": 60, "delta": 50, "attempt": 1, "level": 4,
                 "label": "level_reward", "ms": 12500, "settled_ms": 12900}],
    "counters": {"coins": [{"ms": 0, "value": 10}, {"ms": 12900, "value": 60}],
                 "booster:Hammer": [{"ms": 0, "value": 2}, {"ms": 5000, "value": 1}]},
    "boosters": [{"name": "Hammer", "type": "Gameplay", "first_level": 1}],
    "blockers": [{"name": "Ice", "first_level": 4}],
    "popups": [{"kind": "blocker", "name": "Ice", "ms": 1000}]}


class DemoAnswersTest(unittest.TestCase):
    def test_the_truth_becomes_valid_answers(self):
        found = parse_answers(answers_from(TRUTH), answer_scans.scan_of(
            [(10, ["PLAY"])], [(10, ["PLAY"])]))
        level, = found.levels
        # The popup over the field belongs to the level, which runs into the second file.
        self.assertEqual((level.start_ms, level.end_ms, level.end.video), (1000, 12250, "v2"))
        self.assertEqual(level.result_at.session_ms, 12250)
        self.assertEqual((found.breaks[1].what, found.breaks[1].end_ms), ("popup", 3000))
        self.assertEqual((found.money[0].at.session_ms, found.money[0].level), (13000, 0))
        self.assertEqual([(use.name, use.at.ms) for use in found.booster_uses], [("Hammer", 5000)])
        self.assertAlmostEqual(level.board.box[0], 82 / 540.0)

    def test_a_wrong_number_is_found(self):
        attempt = {"level": 4, "try": 1, "result": "win", "end_reason": None, "continues": 0,
                   "difficulty": "Hard", "timer_start": 30, "timer_end": 21, "boosters_used": "Hammer",
                   "grid": "6x6", "color_count": 2, "object_count": 9, "empty_cells": 3,
                   "blocker_counts": "Ice=3", "session_end": "0:12.3", "play_seconds": 9.2}
        change = {"counter": "coins", "delta": 50, "before": 10, "after": 60, "level": 4, "attempt": 1,
                  "label": "level_reward", "session_time": "0:13.0"}
        for table, row, wrong in ((compare_attempts, attempt, {}), (compare_money, change, {}),
                                  (compare_attempts, attempt, {"object_count": 8}),
                                  (compare_attempts, attempt, {"session_end": "0:12.7"}),
                                  (compare_money, change, {"delta": 51}),
                                  (compare_money, change, {"session_time": "0:13.4"})):
            found = Comparison()
            table([dict(copy.deepcopy(row), **wrong)], TRUTH, found)
            self.assertEqual(len(found.problems), len(wrong), found.problems)


if __name__ == "__main__":
    unittest.main()
