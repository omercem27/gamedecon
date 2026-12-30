"""Loading ocr.jsonl and writing times for people."""
import os
import tempfile
import unittest

from helpers import load_script, write_ocr

from gamedecon.data import ScanFileError, load_scan, timecode
from gamedecon.stretch import typed_moment


class TimecodeTest(unittest.TestCase):
    def test_tenths_round_half_up_with_carry(self):
        self.assertEqual(timecode(59960), "1:00.0")
        self.assertEqual(timecode(2250), "0:02.3")
        self.assertEqual(timecode(2749), "0:02.7")
        self.assertEqual(timecode(3600000), "60:00.0")

    def test_moments_as_they_are_typed(self):
        for typed, moment in (("12:34.5", (None, 754500)), (" 754.5 ", (None, 754500)),
                              ("v2:12.5", ("v2", 12500)), ("v2:12:34.5", ("v2", 754500)),
                              ("v1_00012500.jpg", ("v1", 12500)), ("v1_00012500", ("v1", 12500))):
            self.assertEqual(typed_moment(typed), moment, typed)
        for typed in ("soon", "v2:", "12:ab", ""):
            with self.assertRaisesRegex(ValueError, "is not a time"):
                typed_moment(typed)


class LoadTest(unittest.TestCase):
    def test_two_videos_form_one_session(self):
        scan = load_script([(2, ["PLAY"])], [(1, ["PLAY"])])
        self.assertEqual([video.name for video in scan.videos], ["v1", "v2"])
        self.assertEqual(scan.videos[1].offset_ms, 2000)
        self.assertEqual(scan.frames[8].video, "v2")
        self.assertEqual(scan.frames[8].session_ms, 2000)
        self.assertEqual(sum(frame.duration_ms for frame in scan.frames), 3000)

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

    def loaded(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ocr.jsonl")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return load_scan(path)

    def test_text_without_a_header_is_refused(self):
        with self.assertRaisesRegex(ScanFileError, "does not say how v1 was read"):
            self.loaded('{"f": "v1_00000000.jpg", "t": [["PLAY", 0.4, 0.4, 0.2, 0.1, 1]]}\n')

    def test_a_folder_read_by_an_earlier_version_loads(self):
        """0.2 and 0.3 could read parts of the frame and skip what did not change."""
        scan = self.loaded(
            '{"scan": {"version": 2, "video": "v1", "path": "/a.mp4", "duration_ms": 750, "fps": 4, '
            '"start_ms": 0, "end_ms": 750, "mode": "regions", "skip_unchanged": true, '
            '"audit_ms": 2000, "changes": 0, "regions": [{"name": "coins", "box": [0, 0, 1, 0.1]}]}}\n'
            '{"f": "v1_00000000.jpg", "t": [["1,2", 0.4, 0.4, 0.2, 0.1, 1, "coins", true]]}\n'
            '{"f": "v1_00000250.jpg", "t": [["12", 0.4, 0.4, 0.2, 0.1, 1, "coins", false]], '
            '"c": ["coins"]}\n{"f": "v1_00000500.jpg", "t": [], "audit": ["coins"]}\n'
            '{"done": {"video": "v1", "lines": 3, "read": 2, "copied": 1, "errors": 0}}\n')
        self.assertEqual(([text.clipped for frame in scan.frames for text in frame.texts],
                          [frame.copied for frame in scan.frames], scan.problems),
                         ([True, False], [False, True, False], []))


if __name__ == "__main__":
    unittest.main()
