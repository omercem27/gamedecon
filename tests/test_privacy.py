"""Private text on the screen (a phone notification) must not reach the outputs that are shared."""
import contextlib
import io
import json
import os
import unittest
import zipfile

from helpers import BOOSTER_BAR, CENTRE, TIMER, TOP_LEFT, TOP_RIGHT, BuiltFolder

from gamedecon.check import check

WORDS = ("Quokka", "zeppelin", "quokka77", "550199")
SENTENCES = ("Quokka: the zeppelin lands today", "Quokka owes 40 to the zeppelin",
             "quokka77@post.example 40 code 550199 zeppelin", "quokka77@z.eu")
RAW = ("ocr.jsonl", "frames.csv")      # these hold the text of the screen
STATUS_BAR = (0.05, 0.005, 0.3, 0.02)

SCRIPT = [(3, ["PLAY", "Coins 1500"]), (6, ["Level 1", "1:30", "x3", "Coins 1500"]),
          (3, ["LEVEL COMPLETE", "Coins 1200"]), (6, ["Level 2", "1:30", "Coins 1200"]),
          (3, ["LEVEL FAILED"]), (4, ["???"]), (6, ["INSTALL NOW"]), (3, ["PLAY", "Coins 2000"])]
# Right in part only, so that check has something to say about texts, values and times.
ANSWERS = {
    "levels": [{"level": 1, "start_s": 3, "end_s": 9, "result": "win", "result_s": 9.5, "timer_start": 90,
                "timer_left": 12},
               {"level": 3, "start_s": 13, "end_s": 18, "result": "fail", "sure": False}],
    "ads": [{"start_s": 24, "end_s": 28, "kind": "forced"}],
    "breaks": [{"start_s": 0, "end_s": 3, "what": "menu"}],
    "currencies": [{"name": "coins", "first": {"at_s": 0, "value": 1500},
                    "last": {"at_s": 33, "value": 2000}}],
    "money": [{"at_s": 9, "currency": "coins", "before": 1500, "after": 1200, "why": "purchase"},
              {"at_s": 20, "currency": "coins", "before": 1300, "after": 1450, "why": "gain"}],
    "boosters": [{"name": "Hammer"}], "booster_uses": [{"name": "Hammer", "at_s": 20}]}


def text_of(path):
    """The content of a file; of a workbook the content of all its parts."""
    if path.endswith(".xlsx"):
        with zipfile.ZipFile(path) as book:
            return "\n".join(book.read(name).decode("utf-8", "replace") for name in book.namelist())
    with open(path, "rb") as handle:
        return handle.read().decode("utf-8", "replace")


class PrivacyTest(BuiltFolder):
    """One private sentence in every place of the screen, through the whole write path."""

    def written(self, sentence, place, step, alone):
        """Every file of a check and a build with the sentence on the screen for a part of every
        three seconds. `alone`: it hides the text that is there, as a notification does."""
        self.record(SCRIPT)
        path = os.path.join(self.out, "ocr.jsonl")
        with open(path, encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle]
        for number, line in enumerate(line for line in lines if "f" in line):
            if number % 12 in step:
                x, y, w, h = place
                kept = [item for item in line["t"] if not alone or item[2] != y]
                line["t"] = kept + [[sentence, x, y + (0 if alone else 0.005), w, h, 1.0]]
        with open(path, "w", encoding="utf-8") as handle:
            handle.writelines(json.dumps(line) + "\n" for line in lines)
        self.build(**ANSWERS)
        with contextlib.redirect_stdout(io.StringIO()):
            check(self.out, os.path.join(self.folder, "answers.json"))
        return {name: text_of(os.path.join(base, name))
                for base, _, names in os.walk(self.out) for name in names}

    def test_a_private_sentence_is_in_the_raw_files_only(self):
        asked = 0
        for sentence in SENTENCES:
            for place in (STATUS_BAR, TOP_LEFT, TOP_RIGHT, TIMER, CENTRE, BOOSTER_BAR):
                for step, alone in ((range(4, 8), True), (range(12), False)):
                    files = self.written(sentence, place, step, alone)
                    self.assertLessEqual({"coverage.csv", "counters.csv", "report.md", "check.json"},
                                         set(files))
                    asked += files["coverage.csv"].count("question_open")
                    for name, text in files.items():
                        found = [word for word in WORDS if word in text]
                        if name in RAW:
                            self.assertTrue(found, name)
                        else:
                            self.assertEqual(found, [], (name, sentence, place, alone))
        self.assertGreater(asked, 100)       # the questions, which are about texts, were asked


if __name__ == "__main__":
    unittest.main()
