"""The coverage report: what the answers leave open, what is not certain, and what could not be read.

A tool that quietly misses a level, a fail or a coin change is worse than none, so every build ends
with this report. It always states the same few numbers, also when they are zero, followed by every
single item with its time, so the owner knows exactly where to look.
"""
from collections import Counter
from typing import List, Optional, Sequence

from .data import timecode
from .model import UNEXPLAINED, Coverage, CoverageItem, CounterEvent, Frame, ScanData, Timeline

SEVERITY_ORDER = {"problem": 0, "warning": 1, "info": 2}
UNEXPLAINED_LISTED = 5            # the report names this many of the longest unexplained places
UNEXPLAINED_LISTED_MS = 1000      # ... when they last at least this long


# --- What went wrong while the text was read ------------------------------------------------

def _gap_items(frames: Sequence[Frame], scan: ScanData) -> List[CoverageItem]:
    """Pauses between consecutive lines longer than twice the sampling step."""
    steps = {video.name: video.step_ms for video in scan.videos}
    items = []
    for first, second in zip(frames, frames[1:]):
        step = steps.get(first.video, 0)
        if first.video != second.video or step <= 0:
            continue
        if second.ms - first.ms > 2 * step:
            items.append(CoverageItem(
                kind="timeline_gap", severity="problem",
                detail="No frames were read between %s and %s of %s." % (
                    timecode(first.ms), timecode(second.ms), first.video),
                frame=first.ref(), end=second.ref()))
    return items


def _frame_items(frames: Sequence[Frame]) -> List[CoverageItem]:
    return [CoverageItem(kind="frame_error", severity="problem",
                         detail="Frame %s could not be read: %s." % (frame.file, frame.error),
                         frame=frame.ref()) for frame in frames if frame.error]


def _scan_items(scan: ScanData) -> List[CoverageItem]:
    items = []
    for video in scan.videos:
        if not video.complete:
            items.append(CoverageItem(kind="scan_incomplete", severity="problem",
                                      detail="The text of %s was not read to the end. Run the "
                                             "same command again to finish it." % video.name))
    for problem in scan.problems:
        items.append(CoverageItem(kind="scan_incomplete", severity="warning", detail=problem))
    return items


# --- The report -----------------------------------------------------------------------------

def _longest_unexplained(timeline: Timeline) -> str:
    """": v1 3:20.0 to 3:31.0, ...": where to look for what nobody explained."""
    runs = sorted((run for run in timeline.runs if run.screen == UNEXPLAINED
                   and run.duration_ms >= UNEXPLAINED_LISTED_MS), key=lambda run: -run.duration_ms)
    places = ["%s %s to %s" % (run.start.video, timecode(run.start.ms), timecode(run.end.ms))
              for run in runs[:UNEXPLAINED_LISTED]]
    more = len(runs) - len(places)
    return (": " if places else "") + ", ".join(places) + (" and %d more" % more if more else "")


def build_coverage(scan: ScanData, timeline: Timeline, events: Sequence[CounterEvent],
                   items: Sequence[CoverageItem]) -> Coverage:
    """Every item in the order of the session, with the statistics and the first lines. `items`
    are those of the answers and of the evidence; what went wrong while reading is added here."""
    frames = scan.frames
    items = _scan_items(scan) + _frame_items(frames) + _gap_items(frames, scan) + list(items)
    items.sort(key=lambda item: (item.frame.session_ms if item.frame else -1,
                                 SEVERITY_ORDER[item.severity]))
    kinds = Counter(item.kind for item in items)
    unexplained = [frame for frame in frames if frame.screen == UNEXPLAINED]
    total_ms = sum(frame.duration_ms for frame in frames) or 1
    stats = {
        "frames_total": len(frames),
        "frames_unmatched": len(unexplained),
        "share_unmatched": round(sum(frame.duration_ms for frame in unexplained)
                                 / float(total_ms), 4),
        "frames_failed": sum(1 for frame in frames if frame.error),
        "gaps_over_threshold": kinds["timeline_gap"],
        "attempts_total": len(timeline.attempts),
        "attempts_without_result": sum(1 for attempt in timeline.attempts
                                       if attempt.result in ("unknown", "open")),
        "attempts_low_confidence": sum(1 for attempt in timeline.attempts
                                       if attempt.confidence == "low"),
        "events_low_confidence": sum(1 for event in events if event.confidence == "low"),
        "frames_copied": sum(1 for frame in frames if frame.copied),
        "skip_audit_mismatches": 0,    # no longer counted; the workbook keeps its row
        "questions_open": kinds["question_open"],
        "questions_settled": kinds["question_settled"],
        "answers_not_sure": kinds["answer_not_sure"],
    }
    seconds = sum(run.duration_ms for run in timeline.runs if run.screen == UNEXPLAINED) / 1000.0
    headline = [
        "Coverage report (what the answers leave open or are not sure about):",
        "  Questions of `gamedecon check` that are open: %d (%d settled)" % (
            kinds["question_open"], kinds["question_settled"]),
        "  Answers marked as not sure: %d" % kinds["answer_not_sure"],
        "  Time that no answer explains: %.1f s (%.1f%%; \"%s\" in the Screens sheet)%s" % (
            seconds, 100 * stats["share_unmatched"], UNEXPLAINED, _longest_unexplained(timeline)),
        "  Attempts without a result: %d of %d" % (stats["attempts_without_result"],
                                                    stats["attempts_total"]),
        "  Frames that failed to decode or read: %d" % stats["frames_failed"],
    ]
    return Coverage(headline=headline, stats=stats, items=items)


def _where(item: CoverageItem) -> str:
    if item.frame is None:
        return ""
    return "%s %s: " % (item.frame.video, timecode(item.frame.ms))


def coverage_lines(coverage: Coverage, max_items: Optional[int] = None) -> List[str]:
    """The coverage report in plain words: the headline numbers, then what is open or not sure.

    `max_items` limits the list in the terminal; report.md and the workbook show all of it. Notes
    and settled questions, often a hundred, are only counted here and stand in the Coverage sheet.
    """
    lines = list(coverage.headline)
    shown = [item for item in coverage.items if item.severity != "info"]
    notes = len(coverage.items) - len(shown)
    if notes:
        lines.append("  Notes and settled questions: %d (in the Coverage sheet and coverage.csv)"
                     % notes)
    listed = shown if max_items is None else shown[:max_items]
    if listed:
        lines.append("  Details (check these places in the video):")
    for item in listed:
        lines.append("   - [%s] %s%s" % (item.severity, _where(item), item.detail))
    if len(shown) > len(listed):
        lines.append("   ... and %d more (all of them are in report.md and coverage.csv)"
                     % (len(shown) - len(listed)))
    return lines
