"""Clips, frames and what they were made from (evidence.py), with stand-ins for the Swift tools."""
import json
import os
import unittest
from unittest import mock

from helpers import BuiltFolder

from gamedecon import evidence
from gamedecon.deliver import deliver
from gamedecon.evidence import Evidence, shorten_segments
from gamedecon.media import ClipResult, GrabResult


class ClipLengthTest(unittest.TestCase):
    """GD-10: clips must not copy whole recordings."""

    def test_a_short_attempt_keeps_its_whole_clip(self):
        self.assertEqual(shorten_segments([("a", 0, 40000)], 60000), [("a", 0, 40000)])

    def test_a_long_attempt_keeps_its_start_and_its_end(self):
        self.assertEqual(shorten_segments([("a", 10000, 472000)], 60000),
                         [("a", 10000, 40000), ("a", 442000, 472000)])

    def test_an_attempt_over_two_files_keeps_the_start_of_one_and_the_end_of_the_other(self):
        self.assertEqual(shorten_segments([("a", 0, 100000), ("b", 0, 100000)], 60000),
                         [("a", 0, 30000), ("b", 70000, 100000)])


class LedgerTest(BuiltFolder):
    def test_a_file_is_made_again_when_it_was_made_from_something_else(self):
        path = os.path.join(self.out, "a.jpg")

        def wanted(made_from):
            ledger = Evidence(self.out)
            wanted = ledger.want("a.jpg", made_from)
            open(path, "w").close()
            ledger.finish()
            return wanted
        self.assertEqual([wanted("x"), wanted("x"), wanted("y")], [True, False, True])
        Evidence(self.out).finish()          # nobody wants it any more
        self.assertFalse(os.path.exists(path))


class ClipsTest(BuiltFolder):
    def test_a_clip_leaves_out_ads_and_a_failed_one_loses_its_link(self):
        self.record([(60, ["PLAY"])], [(40, ["PLAY"])])
        videos = [os.path.join(self.folder, name) for name in ("a.mp4", "b.mp4")]
        path = os.path.join(self.out, "ocr.jsonl")
        text = self.text("ocr.jsonl")
        for number, video in enumerate(videos, 1):
            open(video, "w").close()
            text = text.replace("/nonexistent/v%d.mp4" % number, video)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        cut = []

        def clips(requests):
            cut.extend(requests)
            return [ClipResult(request.output, number == 0, "" if number == 0 else "no space")
                    for number, request in enumerate(requests)]
        self.build(levels=[
            {"level": 1, "start_s": 5, "end_s": 20, "result": "win", "result_s": 22},
            {"level": 2, "start_s": 50, "end_s": 10, "end_video": "v2", "result": "quit"}],
            ads=[{"start_s": 10, "end_s": 15}])
        with mock.patch.object(evidence, "clips", clips), \
                mock.patch.object(evidence, "grab", lambda *args, **options: GrabResult()):
            deliver(self.out, os.path.join(self.folder, "answers.json"), say=self.said.append)
        self.assertEqual([request.segments for request in cut], [
            [(videos[0], 4000, 10000), (videos[0], 15000, 24000)],
            [(videos[0], 49000, 60000), (videos[1], 0, 12000)]])
        self.assertEqual([row["clip"] for row in self.table("attempts.csv")],
                         ["clips/attempt_001_level_001_try_1.mp4", ""])
        self.assertIn("The clip of attempt 2 could not be cut: no space",
                      [row["detail"] for row in self.table("coverage.csv")])

    def test_nothing_is_cut_from_another_file_at_the_place_of_a_recording(self):
        self.record([(60, ["PLAY"])])
        video = os.path.join(self.folder, "a.mp4")
        with open(video, "w") as handle:
            handle.write("another recording")
        text = self.text("ocr.jsonl").replace("/nonexistent/v1.mp4", video)
        with open(os.path.join(self.out, "ocr.jsonl"), "w", encoding="utf-8") as handle:
            handle.write(text)
        made = []

        def build(size):
            with open(os.path.join(self.out, "run.json"), "w", encoding="utf-8") as handle:
                json.dump({"videos": [{"name": "v1", "path": video, "size": size}]}, handle)
            del made[:]
            deliver(self.out, os.path.join(self.folder, "answers.json"), say=self.said.append)
            return [row["detail"] for row in self.table("coverage.csv")
                    if row["kind"] == "evidence_unavailable"]

        def clips(requests):
            made.extend(requests)
            return [ClipResult(request.output, True, "") for request in requests]

        def grab(*args, **options):
            made.append(args)
            return GrabResult()
        self.build(levels=[{"level": 1, "start_s": 5, "end_s": 20, "result": "win"}])
        with mock.patch.object(evidence, "clips", clips), mock.patch.object(evidence, "grab", grab):
            details = build(5)
            self.assertEqual((len(details), made), (1, []))
            self.assertIn("Another file lies where the recording(s) v1 were read from", details[0])
            build(os.path.getsize(video))
            self.assertTrue(made)


if __name__ == "__main__":
    unittest.main()
