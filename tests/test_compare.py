"""compare: entries are matched by time, small differences are none, the rest are questions."""
import contextlib
import io
import json
import os
import tempfile
import unittest

from answer_scans import (answers_of, balance, change, level, scan_of, stretch, write_scan)

from gamedecon.compare import compare, differences, match

SCRIPT = [(200, ["Trophy road @50,60"])]
LEVELS = [level(1, 10, 40), level(2, 50, 90), level(3, 100, 140, "fail"), level(3, 150, 190)]


def parts(**changes):
    found = dict(levels=[dict(one) for one in LEVELS], ads=[stretch(40, 48), stretch(90, 99)],
                 currencies=[balance("coins", (0, 100), (199, 130))],
                 money=[change(49, 100, 110), change(195, 110, 130)])
    found.update(changes)
    return found


class Differences(unittest.TestCase):
    def setUp(self):
        self.scan = scan_of(SCRIPT)

    def kinds(self, second, first=None):
        found = differences(self.scan, answers_of(self.scan, **(first or parts())),
                            answers_of(self.scan, **second), "out")
        return [one.kind for findings in found.values() for one in findings]

    def test_small_differences_and_other_names_are_none(self):
        second = parts(currencies=[balance("Coins (shared)", (0, 100), (199, 130))])
        for one in second["money"]:
            one["currency"] = "Coins (shared)"
            one["at_s"] += 1
        for one in second["levels"]:
            one.update(game="Example", start_s=one["start_s"] + 1.25)
        self.assertEqual(self.kinds(second), [])

    def test_a_missed_level_does_not_shift_the_others(self):
        second = parts()
        del second["levels"][1]
        self.assertEqual(self.kinds(second), ["only-one-level"])

    def test_number_result_reward_and_ends(self):
        second = parts()
        second["levels"][0]["level"] = 7
        second["levels"][1].update(end_s=86, reward={"coins": 10})
        second["levels"][2]["result"] = "win"
        self.assertEqual(sorted(self.kinds(second)),
                         ["level-end", "level-number", "result", "reward"])

    def test_one_ad_or_two(self):
        self.assertEqual(self.kinds(parts(ads=[stretch(40, 43), stretch(44, 48),
                                               stretch(90, 99)])), ["ad-divided"])
        self.assertEqual(self.kinds(parts(ads=[stretch(40, 48)])), ["only-one-ad"])
        self.assertEqual(self.kinds(parts(ads=[stretch(40, 48), stretch(93, 99)])), ["ad-start"])

    def test_an_interruption_only_one_side_saw(self):
        self.assertEqual(self.kinds(parts(breaks=[stretch(60, 70, what="popup")])), ["play-time"])

    def test_balances_and_changes(self):
        second = parts(currencies=[balance("coins", (0, 90), (199, 130))])
        second["money"][0]["before"] = 90
        self.assertEqual(self.kinds(second), ["first-balance", "change"])
        second = parts()
        del second["money"][0]
        self.assertEqual(self.kinds(second), ["only-one-change"])

    def test_boards_moves_and_uses(self):
        first, second = parts(), parts()
        first["levels"][0].update(moves_left=5, board={"at_s": 12, "cols": 5, "rows": 6})
        second["levels"][0].update(moves_left=6, board={"at_s": 13, "cols": 5, "rows": 7})
        first.update(boosters=[{"name": "Hammer"}], booster_uses=[{"name": "Hammer", "at_s": 20}])
        self.assertEqual(sorted(self.kinds(second, first)),
                         ["board", "moves-left", "only-one-booster", "only-one-use"])

    def test_playing_without_levels(self):
        def played(*breaks):
            return parts(levels=[], ads=[], money=[], breaks=[
                stretch(start, end, what="play", game=game) for start, end, game in breaks])

        first = played((0, 150, "Farm"))
        self.assertEqual(self.kinds(played((0, 150, "The Farm")), first), [])
        self.assertEqual(self.kinds(played((0, 70, "Farm"), (70.5, 150, "Farm")), first), [])
        self.assertEqual(self.kinds(played((0, 50, "Farm")), first), ["only-one-play"])
        self.assertEqual(self.kinds(played((0, 70, "Farm"), (75, 100, "Farm"), (110, 150, "Zoo")),
                                    played((0, 70, "Farm"), (75, 100, "Farm"),
                                           (110, 150, "Farm"))), ["game"])

    def test_blockers_and_lists(self):
        def answered(counts, first_level=3, names=("Ice", "Crate")):
            found = parts(boosters=[{"name": "Hammer", "first_level": first_level}],
                          blockers=[{"name": name} for name in names])
            found["levels"][0]["board"] = {"at_s": 12, "cols": 5, "rows": 6, "blockers": counts}
            return found

        self.assertEqual(self.kinds(answered({"Ice": 3}), answered({"Ice": 3, "Crate": 0})), [])
        self.assertEqual(self.kinds(answered({}), answered({"Ice": 3})), ["board"])
        self.assertEqual(self.kinds(answered(None), answered({})), ["board"])
        self.assertEqual(self.kinds(answered({}, first_level=9), answered({})), ["first-level"])
        self.assertEqual(self.kinds(answered({}, names=("Ice",)), answered({})),
                         ["only-one-blocker"])

    def test_boards_without_a_grid(self):
        first, second = parts(), parts()
        first["levels"][0]["board"] = {"at_s": 12, "objects": 20}
        self.assertEqual(self.kinds(second, first), ["board"])
        second["levels"][0]["board"] = {"at_s": 12, "objects": 21}
        self.assertEqual(self.kinds(second, first), ["board"])

    def test_the_level_a_reward_belongs_to(self):
        first, second = parts(), parts()
        first["money"][0]["level"] = 0
        second["money"][0]["level"] = 1
        self.assertEqual(self.kinds(second, first), ["change"])
        # A level that only one side has shifts the positions, not the levels.
        del second["levels"][0]
        first["money"][0]["level"], second["money"][0]["level"] = 1, 0
        self.assertEqual(self.kinds(second, first), ["only-one-level"])

    def test_ads_that_go_on_and_boosters_that_last(self):
        first, second = parts(), parts()
        first["ads"][1]["resumed"] = True
        self.assertEqual(self.kinds(second, first), ["ad-resumed"])
        first, second = (parts(boosters=[{"name": "Speed"}], booster_uses=[
            dict({"name": "Speed", "at_s": 20}, **more)]) for more in (
                {"end_s": 80}, {"level": 0}))
        self.assertEqual(self.kinds(second, first), ["use"])

    def test_match_takes_the_best_overlap(self):
        first = answers_of(self.scan, ads=[stretch(10, 50)]).ads
        second = answers_of(self.scan, ads=[stretch(10, 20), stretch(22, 50)]).ads
        pairs, only_first, only_second = match(first, second)
        self.assertEqual([(one.index, other.index) for one, other in pairs], [(0, 1)])
        self.assertEqual((only_first, [one.index for one in only_second]), ([], [0]))

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as folder:
            write_scan(folder, SCRIPT)
            paths = [os.path.join(folder, name) for name in ("a.json", "b.json")]
            other = parts()
            other["levels"][0]["level"] = 7
            for path, content in zip(paths, (parts(), other)):
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(content, handle)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(compare(folder, paths[0], paths[0]), 0)
                self.assertEqual(compare(folder, paths[0], paths[1]), 1)
            self.assertIn("the number is 1 in A and 7 in B", output.getvalue())
            self.assertIn("gamedecon look --out", output.getvalue())


if __name__ == "__main__":
    unittest.main()
