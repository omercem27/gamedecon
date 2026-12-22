"""Games without levels are divided at the resets of a currency (cycles.py)."""
import json
import os
import shutil
import tempfile
import unittest

from helpers import RULES_CONFIG, write_ocr

from gamedecon.pipeline import analyze

SCREENS = [{"name": "play", "text": ["^BOARD$"], "box": [0.0, 0.3, 1.0, 0.7]},
           {"name": "cashed", "text": ["^CASHED OUT$"], "box": [0.0, 0.3, 1.0, 0.7]}]
COINS = dict(RULES_CONFIG["counters"][0], reset_screens=["cashed"])
NO_LEVELS = dict(RULES_CONFIG, level={"none": True}, screens=SCREENS + RULES_CONFIG["screens"],
                 counters=[COINS], boosters=[])

SESSION = [(2, ["PLAY", "Coins 0"]), (10, ["BOARD"]), (5, ["ADVERTISEMENT"]),
           (3, ["PLAY", "Coins 500"]), (2, ["CASHED OUT", "Coins 0"]), (6, ["BOARD"]),
           (3, ["PLAY", "Coins 300"])]


class CyclesTest(unittest.TestCase):
    def analysed(self, *videos, config=NO_LEVELS, recorded=None):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-cycles-")
        self.addCleanup(shutil.rmtree, self.folder)
        rules = os.path.join(self.folder, "rules.json")
        with open(rules, "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        write_ocr(videos, os.path.join(self.folder, "ocr.jsonl"), recorded=recorded)
        analyze(self.folder, rules, say=lambda line: None)
        with open(os.path.join(self.folder, "summary.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def report(self):
        with open(os.path.join(self.folder, "report.md"), encoding="utf-8") as handle:
            return handle.read()

    def test_a_reset_starts_a_new_cycle(self):
        first, second = self.analysed(SESSION)["cycles"]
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
        self.assertIn("## Cycles", self.report())
        self.assertIn("| coins | 1 | v1 0:00.0 | v1 0:19.8 | 20.0 | 10.0 | 5.0 | 1 | 0 -> 500 | "
                      "500 | reset |  |", self.report())

    def test_the_workbook_gets_a_sheet(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl is not installed")
        self.analysed(SESSION)
        book = openpyxl.load_workbook(os.path.join(self.folder, "deconstruction.xlsx"))
        rows = [[cell.value for cell in row] for row in book["Cycles"]]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][rows[0].index("earned: coins")], 500)
        self.assertEqual(book.sheetnames[6:8], ["Economy", "Cycles"])

    def test_a_reset_between_two_files_is_seen_by_the_lower_balance(self):
        cycles = self.analysed(
            [(3, ["PLAY", "Coins 200"]), (3, ["PLAY", "Coins 900"])],
            [(4, ["BOARD"]), (3, ["PLAY", "Coins 100"]), (3, ["PLAY", "Coins 400"])],
            recorded=["2026-01-01T10:00:00Z", "2026-01-01T15:00:00Z"])["cycles"]
        self.assertEqual([(c["start_balance"], c["end_balance"], c["play_seconds"], c["ended_by"],
                           c["cut_by_recording"]) for c in cycles],
                         [(200, 900, 0, "between_recordings", "both"),
                          (100, 400, 4.0, "recording_ended", "both")])
        self.assertEqual([c["start"]["video"] for c in cycles], ["v1", "v2"])

    def test_a_short_zero_after_the_reset_screen_starts_a_cycle(self):
        session = [(3, ["PLAY", "Coins 0"]), (5, ["PLAY", "Coins 300"]), (3, ["CASHED OUT"]),
                   (1, ["PLAY", "Coins 0"]), (5, ["PLAY", "Coins 500"])]
        self.assertEqual([(c["start_balance"], c["end_balance"], c["ended_by"])
                          for c in self.analysed(session)["cycles"]],
                         [(0, 300, "reset"), (0, 500, "recording_ended")])

    def test_a_balance_that_counts_down_is_reset_once(self):
        def cycles(*steps):
            session = [(3, ["PLAY", "Coins 0"]), (5, ["PLAY", "Coins 300"]),
                       (1, ["CASHED OUT", "Coins 300"])] + list(steps)
            return [(c["start"]["ms"], c["start_balance"], c["end_balance"], c["earned"]["coins"])
                    for c in self.analysed(session)["cycles"]]
        end = [(3, ["CASHED OUT", "Coins 0"]), (3, ["PLAY", "Coins 0"]),
               (5, ["PLAY", "Coins 500"])]
        self.assertEqual(cycles((0.25, ["CASHED OUT", "Coins 200"]),
                                (0.25, ["CASHED OUT", "Coins 90"]), *end),
                         [(0, 0, 300, 300), (9000, 0, 500, 500)])
        # Two resets with something earned in between are two.
        self.assertEqual(cycles(*end, (2, ["CASHED OUT", "Coins 0"])),
                         [(0, 0, 300, 300), (9000, 0, 500, 500), (20000, 0, 0, 0)])

    def test_what_a_balance_is_exchanged_for_belongs_to_the_cycle_it_closes(self):
        cash = {"name": "cash", "kind": "currency", "box": [0.3, 0.1, 0.7, 0.15],
                "pattern": "^0:({number})$"}
        config = dict(NO_LEVELS, counters=[COINS, cash])
        def cash_per_cycle(*steps):
            cycles = self.analysed(list(steps), config=config)["cycles"]
            return [cycle["earned"]["cash"] for cycle in cycles]
        first = [(3, ["PLAY", "Coins 0", "0:10"]), (3, ["PLAY", "Coins 500", "0:10"])]
        # On the frame of the reset itself, and a moment later on the reset screen.
        self.assertEqual(cash_per_cycle(*first, (3, ["CASHED OUT", "Coins 0", "0:16"]),
                                        (3, ["PLAY", "Coins 300", "0:16"]),
                                        (1, ["CASHED OUT", "Coins 0", "0:16"]),
                                        (3, ["CASHED OUT", "Coins 0", "0:20"])), [6, 4, 0])
        # Long after the reset, or on another screen: earned in the new cycle.
        self.assertEqual(cash_per_cycle(*first, (8, ["CASHED OUT", "Coins 0", "0:10"]),
                                        (3, ["CASHED OUT", "Coins 0", "0:16"])), [0, 6])
        self.assertEqual(cash_per_cycle(*first, (1, ["CASHED OUT", "Coins 0", "0:10"]),
                                        (2, ["PLAY", "Coins 0", "0:10"]),
                                        (3, ["PLAY", "Coins 0", "0:16"])), [0, 6])

    def test_nothing_appears_with_levels_or_without_resets(self):
        levelled = dict(NO_LEVELS, level=RULES_CONFIG["level"])
        no_resets = dict(NO_LEVELS, counters=[RULES_CONFIG["counters"][0]])
        for config in (levelled, no_resets):
            self.assertNotIn("cycles", self.analysed(SESSION, config=config))
            self.assertNotIn("## Cycles", self.report())
            try:
                import openpyxl
            except ImportError:
                continue
            book = openpyxl.load_workbook(os.path.join(self.folder, "deconstruction.xlsx"))
            self.assertNotIn("Cycles", book.sheetnames)


if __name__ == "__main__":
    unittest.main()
