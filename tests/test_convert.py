"""Recordings that macOS cannot open, and the sheet before reading. The real ffmpeg and Swift tools
are not needed: a small script stands in for ffmpeg, and "macOS" opens files that say MP4."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from gamedecon import convert, peek
from gamedecon.convert import converted_recordings, readable_recordings
from gamedecon.media import GrabResult
from gamedecon.model import VideoInfo
from gamedecon.signs import LEVEL_WORDS, fold, level_named
from gamedecon.stretch import replaced_recordings
from gamedecon.tools import ToolError, VideoScan

try:
    from PIL import Image
except ImportError:
    Image = None

# Prints what the real one prints about a stream; copying works for files that say so.
FFMPEG = """#!%s
import os, sys
args = sys.argv[1:]
with open(os.environ["FFMPEG_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
if "-encoders" in args:
    print(" V....D libx264              libx264 H.264")
    sys.exit()
kind = open(args[args.index("-i") + 1]).read()
if args[-2] == "-i":
    print("  Stream #0:0(eng): Video: %%s, 1080x2400, 60 fps" %% {
        "vp8": "vp8, yuv420p(tv, bt709)", "10 bit": "h264 (High 10), yuv420p10le(tv)",
        }.get(kind, "h264 (High) (H264 / 0x34363248), yuv420p(tv, bt709, progressive)"))
    sys.exit(1)
if kind == "broken":
    print("Invalid data found", file=sys.stderr)
    sys.exit(1)
open(args[-1], "w").write("odd" if kind == "odd copy" and "copy" in args else "MP4 of " + kind)
""" % sys.executable


class ConvertTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-convert-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.out = os.path.join(self.folder, "out")
        self.log = os.path.join(self.folder, "log")
        self.ffmpeg = self.file("ffmpeg", FFMPEG)
        os.chmod(self.ffmpeg, 0o755)
        self.said = []
        for patch in (mock.patch.object(convert, "find_ffmpeg", lambda: self.ffmpeg),
                      mock.patch.object(convert, "video_problem", self.problem),
                      mock.patch.dict(os.environ, {"FFMPEG_LOG": self.log})):
            patch.start()
            self.addCleanup(patch.stop)

    def file(self, name, content):
        path = os.path.join(self.folder, name)
        with open(path, "w") as handle:
            handle.write(content)
        return path

    @staticmethod
    def problem(path):
        with open(path) as handle:
            return "" if handle.read().startswith("MP4") else "cannot open %s" % path

    def readable(self, *videos):
        return readable_recordings(videos, self.out, self.said.append)

    def runs(self):
        """The conversions that were started: what was asked for the pictures."""
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            lines = handle.read().splitlines()
        return [line.split("-c:v ")[1].split()[0] for line in lines if "-c:v " in line]

    def test_a_recording_that_macos_opens_is_read_where_it_is(self):
        path = self.file("a.mp4", "MP4")
        self.assertEqual(self.readable(path), [path])
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(self.runs(), [])

    def test_pictures_are_copied_when_macos_knows_them_and_made_anew_otherwise(self):
        for kind, runs in (("good", ["copy"]), ("vp8", ["libx264"]), ("10 bit", ["libx264"]),
                           ("odd copy", ["copy", "libx264"])):
            with self.subTest(kind):
                self.setUp()
                path = self.file("a.mkv", kind)
                os.utime(path, (1000, 2000))
                target, = self.readable(path)
                self.assertEqual(target, os.path.join(self.out, "converted", "v1.mp4"))
                self.assertEqual(self.runs(), runs)
                self.assertEqual(int(os.path.getmtime(target)), 2000)   # when it was recorded
                self.assertEqual(sorted(os.listdir(os.path.dirname(target))),
                                 ["converted.json", "v1.mp4"])

    def test_it_is_converted_once_and_again_when_the_recording_is_another(self):
        path, fine = self.file("a.mkv", "good"), self.file("b.mp4", "MP4")
        first = self.readable(fine, path)
        self.assertEqual([os.path.basename(one) for one in first], ["b.mp4", "v2.mp4"])
        self.assertEqual(self.readable(fine, path), first)
        self.assertEqual(self.runs(), ["copy"])
        self.file("a.mkv", "vp8")
        self.readable(fine, path)
        self.assertEqual(self.runs(), ["copy", "libx264"])
        self.readable(fine)                              # the MP4 of the other one goes
        self.assertEqual(converted_recordings(self.out), {})
        self.assertEqual(os.listdir(os.path.join(self.out, "converted")), ["converted.json"])

    def test_without_ffmpeg_the_owner_hears_what_to_do(self):
        path = self.file("a.mkv", "good")
        with mock.patch.object(convert, "find_ffmpeg", lambda: ""):
            with self.assertRaisesRegex(ToolError, "cannot open .*\n.*brew install ffmpeg"):
                self.readable(path)

    def test_a_damaged_file_says_both_problems_and_leaves_nothing(self):
        with self.assertRaisesRegex(ToolError, "cannot open .*\nffmpeg could not .*Invalid data found"):
            self.readable(self.file("a.mkv", "broken"))
        self.assertEqual(os.listdir(os.path.join(self.out, "converted")), [])

    def test_the_converted_file_is_not_taken_for_a_replaced_recording(self):
        path = self.file("a.mkv", "good")
        target, = self.readable(path)
        with open(os.path.join(self.out, "run.json"), "w") as handle:
            json.dump({"videos": [{"name": "v1", "path": path, "size": 4}]}, handle)
        videos = [VideoInfo(name="v1", path=target)]
        self.assertEqual(replaced_recordings(self.out, videos), [])
        with open(target, "a") as handle:
            handle.write("another")
        self.assertEqual(replaced_recordings(self.out, videos), videos)


class LevelLabelTest(unittest.TestCase):
    def test_a_level_is_known_in_other_scripts(self):
        for text in ("Level 34", "Уровень 34", "УРОВЕНЬ 34", "Рівень 34", "レベル34", "レベル 34",
                     "ステージ 34", "레벨 34", "المستوى 34", "ด่าน 34", "Stufe 34"):
            self.assertEqual(level_named(text), 34, text)
            folded = fold(text)
            self.assertTrue(any(folded == word + "34" for word in LEVEL_WORDS), text)
        self.assertIsNone(level_named("コイン 34"))


class PeekTest(unittest.TestCase):
    def test_the_pictures_are_spread_over_the_whole_session(self):
        self.assertEqual(peek.peek_times([12000]), [(0, 500 + 1000 * n) for n in range(12)])
        times = peek.peek_times([60000, 60000, 100])
        self.assertEqual([number for number, _ in times], [0] * 6 + [1] * 6 + [2])

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_one_sheet_and_the_command_that_goes_on(self):
        folder = tempfile.mkdtemp(prefix="gamedecon-peek-test-")
        self.addCleanup(shutil.rmtree, folder)
        shapes = {"v1": (200, 400), "v2": (400, 200)}

        def describe(prefix, path, settings):
            return VideoScan(prefix, path, {"duration_ms": 30000, "native_width": shapes[prefix][0],
                                            "native_height": shapes[prefix][1]})

        def grab(path, prefix, times, out, width=0, nearest=False):
            result = GrabResult()
            for ms in times:
                result.paths[ms] = os.path.join(out, "%s_%d.jpg" % (prefix, ms))
                Image.new("RGB", shapes[prefix], (200, 30, 30)).save(result.paths[ms])
            return result

        said = []
        with mock.patch.object(peek, "describe_video", describe), mock.patch.object(peek, "grab", grab):
            sheet = peek.peek(["/x/v1.mp4", "b.mp4"], ["my game.mkv", "b.mp4"], folder, said.append)
        self.assertEqual(sheet, os.path.join(folder, "look", "peek.jpg"))
        self.assertTrue(os.path.exists(sheet))
        self.assertFalse(os.path.exists(os.path.join(folder, "looked.jsonl")))
        self.assertIn("12 pictures", said[0])
        self.assertIn("read 'my game.mkv' b.mp4 --out %s" % folder, said[0])


if __name__ == "__main__":
    unittest.main()
