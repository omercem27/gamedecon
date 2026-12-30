"""`gamedecon read`: what it does around the reading itself, and which folders it goes on with."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from gamedecon import reading
from gamedecon.reading import clear_run, peek_recordings, read_json, read_recordings
from gamedecon.tools import ScanSettings, ToolError


class ReadTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-read-test-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.video = os.path.join(self.folder, "a.mp4")
        open(self.video, "w").close()
        self.out = os.path.join(self.folder, "out")
        self.said = []
        self.scanned = []
        for name, stand_in in (("scan_videos", self.fake_scan), ("readable_recordings", self.readable),
                                ("check_settings", self.check_settings)):
            patch = mock.patch.object(reading, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def fake_scan(self, videos, out_dir, settings, jobs, say):
        self.scanned.append(videos)
        return True

    @staticmethod
    def check_settings(path, settings):
        if settings.lang == "xx-YY":
            raise ToolError("cannot read the language")

    @staticmethod
    def readable(videos, out_dir, say):
        """An MKV is read from the MP4 made of it; everything else where it is."""
        return [os.path.join(out_dir, "converted", "v%d.mp4" % number) if path.endswith(".mkv")
                else path for number, path in enumerate(videos, 1)]

    def read(self, videos=None, fresh=False, **settings):
        read_recordings(videos or [self.video], self.out, ScanSettings(**settings), 1, fresh,
                        self.said.append)

    def test_read_reads_and_says_what_comes_next(self):
        self.read()
        self.assertEqual(self.scanned, [[("v1", self.video)]])
        self.assertEqual(read_json(os.path.join(self.out, "run.json"))["scan"], "complete")
        for words in ("look --out", "text --out", os.path.join(self.folder, "answers.json"),
                      "check --out"):
            self.assertIn(words, self.said[-1])

    def test_the_converted_file_is_read_and_the_recording_remembered(self):
        recording = os.path.join(self.folder, "b.mkv")
        open(recording, "w").close()
        self.read([self.video, recording])
        self.assertEqual(self.scanned, [[("v1", self.video), ("v2", os.path.join(
            self.out, "converted", "v2.mp4"))]])
        videos = read_json(os.path.join(self.out, "run.json"))["videos"]
        self.assertEqual([video["path"] for video in videos], [self.video, recording])

    def test_an_unknown_language_leaves_no_mark_in_the_folder(self):
        self.assertRaises(ToolError, self.read, lang="xx-YY")
        self.read()

    def test_a_first_look_never_touches_the_folder_of_other_recordings(self):
        other = os.path.join(self.folder, "b.mp4")
        open(other, "w").close()
        with mock.patch.object(reading, "peek") as peek:
            peek_recordings([self.video], self.out)      # before reading, and after it
            self.read(lang="ja-JP")
            peek_recordings([self.video], self.out)
            self.assertEqual(peek.call_count, 2)
            with self.assertRaisesRegex(ValueError, "holds another run: it was made from other"):
                peek_recordings([other], self.out)

    def test_other_recordings_or_settings_are_never_mixed_into_a_folder(self):
        self.read()
        other = os.path.join(self.folder, "b.mp4")
        open(other, "w").close()
        with self.assertRaisesRegex(ValueError, "already holds another run: it was made from other"):
            self.read([other])
        with self.assertRaisesRegex(ValueError, "it was made with fps 4.0, you asked for 2.0"):
            self.read(fps=2.0)
        self.read([other], fresh=True)
        self.assertIn("Starting over in %s (--fresh)." % self.out, self.said)
        self.read([other])

    def test_a_folder_read_by_an_earlier_version_is_still_the_same_run(self):
        """run.json of 0.2 and 0.3 has settings that are gone since."""
        self.read()
        path = os.path.join(self.out, "run.json")
        for skipped in (False, True):
            manifest = read_json(path)
            manifest.update(gamedecon="0.2.4", warnings=[], settings={
                "fps": 4.0, "width": 0, "lang": "en-US", "fast": False, "regions_file": "",
                "skip_unchanged": skipped, "audit_ms": 2000, "changes": 0.0})
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(manifest, handle)
            if skipped:                # it did make a difference: that text is another one
                self.assertRaisesRegex(ValueError, "made with other settings", self.read)
            else:
                self.read()

    def test_starting_over_forgets_what_was_looked_at(self):
        os.makedirs(os.path.join(self.out, "look"))
        for name in ("looked.jsonl", "boards_checked.json"):
            open(os.path.join(self.out, name), "w").close()
        clear_run(self.out)
        self.assertEqual(os.listdir(self.out), [])


if __name__ == "__main__":
    unittest.main()
