"""Games without levels are divided at the resets of a currency (cycles.py)."""
import json
import os
import unittest

from helpers import BuiltFolder

try:
    import openpyxl
except ImportError:
    openpyxl = None


def coins(at, before, after, why="gain", currency="coins", **more):
    return dict({"at_s": at, "currency": currency, "before": before, "after": after, "why": why}, **more)


BREAKS = [{"start_s": 0, "end_s": 2, "what": "menu"}, {"start_s": 2, "end_s": 12, "what": "play"},
          {"start_s": 17, "end_s": 22, "what": "menu"}, {"start_s": 22, "end_s": 28, "what": "play"},
          {"start_s": 28, "end_s": 31, "what": "menu"}]
SESSION = {"breaks": BREAKS, "ads": [{"start_s": 12, "end_s": 17, "kind": "rewarded"}],
           "currencies": [{"name": "coins", "first": {"at_s": 0, "value": 0}}],
           "money": [coins(17, 0, 500), coins(20, 500, 0, "reset"), coins(28, 0, 300)]}


class CyclesTest(BuiltFolder):
    def cycles(self, seconds=(31,), **answers):
        self.record(*[[(length, ["PLAY"])] for length in seconds])
        self.build(**answers)
        return json.loads(self.text("summary.json")).get("cycles")

    def balances(self, *money):
        """(start of the cycle in ms, start and end balance, coins earned) of every cycle."""
        found = self.cycles((40,), money=list(money), currencies=SESSION["currencies"])
        return [(cycle["start"]["ms"], cycle["start_balance"], cycle["end_balance"],
                 cycle["earned"]["coins"]) for cycle in found]

    def test_a_reset_starts_a_new_cycle(self):
        first, second = self.cycles(**SESSION)
        self.assertEqual((first["counter"], first["number"], first["start"]["ms"],
                          first["end"]["ms"], first["recorded_seconds"], first["play_seconds"],
                          first["ad_seconds"], first["ads_watched"], first["start_balance"],
                          first["end_balance"], first["earned"], first["ended_by"],
                          first["cut_by_recording"]),
                         ("coins", 1, 0, 19750, 20.0, 10.0, 5.0, 1, 0, 500, {"coins": 500},
                          "reset", ""))
        self.assertEqual((second["start"]["ms"], second["recorded_seconds"],
                          second["play_seconds"], second["ads_watched"], second["end_balance"],
                          second["earned"], second["ended_by"], second["cut_by_recording"]),
                         (20000, 11.0, 6.0, 0, 300, {"coins": 300}, "recording_ended", "end"))
        self.assertIn("| coins | 1 | v1 0:00.0 | v1 0:19.8 | 20.0 | 10.0 | 5.0 | 1 | 0 -> 500 | "
                      "500 | reset |  |", self.text("report.md"))

    @unittest.skipIf(openpyxl is None, "openpyxl is not installed")
    def test_the_workbook_gets_a_sheet(self):
        self.cycles(**SESSION)
        book = openpyxl.load_workbook(os.path.join(self.out, "deconstruction.xlsx"))
        rows = [[cell.value for cell in row] for row in book["Cycles"]]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][rows[0].index("earned: coins")], 500)
        self.assertEqual(book.sheetnames[6:8], ["Economy", "Cycles"])

    def test_a_reset_between_two_files_is_seen_by_the_lower_balance(self):
        cycles = self.cycles(
            (6, 10), currencies=[{"name": "coins", "first": {"at_s": 0, "value": 200}}],
            breaks=[{"video": "v2", "start_s": 0, "end_s": 4, "what": "play"}],
            money=[coins(3, 200, 900), coins(4, 900, 100, "between_recordings", video="v2"),
                   coins(7, 100, 400, video="v2"), coins(9, 400, 0, "reset", video="v2")])
        self.assertEqual([(cycle["start_balance"], cycle["end_balance"], cycle["play_seconds"],
                           cycle["ended_by"], cycle["cut_by_recording"]) for cycle in cycles],
                         [(200, 900, 0, "between_recordings", "both"), (100, 400, 4.0, "reset", "start"),
                          (0, 0, 0, "recording_ended", "end")])
        self.assertEqual([(cycle["start"]["video"], cycle["start"]["ms"]) for cycle in cycles],
                         [("v1", 0), ("v2", 0), ("v2", 9000)])

    def test_a_balance_that_counts_down_is_reset_once(self):
        steps = [coins(3, 0, 300), coins(9, 300, 200, "reset"), coins(9.25, 200, 90, "reset"),
                 coins(9.5, 90, 0, "reset"), coins(15, 0, 500)]
        self.assertEqual(self.balances(*steps), [(0, 0, 300, 300), (9000, 0, 500, 500)])
        # Two resets with something earned in between are two.
        self.assertEqual(self.balances(*steps, coins(17, 500, 0, "reset")),
                         [(0, 0, 300, 300), (9000, 0, 500, 500), (17000, 0, 0, 0)])

    def test_what_is_earned_long_after_the_reset_belongs_to_the_new_cycle(self):
        for later, expected in ((5, [6, 0]), (5.25, [0, 6])):
            cycles = self.cycles((40,), currencies=[{"name": "coins"}, {"name": "cash"}],
                                 money=[coins(3, 0, 500), coins(10, 500, 0, "reset"),
                                        coins(10 + later, 10, 16, currency="cash")])
            self.assertEqual([cycle["earned"]["cash"] for cycle in cycles], expected, later)

    def test_nothing_appears_with_levels_or_without_resets(self):
        level = {"level": 1, "start_s": 2, "end_s": 12, "result": "win"}
        for changes in ({"levels": [level]}, {"money": SESSION["money"][:1]}):
            self.assertIsNone(self.cycles(**dict(SESSION, **changes)))
            self.assertNotIn("## Cycles", self.text("report.md"))
            if openpyxl is not None:
                book = openpyxl.load_workbook(os.path.join(self.out, "deconstruction.xlsx"))
                self.assertNotIn("Cycles", book.sheetnames)


if __name__ == "__main__":
    unittest.main()
