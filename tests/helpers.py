"""Builders for tests: synthetic OCR results, rules and analyses, without any video.

A script is a list of (seconds, [texts]) steps. Every step becomes lines at a fixed sampling
step, and each text is placed where a game would show it: "Level 3" top right, "Coins 1250"
top left, a clock like "1:30" under it, short words with an "x" (booster counts) at the
bottom, everything else in the middle. That matches the boxes of `RULES` below.
"""
import json
import os
import re
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple

from gamedecon.classify import classify_frames
from gamedecon.data import load_scan
from gamedecon.model import ScanData
from gamedecon.rules import Rules, parse_rules
from gamedecon.timeline import build_timeline

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEP_MS = 250

# Where texts are placed: (x, y, w, h), fractions of the frame, top-left origin.
TOP_LEFT = (0.05, 0.03, 0.3, 0.03)
TOP_RIGHT = (0.7, 0.03, 0.2, 0.03)
TIMER = (0.42, 0.11, 0.16, 0.03)
DIFFICULTY = (0.4, 0.16, 0.2, 0.03)
CENTRE = (0.25, 0.45, 0.5, 0.05)
BOOSTER_BAR = (0.15, 0.85, 0.1, 0.03)

RULES_CONFIG = {
    "game": "Test Game",
    "level": {"pattern": "^Level\\s*(\\d+)\\b", "box": [0.5, 0.0, 1.0, 0.1]},
    "screens": [
        {"name": "complete", "text": ["LEVEL COMPLETE"], "box": [0.0, 0.3, 1.0, 0.7]},
        {"name": "failed", "text": ["LEVEL FAILED", "OUT OF MOVES"], "box": [0.0, 0.3, 1.0, 0.7]},
        {"name": "continue", "text": ["^CONTINUE\\?$"], "box": [0.0, 0.3, 1.0, 0.7]},
        {"name": "tutorial", "text": ["^NEW (BLOCKER|BOOSTER)$"], "box": [0.0, 0.3, 1.0, 0.7]},
        {"name": "shop", "text": ["^SHOP$"], "box": [0.0, 0.3, 1.0, 0.7],
         "only_without_level": True},
        {"name": "ad", "text": ["^ADVERTISEMENT$"], "box": [0.0, 0.3, 1.0, 0.7]},
        {"name": "home", "text": ["^PLAY$"], "box": [0.0, 0.3, 1.0, 0.7],
         "only_without_level": True},
    ],
    "play_screens": ["play"], "win_screens": ["complete"], "fail_screens": ["failed"],
    "menu_screens": ["home"], "shop_screens": ["shop"], "ad_screens": ["ad"],
    "overlay_screens": ["tutorial"], "continue_screens": ["continue"],
    "counters": [
        {"name": "coins", "box": [0.0, 0.0, 0.5, 0.1], "kind": "currency"},
        {"name": "timer", "box": [0.3, 0.1, 0.7, 0.15], "kind": "timer", "format": "m:ss"},
    ],
    "difficulty": {"box": [0.0, 0.15, 1.0, 0.2],
                   "labels": {"Very Hard": ["^VERY HARD$"], "Hard": ["^HARD$"]}},
    "boosters": [
        {"name": "Hammer", "type": "Gameplay", "count_box": [0.1, 0.8, 0.3, 0.9],
         "count_pattern": "x?\\s*({number})", "overlay_text": ["^HAMMER!$"],
         "overlay_box": [0.0, 0.3, 1.0, 0.7]},
        {"name": "Bomb", "type": "Gameplay", "price": {"counter": "coins", "amount": 100}},
    ],
}


def make_rules(**changes: object) -> Rules:
    """The test rules, with top-level keys replaced or added."""
    config = json.loads(json.dumps(RULES_CONFIG))
    config.update(changes)
    return parse_rules(config, base_dir=ROOT)


def place(text: str) -> Tuple[float, float, float, float]:
    """Where a game would show this text."""
    if text.startswith("Level"):
        return TOP_RIGHT
    if text.startswith("Coins"):
        return TOP_LEFT
    if re.match(r"^\d{1,2}:\d\d$", text):
        return TIMER
    if text in ("HARD", "VERY HARD"):
        return DIFFICULTY
    if re.match(r"^x\d+$", text):
        return BOOSTER_BAR
    return CENTRE


def script_lines(script: Sequence[Tuple[float, Sequence[str]]], video: str = "v1",
                 step_ms: int = STEP_MS, start_ms: int = 0) -> List[Dict[str, object]]:
    """Frame lines of ocr.jsonl for a script."""
    lines = []
    ms = start_ms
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
    """Write a version-2 ocr.jsonl with one header, the lines and a done line per video."""
    with open(path, "w", encoding="utf-8") as handle:
        for number, script in enumerate(videos, 1):
            name = "v%d" % number
            lines = script_lines(script, name, step_ms)
            duration = len(lines) * step_ms
            header = {"video": name, "path": "/nonexistent/%s.mp4" % name, "duration_ms": duration,
                      "recorded": recorded[number - 1] if recorded else "",
                      "recorded_source": "metadata" if recorded else "file",
                      "fps": 1000.0 / step_ms, "start_ms": 0, "end_ms": duration, "mode": "full"}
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


def timeline_of(*videos: Sequence[Tuple[float, Sequence[str]]], rules: Optional[Rules] = None,
                recorded: Optional[Sequence[str]] = None):
    """Classify and build the timeline of a script. Returns (scan, rules, timeline)."""
    rules = rules or make_rules()
    scan = load_script(*videos, recorded=recorded)
    classify_frames(scan.frames, rules)
    return scan, rules, build_timeline(scan, rules)


def results(timeline) -> List[Tuple[object, int, str]]:
    """(level, try, result) of every attempt."""
    return [(attempt.level, attempt.try_number, attempt.result) for attempt in timeline.attempts]
