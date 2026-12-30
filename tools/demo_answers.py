"""answers.json for the generated demo, written from its truth file.

    python3 tools/demo_answers.py demo/demo.truth.json demo/answers/answers.json

What an agent would find by looking stands in the truth file, which the generator writes from the
script it draws. This turns it into the entries of docs/ANSWERS.md, so that the whole way from the
recording to the workbook can be proven without an agent (tools/check_answers.py).
"""
import json
import os
import sys
from typing import Dict, List, Optional, Tuple

# How the generator lays out a board of 56 px cells with gaps of 8 px (pixels of its frame).
BOARD_TOP, CELL, PITCH = 230, 56, 64
STEP_MS = 250                     # the recording is sampled this often

RESULTS = {"win": "win", "fail": "fail", "unknown": "quit", "open": "unfinished"}
BREAKS = {"menu": "menu", "shop": "shop", "overlay": "popup", "continue": "popup",
          "win": "result", "fail": "result", "other": "other"}

Entry = Dict[str, object]


def answers_from(truth: Entry) -> Entry:
    parts = truth["video"]["parts"]

    def at(ms: int, end: bool = False) -> Tuple[str, float]:
        """The recording and the seconds in it, of the first sampled frame that shows what is new.
        The end of one recording is not the start of the next."""
        ms = -(-ms // STEP_MS) * STEP_MS
        number = next(number for number, part in enumerate(parts, 1)
                      if ms < part["end_ms"] or ms == part["end_ms"] and (end or number == len(parts)))
        return "v%d" % number, (ms - parts[number - 1]["start_ms"]) / 1000.0

    def moment(ms: int, **more: object) -> Entry:
        video, seconds = at(ms)
        return dict({"video": video, "at_s": seconds}, **more)

    def span(start_ms: int, end_ms: int, **more: object) -> Entry:
        (video, start), (end_video, end) = at(start_ms), at(end_ms, end=True)
        return dict({"video": video, "start_s": start, "end_s": end, "end_video": end_video}, **more)

    def level(attempt: Entry) -> Entry:
        # A popup over the field belongs to the level: the level starts with it.
        start = next((screen["start_ms"] for screen in truth["screens"]
                      if screen["role"] == "overlay" and screen["end_ms"] == attempt["start_ms"]),
                     attempt["start_ms"])
        entry = span(start, attempt["end_ms"], level=attempt["level"],
                     result=RESULTS[attempt["result"]], difficulty=attempt["difficulty"],
                     timer_start=attempt["timer_start"], timer_left=attempt["timer_end"],
                     continues=attempt["continues"],
                     board=dict(board(attempt["board"]),
                                **moment(attempt["start_ms"] + STEP_MS)))
        if attempt["result_ms"] is not None:
            entry["result_s"] = at(attempt["result_ms"], end=True)[1]
        if attempt["level_source"] == "carried":
            entry["note"] = "its number is not shown; it follows from its neighbours"
        return entry

    def board(found: Entry) -> Entry:
        width, height = truth["video"]["width"], truth["video"]["height"]
        across, down = (count * PITCH - (PITCH - CELL) for count in (found["cols"], found["rows"]))
        left = (width - across) / 2.0
        return {"cols": found["cols"], "rows": found["rows"], "missing": 0,
                "colors": len(found["color_counts"]), "objects": found["object_count"],
                "empty": found["empty_cells"], "blockers": found["blocker_counts"],
                "box": [left / width, BOARD_TOP / height, (left + across) / width,
                        (BOARD_TOP + down) / height]}

    def money(change: Entry) -> Entry:
        why, _, booster = change["label"].partition(":")
        entry = moment(change["settled_ms"], currency=change["counter"], before=change["before"],
                       after=change["after"], why=why)
        if booster:
            entry["booster"] = booster
        if change["attempt"] is not None:
            entry["level"] = change["attempt"] - 1
        return entry

    def uses(name: str, counts: List[Entry]) -> List[Entry]:
        return [moment(after["ms"], name=name) for before, after in zip(counts, counts[1:])
                if after["value"] < before["value"]]

    def seen(kind: str, thing: Entry) -> Optional[Entry]:
        return next((moment(popup["ms"]) for popup in truth["popups"]
                     if (popup["kind"], popup["name"]) == (kind, thing["name"])), None)

    coins, length = truth["counters"]["coins"], truth["video"]["duration_ms"]
    return {
        "game": "Demo", "author": "GameDecon",
        "levels": [level(attempt) for attempt in truth["attempts"]],
        "ads": [span(screen["start_ms"], screen["end_ms"], kind="forced")
                for screen in truth["screens"] if screen["role"] == "ad"],
        "breaks": [span(screen["start_ms"], screen["end_ms"], what=BREAKS[screen["role"]])
                   for screen in truth["screens"] if screen["role"] in BREAKS],
        "currencies": [{"name": "coins", "first": moment(0, value=coins[0]["value"]),
                        "last": moment(length, value=coins[-1]["value"])}],
        "money": [money(change) for change in truth["economy"]],
        "boosters": [dict(name=thing["name"], type=thing["type"], first_level=thing["first_level"],
                          first_seen=seen("booster", thing)) for thing in truth["boosters"]],
        "booster_uses": [use for name, counts in sorted(truth["counters"].items())
                         if name.startswith("booster:") for use in uses(name.split(":")[1], counts)],
        "blockers": [dict(name=thing["name"], placement="Cell", first_level=thing["first_level"],
                          first_seen=seen("blocker", thing)) for thing in truth["blockers"]]}


def write_answers(truth_path: str, answers_path: str) -> None:
    with open(truth_path, encoding="utf-8") as handle:
        found = answers_from(json.load(handle))
    os.makedirs(os.path.dirname(os.path.abspath(answers_path)), exist_ok=True)
    with open(answers_path, "w", encoding="utf-8") as handle:
        json.dump(found, handle, indent=1)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    write_answers(sys.argv[1], sys.argv[2])
