"""Private text (a phone notification) must not reach the outputs that are shared, and an ad
that may be the same one continued is pointed out."""
import csv
import json
import os
import shutil
import tempfile
import unittest
import zipfile

from helpers import (BOOSTER_BAR, CENTRE, DIFFICULTY, RULES_CONFIG, TIMER, TOP_LEFT, TOP_RIGHT,
                     load_script, make_rules, timeline_of, write_ocr)

from gamedecon.assess import assess, assessment_report
from gamedecon.pipeline import analyze
from gamedecon.summary import ad_views

TUTORIAL = {"screens": ["tutorial"], "box": [0.0, 0.3, 1.0, 0.7]}
NOTICE = "Dear Jane, your test results are in"
SHARED = ("coverage.csv", "report.md", "counters.csv", "economy.csv", "screens.csv",
          "summary.json", "evidence.json", "clips.html")


def quiet(_line):
    """Swallow progress lines in tests."""


class NotificationTest(unittest.TestCase):
    """Texts are put into the coins box: "Coins" at the start places them there."""

    def analysed(self, script, **changes):
        folder = tempfile.mkdtemp(prefix="gamedecon-shown-")
        self.addCleanup(shutil.rmtree, folder)
        rules = os.path.join(folder, "rules.json")
        with open(rules, "w", encoding="utf-8") as handle:
            json.dump(dict(RULES_CONFIG, **changes), handle)
        write_ocr([script], os.path.join(folder, "ocr.jsonl"))
        analyze(folder, rules, say=quiet)
        texts = {}
        for name in SHARED + ("frames.csv",):
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                texts[name] = handle.read()
        try:
            import openpyxl
        except ImportError:
            return texts
        book = openpyxl.load_workbook(os.path.join(folder, "deconstruction.xlsx"))
        texts["workbook"] = "\n".join(str(cell.value) for sheet in book for row in sheet
                                      for cell in row if cell.value is not None)
        return texts

    def test_a_notification_over_a_counter_is_only_described(self):
        texts = self.analysed([(3, ["PLAY", "Coins 1000"]), (0.5, ["PLAY", "Coins " + NOTICE]),
                               (3, ["PLAY", "Coins 1000"])])
        for name, text in texts.items():
            self.assertEqual("Jane" in text, name == "frames.csv", name)
        for name in ("coverage.csv", "report.md"):
            self.assertIn("(read: a text that is not a number)", texts[name])
        self.assertIn("a text that is not a number,,,unparsed", texts["counters.csv"])

    def test_a_number_inside_a_sentence_does_not_bring_the_sentence_along(self):
        texts = self.analysed([(3, ["PLAY", "Coins 1000"]),
                               (3, ["PLAY", "Coins for Jane 1200 at the bank"])])
        self.assertNotIn("Jane", texts["counters.csv"])
        self.assertIn("… 1200 …,1200,1200,ok", texts["counters.csv"])

    def test_a_message_that_gave_a_lower_value_is_only_described(self):
        coins = dict(RULES_CONFIG["counters"][0], only_rises=True)
        texts = self.analysed([(3, ["PLAY", "Coins 1000"]),
                               (3, ["PLAY", "Coins for Jane 500 at the bank"]),
                               (3, ["PLAY", "Coins 1200"])], counters=[coins])
        for name, text in texts.items():
            self.assertEqual("Jane" in text, name == "frames.csv", name)
        self.assertIn('first "… 500 …" at 0:03.0', texts["coverage.csv"].replace('""', '"'))

    def test_only_the_number_that_was_read_stays_of_a_message(self):
        texts = self.analysed([(3, ["PLAY", "Coins 1000"]),
                               (3, ["PLAY", "Coins jane99@mail2.com 1200 code 483920"])])
        self.assertIn("… 1200 …,1200,1200,ok", texts["counters.csv"])
        for name, text in texts.items():
            for private in ("jane99", "483920"):
                self.assertEqual(private in text, name == "frames.csv", (name, private))

    def test_a_popup_without_a_known_name_quotes_short_texts_only(self):
        texts = self.analysed([(3, ["Level 1"]), (3, ["NEW BOOSTER", NOTICE]), (3, ["Level 1"])],
                              tutorial=TUTORIAL)
        for name, text in texts.items():
            self.assertEqual("Jane" in text, name == "frames.csv", name)
        self.assertIn('of the rules: "NEW BOOSTER", a longer text.', texts["report.md"])

    def test_short_texts_that_help_with_rules_stay(self):
        texts = self.analysed([(3, ["PLAY", "Coins 1000"]), (2, ["PLAY", "Coins 500,00"]),
                               (3, ["PLAY", "Coins 1000"])])
        self.assertIn('(read: "Coins 500,00")', texts["report.md"])
        rows = list(csv.DictReader(texts["counters.csv"].splitlines()))
        self.assertEqual({row["raw_text"] for row in rows}, {"Coins 1000", "Coins 500,00"})

    def test_an_unrecognised_screen_quotes_short_texts_only(self):
        script = [(3, ["PLAY"]), (4, ["DAILY GIFT", NOTICE, "jane@example.com"]), (3, ["PLAY"])]
        texts = self.analysed(script)
        for name, text in texts.items():
            self.assertEqual("ane" in text, name == "frames.csv", name)
        self.assertIn('(text seen: "DAILY GIFT", a longer text)', texts["report.md"])
        shown = assessment_report(assess(load_script(script), make_rules()))
        self.assertIn("DAILY GIFT", shown)
        self.assertNotIn("ane", shown)


