"""The way with answers.json, from the recording to the workbook, on the generated demo.

    python3 tools/check_answers.py          (make check runs it after `make demo`)

The answers come from the demo's truth file (tools/demo_answers.py), where an agent would look.
Everything else is what an agent runs: read, look, boards, check, build. It proves that

1. right answers pass `check`: nothing is Wrong, and no answered value is doubted;
2. the numbers of the workbook are those of the truth.

Exits with 1 and says what differs when any of this fails.
"""
import contextlib
import io
import json
import os
import shutil
import sys
from typing import Dict, List, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]

from demo_answers import RESULTS, write_answers  # noqa: E402
from gamedecon.cli import main as gamedecon  # noqa: E402
from gamedecon.deliver import RESULTS as CALLED  # noqa: E402

DEMO = os.path.join(ROOT, "demo")
TRUTH = os.path.join(DEMO, "demo.truth.json")
GAME = os.path.join(DEMO, "answers")            # the folder of the game, as in my-games/
OUT = os.path.join(GAME, "out")
STEP_S = 0.25                                   # the recording is sampled this often
ABOUT_VALUES = ("value-", "balance-", "change-")   # how the ids of these questions begin
ROUNDING_S = 0.06                               # the workbook has tenths of a second

Row = Dict[str, object]


def run(*words: str) -> int:
    """One command; what it prints is shown only when it fails."""
    said = io.StringIO()
    code: object = 0
    with contextlib.redirect_stdout(said):
        try:
            gamedecon([words[0]] + list(words[1:]) + ["--out", OUT])
        except SystemExit as leaving:
            code = leaving.code
    if code not in (0, None) and words[0] != "check":
        print(said.getvalue())
        raise SystemExit("check_answers: `gamedecon %s` failed: %s" % (words[0], code))
    print("  %s: done" % " ".join(words[:1] + tuple(word for word in words[1:] if "/" not in word)))
    return 0 if code in (0, None) else 1


def doubts() -> List[str]:
    """What `check` found although the answers are right: anything Wrong, any doubted value.
    Another question may be fair; it is only printed."""
    with open(os.path.join(OUT, "check.json"), encoding="utf-8") as handle:
        found = json.load(handle)
    for one in found["look"]:
        if not one["id"].startswith(ABOUT_VALUES):
            print("  check also asks: %(text)s (%(id)s)" % one)
    return ["check says Wrong: %(text)s (%(id)s)" % one for one in found["wrong"]] + [
        "check doubts a right value: %(text)s (%(id)s)" % one for one in found["look"]
        if one["id"].startswith(ABOUT_VALUES)]


# --- The workbook against the truth ----------------------------------------------------------

def rows_of(sheet: object, header: int = 1) -> List[Row]:
    table = list(sheet.iter_rows(min_row=header, values_only=True))  # type: ignore[attr-defined]
    return [dict(zip(table[0], row)) for row in table[1:] if any(value is not None for value in row)]


def seconds(text: object) -> float:
    minutes, rest = str(text).split(":")
    return int(minutes) * 60 + float(rest)


class Comparison:
    def __init__(self) -> None:
        self.compared = 0
        self.problems: List[str] = []

    def same(self, what: str, found: object, expected: object) -> None:
        self.compared += 1
        if found != expected:
            self.problems.append("%s is %r in the workbook, %r in the truth" % (what, found, expected))

    def close(self, what: str, found: float, expected_ms: float, steps: int = 1) -> None:
        """A time or a length; every edge it depends on may lie one sample beside the truth."""
        self.compared += 1
        if abs(found - expected_ms / 1000.0) > steps * STEP_S + ROUNDING_S:
            self.problems.append("%s is %.1f s in the workbook, %.1f s in the truth"
                                 % (what, found, expected_ms / 1000.0))


def compare_attempts(rows: Sequence[Row], truth: Row, found: Comparison) -> None:
    found.same("the number of attempts", len(rows), len(truth["attempts"]))
    for row, attempt in zip(rows, truth["attempts"]):
        name, board = "attempt %d: " % attempt["index"], attempt["board"]
        result, reason = CALLED[RESULTS[attempt["result"]]]
        for column, expected in (
                ("level", attempt["level"]), ("try", attempt["try"]), ("result", result),
                ("end_reason", reason or None), ("continues", attempt["continues"]),
                ("difficulty", attempt["difficulty"]), ("timer_start", attempt["timer_start"]),
                ("timer_end", attempt["timer_end"]),
                ("boosters_used", ", ".join(attempt["boosters_used"]) or None),
                ("grid", "%dx%d" % (board["cols"], board["rows"])),
                ("color_count", len(board["color_counts"])), ("object_count", board["object_count"]),
                ("empty_cells", board["empty_cells"]),
                ("blocker_counts", "; ".join("%s=%d" % item for item in sorted(
                    board["blocker_counts"].items())) or None)):
            found.same(name + column, row[column], expected)
        found.close(name + "end", seconds(row["session_end"]), attempt["end_ms"])
        found.close(name + "play time", float(str(row["play_seconds"])), attempt["play_ms"], 2)


