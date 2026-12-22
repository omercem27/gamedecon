"""How good is a rules file? The same analysis as `analyze`, in memory, in about a second.

`assess` runs the text part of the analysis (screens, attempts, counters, economy, facts,
coverage) with a rules file and returns what a person or the rules agent needs to judge it:
the attempts with their results, where the time went, the coin changes, the coverage report,
and the texts that matched no screen, most time first. It writes nothing and needs no video,
so rules can be tried again and again. Boards, clips and the workbook come with `analyze`.
"""
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from .classify import classify_frames
from .counters import read_counters
from .coverage import build_coverage, coverage_lines
from .data import timecode
from .economy import build_events
from .features import fill_attempts
from .model import Coverage, ScanData, Timeline
from .rules import Rules
from .shown import LONGER_TEXT, quoted_screen_text
from .timeline import build_timeline

UNMATCHED_EXAMPLES = 15

# Coverage kinds that a good rules file can remove; the others describe the recording itself
# (a recording that ends mid-level, a pause between files, no sound).
RULE_PROBLEMS = ("unmatched_frames", "timeline_gap", "result_without_play", "short_play_ignored",
                 "counter_unreadable", "state_correction", "level_assumed", "popup_unassigned")


@dataclass
class Assessment:
    """The verdict on one rules file."""
    timeline: Timeline
    coverage: Coverage
    attempts: List[Tuple[object, ...]]
    events: List[Tuple[object, ...]]
    screen_seconds: Dict[str, float]
    unmatched_texts: List[Tuple[str, float]]       # text, seconds on unmatched frames
    rule_problems: int                             # warnings and problems the rules could fix
    score: float = 0.0                             # lower is better
    notes: List[str] = field(default_factory=list)


def assess(scan: ScanData, rules: Rules) -> Assessment:
    """Analyse the recording's text with these rules and judge the result."""
    classify_frames(scan.frames, rules)
    timeline = build_timeline(scan, rules)
    readings = read_counters(scan.frames, rules)
    facts = fill_attempts(timeline, scan.frames, readings, rules)
    events = build_events(readings, scan.frames, timeline, scan.videos, facts.booster_uses, rules)
    coverage = build_coverage(scan, timeline, readings, events, facts.items, rules)
    attempts = [(a.index, a.level, a.try_number, a.result, a.end_reason or "-",
                 "%s %s" % (a.start.video, timecode(a.start.ms)), round(a.play_ms / 1000.0, 1),
                 a.difficulty, a.timer_start, a.timer_end,
                 ",".join(sorted({use.name for use in a.boosters_used})) or "-", a.confidence)
                for a in timeline.attempts]
    event_rows = [("%s %s" % (e.frame.video, timecode(e.frame.ms)), e.counter, e.delta, e.after,
                   e.screen, e.level, e.label, e.confidence) for e in events]
    seconds: Dict[str, float] = Counter()
    for run in timeline.runs:
        seconds[run.screen] += run.duration_ms / 1000.0
    unmatched: Dict[str, float] = Counter()
    for frame in scan.frames:
        if frame.screen == rules.default:
            for text in frame.texts:
                unmatched[text.s] += frame.duration_ms / 1000.0
    problems = sum(1 for item in coverage.items
                   if item.kind in RULE_PROBLEMS and item.severity != "info")
    result = Assessment(timeline=timeline, coverage=coverage, attempts=attempts, events=event_rows,
                        screen_seconds={k: round(v, 1) for k, v in seconds.items()},
                        unmatched_texts=[(text, round(sec, 1)) for text, sec in
                                         Counter(unmatched).most_common(UNMATCHED_EXAMPLES)],
                        rule_problems=problems)
    result.score = round(problems + 10 * coverage.stats["share_unmatched"]
                         + coverage.stats["attempts_low_confidence"], 3)
    return result


def assessment_report(result: Assessment) -> str:
    """The assessment as plain text: attempts, time, coin changes, coverage, unmatched texts."""
    lines = ["Attempts (#, level, try, result, end reason, start, play s, difficulty, timer "
             "start, timer end, boosters, confidence):"]
    lines += ["  %s" % (row,) for row in result.attempts] or ["  none"]
    lines += ["", "Time per screen (s): %s" % ", ".join(
        "%s %.1f" % item for item in sorted(result.screen_seconds.items(), key=lambda i: -i[1]))]
    lines += ["", "Counter changes (time, counter, change, balance, screen, level, label, "
              "confidence):"]
    lines += ["  %s" % (row,) for row in result.events] or ["  none"]
    lines += [""] + coverage_lines(result.coverage, max_items=40)
    lines += ["", "Texts on frames that matched no screen (seconds):"]
    shown = [(text, sec) for text, sec in result.unmatched_texts
             if quoted_screen_text(text) != LONGER_TEXT]
    lines += ["  %r %.1f" % item for item in shown]
    longer = len(result.unmatched_texts) - len(shown)
    if longer:
        lines.append("  %d longer texts are left out (see the frames, or ocr.jsonl)" % longer)
    lines += [] if result.unmatched_texts else ["  none"]
    lines += ["", "Score (lower is better): %g; problems the rules could fix: %d" % (
        result.score, result.rule_problems)]
    return "\n".join(lines)
