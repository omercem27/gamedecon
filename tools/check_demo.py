"""The checks of `make check` that need real videos (run after `make demo`).

1. Classic regression: the new pipeline with the 0.1.0 rules gives the same attempts as
   0.1.0 did on the 0.1.0 demo (the eight 0.1.0 columns of attempts.csv, row for row).
2. Slices: the sliced scan in demo/out has the same lines and texts as one serial scan.
3. Resume: a scan killed in the middle and started again writes the same lines.
4. End to end: tests/test_demo_end_to_end.py (demo/out against demo/demo.truth.json).

Exits with 1 and says what differs when any check fails.
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from gamedecon.tools import build_tool  # noqa: E402

CLASSIC_COLUMNS = ["video", "level", "try", "start", "end", "play_seconds", "segments", "result"]
KILL_AFTER_S = 3.0


def rows(path: str) -> List[Dict[str, str]]:
    with open(path, encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def check_classic() -> List[str]:
    found = rows(os.path.join(ROOT, "demo", "out_classic", "attempts.csv"))
    expected = rows(os.path.join(ROOT, "tests", "fixtures", "classic", "attempts.csv"))
    found_values = [[row[column] for column in CLASSIC_COLUMNS] for row in found]
    expected_values = [[row[column] for column in CLASSIC_COLUMNS] for row in expected]
    if found_values != expected_values:
        return ["Classic regression: attempts differ from 0.1.0.\n  0.1.0: %s\n  now:   %s"
                % (expected_values, found_values)]
    return []


def frame_texts(path: str, video: str) -> Dict[str, List[str]]:
    texts = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            data = json.loads(line)
            if "f" in data and data["f"].startswith(video + "_"):
                texts[data["f"]] = [item[0] for item in data["t"]]
    return texts


def serial_scan(video: str, out_path: str) -> None:
    subprocess.run([build_tool("scan"), video, out_path, "--prefix", "v1"], check=True,
                   stdout=subprocess.DEVNULL)


def check_slices(serial: str) -> List[str]:
    sliced = frame_texts(os.path.join(ROOT, "demo", "out", "ocr.jsonl"), "v1")
    single = frame_texts(serial, "v1")
    if list(sliced) != list(single):
        return ["Slices: the sliced scan has other frame names than one serial scan."]
    differing = [name for name in single if single[name] != sliced[name]]
    if differing:
        return ["Slices: %d frames were read differently, first %s." % (len(differing),
                                                                         differing[0])]
    return []


def check_resume(video: str, serial: str, folder: str) -> List[str]:
    resumed = os.path.join(folder, "resumed.jsonl")
    process = subprocess.Popen([build_tool("scan"), video, resumed, "--prefix", "v1"],
                               stdout=subprocess.DEVNULL)
    time.sleep(KILL_AFTER_S)
    process.kill()
    process.wait()
    partial = len(frame_texts(resumed, "v1"))
    serial_scan(video, resumed)
    if frame_texts(resumed, "v1") != frame_texts(serial, "v1"):
        return ["Resume: a scan killed after %d frames and resumed differs from one run."
                % partial]
    print("  resume: killed after %d frames, resumed, identical" % partial)
    return []


def main() -> int:
    problems = check_classic()
    print("  classic regression: %s" % ("OK" if not problems else "DIFFERENT"))
    folder = tempfile.mkdtemp(prefix="gamedecon-check-")
    try:
        video = os.path.join(ROOT, "demo", "demo_part1.mp4")
        serial = os.path.join(folder, "serial.jsonl")
        serial_scan(video, serial)
        found = check_slices(serial)
        print("  sliced scan versus one serial scan: %s" % ("identical" if not found else "DIFFERENT"))
        problems += found + check_resume(video, serial, folder)
    finally:
        shutil.rmtree(folder)
    suite = unittest.defaultTestLoader.discover(os.path.join(ROOT, "tests"),
                                                pattern="test_demo_end_to_end.py")
    outcome = unittest.TextTestRunner(verbosity=1).run(suite)
    if not outcome.wasSuccessful() or outcome.skipped:
        problems.append("The end-to-end comparison with demo.truth.json failed or was skipped.")
    for problem in problems:
        print("PROBLEM: " + problem)
    print("check_demo: %s" % ("all checks passed" if not problems else "%d problem(s)" % len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
