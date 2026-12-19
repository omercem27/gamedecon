"""Reading numbers and timers from recognised text (brief item 2)."""
import unittest

from gamedecon.numbers import compile_pattern, parse_number, parse_timer


class NumberTest(unittest.TestCase):
    def value(self, text, **options):
        return parse_number(text, **options).value

    def test_formats_from_the_brief(self):
        self.assertEqual(self.value("1,250"), 1250)
        self.assertEqual(self.value("1.250"), 1250)
        self.assertEqual(self.value("12.5K"), 12500)
        self.assertEqual(self.value("1M"), 1000000)
        self.assertEqual(self.value("Coins 1 250"), 1250)

    def test_lookalike_letters_are_repaired_and_marked(self):
        for text, expected in (("1O5O", 1050), ("I25", 125), ("S00", 500), ("B0", 80)):
            parsed = parse_number(text)
            self.assertEqual(parsed.value, expected, text)
            self.assertEqual(parsed.status, "repaired", text)

    def test_a_number_is_never_made_from_part_of_a_word(self):
        self.assertEqual(self.value("Coins 1,25O"), 1250)       # repaired, not 125
        self.assertEqual(self.value("30 Moves"), 30)            # not 30 million
        self.assertIsNone(self.value("12.5"))                   # a lost suffix, not 12.5
        self.assertIsNone(self.value("---"))
        self.assertEqual(parse_number("12.5").status, "unparsed")

    def test_a_lookalike_split_off_by_a_space_is_not_dropped(self):
        # GD-07: "500 O" is 5000 with a space, never 500.
        self.assertIsNone(self.value("500 O"))
        self.assertIsNone(self.value("500 O", pattern=compile_pattern("({number})")))
        self.assertEqual(self.value("500O"), 5000)

    def test_suffix_letters_are_matched_as_written(self):
        # GD-06: a lower-case "m" next to a number is usually minutes.
        self.assertIsNone(self.value("24m"))
        self.assertEqual(self.value("12.5k"), 12500)
        self.assertEqual(self.value("1.5m", suffixes="KMkm"), 1500000)

    def test_rounded_values_say_how_rounded_they_are(self):
        self.assertEqual(parse_number("12.5K").resolution, 100)
        self.assertEqual(parse_number("1,250").resolution, 1)

    def test_a_pattern_locates_the_number(self):
        pattern = compile_pattern("x\\s*({number})")
        self.assertEqual(parse_number("x3", pattern=pattern).value, 3)
        self.assertEqual(parse_number("x 12", pattern=pattern).value, 12)

    def test_timers(self):
        self.assertEqual(parse_timer("1:30").value, 90)
        self.assertEqual(parse_timer("0:05").value, 5)
        self.assertEqual(parse_timer("1.30", timer_format="m:ss").value, 90)
        self.assertEqual(parse_timer("45", timer_format="seconds").value, 45)


if __name__ == "__main__":
    unittest.main()
