"""Loading ocr.jsonl and writing times for people."""
import json
import os
import tempfile
import unittest

from helpers import ROOT, load_script, write_ocr

from gamedecon.data import load_scan, parse_moment, timecode


class TimecodeTest(unittest.TestCase):
    def test_tenths_round_half_up_with_carry(self):
        self.assertEqual(timecode(59960), "1:00.0")
        self.assertEqual(timecode(2250), "0:02.3")
        self.assertEqual(timecode(2749), "0:02.7")
        self.assertEqual(timecode(3600000), "60:00.0")

    def test_moments_typed_by_the_owner(self):
        self.assertEqual(parse_moment("12:34.5"), (None, 754500))
        self.assertEqual(parse_moment("v2:12500"), ("v2", 12500))
        self.assertEqual(parse_moment("v1_00012500.jpg"), ("v1", 12500))
        with self.assertRaises(ValueError):
            parse_moment("soon")


class LoadTest(unittest.TestCase):
    def test_two_videos_form_one_session(self):
        scan = load_script([(2, ["PLAY"])], [(1, ["PLAY"])],
                           recorded=["2026-01-15T12:00:00Z", "2026-01-15T12:00:02Z"])
        self.assertEqual([video.name for video in scan.videos], ["v1", "v2"])
        self.assertEqual(scan.videos[1].offset_ms, 2000)
        self.assertEqual(scan.videos[1].gap_before_ms, 0)
        self.assertEqual(scan.frames[8].video, "v2")
        self.assertEqual(scan.frames[8].session_ms, 2000)
        self.assertEqual(sum(frame.duration_ms for frame in scan.frames), 3000)

    def test_dates_from_the_file_give_an_unknown_gap(self):
        scan = load_script([(1, ["PLAY"])], [(1, ["PLAY"])])
        self.assertIsNone(scan.videos[1].gap_before_ms)

    def test_videos_are_ordered_by_number_not_by_text(self):
        scripts = [[(0.25, ["PLAY"])]] * 10
        scan = load_script(*scripts)
        self.assertEqual([video.name for video in scan.videos][-2:], ["v9", "v10"])

    def test_nothing_is_dropped_silently(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        handle.close()
        write_ocr([[(1, ["PLAY"])]], handle.name, complete=False)
        with open(handle.name, "a", encoding="utf-8") as extra:
            extra.write('{"f": "v1_00000000.jpg", "t": []}\n{"f": "bad name", "t": []}\n{"f": "v1_0001')
        try:
            scan = load_scan(handle.name)
        finally:
            os.remove(handle.name)
        self.assertEqual(len(scan.frames), 4)
        self.assertEqual(len(scan.problems), 4, scan.problems)

    def test_a_0_1_file_without_header_still_loads(self):
        scan = load_scan(os.path.join(ROOT, "tests", "fixtures", "classic", "ocr_v1.jsonl"))
        self.assertEqual(len(scan.frames), 6)
        self.assertEqual(scan.videos[0].step_ms, 500)
        self.assertEqual(len(scan.problems), 1)
        self.assertEqual(scan.frames[0].texts[0].s, "PLAY")


if __name__ == "__main__":
    unittest.main()
