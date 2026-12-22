"""Which small counter boxes are read again, enlarged, and how the results are kept. No video is
needed: the results of the zoom tool are made up."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import helpers
from test_zoom import INSIDE, rules_with

from gamedecon import zoom
from gamedecon.counters import read_counters
from gamedecon.pipeline import clear_run
from gamedecon.tools import ToolError, tool_sources


class ReadEnlargedTest(unittest.TestCase):
    """Which frames are read again, the cache, and recordings that are gone."""

    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="gamedecon-zoom-test-")
        self.addCleanup(shutil.rmtree, self.out)
        self.recording = os.path.join(self.out, "recording.mp4")
        open(self.recording, "w").close()
        self.asked = []

    def fake_run(self, jobs, cache):
        for video, boxes, requests in jobs:
            for ms, numbers in requests:
                for number in numbers:
                    self.asked.append((video.name, ms, boxes[number]))
                    found = cache.setdefault((video.name, boxes[number]), {})
                    found[str(ms)] = [["3"] + INSIDE]
        return []

    def go(self, rules, path=None, run=None):
        """Level 1 for 1 s (the badge is read on the second half), then a menu for 1 s."""
        scan, _, _ = helpers.timeline_of([(0.5, ["Level 1"]), (0.5, ["Level 1", "x3"]),
                                          (1.0, ["PLAY"])], rules=rules)
        scan.videos[0].path = self.recording if path is None else path
        self.asked = []
        with mock.patch.object(zoom, "_run", run or self.fake_run):
            items = zoom.read_enlarged(scan.frames, scan.videos, rules, self.out, lambda text: None)
        series = read_counters(scan.frames, rules)["booster:Hammer"]
        return items, [reading.value for reading in series]

    def test_only_empty_boxes_on_the_counters_screens_are_read(self):
        items, values = self.go(rules_with(pattern="^x?({number})$"))
        self.assertEqual(self.asked, [("v1", 0, "0.1,0.8,0.3,0.9"), ("v1", 250, "0.1,0.8,0.3,0.9")])
        self.assertEqual(values, [3, 3, 3, 3, None, None, None, None])
        self.assertEqual(items, [])

    def test_a_repeat_reads_nothing_and_a_changed_box_is_read_again(self):
        self.go(rules_with())
        _, values = self.go(rules_with())
        self.assertEqual(self.asked, [])
        self.assertEqual(values[:2], [3, 3])
        self.go(rules_with(count_box=[0.1, 0.8, 0.31, 0.9]))
        self.assertEqual([box for _, _, box in self.asked], ["0.1,0.8,0.31,0.9"] * 2)

    def test_a_damaged_or_older_cache_is_made_again(self):
        self.go(rules_with())
        path = os.path.join(self.out, zoom.CACHE_FILE)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("not json\n")
        self.go(rules_with())
        self.assertEqual(len(self.asked), 2)
        with mock.patch.object(zoom, "METHOD", zoom.METHOD + 1):
            self.go(rules_with())
        self.assertEqual(len(self.asked), 2)

    def test_rules_without_the_key_read_nothing_and_write_nothing(self):
        self.go(rules_with(zoom_on=False))
        self.assertEqual(self.asked, [])
        self.assertFalse(os.path.exists(os.path.join(self.out, zoom.CACHE_FILE)))

    def test_recordings_that_are_gone_give_a_warning_and_the_cache_still_counts(self):
        items, values = self.go(rules_with(), path="/nonexistent/v1.mp4")
        self.assertEqual({item.kind for item in items}, {"evidence_unavailable"})
        self.assertIn("no longer at the path", items[0].detail)
        self.assertEqual(items[1].count, 2)
        self.assertEqual(values[:2], [None, None])

    def test_readings_made_before_the_recording_went_away_are_kept(self):
        self.go(rules_with())
        os.remove(self.recording)
        items, values = self.go(rules_with())
        self.assertEqual((items, values[:2]), ([], [3, 3]))

    def test_a_tool_that_cannot_be_built_is_a_warning_not_a_crash(self):
        def broken(jobs, cache):
            raise ToolError("The Swift compiler is missing.")
        items, values = self.go(rules_with(), run=broken)
        self.assertIn("The Swift compiler is missing.", items[0].detail)
        self.assertEqual(values[:2], [None, None])

    def test_starting_over_removes_the_cache(self):
        self.go(rules_with())
        clear_run(self.out)
        self.assertFalse(os.path.exists(os.path.join(self.out, zoom.CACHE_FILE)))

    def test_the_languages_of_the_scan_are_used(self):
        scan = helpers.load_script([(1.0, ["Level 1"])])
        self.assertEqual(zoom._languages(scan.videos[0]), "en-US")
        scan.videos[0].settings["lang"] = ["en-US", "tr-TR"]
        self.assertEqual(zoom._languages(scan.videos[0]), "en-US,tr-TR")

    def test_the_cache_is_one_line_per_recording_and_box(self):
        self.go(rules_with())
        with open(os.path.join(self.out, zoom.CACHE_FILE), encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle]
        self.assertEqual([line.get("box") for line in lines], [None, "0.1,0.8,0.3,0.9"])
        self.assertEqual(sorted(lines[1]["frames"]), ["0", "250"])


class ZoomToolTest(unittest.TestCase):
    def test_the_tool_is_built_from_the_shared_helpers(self):
        names = [os.path.basename(path) for path in tool_sources("zoom")]
        self.assertIn("EnlargedReading.swift", names)
        self.assertEqual(names[-1], "main.swift")


if __name__ == "__main__":
    unittest.main()
