"""The coverage report: everything GameDecon could not read, had to assume, or wants checked.

A fast tool that quietly misses a level, a fail or a coin change is worse than a slow one,
so every run ends with this report. It always states the five numbers the product brief asks
for (time that matched no screen, gaps in the timeline, attempts without a result, counter
values that could not be read, frames that failed), also when they are zero, followed by
every single item with its time, so the owner knows exactly where to look.
"""
from collections import Counter
from typing import Dict, List, Optional, Sequence

from .data import timecode
from .model import (COVERAGE_STATS, Coverage, CoverageItem, CounterEvent, CounterReading, Frame,
                    ScanData, Timeline)
from .rules import Rules
from .shown import counter_text, quoted_counter_text, quoted_screen_texts
from .summary import returned_ads

# Readings that count as "could not be read": the counter was expected on that screen.
UNREADABLE_STATUSES = ("unparsed", "clipped", "low_confidence")
SEVERITY_ORDER = {"problem": 0, "warning": 1, "info": 2}


def _unmatched_items(frames: Sequence[Frame], rules: Rules) -> List[CoverageItem]:
    """Stretches of frames that matched no screen and lasted at least `coverage_gap_ms`."""
    items = []
    stretch: List[Frame] = []
    for frame in list(frames) + [None]:  # type: ignore[list-item]
        unmatched = frame is not None and frame.screen == rules.default
        same_video = frame is not None and stretch and stretch[-1].video == frame.video
        if unmatched and (not stretch or same_video):
            stretch.append(frame)
            continue
        if stretch:
            duration = sum(line.duration_ms for line in stretch)
            if duration >= rules.coverage_gap_ms:
                texts = Counter(text.s for line in stretch for text in line.texts)
                shown = quoted_screen_texts(text for text, _ in texts.most_common(3))
                items.append(CoverageItem(
                    kind="unmatched_frames", severity="warning",
                    detail="%.1f s from %s matched no screen of the rules (text seen: %s)."
                           % (duration / 1000.0, timecode(stretch[0].ms), shown),
                    frame=stretch[0].ref(), end=stretch[-1].ref(), count=len(stretch)))
        stretch = [frame] if unmatched else []
    return items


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
    items = []
    for frame in frames:
        if frame.error:
            items.append(CoverageItem(kind="frame_error", severity="problem",
                                      detail="Frame %s could not be read: %s." % (frame.file,
                                                                                   frame.error),
                                      frame=frame.ref()))
        for region in frame.audit_mismatches:
            items.append(CoverageItem(kind="skip_audit_mismatch", severity="info",
                                      detail="An audit read of region %s at %s differed from "
                                             "the copied result." % (region, timecode(frame.ms)),
                                      frame=frame.ref()))
    return items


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


def _counter_items(readings: Dict[str, List[CounterReading]]) -> List[CoverageItem]:
    """One item per stretch of unreadable values of each counter."""
    items = []
    for name, series in readings.items():
        stretch: List[CounterReading] = []
        for reading in list(series) + [None]:  # type: ignore[list-item]
            if reading is not None and reading.status in UNREADABLE_STATUSES:
                stretch.append(reading)
                continue
            if stretch:
                example = quoted_counter_text(stretch[0].raw_text) if stretch[0].raw_text \
                    else "nothing"
                items.append(CoverageItem(
                    kind="counter_unreadable", severity="warning",
                    detail="%s could not be read on %d frame(s) from %s (read: %s)."
                           % (name, len(stretch), timecode(stretch[0].frame.ms), example),
                    frame=stretch[0].frame, end=stretch[-1].frame, count=len(stretch)))
                stretch = []
        late = [reading for reading in series if reading.status == "out_of_order"]
        if late:
            items.append(CoverageItem(
                kind="counter_out_of_order", severity="warning",
                detail="%s can only rise (\"only_rises\"), but %d frame(s) showed a value that "
                       "does not fit the ones around it, first \"%s\" at %s. These were left "
                       "out." % (
                           name, len(late), counter_text(late[0].raw_text, late[0].raw_value),
                           timecode(late[0].frame.ms)),
                frame=late[0].frame, count=len(late)))
        rounded = [reading for reading in series if reading.resolution > 1]
        if rounded:
            items.append(CoverageItem(
                kind="counter_rounded", severity="info",
                detail="%s is shown rounded (for example \"%s\"), so changes smaller than %g "
                       "cannot be seen." % (name, counter_text(rounded[0].raw_text,
                                                         rounded[0].raw_value),
                                            rounded[0].resolution),
                frame=rounded[0].frame))
    return items


