"""Slicing a scan, merging the slices, and reading the results of the evidence tools."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from gamedecon import tools
from gamedecon.media import _clip_errors
from gamedecon.tools import (MIN_SLICE_MS, VideoScan, instant_count, merge_parts, plan_slices,
                            sampling_instant)


class SliceTest(unittest.TestCase):
    def test_sampling_instants_match_the_swift_rule(self):
        self.assertEqual([sampling_instant(k, 4) for k in range(5)], [0, 250, 500, 750, 1000])
        self.assertEqual([sampling_instant(k, 3) for k in range(4)], [0, 333, 667, 1000])
        self.assertEqual(instant_count(35000, 4), 140)
        self.assertEqual(instant_count(35001, 4), 141)

    def test_slices_cover_every_instant_once_and_start_on_instants(self):
        slices = plan_slices("v1", 131000, 4, 4, "/parts")
        self.assertEqual(len(slices), 4)
        self.assertEqual(sum(item.instants for item in slices), 524)
        self.assertEqual(slices[0].start_ms, 0)
        self.assertEqual(slices[-1].end_ms, 131000)
        for first, second in zip(slices, slices[1:]):
            self.assertEqual(first.end_ms, second.start_ms)
            self.assertEqual(second.start_ms % 250, 0)

    def test_a_short_video_is_not_sliced(self):
        self.assertEqual(len(plan_slices("v1", MIN_SLICE_MS - 1, 4, 4, "/parts")), 1)

    def test_merge_writes_one_header_all_lines_in_order_and_one_done(self):
        folder = tempfile.mkdtemp(prefix="gamedecon-merge-")
        try:
            slices = plan_slices("v1", 20000, 1, 2, folder)
            for item in slices:
                with open(item.part, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps({"scan": {"video": "v1", "start_ms": item.start_ms}}) + "\n")
                    for ms in range(item.start_ms, item.end_ms, 1000):
                        handle.write(json.dumps({"f": "v1_%08d.jpg" % ms, "t": []}) + "\n")
                    handle.write(json.dumps({"done": {"video": "v1", "lines": 10, "read": 10,
                                                      "copied": 0, "errors": 0, "seconds": 2.0,
                                                      "longest_hold_ms": 33}}) + "\n")
            ocr = os.path.join(folder, "ocr.jsonl")
            added = merge_parts(VideoScan("v1", "/x.mp4", {"video": "v1", "duration_ms": 20000}),
                                slices, ocr)
            with open(ocr, encoding="utf-8") as handle:
                lines = [json.loads(line) for line in handle]
            self.assertEqual(added, 20)
            self.assertEqual(list(lines[0]), ["scan"])
            self.assertEqual(lines[0]["scan"]["duration_ms"], 20000)
            self.assertEqual([line["f"] for line in lines[1:-1]],
                             ["v1_%08d.jpg" % ms for ms in range(0, 20000, 1000)])
            self.assertEqual(lines[-1]["done"]["lines"], 20)
            self.assertEqual(lines[-1]["done"]["slices"], 2)
            self.assertFalse(any(os.path.exists(item.part) for item in slices))
        finally:
            shutil.rmtree(folder)


# A compiler that takes a moment and writes its output in two steps, as the real one does.
SLOW_COMPILER = """
import os, sys, time
out = sys.argv[sys.argv.index("-o") + 1]
with open(out, "w") as handle:
    handle.write("#!/bin/sh\\n")
    handle.flush()
    time.sleep(0.3)
    handle.write("exit 0\\n")
os.chmod(out, 0o755)
with open(os.environ["COMPILED"], "a") as handle:
    handle.write("once\\n")
