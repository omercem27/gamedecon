"""Reading numbers and timers from recognised text."""
import unittest

from gamedecon.numbers import compile_pattern, parse_number, parse_timer, parse_unit_clock, text_of_value


class NumberTest(unittest.TestCase):
    def value(self, text, **options):
        return parse_number(text, **options).value

    def test_the_usual_formats(self):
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

    def test_a_pattern_locates_the_number(self):
        pattern = compile_pattern("x\\s*({number})")
        self.assertEqual(parse_number("x3", pattern=pattern).value, 3)
        self.assertEqual(parse_number("x 12", pattern=pattern).value, 12)

    def test_timers(self):
        self.assertEqual(parse_timer("1:30").value, 90)
        self.assertEqual(parse_timer("0:05").value, 5)
        self.assertEqual(parse_timer("1.30").value, 90)
        self.assertEqual(parse_timer("45").value, 45)
        self.assertIsNone(parse_timer("130", clock_only=True).value)     # "1:30" without its colon
        self.assertEqual(parse_timer("Th 1:30", clock_only=True).value, 90)


class UnitClockTest(unittest.TestCase):
    """The bug: "Th 59m 44s" (a misread 1h) gave 59m 44s with status ok, one hour short."""

    def read(self, text):
        found = parse_unit_clock(text)
        return found.value, found.status

    def test_a_misread_part_next_to_the_clock_makes_it_unparsed(self):
        for text in ("Th 59m 44s", "'Th 5lm 47s", "1h 5im 47s", "Th59m 44s", "Th:59m:44s",
                     "T 59m 44s", "ih 57m 45s", "3h 45m 263", "1h Tm 47s", "Tm 47s",
                     "2d 5h 3m", "1h 5 47s"):
            self.assertEqual(self.read(text), (None, "unparsed"), text)

    def test_other_words_and_whole_clocks_are_read(self):
        for text, seconds, status in (
                ("1h 59m 44s", 7184, "ok"), ("0h:14m:30s", 870, "ok"), ("14m30s", 870, "ok"),
                ("Next in 1h 5m", 3900, "ok"), ("Ends in: 45s", 45, "ok"),
                ("1h 5m left", 3900, "ok"), ("(1h 5m)", 3900, "ok"), ("3h 56m 57s.", 14217, "ok"),
                ("Oh:4m:2s", 242, "repaired"), ("1h 5lm 47s", 6707, "repaired"),
                ("5m 30s 2 left", 330, "ok")):
            self.assertEqual(self.read(text), (seconds, status), text)


class DecimalMarkTest(unittest.TestCase):
    def test_three_digits_are_a_group_unless_the_mark_is_known(self):
        self.assertEqual(parse_number("0.125", decimals=True).value, 125)
        self.assertEqual(parse_number("0.125", decimals=True, decimal_marks=".").value, 0.125)
        self.assertEqual(parse_number("1,250", decimals=True, decimal_marks=".").value, 1250)


class TextOfValueTest(unittest.TestCase):
    def test_the_part_that_reads_as_the_value(self):
        for text, value, part in (
                ("Coins 1,250 for Jane", 1250, "1,250"), ("38.25K/100K of Jane", 38250, "38.25K/100K"),
                ("Day 3 1200 for Jane", 1200, "1200"), ("Jane99 sent x3", 3, "3"),
                ("Next prize in 1h 5m 47s", 3947, "1h 5m 47s"), ("Time left 1:30", 90, "1:30"),
                ("Balance: $1.05", 1.05, "1.05"), ("Coins 1O0", 100, "1O0"), ("Jane has seven", 7, "")):
            self.assertEqual(text_of_value(text, value), part, text)


if __name__ == "__main__":
    unittest.main()