# Up to this many places get an item each; more are listed in one item, the first ones by time.
AD_RETURNS_LISTED = 3
AD_RETURN_TIMES = 10


def _ad_items(timeline: Timeline, rules: Rules) -> List[CoverageItem]:
    """Places where a second ad may be the first one, left and opened again. The number of ads
    is not changed: two real ads in a row look the same."""
    pairs = returned_ads(timeline, rules.default)
    if len(pairs) <= AD_RETURNS_LISTED:
        return [CoverageItem(
            kind="ad_may_continue", severity="info",
            detail="The ad at %s followed %.1f s after another one, with no play between; it "
                   "may be the same ad continued. It is counted as a new ad." % (
                       timecode(second.start.ms), gap_ms / 1000.0),
            frame=second.start, end=second.end) for _, second, gap_ms in pairs]
    places = ["%s %s" % (second.start.video, timecode(second.start.ms)) for _, second, _ in pairs]
    more = len(places) - AD_RETURN_TIMES
    return [CoverageItem(
        kind="ad_may_continue", severity="info",
        detail="%d ads followed shortly after another one, with no play between; each may be the "
               "same ad continued. They are counted as new ads (at %s%s)." % (
                   len(places), ", ".join(places[:AD_RETURN_TIMES]),
                   " and %d more" % more if more > 0 else ""),
        frame=pairs[0][1].start, end=pairs[-1][1].end, count=len(pairs))]


def _attempt_items(timeline: Timeline) -> List[CoverageItem]:
    items = []
    for attempt in timeline.attempts:
        if attempt.result in ("unknown", "open"):
            reason = {"left_to_menu": "the player went back to a menu",
                      "level_changed": "another level started",
                      "recording_ended": "the recording ended"}.get(attempt.end_reason,
                                                                    "no result screen was seen")
            items.append(CoverageItem(
                kind="attempt_without_result", severity="warning",
                detail="Attempt %d (level %s, try %d) has no result: %s." % (
                    attempt.index, attempt.level, attempt.try_number, reason),
                frame=attempt.start, end=attempt.end, level=attempt.level,
                attempt_index=attempt.index))
    return items


def _stats(scan: ScanData, timeline: Timeline, readings: Dict[str, List[CounterReading]],
           events: Sequence[CounterEvent], items: Sequence[CoverageItem], unmatched_screen: str
           ) -> Dict[str, float]:
    frames = scan.frames
    total_ms = sum(frame.duration_ms for frame in frames) or 1
    unmatched = [frame for frame in frames if frame.screen == unmatched_screen]
    unmatched_ms = sum(frame.duration_ms for frame in unmatched)
    kinds = Counter(item.kind for item in items)
    problem_audits = sum(1 for item in items
                         if item.kind == "skip_audit_mismatch" and item.severity == "problem")
    values = {
        "frames_total": len(frames),
        "frames_unmatched": len(unmatched),
        "share_unmatched": round(unmatched_ms / float(total_ms), 4),
        "frames_failed": sum(1 for frame in frames if frame.error),
        "gaps_over_threshold": kinds["timeline_gap"] + kinds["unmatched_frames"],
        "attempts_total": len(timeline.attempts),
        "attempts_without_result": sum(1 for attempt in timeline.attempts
                                       if attempt.result in ("unknown", "open")),
        "results_without_play": kinds["result_without_play"],
        "attempts_low_confidence": sum(1 for attempt in timeline.attempts
                                       if attempt.confidence == "low"),
        "counter_values_unreadable": sum(1 for series in readings.values() for reading in series
                                         if reading.status in UNREADABLE_STATUSES),
        "events_low_confidence": sum(1 for event in events if event.confidence == "low"),
        "state_corrections": len(timeline.corrections),
        "frames_copied": sum(1 for frame in frames if frame.copied_regions),
        "skip_audit_mismatches": problem_audits,
    }
    return {key: values[key] for key in COVERAGE_STATS}