"""


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-build-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.log = os.path.join(self.folder, "compiled")
        for patch in (mock.patch.object(tools, "BIN", os.path.join(self.folder, "bin")),
                      mock.patch.object(tools, "SWIFT_COMPILER", [sys.executable, "-c", SLOW_COMPILER]),
                      mock.patch.object(tools.shutil, "which", lambda name: "/usr/bin/" + name),
                      mock.patch.dict(os.environ, {"COMPILED": self.log}),
                      mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_three_threads_build_a_tool_once_and_none_starts_it_half_written(self):
        """review:tools: the first look compiled grab three times at once and could crash."""
        wrong = []

        def use():
            with open(tools.build_tool("grab")) as handle:
                if handle.read() != "#!/bin/sh\nexit 0\n":
                    wrong.append("half-written")
        threads = [threading.Thread(target=use) for _ in range(3)]
        for thread in threads:
            thread.start()
            time.sleep(0.1)
        for thread in threads:
            thread.join()
        self.assertEqual(wrong, [])
        with open(self.log) as handle:
            self.assertEqual(handle.read(), "once\n")
        self.assertEqual(os.listdir(tools.BIN), ["grab"])


class ReadingLockTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-lock-")
        self.addCleanup(shutil.rmtree, self.folder)

    def other(self):
        """What another command says that wants to read into the same folder."""
        code = ("import sys\nfrom gamedecon import tools\ntry:\n    with tools.reading_lock(sys.argv[1]):"
                " print('free')\nexcept tools.ToolError as error: print(error)")
        return subprocess.run([sys.executable, "-c", code, self.folder], cwd=tools.ROOT,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout

    def test_only_one_command_reads_into_a_folder(self):
        with tools.reading_lock(self.folder):
            with tools.reading_lock(self.folder):        # the parts of one command
                self.assertIn("Another command is reading", self.other())
        self.assertEqual(self.other(), "free\n")
        self.assertEqual(os.listdir(self.folder), [])

    def scan_with(self, seconds):
        """Run a slice with a stand-in for the scan tool that sleeps; returns its process."""
        with open(os.path.join(self.folder, "scan"), "w") as handle:
            handle.write("#!/bin/sh\nexec sleep %d\n" % seconds)
        os.chmod(handle.name, 0o755)
        parts = os.path.join(self.folder, tools.PARTS_FOLDER)
        os.makedirs(parts, exist_ok=True)
        video = VideoScan("v1", "/x.mp4", {"duration_ms": 1000})
        item = plan_slices("v1", 1000, 4, 1, parts)[0]
        with mock.patch.object(tools, "build_tool", lambda name: handle.name):
            process, log = tools._start_slice(item, video, tools.ScanSettings(), 1)
        log.close()
        return process

    def test_left_over_scan_processes_keep_the_lock(self):
        with tools.reading_lock(self.folder):
            process = self.scan_with(30)
        try:
            self.assertIn("its last processes are still running", self.other())
        finally:
            process.kill()
            process.wait()
        self.assertEqual(self.other(), "free\n")

    def test_kill_ends_like_control_c(self):
        with self.assertRaises(KeyboardInterrupt):
            with tools._ending_on_sigterm():
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)


class MediaTest(unittest.TestCase):
    def test_clip_errors_are_read_per_clip(self):
        stderr = ("clip: attempt_002.mp4: the segment starts at 40000 ms, after the end of a.mp4\n"
                  "clip: attempt_003.mp4: cannot open b.mp4\n")
        self.assertEqual(_clip_errors(stderr), {
            "attempt_002.mp4": "the segment starts at 40000 ms, after the end of a.mp4",
            "attempt_003.mp4": "cannot open b.mp4"})


if __name__ == "__main__":
    unittest.main()


class ClipLengthTest(unittest.TestCase):
    """GD-10: clips must not copy whole recordings."""

    def test_a_short_attempt_keeps_its_whole_clip(self):
        from gamedecon.pipeline import shorten_segments
        self.assertEqual(shorten_segments([("a", 0, 40000)], 60000), [("a", 0, 40000)])

    def test_a_long_attempt_keeps_its_start_and_its_end(self):
        from gamedecon.pipeline import shorten_segments
        self.assertEqual(shorten_segments([("a", 10000, 472000)], 60000),
                         [("a", 10000, 40000), ("a", 442000, 472000)])

    def test_an_attempt_over_two_files_keeps_the_start_of_one_and_the_end_of_the_other(self):
        from gamedecon.pipeline import shorten_segments
        self.assertEqual(shorten_segments([("a", 0, 100000), ("b", 0, 100000)], 60000),
                         [("a", 0, 30000), ("b", 70000, 100000)])
