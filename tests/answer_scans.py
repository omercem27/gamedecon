"""Synthetic recordings for the tests of check and compare: a script of (seconds, texts), where
every text says where it stands: "Level 3 @50,13" is centred at 50 % from the left and 13 % from
the top. Without a place a text stands in the middle."""
import json
import os
import tempfile
from typing import Dict, List, Sequence, Tuple

from gamedecon.answers import Answers, parse_answers
from gamedecon.data import load_scan
from gamedecon.model import ScanData

STEP_MS = 250
Script = Sequence[Tuple[float, Sequence[str]]]


def text_item(text: str) -> List[object]:
    words, _, place = text.partition(" @")
    x, y = (float(part) / 100 for part in (place or "50,45").split(","))
    width = 0.02 * len(words)
    return [words, x - width / 2, y - 0.01, width, 0.02, 1.0]


def write_scan(folder: str, *videos: Script) -> str:
    """Write ocr.jsonl for one or more recordings into a folder and return the folder."""
    with open(os.path.join(folder, "ocr.jsonl"), "w", encoding="utf-8") as handle:
        for number, script in enumerate(videos, 1):
            name, lines = "v%d" % number, []
            for seconds, texts in script:
                for _ in range(int(round(seconds * 1000 / STEP_MS))):
                    lines.append({"f": "%s_%08d.jpg" % (name, len(lines) * STEP_MS),
                                  "t": [text_item(text) for text in texts]})
            length = len(lines) * STEP_MS
            handle.write(json.dumps({"scan": {"video": name, "path": "/nonexistent/%s.mp4" % name,
                                              "duration_ms": length, "fps": 1000.0 / STEP_MS,
                                              "start_ms": 0, "end_ms": length}}) + "\n")
            handle.writelines(json.dumps(line) + "\n" for line in lines)
            handle.write(json.dumps({"done": {"video": name, "lines": len(lines)}}) + "\n")
    return folder


def scan_of(*videos: Script) -> ScanData:
    with tempfile.TemporaryDirectory() as folder:
        return load_scan(os.path.join(write_scan(folder, *videos), "ocr.jsonl"))


def answers_of(scan: ScanData, **parts: object) -> Answers:
    return parse_answers(parts, scan)


def level(number: int, start: float, end: float, result: str = "win", **more: object
          ) -> Dict[str, object]:
    return dict({"level": number, "start_s": start, "end_s": end, "result": result}, **more)


def stretch(start: float, end: float, **more: object) -> Dict[str, object]:
    return dict({"start_s": start, "end_s": end}, **more)


def change(at: float, before: float, after: float, why: str = "gain", currency: str = "coins",
           **more: object) -> Dict[str, object]:
    return dict({"at_s": at, "currency": currency, "before": before, "after": after, "why": why},
                **more)


def balance(name: str, first: Tuple[float, float], last: Tuple[float, float]) -> Dict[str, object]:
    return {"name": name, "first": {"at_s": first[0], "value": first[1]},
            "last": {"at_s": last[0], "value": last[1]}}