class MarkerTest(unittest.TestCase):
    """One private sentence in every place of the screen, through the whole write path."""

    WORDS = ("Quokka", "zeppelin", "quokka77", "550199")
    SENTENCES = ("Quokka: the zeppelin lands today", "Quokka owes 40 to the zeppelin",
                 "quokka77@post.example 40 code 550199 zeppelin", "quokka77@z.eu")
    RAW = ("ocr.jsonl", "frames.csv")      # not for sharing (README.md)
    PLACES = (TOP_LEFT, TOP_RIGHT, TIMER, DIFFICULTY, CENTRE, BOOSTER_BAR)

    SCRIPT = [(3, ["PLAY", "Coins 1.5K"]), (3, ["Level 1", "1:30", "x3"]),
              (3, ["LEVEL COMPLETE", "Coins 1200"]), (3, ["Level 2", "1:30"]),
              (3, ["LEVEL FAILED"]), (3, ["Level 2", "1:20"]), (3, ["NEW BOOSTER"]),
              (3, ["Level 2", "1:10"]), (3, ["CONTINUE?"]), (3, ["SHOP", "Coins 1000"]),
              (3, ["ADVERTISEMENT"]), (4, ["???"]), (3, ["PLAY", "Coins 2000"])]

    def written(self, sentence, place, step, alone):
        """Every file of a run with the sentence on the screen for a second of every step.
        `alone`: it hides the text that is there, as a notification over a counter does."""
        folder = tempfile.mkdtemp(prefix="gamedecon-marker-")
        self.addCleanup(shutil.rmtree, folder, True)
        config = json.loads(json.dumps(RULES_CONFIG))
        config["counters"][0]["only_rises"] = True
        config["tutorial"] = TUTORIAL
        with open(os.path.join(folder, "rules.json"), "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        path = os.path.join(folder, "ocr.jsonl")
        write_ocr([self.SCRIPT], path)
        with open(path, encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle]
        for number, line in enumerate(line for line in lines if "f" in line):
            if number % 12 in step:
                x, y, w, h = place
                kept = [item for item in line["t"] if not alone or item[2] != y]
                line["t"] = kept + [[sentence, x, y + (0 if alone else 0.005), w, h, 1.0]]
        with open(path, "w", encoding="utf-8") as handle:
            handle.writelines(json.dumps(line) + "\n" for line in lines)
        analyze(folder, os.path.join(folder, "rules.json"), say=quiet)
        contents = {}
        for base, _, names in os.walk(folder):
            for name in names:
                contents[name] = self.text_of(os.path.join(base, name))
        shutil.rmtree(folder)
        return contents

    @staticmethod
    def text_of(path):
        """The content of a file; of a workbook the content of all its parts."""
        if path.endswith(".xlsx"):
            with zipfile.ZipFile(path) as book:
                return "\n".join(book.read(name).decode("utf-8", "replace")
                                 for name in book.namelist())
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8", "replace")

    def test_a_private_sentence_is_in_the_raw_files_only(self):
        kinds = set()
        for sentence in self.SENTENCES:
            for place in self.PLACES:
                for step, alone in ((range(4, 8), True), (range(12), False)):
                    files = self.written(sentence, place, step, alone)
                    self.assertIn("coverage.csv", files)
                    self.assertIn("counters.csv", files)
                    kinds.update(row["kind"] for row in
                                 csv.DictReader(files["coverage.csv"].splitlines()))
                    for name, text in files.items():
                        found = [word for word in self.WORDS if word in text]
                        if name in self.RAW:
                            self.assertTrue(found, name)
                        else:
                            self.assertEqual(found, [], (name, sentence, place, alone))
        # The items that quote what was on screen were all made.
        self.assertLessEqual({"unmatched_frames", "counter_unreadable", "counter_out_of_order",
                              "counter_rounded", "popup_unassigned"}, kinds)


class CounterTextTest(unittest.TestCase):
    def test_what_is_quoted(self):
        from gamedecon.shown import counter_text
        for raw in ("500,00", "MAX", "Th 59m 44s", "38.25K/100K", "1 250 000 000",
                    "1h 5im 47s | 5K/100K", "@1%34"):
            self.assertEqual(counter_text(raw), raw)
        self.assertEqual(counter_text("j9@a.co"), "a text that is not a number")
        self.assertEqual(counter_text("Jane Doe | See you at 5"), "a text that is not a number")
        self.assertEqual(counter_text("Th 59m 44s | Double it now! | 5K/100K"),
                         "Th 59m 44s | (a text that is not a number) | 5K/100K")

    def test_the_part_that_gave_the_value(self):
        from gamedecon.shown import counter_text
        for raw, value, shown in (
                ("Coins 1,250 for Jane", 1250, "… 1,250 …"), ("38.25K/100K of Jane", 38250, "38.25K/100K …"),
                ("Day 3 1200 for Jane", 1200, "… 1200 …"), ("Jane99 sent x3", 3, "… 3"),
                ("Next prize in 1h 5m 47s", 3947, "… 1h 5m 47s"), ("Time left 1:30", 90, "… 1:30"),
                ("Balance: $1.05", 1.05, "… 1.05"), ("Coins 1O0 for Jane", 100, "… 1O0 …"),
                ("Jane has seven", 7, "…"), ("Coins 1200", 1200, "Coins 1200")):
            self.assertEqual(counter_text(raw, value), shown, raw)


class ReturnedAdTest(unittest.TestCase):
    """The bug: an ad left for a moment and opened again counts as two, without a word."""

    def items(self, *between, ads=1):
        script = [(3, ["Level 1"])]
        for _ in range(ads):
            script += [(20, ["ADVERTISEMENT"])] + list(between) + [(10, ["ADVERTISEMENT"]),
                                                                  (3, ["Level 1"])]
        scan, rules, timeline = timeline_of(script)
        coverage = assess(load_script(script), rules).coverage
        return (ad_views(timeline, rules.default),
                [item for item in coverage.items if item.kind == "ad_may_continue"])

    def test_an_ad_after_a_short_other_screen_is_pointed_out(self):
        for screen in (["PLAY"], ["19:45", "a lock screen"]):
            views, items = self.items((5, screen))
            self.assertEqual((views, len(items)), (2, 1))        # the number stays as it is
            self.assertIn("may be the same ad continued", items[0].detail)
            self.assertEqual((items[0].severity, items[0].frame.ms), ("info", 28000))

    def test_ads_with_play_a_popup_or_a_long_pause_between_are_two_ads(self):
        for between in ([(5, ["Level 1"])], [(5, ["NEW BOOSTER"])], [(5, ["SHOP"])],
                        [(20, ["PLAY"])]):
            views, items = self.items(*between)
            self.assertEqual((views, items), (2, []), between)

    def test_one_ad_across_a_gap_that_is_joined_anyway_is_not_pointed_out(self):
        self.assertEqual(self.items((2, ["???"])), (1, []))

    def test_many_places_give_one_line(self):
        views, items = self.items((5, ["PLAY"]), ads=4)
        self.assertEqual((views, len(items), items[0].count), (8, 1, 4))
        self.assertIn("4 ads followed shortly after another one", items[0].detail)
        self.assertIn("v1 0:28.0", items[0].detail)


if __name__ == "__main__":
    unittest.main()
