"""Builders for tests: synthetic read text and built results, without any video.

A script is a list of (seconds, [texts]) steps. Every step becomes lines at a fixed sampling
step, and each text is placed where a game would show it: "Level 3" top right, "Coins 1250"
top left, a clock like "1:30" under it, short words with an "x" (booster counts) at the
bottom, everything else in the middle.
"""
import csv
import json
import os
import re
import shutil
import tempfile
import unittest
from typing import Dict, List, Optional, Sequence, Tuple

from gamedecon.data import load_scan
from gamedecon.deliver import deliver
from gamedecon.model import Analysis, ScanData

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEP_MS = 250

# Where texts are placed: (x, y, w, h), fractions of the frame, top-left origin.
TOP_LEFT = (0.05, 0.03, 0.3, 0.03)
TOP_RIGHT = (0.7, 0.03, 0.2, 0.03)
TIMER = (0.42, 0.11, 0.16, 0.03)
CENTRE = (0.25, 0.45, 0.5, 0.05)
BOOSTER_BAR = (0.15, 0.85, 0.1, 0.03)

def place(text: str) -> Tuple[float, float, float, float]:
    """Where a game would show this text."""
    if text.startswith("Level"):
        return TOP_RIGHT
    if text.startswith("Coins"):
        return TOP_LEFT
    if re.match(r"^\d{1,2}:\d\d$", text):
        return TIMER
    if re.match(r"^x\d+$", text):
        return BOOSTER_BAR
    return CENTRE


def script_lines(script: Sequence[Tuple[float, Sequence[str]]], video: str = "v1",
                 step_ms: int = STEP_MS) -> List[Dict[str, object]]:
    """Frame lines of ocr.jsonl for a script."""
    lines = []
    ms = 0
    for seconds, texts in script:
        for _ in range(int(round(seconds * 1000 / step_ms))):
            items = []
            for text in texts:
                if text == "<error>":
                    continue
                x, y, w, h = place(text)
                items.append([text, x, y, w, h, 1.0])
            line: Dict[str, object] = {"f": "%s_%08d.jpg" % (video, ms), "t": items}
            if "<error>" in texts:
                line["err"] = "could not decode frame"
            lines.append(line)
            ms += step_ms
    return lines


def write_ocr(videos: Sequence[Sequence[Tuple[float, Sequence[str]]]], path: str,
              step_ms: int = STEP_MS, recorded: Optional[Sequence[str]] = None,
              complete: bool = True) -> str:
    """Write an ocr.jsonl with one header, the lines and a done line per video."""
    with open(path, "w", encoding="utf-8") as handle:
        for number, script in enumerate(videos, 1):
            name = "v%d" % number
            lines = script_lines(script, name, step_ms)
            duration = len(lines) * step_ms
            header = {"video": name, "path": "/nonexistent/%s.mp4" % name, "duration_ms": duration,
                      "recorded": recorded[number - 1] if recorded else "",
                      "native_width": 1080, "native_height": 2340,
                      "fps": 1000.0 / step_ms, "start_ms": 0, "end_ms": duration}
            handle.write(json.dumps({"scan": header}) + "\n")
            for line in lines:
                handle.write(json.dumps(line) + "\n")
            if complete:
                handle.write(json.dumps({"done": {"video": name, "lines": len(lines),
                                                  "read": len(lines), "copied": 0,
                                                  "errors": 0}}) + "\n")
    return path


def load_script(*videos: Sequence[Tuple[float, Sequence[str]]], step_ms: int = STEP_MS,
                recorded: Optional[Sequence[str]] = None) -> ScanData:
    """Write a script to a temporary ocr.jsonl and load it."""
    handle = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
    handle.close()
    try:
        write_ocr(videos, handle.name, step_ms, recorded)
        return load_scan(handle.name)
    finally:
        os.remove(handle.name)


class BuiltFolder(unittest.TestCase):
    """A folder with read text, and what `gamedecon build` makes of answers about it."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-build-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.out = os.path.join(self.folder, "out")
        os.makedirs(self.out)
        self.said: List[str] = []

    def record(self, *videos: Sequence[Tuple[float, Sequence[str]]],
               recorded: Optional[Sequence[str]] = None) -> None:
        write_ocr(videos, os.path.join(self.out, "ocr.jsonl"), recorded=recorded)

    def build(self, author: str = "Ann Example", **answers: object) -> Analysis:
        self.said = []
        path = os.path.join(self.folder, "answers.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(answers, handle)
        return deliver(self.out, path, author, clips="none", say=self.said.append)

    def table(self, name: str) -> List[Dict[str, str]]:
        with open(os.path.join(self.out, name), encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    def text(self, name: str) -> str:
        with open(os.path.join(self.out, name), encoding="utf-8") as handle:
            return handle.read()
