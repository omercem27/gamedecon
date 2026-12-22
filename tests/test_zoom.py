"""The rules key "zoom", and what a counter does with the texts of its enlarged box."""
import unittest

import helpers

from gamedecon.counters import read_one
from gamedecon.model import Text
from gamedecon.rules import RulesError, parse_rules

COUNT_BOX = [0.1, 0.8, 0.3, 0.9]
INSIDE = [0.15, 0.85, 0.1, 0.03, 1.0]          # x, y, w, h, confidence


def rules_with(zoom_on=True, pattern="^({number})$", **changes):
    booster = {"name": "Hammer", "count_box": COUNT_BOX, "count_pattern": pattern,
               "screens": ["play"]}
    if zoom_on:
        booster["zoom"] = True
    booster.update(changes)
    return helpers.make_rules(boosters=[booster])


class ZoomRulesTest(unittest.TestCase):
    def problems(self, **counter):
        with self.assertRaises(RulesError) as caught:
            parse_rules({"screens": [{"name": "play", "text": ["a"]}], "counters": [counter]})
        return "\n".join(caught.exception.problems)

    def test_the_key_reaches_the_counter_and_is_off_by_default(self):
        self.assertTrue(rules_with().counters_to_read()[-1].zoom)
        self.assertFalse(rules_with(zoom_on=False).counters_to_read()[-1].zoom)
        counter = {"name": "hearts", "box": COUNT_BOX, "screens": ["home"], "zoom": True}
        self.assertTrue(helpers.make_rules(counters=[counter], boosters=[]).counters[0].zoom)

    def test_zoom_needs_a_box_and_screens(self):
        self.assertIn('"zoom" needs "box"', self.problems(
            name="hearts", kind="other", pattern="x({number})", zoom=True, screens=["play"]))
        self.assertIn('"zoom" needs "screens"', self.problems(
            name="hearts", kind="other", box=COUNT_BOX, zoom=True))
        self.assertIn('"zoom" must be true or false', self.problems(
            name="hearts", kind="other", box=COUNT_BOX, zoom="yes", screens=["play"]))
        with self.assertRaises(RulesError) as caught:
            rules_with(count_box=None)
        self.assertIn('"zoom" needs "count_box"', "\n".join(caught.exception.problems))


class ZoomReadingTest(unittest.TestCase):
    """What counters.py does with the enlarged texts."""

    def read(self, rules, enlarged, texts=("Level 1",)):
        scan, _, _ = helpers.timeline_of([(1.0, list(texts))], rules=rules)
        frame = scan.frames[0]
        frame.enlarged["booster:Hammer"] = [Text(text, *INSIDE) for text in enlarged]
        return read_one(frame, rules.counters_to_read()[-1], rules.min_conf)

    def test_an_empty_box_takes_the_enlarged_reading(self):
        reading = self.read(rules_with(), ["3"])
        self.assertEqual((reading.value, reading.status, reading.raw_text), (3, "ok", "3"))

    def test_a_reading_of_the_scan_is_never_replaced(self):
        reading = self.read(rules_with(pattern="x?({number})"), ["8"], ("Level 1", "x3"))
        self.assertEqual(reading.value, 3)

    def test_a_text_that_does_not_fit_the_pattern_gives_nothing(self):
        for text in ("N", "OK", "x3"):
            reading = self.read(rules_with(), [text])
            self.assertEqual((reading.value, reading.status), (None, "missing"), text)

    def test_a_lone_zero_is_read_as_zero(self):
        for text in ("0", "O"):
            self.assertEqual(self.read(rules_with(), [text]).value, 0, text)

    def test_a_lone_letter_is_no_zero_where_the_pattern_asks_for_more(self):
        self.assertIsNone(self.read(rules_with(pattern="^x({number})$"), ["O"]).value)

    def test_without_the_key_nothing_changes(self):
        self.assertEqual(self.read(rules_with(zoom_on=False), ["3"]).status, "missing")


if __name__ == "__main__":
    unittest.main()