def reading_items(scan: ScanData) -> List[CoverageItem]:
    """What went wrong while the text was read: unread parts, broken frames, gaps."""
    return _scan_items(scan) + _frame_items(scan.frames) + _gap_items(scan.frames, scan)


def coverage_of(scan: ScanData, timeline: Timeline, readings: Dict[str, List[CounterReading]],
                events: Sequence[CounterEvent], items: Sequence[CoverageItem],
                unmatched_screen: str) -> Coverage:
    """The items in the order of the session, with the fixed statistics."""
    ordered = sorted(items, key=lambda item: (item.frame.session_ms if item.frame else -1,
                                              SEVERITY_ORDER.get(item.severity, 3)))
    return Coverage(stats=_stats(scan, timeline, readings, events, ordered, unmatched_screen),
                    items=ordered)


def build_coverage(scan: ScanData, timeline: Timeline, readings: Dict[str, List[CounterReading]],
                   events: Sequence[CounterEvent], extra_items: Sequence[CoverageItem],
                   rules: Rules) -> Coverage:
    """Collect every coverage item of the run and the fixed statistics."""
    items = reading_items(scan)
    items += _unmatched_items(scan.frames, rules)
    items += list(timeline.items)
    items += _attempt_items(timeline)
    items += _ad_items(timeline, rules)
    items += _counter_items(readings)
    items += list(extra_items)
    for warning in rules.warnings:
        items.append(CoverageItem(kind="rules_warning", severity="info", detail=warning))
    return coverage_of(scan, timeline, readings, events, items, rules.default)


def _where(item: CoverageItem) -> str:
    if item.frame is None:
        return ""
    return "%s %s" % (item.frame.video, timecode(item.frame.ms))


def coverage_lines(coverage: Coverage, max_items: Optional[int] = None) -> List[str]:
    """The coverage report in plain words: the five headline numbers, then every item.

    `max_items` limits the list in the terminal; report.md and the workbook show all items.
    Of a workbook made from answers only what is open or not sure is listed. Its notes and
    settled questions, often a hundred, are counted here and stand in the Coverage sheet.
    """
    stats = coverage.stats
    lines = list(coverage.headline) or [
        "Coverage report (what GameDecon could not read or had to assume):",
        "  Time that matched no screen: %.1f%% (%d of %d frames)" % (
            100 * stats["share_unmatched"], stats["frames_unmatched"], stats["frames_total"]),
        "  Gaps in the timeline longer than a few seconds: %d" % stats["gaps_over_threshold"],
        "  Attempts without a result: %d of %d" % (stats["attempts_without_result"],
                                                    stats["attempts_total"]),
        "  Counter values that could not be read: %d" % stats["counter_values_unreadable"],
        "  Frames that failed to decode or read: %d" % stats["frames_failed"],
    ]
    infos = [item for item in coverage.items if item.severity == "info"]
    shown = [item for item in coverage.items if item.severity != "info"]
    if not coverage.headline:
        shown += infos
    elif infos:
        lines.append("  Notes and settled questions: %d (in the Coverage sheet and coverage.csv)"
                     % len(infos))
    if max_items is not None and len(shown) > max_items:
        hidden = len(shown) - max_items
        shown = shown[:max_items]
    else:
        hidden = 0
    if shown:
        lines.append("  Details (check these places in the video):")
    for item in shown:
        where = _where(item)
        lines.append("   - [%s] %s%s" % (item.severity, where + ": " if where else "", item.detail))
    if hidden:
        lines.append("   ... and %d more (all of them are in report.md and coverage.csv)" % hidden)
    return lines
