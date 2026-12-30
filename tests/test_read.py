"""`gamedecon read`: the reading half of a run, on its own."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from gamedecon import pipeline
from gamedecon.pipeline import PipelineError, RunOptions, clear_run, read_recordings, run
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
        for name, new in (("scan_videos", self.fake_scan), ("audio", lambda *args: "written")):
            patch = mock.patch.object(pipeline, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def fake_scan(self, videos, out_dir, settings, jobs, say):
        self.scanned.append(videos)
        return True

    def options(self, **changes):
        values = dict(videos=[self.video], rules_path="", out_dir=self.out,
                      settings=ScanSettings(), jobs=1)
        values.update(changes)
        return RunOptions(**values)

    def test_read_reads_and_says_what_comes_next(self):
        read_recordings(self.options(), self.said.append)
        self.assertEqual(self.scanned, [[("v1", self.video)]])
        manifest = pipeline._read_json(os.path.join(self.out, "run.json"))
        self.assertEqual(manifest["scan"], "complete")
        last = self.said[-1]
        for words in ("look --out", "text --out", os.path.join(self.folder, "answers.json"),
                      "check --out"):
            self.assertIn(words, last)

    def test_run_without_rules_reads_the_same_and_speaks_of_rules(self):
        self.assertIsNone(run(self.options(), self.said.append))
        self.assertEqual(len(self.scanned), 1)
        self.assertIn("write the rules", self.said[-1])

    def test_other_recordings_are_never_mixed_into_a_folder(self):
        read_recordings(self.options(), self.said.append)
        other = os.path.join(self.folder, "b.mp4")
        open(other, "w").close()
        with self.assertRaisesRegex(PipelineError, "already holds another run"):
            read_recordings(self.options(videos=[other]), self.said.append)

    def test_starting_over_forgets_what_was_looked_at(self):
        os.makedirs(os.path.join(self.out, "look"))
        for name in ("looked.jsonl", "boards_checked.json"):
            open(os.path.join(self.out, name), "w").close()
        clear_run(self.out)
        self.assertEqual(os.listdir(self.out), [])


if __name__ == "__main__":
    unittest.main()
