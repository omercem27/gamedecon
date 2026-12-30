"""`gamedecon read`: what it does around the reading itself, and which folders it goes on with."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from gamedecon import reading
from gamedecon.reading import clear_run, read_json, read_recordings
from gamedecon.tools import ScanSettings


class ReadTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-read-test-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.video = os.path.join(self.folder, "a.mp4")
        open(self.video, "w").close()
        self.out = os.path.join(self.folder, "out")
        self.said = []
        self.scanned = []
        patch = mock.patch.object(reading, "scan_videos", self.fake_scan)
        patch.start()
        self.addCleanup(patch.stop)

    def fake_scan(self, videos, out_dir, settings, jobs, say):
        self.scanned.append(videos)
        return True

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