def compare_money(rows: Sequence[Row], truth: Row, found: Comparison) -> None:
    found.same("the number of changes", len(rows), len(truth["economy"]))
    for number, (row, change) in enumerate(zip(rows, truth["economy"]), 1):
        for column in ("counter", "delta", "before", "after", "label", "level", "attempt"):
            found.same("change %d: %s" % (number, column), row[column], change[column])
        found.close("change %d: time" % number, seconds(row["session_time"]), change["settled_ms"])


def compare_summary(values: Row, truth: Row, found: Comparison) -> None:
    results = [attempt["result"] for attempt in truth["attempts"]]
    changes = [change["delta"] for change in truth["economy"]]
    coins = truth["counters"]["coins"]
    for name, expected in (
            ("Won", results.count("win")), ("Failed", results.count("fail")),
            ("Ads watched", sum(screen["role"] == "ad" for screen in truth["screens"])),
            ("coins earned", sum(change for change in changes if change > 0)),
            ("coins spent", -sum(change for change in changes if change < 0)),
            ("coins at the start", coins[0]["value"]), ("coins at the end", coins[-1]["value"]),
            ("Unrecognised time (s)", 0)):
        found.same(name, values[name], expected)
    found.close("the session", float(str(values["Session length (s)"])), truth["video"]["duration_ms"])
    for name, roles in (("Time playing (s)", ("play",)), ("Time in menus (s)", ("menu",)),
                        ("Time in the shop (s)", ("shop",)), ("Time on ads (s)", ("ad",)),
                        ("Time on result screens (s)", ("win", "fail")),
                        ("Time on popups and offers (s)", ("overlay", "continue"))):
        mine = [screen for screen in truth["screens"] if screen["role"] in roles]
        found.close(name, float(str(values[name])), sum(
            screen["end_ms"] - screen["start_ms"] for screen in mine), len(mine))


def compare_levels(book: object, truth: Row, found: Comparison) -> None:
    levels = rows_of(book["Level Design Deconstruction"], header=2)  # type: ignore[index]
    tries: Dict[int, List[Row]] = {}
    for attempt in truth["attempts"]:
        tries.setdefault(attempt["level"], []).append(attempt)
    found.same("the number of levels", len(levels), len(tries))
    for row, (level, attempts) in zip(levels, sorted(tries.items())):
        found.same("the level", list(row.values())[0], level)
        found.same("level %d: attempts" % level, row["Attempts"], len(attempts))
        for things, used in (("boosters", "boosters_used"), ("blockers", "blockers")):
            for thing in truth[things]:
                found.same("level %d: %s" % (level, thing["name"]), row[thing["name"]],
                           any(thing["name"] in attempt[used] for attempt in attempts))
    for title, things in (("Level Blockers Overview", "blockers"), ("Boosters Overview", "boosters")):
        found.same(title, {row["Name"]: row["First Introduction Level"]
                           for row in rows_of(book[title], header=2)},  # type: ignore[index]
                   {thing["name"]: thing["first_level"] for thing in truth[things]})


def compare(truth: Row) -> Comparison:
    import openpyxl
    book, found = openpyxl.load_workbook(os.path.join(OUT, "deconstruction.xlsx")), Comparison()
    compare_attempts(rows_of(book["Attempts"]), truth, found)
    compare_money(rows_of(book["Economy"]), truth, found)
    compare_summary({row["Item"]: row["Value"] for row in rows_of(book["Summary"])}, truth, found)
    compare_levels(book, truth, found)
    return found


def main() -> int:
    if not os.path.exists(TRUTH):
        raise SystemExit("check_answers: there is no demo yet. Run `make demo` first.")
    with open(TRUTH, encoding="utf-8") as handle:
        truth = json.load(handle)
    shutil.rmtree(GAME, ignore_errors=True)
    run("read", *[os.path.join(DEMO, part["file"]) for part in truth["video"]["parts"]])
    write_answers(TRUTH, os.path.join(GAME, "answers.json"))
    for words in (("look", "--step", "2"), ("look", "--edges"), ("boards",), ("check",),
                  ("build", "--clips", "none")):
        run(*words)
    found = compare(truth)
    problems = doubts() + found.problems
    for problem in problems:
        print("PROBLEM: " + problem)
    print("check_answers: %s" % (
        "right answers pass check, and %d numbers of the workbook equal the truth" % found.compared
        if not problems else "%d problem(s)" % len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
